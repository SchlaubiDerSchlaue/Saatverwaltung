import fcntl
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask.sessions import SecureCookieSessionInterface
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.middleware.proxy_fix import ProxyFix

import beete
import konto
import mcp_server

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
SECRET_FILE = os.path.join(DATA_DIR, ".secret")
LEGACY_DATA_FILE = os.path.join(DATA_DIR, "saatgut.json")
LEGACY_DRAFT_FILE = os.path.join(DATA_DIR, "entwuerfe.json")
LEGACY_SETTINGS_FILE = os.path.join(DATA_DIR, "einstellungen.json")
LEGACY_BACKUP_DIR = os.path.join(DATA_DIR, "sicherungen")
LEGACY_FOTOS_DIR = os.path.join(BASE_DIR, "static", "fotos")
KONTO_LOCK_FILE = os.path.join(DATA_DIR, "konto.lock")
MIGRATION_LOCK_FILE = os.path.join(DATA_DIR, "migration.lock")
ANMELDE_VERSUCHE_DATEI = "anmeldeversuche.json"
ANMELDE_VERSUCHE_LOCK = "anmeldeversuche.lock"
ANMELDUNG_MAX_FEHLVERSUCHE = 5
ANMELDUNG_FENSTER_SEKUNDEN = 15 * 60
ANMELDUNG_SPERRE_SEKUNDEN = 15 * 60
ANMELDUNG_GESPERRT_TEXT = (
    "Zu viele fehlgeschlagene Anmeldeversuche. Bitte in 15 Minuten erneut versuchen."
)
LOKALE_PROXY_ADRESSEN = {"127.0.0.1", "::1", "localhost"}

EINHEITEN = ("g", "Stück", "ml", "Pkg")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
MONAT_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
DATUM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MARKEN = (
    "quedlinburger",
    "gardenline",
    "bingenheimer",
    "kiepenkerl",
    "sperli",
    "floraself",
    "reinsaat",
    "dreschflegel",
    "nebelung",
    "austrosaat",
    "sativa",
)


def _env_flag(name: str) -> bool | None:
    wert = os.environ.get(name, "").strip().lower()
    if wert in {"1", "true", "yes", "on"}:
        return True
    if wert in {"0", "false", "no", "off"}:
        return False
    return None


class SaatSessionInterface(SecureCookieSessionInterface):
    """HttpOnly und SameSite=Lax immer; Secure bei HTTPS bzw. hinter Caddy."""

    def get_cookie_secure(self, app: Flask) -> bool:
        erzwungen = _env_flag("SESSION_COOKIE_SECURE")
        if erzwungen is not None:
            return erzwungen
        if has_request_context():
            return bool(request.is_secure)
        return bool(app.config.get("SESSION_COOKIE_SECURE"))


class VertrauensProxyFix:
    """X-Forwarded-* nur vom lokalen Reverse-Proxy oder bei TRUST_PROXY übernehmen."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app
        self.proxied = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)

    def __call__(self, environ, start_response):
        if _proxy_vertrauen(environ.get("REMOTE_ADDR", "")):
            return self.proxied(environ, start_response)
        return self.wsgi_app(environ, start_response)


def _proxy_vertrauen(peer: str) -> bool:
    erzwungen = _env_flag("TRUST_PROXY")
    if erzwungen is not None:
        return erzwungen
    return peer in LOKALE_PROXY_ADRESSEN


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = False
app.session_interface = SaatSessionInterface()
app.wsgi_app = VertrauensProxyFix(app.wsgi_app)


def _secret_key() -> str:
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(SECRET_FILE):
        with open(SECRET_FILE, "r", encoding="utf-8") as f:
            gespeichert = f.read().strip()
        if gespeichert:
            return gespeichert
    neu = secrets.token_hex(32)
    with open(SECRET_FILE, "w", encoding="utf-8") as f:
        f.write(neu)
    os.chmod(SECRET_FILE, 0o600)
    return neu


app.secret_key = _secret_key()


def csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(16)
        session["csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = csrf_token


def zeit_anzeigen(wert) -> str:
    if not wert:
        return "–"
    try:
        return datetime.fromisoformat(str(wert)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(wert)


app.jinja_env.filters["zeit"] = zeit_anzeigen


def aktueller_benutzer() -> dict | None:
    benutzer_id = session.get("benutzer_id")
    if not benutzer_id:
        return None
    benutzer = konto.finde_benutzer(benutzer_id)
    if not benutzer or not benutzer.get("aktiv"):
        return None
    return benutzer


def aktueller_mandant_id() -> str | None:
    if has_request_context():
        api_id = getattr(request, "api_mandant_id", None)
        if api_id and konto.ist_mandant_id(api_id):
            return api_id
        if session.get("benutzer_id"):
            mid = session.get("mandant_id")
            if mid and konto.ist_mandant_id(mid):
                return mid
    mandanten = konto.lade_mandanten()
    if len(mandanten) == 1:
        return mandanten[0].get("id")
    aktive = [m for m in mandanten if m.get("aktiv")]
    if len(aktive) == 1:
        return aktive[0].get("id")
    return None


def aktueller_mandant() -> dict | None:
    mid = aktueller_mandant_id()
    return konto.finde_mandant(mid) if mid else None


def _mandant_id_oder_fehler(mandant_id: str | None = None) -> str:
    mid = mandant_id or aktueller_mandant_id()
    if not mid or not konto.ist_mandant_id(mid):
        raise RuntimeError("Kein aktiver Mandant.")
    return mid


def mandant_daten_dir(mandant_id: str | None = None) -> str:
    return konto.mandant_verzeichnis(_mandant_id_oder_fehler(mandant_id))


def data_file(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "saatgut.json")


def lock_file(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "saatgut.lock")


def draft_file(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "entwuerfe.json")


def backup_dir(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "sicherungen")


def fotos_dir(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "fotos")


def beete_lock_file(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_daten_dir(mandant_id), "beete.lock")


def sitzung_mandant_setzen(benutzer: dict, mandant_id: str | None = None) -> str | None:
    erlaubt = konto.mandanten_fuer_benutzer(benutzer)
    erlaubt_ids = {m["id"] for m in erlaubt}
    ziel = mandant_id if mandant_id in erlaubt_ids else None
    if not ziel:
        aktuell = session.get("mandant_id")
        if aktuell in erlaubt_ids:
            ziel = aktuell
        elif erlaubt:
            ziel = erlaubt[0]["id"]
    if ziel:
        session["mandant_id"] = ziel
    else:
        session.pop("mandant_id", None)
    return ziel


@app.context_processor
def vorlagen_werte():
    benutzer = aktueller_benutzer()
    mandant = aktueller_mandant() if benutzer else None
    mandant_id = mandant.get("id") if mandant else None
    rolle = konto.rolle_im_mandanten(benutzer, mandant_id) if benutzer and mandant_id else None
    mandanten = konto.mandanten_fuer_benutzer(benutzer) if benutzer else []
    return {
        "aktueller_benutzer": benutzer,
        "aktueller_mandant": mandant,
        "verfuegbare_mandanten": mandanten,
        "ist_system_admin": konto.ist_system_admin(benutzer),
        "ist_admin": rolle == "admin",
        "ist_mandanten_admin": rolle == "admin",
        "aktuelle_seite": request.endpoint,
        "foto_url": foto_url,
        "beet_typen": beete.TYPEN,
        "bepflanzung_status": beete.STATUS,
    }


def ist_uuid(wert: str) -> bool:
    return bool(wert and UUID_RE.fullmatch(wert))


def foto_verzeichnis(id_: str, mandant_id: str | None = None) -> str:
    if not ist_uuid(id_):
        raise ValueError("Ungültige Kennung.")
    wurzel = os.path.realpath(fotos_dir(mandant_id))
    pfad = os.path.realpath(os.path.join(wurzel, id_))
    if pfad != wurzel and not pfad.startswith(wurzel + os.sep):
        raise ValueError("Ungültiger Fotopfad.")
    return pfad


def foto_url(foto) -> str:
    if isinstance(foto, dict):
        dateiname = foto.get("dateiname") or ""
        foto_id = ""
        teile = str(dateiname).replace("\\", "/").split("/")
        if len(teile) >= 2 and teile[0] == "fotos":
            foto_id = teile[1]
        name = os.path.basename(teile[-1] if teile else "")
        if foto_id and name:
            return url_for("foto_ausliefern", id_=foto_id, dateiname=name)
        return ""
    return ""


@contextmanager
def konto_sperre():
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(KONTO_LOCK_FILE, "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


@contextmanager
def daten_sperre(mandant_id: str | None = None):
    verzeichnis = mandant_daten_dir(mandant_id)
    os.makedirs(verzeichnis, exist_ok=True)
    with open(lock_file(mandant_id), "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


@contextmanager
def beete_sperre(mandant_id: str | None = None):
    verzeichnis = mandant_daten_dir(mandant_id)
    os.makedirs(verzeichnis, exist_ok=True)
    with open(beete_lock_file(mandant_id), "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _json_atomar_schreiben(pfad: str, data) -> None:
    verzeichnis = os.path.dirname(pfad)
    os.makedirs(verzeichnis, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=verzeichnis, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, pfad)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def load_data(mandant_id: str | None = None) -> dict:
    pfad = data_file(mandant_id)
    if not os.path.exists(pfad):
        data = {"saatgut": []}
        save_data(data, mandant_id)
        return data
    with open(pfad, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = {"saatgut": []}
    data.setdefault("saatgut", [])
    for eintrag in data["saatgut"]:
        eintrag.setdefault("fotos", [])
        eintrag.setdefault("verbrauch", [])
        eintrag.setdefault("sorte", "")
        eintrag.setdefault("herkunft", "")
        eintrag.setdefault("notizen", "")
    return data


def save_data(data: dict, mandant_id: str | None = None) -> None:
    _json_atomar_schreiben(data_file(mandant_id), data)


def load_entwuerfe(mandant_id: str | None = None) -> dict:
    pfad = draft_file(mandant_id)
    if not os.path.exists(pfad):
        return {}
    with open(pfad, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def save_entwuerfe(data: dict, mandant_id: str | None = None) -> None:
    _json_atomar_schreiben(draft_file(mandant_id), data)


def merke_entwurf(foto_id: str, mandant_id: str | None = None) -> None:
    entwuerfe = load_entwuerfe(mandant_id)
    entwuerfe[foto_id] = datetime.now().isoformat(timespec="seconds")
    save_entwuerfe(entwuerfe, mandant_id)


def vergiss_entwurf(foto_id: str, mandant_id: str | None = None) -> None:
    entwuerfe = load_entwuerfe(mandant_id)
    if foto_id in entwuerfe:
        del entwuerfe[foto_id]
        save_entwuerfe(entwuerfe, mandant_id)


def loesche_foto_ordner(id_: str, mandant_id: str | None = None) -> None:
    try:
        pfad = foto_verzeichnis(id_, mandant_id)
    except ValueError:
        return
    if os.path.isdir(pfad):
        shutil.rmtree(pfad)


def bereinige_alte_entwuerfe(mandant_id: str | None = None) -> None:
    grenze = datetime.now() - timedelta(hours=24)
    entwuerfe = load_entwuerfe(mandant_id)
    data = load_data(mandant_id)
    bekannte_ids = {e.get("id") for e in data.get("saatgut", [])}
    geblieben = {}
    for foto_id, zeit in entwuerfe.items():
        try:
            angelegt = datetime.fromisoformat(zeit)
        except ValueError:
            angelegt = datetime.min
        if foto_id in bekannte_ids or angelegt >= grenze:
            geblieben[foto_id] = zeit
            continue
        loesche_foto_ordner(foto_id, mandant_id)
    if geblieben != entwuerfe:
        save_entwuerfe(geblieben, mandant_id)


def find_by_id(liste: list, id_: str) -> dict | None:
    return next((e for e in liste if e.get("id") == id_), None)


def berechne_verbleibend(eintrag: dict) -> float:
    verbraucht = sum(float(v.get("menge", 0)) for v in eintrag.get("verbrauch", []))
    return round(float(eintrag["menge"]) - verbraucht, 4)


def ist_niedrig(eintrag: dict) -> bool:
    menge = float(eintrag["menge"])
    if menge <= 0:
        return True
    return berechne_verbleibend(eintrag) <= 0.2 * menge


def ist_abgelaufen(eintrag: dict) -> bool:
    ablauf = eintrag.get("ablaufdatum") or ""
    if not MONAT_RE.fullmatch(ablauf):
        return False
    return ablauf < date.today().strftime("%Y-%m")


def parse_menge(roh: str) -> float:
    menge = float(roh.replace(",", "."))
    if menge != menge or menge in (float("inf"), float("-inf")):
        raise ValueError("Menge muss eine Zahl sein.")
    return round(menge, 4)


def pruefe_stammdaten(form) -> tuple[dict | None, str | None]:
    name = form.get("name", "").strip()
    menge_str = form.get("menge", "").strip()
    einheit = form.get("einheit", "").strip()
    if not name or not menge_str or not einheit:
        return None, "Name, Menge und Einheit sind Pflichtfelder."
    if einheit not in EINHEITEN:
        return None, "Bitte eine der Einheiten g, Stück, ml oder Pkg wählen."
    try:
        menge = parse_menge(menge_str)
    except ValueError:
        return None, "Menge muss eine Zahl sein."
    if menge <= 0:
        return None, "Menge muss größer als 0 sein."
    ablauf_roh = form.get("ablaufdatum", "").strip()
    if ablauf_roh and not MONAT_RE.fullmatch(ablauf_roh):
        return None, "Ablaufdatum bitte im Format JJJJ-MM angeben, zum Beispiel 2027-03."
    return {
        "name": name,
        "sorte": form.get("sorte", "").strip(),
        "menge": menge,
        "einheit": einheit,
        "ablaufdatum": ablauf_roh or None,
        "herkunft": form.get("herkunft", "").strip(),
        "notizen": form.get("notizen", "").strip(),
    }, None


def bild_ausrichten(quelle) -> Image.Image:
    try:
        bild = Image.open(quelle)
        bild.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Die Datei ist kein lesbares Bild.") from exc
    bild = ImageOps.exif_transpose(bild)
    if bild.mode != "RGB":
        bild = bild.convert("RGB")
    return bild


def bild_oeffnen(quelle) -> Image.Image:
    bild = bild_ausrichten(quelle)
    bild.thumbnail((1600, 1600))
    return bild


def speichere_upload(datei, id_: str, seite: str) -> str:
    if seite not in ("vorne", "hinten", "foto"):
        raise ValueError("Ungültige Seite.")
    if not datei or not datei.filename:
        raise ValueError("Keine Datei ausgewählt.")
    ext = os.path.splitext(datei.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Nur JPG, PNG und WebP sind erlaubt.")
    bild = bild_oeffnen(datei.stream)
    zielverz = foto_verzeichnis(id_)
    os.makedirs(zielverz, exist_ok=True)
    for vorhanden in os.listdir(zielverz):
        if vorhanden.startswith(seite):
            os.remove(os.path.join(zielverz, vorhanden))
    dateiname = f"{seite}.jpg"
    bild.save(os.path.join(zielverz, dateiname), "JPEG", quality=85, optimize=True)
    return f"fotos/{id_}/{dateiname}"


def fotos_aus_ordner(id_: str, zeitpunkt: str) -> list:
    fotos = []
    try:
        ordner = foto_verzeichnis(id_)
    except ValueError:
        return fotos
    if not os.path.isdir(ordner):
        return fotos
    for filename in sorted(os.listdir(ordner)):
        ext = os.path.splitext(filename)[1].lower()
        if ext not in ALLOWED_EXTENSIONS and ext != ".jpg":
            continue
        if not (filename.startswith("vorne") or filename.startswith("hinten")):
            continue
        seite = "vorne" if filename.startswith("vorne") else "hinten"
        fotos.append({
            "seite": seite,
            "dateiname": f"fotos/{id_}/{filename}",
            "hochgeladen_am": zeitpunkt,
        })
    return fotos


def ocr_text_von_pfad(pfad: str) -> str:
    import pytesseract

    bild = bild_ausrichten(pfad)
    texte = [pytesseract.image_to_string(bild, lang="deu")]
    breite, hoehe = bild.size
    unten = bild.crop((0, int(hoehe * 0.72), breite, hoehe))
    texte.append(pytesseract.image_to_string(unten, lang="deu"))
    datum = bild.crop((int(breite * 0.28), int(hoehe * 0.80), int(breite * 0.82), int(hoehe * 0.98)))
    texte.append(pytesseract.image_to_string(datum, lang="deu", config="--psm 6"))
    return "\n".join(teil for teil in texte if teil.strip())


def _zeilen(text: str) -> list[str]:
    zeilen = []
    for roh in text.splitlines():
        zeile = re.sub(r"\s+", " ", roh).strip(" -_|")
        if len(zeile) < 3:
            continue
        buchstaben = sum(ch.isalpha() for ch in zeile)
        if buchstaben < 3 or buchstaben / max(len(zeile), 1) < 0.45:
            continue
        zeilen.append(zeile)
    return zeilen


def _ziffern_fuer_datum(text: str) -> str:
    return (
        text.replace("O", "0")
        .replace("o", "0")
        .replace("I", "1")
        .replace("l", "1")
    )


def extrahiere_ablaufdatum(text: str) -> str:
    suchtext = _ziffern_fuer_datum(text)
    muster = [
        r"(?:haltbar\s*bis|mindestens\s*haltbar(?:\s*bis)?)\s*[:\s]*?(0?[1-9]|1[0-2])\s*[./-]\s*(20\d{2})",
        r"\b(0?[1-9]|1[0-2])\s*[./]\s*(20\d{2})\b",
        r"\b(0?[1-9]|[12]\d|3[01])\s*[./]\s*(0?[1-9]|1[0-2])\s*[./]\s*(20\d{2})\b",
    ]
    for index, pattern in enumerate(muster):
        treffer = re.search(pattern, suchtext, flags=re.IGNORECASE)
        if not treffer:
            continue
        if index < 2:
            monat = int(treffer.group(1))
            jahr = treffer.group(2)
        else:
            monat = int(treffer.group(2))
            jahr = treffer.group(3)
        if 1 <= monat <= 12:
            return f"{jahr}-{monat:02d}"
    return ""


def analysiere_text(text: str) -> dict:
    zeilen = _zeilen(text)
    herkunft = ""
    klein = text.lower()
    for marke in MARKEN:
        if marke.strip() and marke.strip() in klein:
            herkunft = marke.strip().title() if marke.strip() != "gardenline" else "GARDENLINE"
            if marke.strip() == "quedlinburger":
                herkunft = "Quedlinburger"
            break
    # Die Marke steht oft nur im Logo und wird nicht zuverlässig gelesen.
    # Deshalb nur bekannte Markennamen übernehmen, keine beliebige erste Zeile.

    name = ""
    sorte = ""
    ignorieren = re.compile(
        r"preisgruppe|saatgut|reicht für|haltbar|aussaat|pflege|ernte|keimzeit|wirtschaftsjahr|verschließung",
        flags=re.IGNORECASE,
    )
    for zeile in zeilen:
        if herkunft and herkunft.lower() in zeile.lower() and len(zeile) <= len(herkunft) + 4:
            continue
        if ignorieren.search(zeile) or re.search(r"\d", zeile):
            continue
        if not name:
            name = zeile.split("|")[0].strip(" xX_.")
            continue
        if not sorte and zeile.lower() != name.lower():
            sorte = zeile.split("|")[0].strip(" xX_.")
            break
    # Eine kurze Pflanzenzeile ist ein besserer Name als die Sortenzeile darunter.
    for zeile in zeilen:
        knapp = zeile.split("|")[0].strip(" xX_.")
        if ignorieren.search(knapp) or "-" in knapp:
            continue
        if herkunft and knapp.lower() == herkunft.lower():
            continue
        if 3 <= len(knapp) <= 32 and " " not in knapp and knapp[:1].isupper():
            if name and name.lower() != knapp.lower() and ("-" in name or "/" in name):
                sorte = name.split("|")[0].strip(" xX_.")
            name = knapp
            break
    if sorte.lower() == name.lower():
        sorte = ""
    if sorte:
        buchstaben = sum(ch.isalpha() for ch in sorte)
        if buchstaben < 4 or buchstaben / max(len(sorte), 1) < 0.6:
            sorte = ""
    return {
        "name": name,
        "sorte": sorte,
        "herkunft": herkunft,
        "ablaufdatum": extrahiere_ablaufdatum(text),
    }


KI_MAX_TOKENS = 4096
KI_BILD_KANTE = 1600
KI_PROMPT = (
    "Du liest Fotos einer Saatgut-Tüte. Das erste Bild ist die Vorderseite, "
    "ein weiteres Bild die Rückseite, falls vorhanden.\n"
    "Extrahiere folgende Felder als JSON-Objekt mit genau diesen Schlüsseln:\n"
    "- name: deutscher Pflanzenname, z.B. \"Andenbeeren\", \"Tomate\", \"Basilikum\"\n"
    "- sorte: Sorte, Alternativname oder botanischer Name, z.B. \"Kap-Stachelbeere\" "
    "oder \"Physalis peruviana\". Leer wenn nicht vorhanden.\n"
    "- herkunft: Marke oder Hersteller, z.B. \"Quedlinburger\"\n"
    "- ablaufdatum: Ablaufmonat im Format YYYY-MM. Steht auf der Tüte 01/2023 oder "
    "01.2023, dann 2023-01. Auch bereits abgelaufene Daten übernehmen. "
    "Leer wenn nicht erkennbar.\n"
    "- menge: nur die Saatgutmenge als Zahl, also Gewicht oder Kornzahl. "
    "Angaben wie \"reicht für ca. 20 Pflanzen\" sind keine Saatgutmenge; dann leer lassen.\n"
    "- einheit: genau einer dieser Werte: g / Stück / ml / Pkg. "
    "Ohne Gewichts- oder Kornangabe bei einem Tütchen Pkg. Leer wenn unklar.\n\n"
    "Antworte nur mit dem JSON-Objekt, ohne Markdown und ohne Erklärungen."
)
KI_FELD_ALIAS = {
    "name": ("name", "pflanze", "pflanzenname", "art"),
    "sorte": ("sorte", "sortenbezeichnung", "cultivar", "botanischer_name", "botanisch"),
    "herkunft": ("herkunft", "marke", "hersteller", "brand", "firma"),
    "ablaufdatum": (
        "ablaufdatum",
        "ablauf",
        "ablaufmonat",
        "haltbar_bis",
        "haltbarkeit",
        "mhd",
        "mindestens_haltbar_bis",
    ),
    "menge": ("menge", "inhalt", "anzahl", "gewicht", "saatgutmenge"),
    "einheit": ("einheit", "unit", "mengeneinheit"),
}
KI_EINHEIT_ALIAS = {
    "g": "g",
    "gr": "g",
    "gramm": "g",
    "gram": "g",
    "stück": "Stück",
    "stueck": "Stück",
    "stk": "Stück",
    "stk.": "Stück",
    "samen": "Stück",
    "korn": "Stück",
    "körner": "Stück",
    "koerner": "Stück",
    "ml": "ml",
    "pkg": "Pkg",
    "pkg.": "Pkg",
    "packung": "Pkg",
    "packungen": "Pkg",
    "tüte": "Pkg",
    "tuete": "Pkg",
    "beutel": "Pkg",
    "portion": "Pkg",
    "portionen": "Pkg",
}


class KiFehler(Exception):
    """Fehler der KI-Erkennung mit deutscher Meldung für die Oberfläche."""

    def __init__(self, nachricht: str, status: int = 502):
        super().__init__(nachricht)
        self.nachricht = nachricht
        self.status = status


def ki_bild_kodieren(pfad: str) -> tuple[str, str]:
    import base64

    bild = bild_ausrichten(pfad)
    bild.thumbnail((KI_BILD_KANTE, KI_BILD_KANTE))
    puffer = io.BytesIO()
    bild.save(puffer, "JPEG", quality=85, optimize=True)
    return "image/jpeg", base64.standard_b64encode(puffer.getvalue()).decode("ascii")


def ki_bild_pfade_im_ordner(ordner: str) -> list[str]:
    gefunden = {"vorne": [], "hinten": []}
    if not os.path.isdir(ordner):
        return []
    for filename in sorted(os.listdir(ordner)):
        if filename.startswith("vorne"):
            gefunden["vorne"].append(os.path.join(ordner, filename))
        elif filename.startswith("hinten"):
            gefunden["hinten"].append(os.path.join(ordner, filename))
    return gefunden["vorne"] + gefunden["hinten"]


def _text_aus_inhalt(inhalt) -> str:
    if inhalt is None:
        return ""
    if isinstance(inhalt, str):
        return inhalt
    if isinstance(inhalt, (int, float)):
        return str(inhalt)
    if isinstance(inhalt, list):
        teile = []
        for block in inhalt:
            text = _text_aus_inhalt(block)
            if text.strip():
                teile.append(text)
        return "\n".join(teile)
    if isinstance(inhalt, dict):
        typ = str(inhalt.get("type") or "")
        if typ in {"thinking", "reasoning", "redacted_thinking"}:
            return ""
        if inhalt.get("text") not in (None, ""):
            return str(inhalt.get("text"))
        if "content" in inhalt:
            return _text_aus_inhalt(inhalt.get("content"))
        if inhalt.get("output_text") not in (None, ""):
            return str(inhalt.get("output_text"))
    typ = str(getattr(inhalt, "type", "") or "")
    if typ in {"thinking", "reasoning", "redacted_thinking"}:
        return ""
    text = getattr(inhalt, "text", None)
    if text:
        return str(text)
    return ""


def _ohne_markdown_zaun(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _erstes_json_fragment(text: str) -> str:
    start = None
    opener = ""
    for index, zeichen in enumerate(text):
        if zeichen in "{[":
            start = index
            opener = zeichen
            break
    if start is None:
        return ""
    closer = "}" if opener == "{" else "]"
    tiefe = 0
    in_text = False
    escape = False
    for index in range(start, len(text)):
        zeichen = text[index]
        if in_text:
            if escape:
                escape = False
            elif zeichen == "\\":
                escape = True
            elif zeichen == '"':
                in_text = False
            continue
        if zeichen == '"':
            in_text = True
        elif zeichen == opener:
            tiefe += 1
        elif zeichen == closer:
            tiefe -= 1
            if tiefe == 0:
                return text[start:index + 1]
    return text[start:]


def _json_laden_tolerant(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        bereinigt = re.sub(r",\s*([}\]])", r"\1", text)
        return json.loads(bereinigt)


def _json_aus_antwort(text) -> dict:
    roh = _ohne_markdown_zaun(_text_aus_inhalt(text))
    if not roh:
        raise KiFehler(
            "Die KI hat keine auswertbare Antwort geliefert. "
            "Bitte erneut versuchen oder die Angaben selbst eintragen."
        )
    kandidaten = [roh]
    fragment = _erstes_json_fragment(roh)
    if fragment and fragment not in kandidaten:
        kandidaten.append(fragment)
    letzter_fehler = None
    daten = None
    for kandidat in kandidaten:
        try:
            daten = _json_laden_tolerant(kandidat)
            break
        except json.JSONDecodeError as exc:
            letzter_fehler = exc
    if daten is None:
        raise KiFehler(
            "Die KI-Antwort war kein lesbares JSON. "
            "Bitte die Angaben selbst eintragen."
        ) from letzter_fehler
    if isinstance(daten, list):
        objekte = [eintrag for eintrag in daten if isinstance(eintrag, dict)]
        if len(objekte) == 1:
            daten = objekte[0]
        else:
            raise KiFehler("Die KI-Antwort ist kein einzelnes Objekt.")
    if not isinstance(daten, dict):
        raise KiFehler("Die KI-Antwort ist kein Objekt.")
    return daten


def _ki_feld(daten: dict, feld: str):
    klein = {}
    for schluessel, wert in daten.items():
        name = re.sub(r"[\s\-]+", "_", str(schluessel).strip().lower())
        klein[name] = wert
    for alias in KI_FELD_ALIAS[feld]:
        alias_name = alias.strip().lower().replace(" ", "_")
        if alias_name in klein and klein[alias_name] not in (None,):
            return klein[alias_name]
    return ""


def normalisiere_ki_ablaufdatum(wert) -> str:
    text = str(wert or "").strip()
    if not text:
        return ""
    if MONAT_RE.fullmatch(text):
        return text
    treffer = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])-\d{2}", text)
    if treffer:
        return f"{treffer.group(1)}-{treffer.group(2)}"
    treffer = re.fullmatch(r"(20\d{2})[./-](0?[1-9]|1[0-2])", text)
    if treffer:
        return f"{treffer.group(1)}-{int(treffer.group(2)):02d}"
    gefunden = extrahiere_ablaufdatum(text)
    return gefunden if MONAT_RE.fullmatch(gefunden or "") else ""


def _einheit_aus_text(text: str) -> str:
    klein = str(text or "").strip().lower()
    if not klein:
        return ""
    if klein in KI_EINHEIT_ALIAS:
        return KI_EINHEIT_ALIAS[klein]
    if klein in EINHEITEN:
        return klein if klein != "stück" else "Stück"
    for alias, ziel in sorted(KI_EINHEIT_ALIAS.items(), key=lambda eintrag: -len(eintrag[0])):
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", klein):
            return ziel
    return ""


def normalisiere_ki_menge_einheit(menge, einheit) -> tuple[str, str]:
    menge_roh = "" if menge in (None, "") else str(menge).strip()
    einheit_roh = "" if einheit in (None, "") else str(einheit).strip()
    kombiniert = f"{menge_roh} {einheit_roh}".strip()
    if re.search(r"pflanz", kombiniert, flags=re.IGNORECASE) and not re.search(
        r"samen|korn|körner|koerner|st(?:ü|ue)ck",
        kombiniert,
        flags=re.IGNORECASE,
    ):
        return "", ""
    zahl = None
    suchtext = menge_roh or kombiniert
    treffer = re.search(r"(\d+(?:[.,]\d+)?)", suchtext)
    if treffer:
        try:
            zahl = parse_menge(treffer.group(1))
        except ValueError:
            zahl = None
    if zahl is not None and zahl <= 0:
        zahl = None
    einheit_norm = einheit_roh if einheit_roh in EINHEITEN else _einheit_aus_text(einheit_roh)
    if not einheit_norm:
        einheit_norm = _einheit_aus_text(kombiniert)
    menge_text = "" if zahl is None else f"{zahl:g}"
    return menge_text, einheit_norm


def normalisiere_ki_daten(daten: dict) -> dict:
    menge, einheit = normalisiere_ki_menge_einheit(
        _ki_feld(daten, "menge"),
        _ki_feld(daten, "einheit"),
    )
    return {
        "name": str(_ki_feld(daten, "name") or "").strip(),
        "sorte": str(_ki_feld(daten, "sorte") or "").strip(),
        "herkunft": str(_ki_feld(daten, "herkunft") or "").strip(),
        "ablaufdatum": normalisiere_ki_ablaufdatum(_ki_feld(daten, "ablaufdatum")),
        "menge": menge,
        "einheit": einheit,
    }


def _api_fehlermeldung(status: int, koerper: str) -> str:
    detail = ""
    try:
        daten = json.loads(koerper) if koerper else {}
    except json.JSONDecodeError:
        daten = {}
    if isinstance(daten, dict):
        fehler = daten.get("error")
        if isinstance(fehler, dict):
            detail = str(fehler.get("message") or fehler.get("code") or "").strip()
        elif fehler:
            detail = str(fehler).strip()
        elif daten.get("message"):
            detail = str(daten.get("message")).strip()
    if status in (401, 403):
        return "Der KI-Schlüssel wurde abgelehnt. Bitte in den Einstellungen prüfen."
    if status == 402:
        return "Das KI-Guthaben reicht nicht aus. Bitte das Konto beim Anbieter prüfen."
    if status == 404:
        return "Das eingestellte KI-Modell wurde nicht gefunden. Bitte den Modellnamen in den Einstellungen prüfen."
    if status == 429:
        return "Die KI-Schnittstelle ist gerade ausgelastet. Bitte kurz warten und erneut versuchen."
    if detail:
        return f"Die KI-Schnittstelle antwortete mit Fehler {status}: {detail}"
    return f"Die KI-Schnittstelle antwortete mit Fehler {status}."


def _ki_text_aus_chat_antwort(koerper: dict) -> str:
    if not isinstance(koerper, dict):
        raise KiFehler("Die KI-Antwort hatte ein unbekanntes Format.")
    if koerper.get("error"):
        raise KiFehler(_api_fehlermeldung(502, json.dumps(koerper, ensure_ascii=False)))
    choices = koerper.get("choices") or []
    if not choices:
        raise KiFehler("Die KI hat keine Antwort geliefert. Bitte erneut versuchen.")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    text = _text_aus_inhalt(message.get("content")).strip()
    finish = str(choice.get("finish_reason") or choice.get("native_finish_reason") or "")
    if not text:
        if finish == "length":
            raise KiFehler(
                "Die KI-Antwort wurde abgeschnitten, bevor die Felder fertig waren. "
                "Bitte erneut versuchen."
            )
        reasoning = _text_aus_inhalt(
            message.get("reasoning") or message.get("reasoning_content")
        )
        if "{" in reasoning:
            return reasoning
        raise KiFehler(
            "Die KI hat keinen Text zurückgegeben. "
            "Bitte erneut versuchen oder die Angaben selbst eintragen."
        )
    if finish == "length" and text.count("{") > text.count("}"):
        raise KiFehler(
            "Die KI-Antwort wurde unvollständig übertragen. Bitte erneut versuchen."
        )
    return text


def _chat_anfrage(url: str, headers: dict, nutzlast: dict, timeout: int = 90) -> dict:
    import urllib.error
    import urllib.request

    anfrage = urllib.request.Request(
        url,
        data=json.dumps(nutzlast).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(anfrage, timeout=timeout) as antwort:
            return json.loads(antwort.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        koerper = ""
        try:
            koerper = exc.read().decode("utf-8", errors="replace")
        except Exception:
            koerper = ""
        raise KiFehler(_api_fehlermeldung(exc.code, koerper), 502) from exc
    except urllib.error.URLError as exc:
        raise KiFehler(
            "Die KI-Schnittstelle ist nicht erreichbar. Bitte die Verbindung prüfen."
        ) from exc
    except json.JSONDecodeError as exc:
        raise KiFehler("Die KI-Schnittstelle hat keine gültige Antwort geliefert.") from exc


def ki_bilder_lesen(bild_pfade: list[str]) -> dict:
    zugang = konto.ki_zugang()
    if not zugang["schluessel"]:
        raise RuntimeError("fehlt")
    bilder = []
    for pfad in bild_pfade:
        try:
            bilder.append(ki_bild_kodieren(pfad))
        except ValueError as exc:
            raise KiFehler("Ein Foto konnte nicht für die KI vorbereitet werden.") from exc

    if zugang["anbieter"] == "anthropic":
        import anthropic

        inhalt = []
        for media_type, bild_b64 in bilder:
            inhalt.append({
                "type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": bild_b64},
            })
        inhalt.append({"type": "text", "text": KI_PROMPT})
        client = anthropic.Anthropic(api_key=zugang["schluessel"])
        try:
            antwort = client.messages.create(
                model=zugang["modell"],
                max_tokens=KI_MAX_TOKENS,
                messages=[{"role": "user", "content": inhalt}],
            )
        except Exception as exc:
            raise KiFehler(
                "Die KI-Erkennung über Claude ist fehlgeschlagen. "
                "Bitte Schlüssel, Modell und Verbindung prüfen."
            ) from exc
        text = _text_aus_inhalt(getattr(antwort, "content", None))
        return _json_aus_antwort(text)

    inhalt = [{"type": "text", "text": KI_PROMPT}]
    for media_type, bild_b64 in bilder:
        inhalt.append({
            "type": "image_url",
            "image_url": {"url": f"data:{media_type};base64,{bild_b64}"},
        })
    if zugang["anbieter"] == "openai":
        url = "https://api.openai.com/v1/chat/completions"
    elif zugang["anbieter"] == "openrouter":
        url = "https://openrouter.ai/api/v1/chat/completions"
    else:
        raise RuntimeError("unbekannt")
    nutzlast = {
        "model": zugang["modell"],
        "max_tokens": KI_MAX_TOKENS,
        "messages": [{"role": "user", "content": inhalt}],
    }
    if zugang["anbieter"] == "openai":
        nutzlast["response_format"] = {"type": "json_object"}
    headers = {
        "Authorization": f"Bearer {zugang['schluessel']}",
        "Content-Type": "application/json",
    }
    if zugang["anbieter"] == "openrouter":
        headers["X-Title"] = "Saatverwaltung"
        headers["HTTP-Referer"] = "https://saatverwaltung.local"
        nutzlast["reasoning"] = {"effort": "low", "exclude": True}
        try:
            koerper = _chat_anfrage(url, headers, nutzlast)
        except KiFehler as exc:
            # Nicht jedes OpenRouter-Modell akzeptiert Reasoning-Parameter.
            if "Fehler 400" not in exc.nachricht and "Fehler 404" not in exc.nachricht:
                raise
            nutzlast.pop("reasoning", None)
            koerper = _chat_anfrage(url, headers, nutzlast)
    else:
        koerper = _chat_anfrage(url, headers, nutzlast)
    return _json_aus_antwort(_ki_text_aus_chat_antwort(koerper))


def anreichern(eintrag: dict) -> dict:
    return {
        **eintrag,
        "verbleibend": berechne_verbleibend(eintrag),
        "niedrig": ist_niedrig(eintrag),
        "abgelaufen": ist_abgelaufen(eintrag),
    }


def login_erforderlich(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        benutzer = aktueller_benutzer()
        if not benutzer:
            if request.path.startswith("/saatgut/") and request.method == "POST":
                return jsonify({"error": "Bitte zuerst anmelden."}), 401
            return redirect(url_for("anmelden", next=request.path))
        if not aktueller_mandant_id() or not konto.darf_mandant_nutzen(benutzer, aktueller_mandant_id()):
            flash("Für dieses Konto ist kein aktiver Mandant hinterlegt.", "danger")
            return redirect(url_for("kein_mandant"))
        return view(*args, **kwargs)

    return wrapper


def admin_erforderlich(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        benutzer = aktueller_benutzer()
        if not benutzer:
            return redirect(url_for("anmelden", next=request.path))
        mandant_id = aktueller_mandant_id()
        if not mandant_id or not konto.ist_mandanten_admin(benutzer, mandant_id):
            flash("Dafür fehlen die Rechte.", "danger")
            return redirect(url_for("bestand"))
        return view(*args, **kwargs)

    return wrapper


def system_admin_erforderlich(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        benutzer = aktueller_benutzer()
        if not benutzer:
            return redirect(url_for("anmelden", next=request.path))
        if not konto.ist_system_admin(benutzer):
            flash("Dafür fehlen die Rechte.", "danger")
            return redirect(url_for("bestand"))
        return view(*args, **kwargs)

    return wrapper


def _bearer_token() -> str:
    kopf = request.headers.get("Authorization", "")
    if kopf.lower().startswith("bearer "):
        return kopf[7:].strip()
    return ""


OEFFENTLICHE_ENDPUNKTE = {"anmelden", "einrichten", "einladung_seite", "static"}


@app.before_request
def vor_jeder_anfrage():
    if request.endpoint == "static":
        return None
    if request.path.startswith("/api/") or request.path == "/mcp":
        if request.path == "/mcp":
            origin_fehler = mcp_server.origin_pruefen()
            if origin_fehler:
                return origin_fehler
        if not konto.hat_benutzer():
            return jsonify({"error": "Zuerst einen Administrator anlegen."}), 503
        benutzer, token = konto.token_und_benutzer(_bearer_token())
        if not benutzer or not token:
            antwort = jsonify({"error": "API-Token fehlt oder ist ungültig."})
            antwort.status_code = 401
            if request.path == "/mcp":
                antwort.headers["WWW-Authenticate"] = 'Bearer realm="Saatverwaltung"'
            return antwort
        request.api_benutzer = benutzer
        request.api_mandant_id = token.get("mandant_id")
        return None
    if not konto.hat_benutzer():
        if request.endpoint != "einrichten":
            return redirect(url_for("einrichten"))
    elif request.endpoint not in OEFFENTLICHE_ENDPUNKTE and not aktueller_benutzer():
        return redirect(url_for("anmelden", next=request.path))
    elif aktueller_benutzer() and request.endpoint not in OEFFENTLICHE_ENDPUNKTE | {"abmelden", "kein_mandant", "mandant_wechseln"}:
        benutzer = aktueller_benutzer()
        sitzung_mandant_setzen(benutzer)
        mandant_id = aktueller_mandant_id()
        if request.endpoint != "foto_ausliefern" and (
            not mandant_id or not konto.darf_mandant_nutzen(benutzer, mandant_id)
        ):
            if request.endpoint != "kein_mandant":
                return redirect(url_for("kein_mandant"))
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or token != session.get("csrf_token"):
            if request.path in ("/saatgut/ocr", "/saatgut/ki") or request.path.endswith("/ocr"):
                return jsonify({"error": "Die Sitzung ist abgelaufen. Bitte die Seite neu laden."}), 400
            abort(400)
    return None


@app.route("/einrichten", methods=["GET", "POST"])
def einrichten():
    if konto.hat_benutzer():
        return redirect(url_for("anmelden"))
    if request.method == "POST":
        token = request.form.get("csrf_token")
        if not token or token != session.get("csrf_token"):
            abort(400)
        with konto_sperre():
            if konto.hat_benutzer():
                return redirect(url_for("anmelden"))
            mandant_name = request.form.get("mandant_name", "").strip() or konto.STANDARD_MANDANT_NAME
            mandant, mandant_fehler = konto.mandant_anlegen(mandant_name, konto.STANDARD_MANDANT_ID)
            if mandant_fehler and not konto.finde_mandant(konto.STANDARD_MANDANT_ID):
                flash(mandant_fehler, "danger")
                return render_template("einrichten.html")
            mandant_id = (mandant or konto.finde_mandant(konto.STANDARD_MANDANT_ID) or {}).get("id")
            eintrag, fehler = konto.benutzer_anlegen(
                request.form.get("benutzername", ""),
                request.form.get("passwort", ""),
                "admin",
                system_admin=True,
                mandant_id=mandant_id,
            )
        if fehler:
            flash(fehler, "danger")
            return render_template("einrichten.html")
        session["benutzer_id"] = eintrag["id"]
        sitzung_mandant_setzen(eintrag, mandant_id)
        flash("Administrator angelegt.", "success")
        return redirect(url_for("bestand"))
    return render_template("einrichten.html")


def _anmeldeversuche_pfad() -> str:
    return os.path.join(DATA_DIR, ANMELDE_VERSUCHE_DATEI)


def _anmeldeversuche_lock_pfad() -> str:
    return os.path.join(DATA_DIR, ANMELDE_VERSUCHE_LOCK)


@contextmanager
def anmeldeversuche_sperre():
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(_anmeldeversuche_lock_pfad(), "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _parse_zeit(wert) -> datetime | None:
    if not wert:
        return None
    try:
        return datetime.fromisoformat(str(wert))
    except ValueError:
        return None


def _anmeldeversuche_laden() -> dict:
    pfad = _anmeldeversuche_pfad()
    if not os.path.exists(pfad):
        return {"eintraege": {}}
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"eintraege": {}}
    if not isinstance(data, dict):
        return {"eintraege": {}}
    eintraege = data.get("eintraege")
    if not isinstance(eintraege, dict):
        eintraege = {}
    return {"eintraege": eintraege}


def _anmeldeversuche_speichern(data: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=DATA_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, _anmeldeversuche_pfad())
        os.chmod(_anmeldeversuche_pfad(), 0o600)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _versuche_bereinigen(eintraege: dict, jetzt: datetime) -> dict:
    fenster_start = jetzt - timedelta(seconds=ANMELDUNG_FENSTER_SEKUNDEN)
    bereinigt = {}
    for schluessel, eintrag in eintraege.items():
        if not isinstance(eintrag, dict):
            continue
        gesperrt_bis = _parse_zeit(eintrag.get("gesperrt_bis"))
        if gesperrt_bis and gesperrt_bis <= jetzt:
            continue
        versuche = []
        for roh in eintrag.get("fehlversuche") or []:
            zeit = _parse_zeit(roh)
            if zeit and zeit >= fenster_start:
                versuche.append(zeit.isoformat(timespec="seconds"))
        if not versuche and not (gesperrt_bis and gesperrt_bis > jetzt):
            continue
        bereinigt[schluessel] = {
            "fehlversuche": versuche,
            "gesperrt_bis": (
                gesperrt_bis.isoformat(timespec="seconds")
                if gesperrt_bis and gesperrt_bis > jetzt
                else None
            ),
        }
    return bereinigt


def client_adresse() -> str:
    adresse = (request.remote_addr or "").strip()
    return adresse or "unbekannt"


def _anmelde_schluessel(benutzername: str) -> list[str]:
    schluessel = [f"ip:{client_adresse()}"]
    name = benutzername.strip().lower()
    if name:
        schluessel.append(f"name:{name}")
    return schluessel


def _sperre_rest_aus_daten(data: dict, benutzername: str, jetzt: datetime) -> int:
    rest = 0
    eintraege = data.get("eintraege") or {}
    for schluessel in _anmelde_schluessel(benutzername):
        eintrag = eintraege.get(schluessel) or {}
        bis = _parse_zeit(eintrag.get("gesperrt_bis"))
        if bis and bis > jetzt:
            rest = max(rest, int((bis - jetzt).total_seconds()) + 1)
    return rest


def anmelde_sperre_rest(benutzername: str) -> int:
    with anmeldeversuche_sperre():
        jetzt = datetime.now()
        data = _anmeldeversuche_laden()
        data["eintraege"] = _versuche_bereinigen(data.get("eintraege", {}), jetzt)
        _anmeldeversuche_speichern(data)
        return _sperre_rest_aus_daten(data, benutzername, jetzt)


def merke_fehlversuch(benutzername: str) -> int:
    with anmeldeversuche_sperre():
        jetzt = datetime.now()
        data = _anmeldeversuche_laden()
        eintraege = _versuche_bereinigen(data.get("eintraege", {}), jetzt)
        rest = _sperre_rest_aus_daten({"eintraege": eintraege}, benutzername, jetzt)
        if rest:
            data["eintraege"] = eintraege
            _anmeldeversuche_speichern(data)
            return rest
        stempel = jetzt.isoformat(timespec="seconds")
        for schluessel in _anmelde_schluessel(benutzername):
            eintrag = eintraege.get(schluessel) or {"fehlversuche": [], "gesperrt_bis": None}
            versuche = list(eintrag.get("fehlversuche") or [])
            versuche.append(stempel)
            gesperrt_bis = eintrag.get("gesperrt_bis")
            if len(versuche) >= ANMELDUNG_MAX_FEHLVERSUCHE:
                gesperrt_bis = (jetzt + timedelta(seconds=ANMELDUNG_SPERRE_SEKUNDEN)).isoformat(
                    timespec="seconds"
                )
            eintraege[schluessel] = {
                "fehlversuche": versuche,
                "gesperrt_bis": gesperrt_bis,
            }
        data["eintraege"] = eintraege
        _anmeldeversuche_speichern(data)
        return _sperre_rest_aus_daten(data, benutzername, jetzt)


def loesche_fehlversuche(benutzername: str) -> None:
    with anmeldeversuche_sperre():
        jetzt = datetime.now()
        data = _anmeldeversuche_laden()
        eintraege = _versuche_bereinigen(data.get("eintraege", {}), jetzt)
        for schluessel in _anmelde_schluessel(benutzername):
            eintraege.pop(schluessel, None)
        data["eintraege"] = eintraege
        _anmeldeversuche_speichern(data)


def anmelden_gesperrt_antwort(rest_sekunden: int):
    flash(ANMELDUNG_GESPERRT_TEXT, "danger")
    antwort = render_template("anmelden.html")
    return antwort, 429, {"Retry-After": str(max(rest_sekunden, 1))}


@app.route("/anmelden", methods=["GET", "POST"])
def anmelden():
    if not konto.hat_benutzer():
        return redirect(url_for("einrichten"))
    if aktueller_benutzer():
        return redirect(url_for("bestand"))
    if request.method == "POST":
        token = request.form.get("csrf_token")
        if not token or token != session.get("csrf_token"):
            abort(400)
        benutzername = request.form.get("benutzername", "")
        rest = anmelde_sperre_rest(benutzername)
        if rest:
            return anmelden_gesperrt_antwort(rest)
        eintrag = konto.anmelden(benutzername, request.form.get("passwort", ""))
        if eintrag:
            loesche_fehlversuche(benutzername)
            session["benutzer_id"] = eintrag["id"]
            sitzung_mandant_setzen(eintrag)
            ziel = request.args.get("next") or url_for("bestand")
            if not ziel.startswith("/") or ziel.startswith("//"):
                ziel = url_for("bestand")
            return redirect(ziel)
        rest = merke_fehlversuch(benutzername)
        if rest:
            return anmelden_gesperrt_antwort(rest)
        flash("Benutzername oder Passwort stimmt nicht.", "danger")
    return render_template("anmelden.html")


@app.route("/abmelden", methods=["POST"])
def abmelden():
    session.pop("benutzer_id", None)
    session.pop("mandant_id", None)
    flash("Abgemeldet.", "success")
    return redirect(url_for("anmelden"))


@app.route("/kein-mandant")
def kein_mandant():
    if not aktueller_benutzer():
        return redirect(url_for("anmelden"))
    return render_template("kein_mandant.html")


@app.route("/mandant/wechseln", methods=["POST"])
def mandant_wechseln():
    benutzer = aktueller_benutzer()
    if not benutzer:
        return redirect(url_for("anmelden"))
    mandant_id = request.form.get("mandant_id", "").strip()
    if not konto.darf_mandant_nutzen(benutzer, mandant_id):
        flash("Dieser Mandant ist nicht verfügbar.", "danger")
        return redirect(url_for("bestand"))
    session["mandant_id"] = mandant_id
    mandant = konto.finde_mandant(mandant_id)
    flash(f'Mandant „{mandant["name"]}“ ist jetzt aktiv.', "success")
    ziel = request.form.get("weiter") or url_for("bestand")
    if not str(ziel).startswith("/") or str(ziel).startswith("//"):
        ziel = url_for("bestand")
    return redirect(ziel)


def _legacy_daten_vorhanden() -> bool:
    kandidaten = [
        LEGACY_DATA_FILE,
        os.path.join(DATA_DIR, "benutzer.json"),
        LEGACY_SETTINGS_FILE,
        LEGACY_DRAFT_FILE,
        os.path.join(DATA_DIR, "tokens.json"),
        LEGACY_BACKUP_DIR,
    ]
    for pfad in kandidaten:
        if os.path.isfile(pfad):
            return True
        if os.path.isdir(pfad) and any(
            name not in {".gitkeep"} for name in os.listdir(pfad)
        ):
            return True
    return False


def _kopiere_datei_wenn_fehlt(quelle: str, ziel: str) -> None:
    if not os.path.isfile(quelle) or os.path.exists(ziel):
        return
    os.makedirs(os.path.dirname(ziel), exist_ok=True)
    shutil.copy2(quelle, ziel)


def _kopiere_ordner_inhalt(quelle: str, ziel: str) -> None:
    if not os.path.isdir(quelle):
        return
    os.makedirs(ziel, exist_ok=True)
    for name in os.listdir(quelle):
        src = os.path.join(quelle, name)
        dst = os.path.join(ziel, name)
        if os.path.isdir(src):
            _kopiere_ordner_inhalt(src, dst)
        elif os.path.isfile(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)


def _foto_ids_aus_daten() -> set[str]:
    ids = set()
    if os.path.isfile(LEGACY_DATA_FILE):
        try:
            with open(LEGACY_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for eintrag in (data.get("saatgut") or []) if isinstance(data, dict) else []:
                if ist_uuid(str(eintrag.get("id", ""))):
                    ids.add(eintrag["id"])
                for foto in eintrag.get("fotos") or []:
                    teile = str(foto.get("dateiname") or "").replace("\\", "/").split("/")
                    if len(teile) >= 2 and teile[0] == "fotos" and ist_uuid(teile[1]):
                        ids.add(teile[1])
        except (OSError, json.JSONDecodeError, TypeError, AttributeError):
            pass
    if os.path.isfile(LEGACY_DRAFT_FILE):
        try:
            with open(LEGACY_DRAFT_FILE, "r", encoding="utf-8") as f:
                entwuerfe = json.load(f)
            if isinstance(entwuerfe, dict):
                ids.update(foto_id for foto_id in entwuerfe if ist_uuid(str(foto_id)))
        except (OSError, json.JSONDecodeError):
            pass
    if os.path.isdir(LEGACY_FOTOS_DIR):
        try:
            for name in os.listdir(LEGACY_FOTOS_DIR):
                if ist_uuid(name) and os.path.isdir(os.path.join(LEGACY_FOTOS_DIR, name)):
                    ids.add(name)
        except OSError:
            pass
    return ids


def _migriere_fotos(mandant_id: str) -> None:
    ziel_wurzel = fotos_dir(mandant_id)
    os.makedirs(ziel_wurzel, exist_ok=True)
    for foto_id in _foto_ids_aus_daten():
        quelle = os.path.join(LEGACY_FOTOS_DIR, foto_id)
        ziel = os.path.join(ziel_wurzel, foto_id)
        if os.path.isdir(quelle):
            _kopiere_ordner_inhalt(quelle, ziel)


def _migriere_benutzer(mandant_id: str) -> None:
    liste = konto.lade_benutzer()
    geaendert = False
    for eintrag in liste:
        if "mitgliedschaften" not in eintrag:
            rolle = eintrag.get("rolle") or "nutzer"
            eintrag["system_admin"] = rolle == "admin"
            eintrag["mitgliedschaften"] = [{
                "mandant_id": mandant_id,
                "rolle": "admin" if rolle == "admin" else "nutzer",
                "aktiv": True,
            }]
            eintrag.pop("rolle", None)
            geaendert = True
        else:
            eintrag.setdefault("system_admin", False)
            if eintrag.get("rolle"):
                eintrag.pop("rolle", None)
                geaendert = True
    if geaendert:
        konto.speichere_benutzer(liste)


def _migriere_tokens(mandant_id: str) -> None:
    tokens = konto.lade_tokens()
    geaendert = False
    for token in tokens:
        if not token.get("mandant_id"):
            token["mandant_id"] = mandant_id
            geaendert = True
    if geaendert:
        konto.speichere_tokens(tokens)


def migriere_mandanten() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(MIGRATION_LOCK_FILE, "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            if os.path.exists(os.path.join(DATA_DIR, "mandanten.json")):
                return
            if not _legacy_daten_vorhanden() and not konto.hat_benutzer():
                return
            mandant_id = konto.STANDARD_MANDANT_ID
            ziel = os.path.join(DATA_DIR, "mandanten", mandant_id)
            os.makedirs(os.path.join(ziel, "fotos"), exist_ok=True)
            os.makedirs(os.path.join(ziel, "sicherungen"), exist_ok=True)
            _kopiere_datei_wenn_fehlt(LEGACY_DATA_FILE, os.path.join(ziel, "saatgut.json"))
            _kopiere_datei_wenn_fehlt(LEGACY_DRAFT_FILE, os.path.join(ziel, "entwuerfe.json"))
            _kopiere_datei_wenn_fehlt(LEGACY_SETTINGS_FILE, os.path.join(ziel, "einstellungen.json"))
            _kopiere_ordner_inhalt(LEGACY_BACKUP_DIR, os.path.join(ziel, "sicherungen"))
            _migriere_fotos(mandant_id)
            _migriere_benutzer(mandant_id)
            _migriere_tokens(mandant_id)
            konto.speichere_mandanten([{
                "id": mandant_id,
                "name": konto.STANDARD_MANDANT_NAME,
                "erstellt_am": datetime.now().isoformat(timespec="seconds"),
                "aktiv": True,
            }])
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def migriere_ablaufdaten() -> None:
    for mandant in konto.lade_mandanten():
        mandant_id = mandant.get("id")
        if not mandant_id:
            continue
        try:
            with daten_sperre(mandant_id):
                data = load_data(mandant_id)
                geaendert = False
                for eintrag in data.get("saatgut", []):
                    raw = eintrag.get("ablaufdatum")
                    if not raw:
                        continue
                    if MONAT_RE.fullmatch(str(raw)):
                        continue
                    treffer = re.fullmatch(r"(\d{4})-(\d{2})-\d{2}", str(raw))
                    if treffer and MONAT_RE.fullmatch(f"{treffer.group(1)}-{treffer.group(2)}"):
                        eintrag["ablaufdatum"] = f"{treffer.group(1)}-{treffer.group(2)}"
                        geaendert = True
                        continue
                    treffer = re.fullmatch(r"\d{2}\.(\d{2})\.(\d{4})(?:-\d{2})?", str(raw))
                    if treffer:
                        eintrag["ablaufdatum"] = f"{treffer.group(2)}-{treffer.group(1)}"
                        geaendert = True
                        continue
                    eintrag["ablaufdatum"] = None
                    geaendert = True
                if geaendert:
                    save_data(data, mandant_id)
                bereinige_alte_entwuerfe(mandant_id)
        except RuntimeError:
            continue


def app_starten() -> None:
    migriere_mandanten()
    migriere_ablaufdaten()


app_starten()


@app.route("/")
def index():
    return redirect(url_for("bestand"))


@app.route("/bestand")
@login_erforderlich
def bestand():
    data = load_data()
    suche = request.args.get("suche", "").strip().lower()
    filter_status = request.args.get("filter_status", "alle")
    if filter_status not in ("alle", "abgelaufen", "niedrig"):
        filter_status = "alle"
    eintraege = data["saatgut"]
    if suche:
        eintraege = [
            e for e in eintraege
            if suche in e.get("name", "").lower()
            or suche in e.get("sorte", "").lower()
            or suche in e.get("herkunft", "").lower()
            or suche in e.get("notizen", "").lower()
        ]
    if filter_status == "abgelaufen":
        eintraege = [e for e in eintraege if ist_abgelaufen(e)]
    elif filter_status == "niedrig":
        eintraege = [e for e in eintraege if ist_niedrig(e)]
    alle = data["saatgut"]
    return render_template(
        "index.html",
        eintraege=[anreichern(e) for e in eintraege],
        suche=request.args.get("suche", "").strip(),
        filter_status=filter_status,
        anzahl=len(alle),
        anzahl_abgelaufen=sum(1 for e in alle if ist_abgelaufen(e)),
        anzahl_niedrig=sum(1 for e in alle if ist_niedrig(e)),
    )


def formular_neu(eintrag, foto_id="", batch="0", batch_count=0, fehler=None):
    if fehler:
        flash(fehler, "danger")
    return render_template(
        "saatgut_form.html",
        eintrag=eintrag,
        modus="neu",
        foto_id=foto_id,
        batch=batch,
        batch_count=batch_count,
        form_action=url_for("saatgut_neu"),
    )


@app.route("/saatgut/neu", methods=["GET", "POST"])
@login_erforderlich
def saatgut_neu():
    if request.method == "POST":
        foto_id = request.form.get("foto_id", "").strip()
        batch = request.form.get("batch", "0").strip()
        try:
            batch_count = int(request.form.get("batch_count", "0"))
        except ValueError:
            batch_count = 0
        felder, fehler = pruefe_stammdaten(request.form)
        if fehler:
            return formular_neu(request.form, foto_id, batch, batch_count, fehler)
        if foto_id and not ist_uuid(foto_id):
            return formular_neu(request.form, "", batch, batch_count, "Die Foto-Kennung ist ungültig.")
        jetzt = datetime.now().isoformat(timespec="seconds")
        with daten_sperre():
            data = load_data()
            entry_id = foto_id if foto_id else str(uuid.uuid4())
            if find_by_id(data["saatgut"], entry_id):
                return formular_neu(request.form, foto_id, batch, batch_count, "Diese Kennung ist schon vergeben.")
            eintrag = {
                "id": entry_id,
                **felder,
                "erstellt_am": jetzt,
                "geaendert_am": jetzt,
                "verbrauch": [],
                "fotos": fotos_aus_ordner(foto_id, jetzt) if foto_id else [],
            }
            data["saatgut"].append(eintrag)
            save_data(data)
            if foto_id:
                vergiss_entwurf(foto_id)
        if batch == "1":
            new_count = batch_count + 1
            flash(f"Eintrag {new_count} gespeichert. Weiter mit dem nächsten Tütchen oder Fertig.", "success")
            return redirect(url_for("saatgut_neu", batch=1, count=new_count))
        flash(f'"{felder["name"]}" wurde erfasst.', "success")
        return redirect(url_for("saatgut_detail", id_=eintrag["id"]))
    batch = request.args.get("batch", "0")
    try:
        batch_count = int(request.args.get("count", "0"))
    except ValueError:
        batch_count = 0
    return render_template(
        "saatgut_form.html",
        eintrag={},
        modus="neu",
        batch=batch,
        batch_count=batch_count,
        foto_id="",
    )


@app.route("/saatgut/<id_>")
@login_erforderlich
def saatgut_detail(id_):
    if not ist_uuid(id_):
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    karte = beete.saatgut_karte(data["saatgut"])
    verwendung = beete.beete_fuer_saatgut(beete.load_beete()["beete"], id_, karte)
    return render_template("detail.html", eintrag=anreichern(eintrag), beet_verwendung=verwendung)


@app.route("/saatgut/<id_>/bearbeiten", methods=["GET", "POST"])
@login_erforderlich
def saatgut_bearbeiten(id_):
    if not ist_uuid(id_):
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        if request.method == "POST":
            felder, fehler = pruefe_stammdaten(request.form)
            if fehler:
                flash(fehler, "danger")
                return render_template(
                    "saatgut_form.html",
                    eintrag={**eintrag, **request.form},
                    modus="bearbeiten",
                )
            verbraucht = sum(float(v.get("menge", 0)) for v in eintrag.get("verbrauch", []))
            if felder["menge"] + 1e-9 < verbraucht:
                flash(
                    f"Die Menge darf nicht unter dem schon gebuchten Verbrauch von {verbraucht:g} {eintrag['einheit']} liegen.",
                    "danger",
                )
                return render_template(
                    "saatgut_form.html",
                    eintrag={**eintrag, **request.form},
                    modus="bearbeiten",
                )
            eintrag.update(felder)
            eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            save_data(data)
            flash(f'"{felder["name"]}" wurde aktualisiert.', "success")
            return redirect(url_for("saatgut_detail", id_=id_))
    return render_template("saatgut_form.html", eintrag=eintrag, modus="bearbeiten")


@app.route("/saatgut/<id_>/loeschen", methods=["POST"])
@login_erforderlich
def saatgut_loeschen(id_):
    if not ist_uuid(id_):
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        data["saatgut"] = [e for e in data["saatgut"] if e["id"] != id_]
        save_data(data)
        loesche_foto_ordner(id_)
        vergiss_entwurf(id_)
    flash(f'"{eintrag["name"]}" wurde gelöscht.', "success")
    return redirect(url_for("bestand"))


@app.route("/saatgut/<id_>/verbrauch", methods=["GET", "POST"])
@login_erforderlich
def verbrauch_buchen(id_):
    if not ist_uuid(id_):
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        verbleibend = berechne_verbleibend(eintrag)
        if request.method == "POST":
            datum = request.form.get("datum", "").strip()
            menge_str = request.form.get("menge", "").strip()
            zweck = request.form.get("zweck", "").strip()
            if not datum or not menge_str or not DATUM_RE.fullmatch(datum):
                flash("Datum und Menge sind Pflichtfelder.", "danger")
                return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend, today=date.today().isoformat())
            try:
                datetime.strptime(datum, "%Y-%m-%d")
                menge = parse_menge(menge_str)
            except ValueError:
                flash("Menge und Datum müssen gültig sein.", "danger")
                return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend, today=date.today().isoformat())
            if menge <= 0:
                flash("Menge muss größer als 0 sein.", "danger")
                return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend, today=date.today().isoformat())
            if menge > verbleibend + 1e-9:
                flash(f"Menge überschreitet die verbleibende Menge ({verbleibend:g} {eintrag['einheit']}).", "danger")
                return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend, today=date.today().isoformat())
            eintrag.setdefault("verbrauch", []).append({
                "id": str(uuid.uuid4()),
                "datum": datum,
                "menge": menge,
                "zweck": zweck,
            })
            eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            save_data(data)
            flash(f"Verbrauch von {menge:g} {eintrag['einheit']} wurde gebucht.", "success")
            return redirect(url_for("verbrauch_buchen", id_=id_))
    # Alte Buchungen ohne eigene Kennung nachziehen, damit sie korrigierbar sind.
    geaendert = False
    for buchung in eintrag.get("verbrauch", []):
        if not buchung.get("id"):
            buchung["id"] = str(uuid.uuid4())
            geaendert = True
    if geaendert:
        with daten_sperre():
            data = load_data()
            aktuell = find_by_id(data["saatgut"], id_)
            if aktuell:
                for buchung in aktuell.get("verbrauch", []):
                    if not buchung.get("id"):
                        buchung["id"] = str(uuid.uuid4())
                save_data(data)
                eintrag = aktuell
                verbleibend = berechne_verbleibend(eintrag)
    return render_template(
        "verbrauch_form.html",
        eintrag=eintrag,
        verbleibend=verbleibend,
        today=date.today().isoformat(),
    )


@app.route("/saatgut/<id_>/verbrauch/<buchung_id>/loeschen", methods=["POST"])
@login_erforderlich
def verbrauch_loeschen(id_, buchung_id):
    if not ist_uuid(id_) or not ist_uuid(buchung_id):
        flash("Buchung nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        vorher = len(eintrag.get("verbrauch", []))
        eintrag["verbrauch"] = [v for v in eintrag.get("verbrauch", []) if v.get("id") != buchung_id]
        if len(eintrag["verbrauch"]) == vorher:
            flash("Buchung nicht gefunden.", "danger")
            return redirect(url_for("verbrauch_buchen", id_=id_))
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
    flash("Die Verbrauchsbuchung wurde zurückgenommen.", "success")
    return redirect(url_for("verbrauch_buchen", id_=id_))


@app.route("/saatgut/<id_>/fotos", methods=["GET", "POST"])
@login_erforderlich
def fotos_verwalten(id_):
    if not ist_uuid(id_):
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        if request.method == "POST":
            seite = request.form.get("seite", "").strip()
            try:
                rel_pfad = speichere_upload(request.files.get("foto"), id_, seite)
            except ValueError as exc:
                flash(str(exc), "danger")
                return redirect(request.referrer or url_for("fotos_verwalten", id_=id_))
            fotos = eintrag.setdefault("fotos", [])
            fotos[:] = [f for f in fotos if f.get("seite") != seite]
            fotos.append({
                "seite": seite,
                "dateiname": rel_pfad,
                "hochgeladen_am": datetime.now().isoformat(timespec="seconds"),
            })
            eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            save_data(data)
            flash(f"Foto ({seite}) wurde hochgeladen.", "success")
            ziel = request.form.get("weiter") or url_for("fotos_verwalten", id_=id_)
            if not str(ziel).startswith("/") or str(ziel).startswith("//"):
                ziel = url_for("fotos_verwalten", id_=id_)
            return redirect(ziel)
    return render_template("fotos_form.html", eintrag=eintrag)


@app.route("/saatgut/<id_>/fotos/<seite>/loeschen", methods=["POST"])
@login_erforderlich
def foto_loeschen(id_, seite):
    if not ist_uuid(id_) or seite not in ("vorne", "hinten"):
        flash("Foto nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            flash("Saatgut nicht gefunden.", "danger")
            return redirect(url_for("bestand"))
        fotos = eintrag.get("fotos", [])
        foto = next((f for f in fotos if f.get("seite") == seite), None)
        if foto:
            dateiname = os.path.basename(foto.get("dateiname", ""))
            try:
                dateipfad = os.path.join(foto_verzeichnis(id_), dateiname)
            except ValueError:
                dateipfad = ""
            if dateipfad and os.path.isfile(dateipfad):
                os.remove(dateipfad)
            eintrag["fotos"] = [f for f in fotos if f.get("seite") != seite]
            eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            save_data(data)
            flash(f"Foto ({seite}) wurde gelöscht.", "success")
    ziel = request.form.get("weiter") or url_for("fotos_verwalten", id_=id_)
    if not str(ziel).startswith("/") or str(ziel).startswith("//"):
        ziel = url_for("fotos_verwalten", id_=id_)
    return redirect(ziel)


def _ocr_vorschlaege(pfade: list[str]) -> tuple[dict, str, str | None]:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return {}, "", "Die Texterkennung ist nicht installiert."
    teile = []
    fehler = None
    for pfad in pfade:
        if not os.path.isfile(pfad):
            continue
        try:
            teile.append(ocr_text_von_pfad(pfad))
        except Exception:
            fehler = "Ein Foto konnte nicht gelesen werden."
    rohtext = "\n".join(t for t in teile if t.strip())
    if not rohtext.strip():
        return {}, "", fehler or "Es wurde kein Text erkannt."
    return analysiere_text(rohtext), rohtext, fehler


@app.route("/saatgut/<id_>/ocr", methods=["POST"])
@login_erforderlich
def fotos_ocr(id_):
    if not ist_uuid(id_):
        return jsonify({"error": "Saatgut nicht gefunden."}), 404
    eintrag = find_by_id(load_data()["saatgut"], id_)
    if eintrag is None:
        return jsonify({"error": "Saatgut nicht gefunden."}), 404
    pfade = []
    for foto in eintrag.get("fotos", []):
        dateiname = os.path.basename(foto.get("dateiname", ""))
        try:
            pfade.append(os.path.join(foto_verzeichnis(id_), dateiname))
        except ValueError:
            continue
    if not pfade:
        return jsonify({"error": "Keine Fotos vorhanden."}), 400
    vorschlag, rohtext, fehler = _ocr_vorschlaege(pfade)
    if fehler and not rohtext:
        return jsonify({"error": fehler}), 400
    return jsonify({**vorschlag, "ocr_text": rohtext, "hinweis": fehler or ""})


@app.route("/saatgut/ocr", methods=["POST"])
@login_erforderlich
def saatgut_ocr():
    vorne = request.files.get("foto_vorne")
    hinten = request.files.get("foto_hinten")
    if (not vorne or not vorne.filename) and (not hinten or not hinten.filename):
        return jsonify({"error": "Mindestens ein Foto erforderlich."}), 400
    foto_id = request.form.get("foto_id", "").strip()
    if foto_id and not ist_uuid(foto_id):
        return jsonify({"error": "Die Foto-Kennung ist ungültig."}), 400
    if not foto_id:
        foto_id = str(uuid.uuid4())
    gespeichert = []
    try:
        for seite, datei in (("vorne", vorne), ("hinten", hinten)):
            if not datei or not datei.filename:
                continue
            rel = speichere_upload(datei, foto_id, seite)
            gespeichert.append(os.path.join(foto_verzeichnis(foto_id), os.path.basename(rel)))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    with daten_sperre():
        merke_entwurf(foto_id)
    vorschlag, rohtext, fehler = _ocr_vorschlaege(gespeichert)
    antwort = {
        "foto_id": foto_id,
        "name": vorschlag.get("name", ""),
        "sorte": vorschlag.get("sorte", ""),
        "herkunft": vorschlag.get("herkunft", ""),
        "ablaufdatum": vorschlag.get("ablaufdatum", ""),
        "ocr_text": rohtext,
        "hinweis": fehler or "",
    }
    if not rohtext:
        antwort["hinweis"] = fehler or "Es wurde kein Text erkannt. Die Fotos sind gespeichert, die Felder kannst du selbst ausfüllen."
    return jsonify(antwort)


@app.route("/saatgut/ki", methods=["POST"])
@login_erforderlich
def saatgut_ki():
    if not konto.ki_zugang()["schluessel"]:
        return jsonify({"error": "Für die KI-Erkennung fehlt der Schlüssel. Bitte in den Einstellungen hinterlegen."}), 503

    foto_id = request.form.get("foto_id", "").strip()
    if foto_id and not ist_uuid(foto_id):
        return jsonify({"error": "Die Foto-Kennung ist ungültig."}), 400
    if not foto_id:
        foto_id = str(uuid.uuid4())

    try:
        for seite, feld in (("vorne", "foto_vorne"), ("hinten", "foto_hinten")):
            datei = request.files.get(feld)
            if datei and datei.filename:
                speichere_upload(datei, foto_id, seite)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        ordner = foto_verzeichnis(foto_id)
    except ValueError:
        return jsonify({"error": "Die Foto-Kennung ist ungültig."}), 400
    bild_pfade = ki_bild_pfade_im_ordner(ordner)
    if not bild_pfade:
        return jsonify({"error": "Keine Bilder vorhanden. Bitte zuerst Fotos hochladen."}), 400

    with daten_sperre():
        if find_by_id(load_data()["saatgut"], foto_id) is None:
            merke_entwurf(foto_id)

    try:
        ki_daten = ki_bilder_lesen(bild_pfade)
    except KiFehler as exc:
        return jsonify({"error": exc.nachricht}), exc.status
    except RuntimeError as exc:
        if str(exc) == "fehlt":
            return jsonify({"error": "Für die KI-Erkennung fehlt der Schlüssel. Bitte in den Einstellungen hinterlegen."}), 503
        return jsonify({"error": "Die KI-Erkennung ist fehlgeschlagen. Bitte die Angaben selbst eintragen."}), 502
    except Exception:
        return jsonify({"error": "Die KI-Erkennung ist fehlgeschlagen. Bitte die Angaben selbst eintragen."}), 502

    felder = normalisiere_ki_daten(ki_daten if isinstance(ki_daten, dict) else {})
    antwort = {"foto_id": foto_id, **felder}
    if not any(felder[name] for name in ("name", "sorte", "herkunft", "ablaufdatum", "menge")):
        antwort["hinweis"] = (
            "Die KI hat keine sicheren Feldvorschläge erkannt. "
            "Bitte die Angaben selbst eintragen."
        )
    return jsonify(antwort)


@app.route("/saatgut/entwurf/<foto_id>/verwerfen", methods=["POST"])
@login_erforderlich
def entwurf_verwerfen(foto_id):
    if not ist_uuid(foto_id):
        return redirect(url_for("bestand"))
    with daten_sperre():
        if find_by_id(load_data()["saatgut"], foto_id) is None:
            loesche_foto_ordner(foto_id)
            vergiss_entwurf(foto_id)
    return redirect(url_for("bestand"))


@app.route("/saatgut/batch")
@login_erforderlich
def saatgut_batch():
    return render_template("batch_start.html")


@app.route("/saatgut/neu/via-foto")
@login_erforderlich
def saatgut_neu_via_foto():
    batch = request.args.get("batch", "0")
    try:
        count = int(request.args.get("count", "0"))
    except ValueError:
        count = 0
    if batch == "1":
        return redirect(url_for("saatgut_neu", batch=1, count=count))
    return redirect(url_for("saatgut_neu"))


def _saatgut_karte() -> dict:
    return beete.saatgut_karte(load_data()["saatgut"])


def _beet_seite(beet: dict, saison: int | None = None):
    karte = _saatgut_karte()
    angereichert = beete.beet_anreichern(beet, karte)
    jahr = saison if saison is not None else beete.aktuelle_saison()
    aktuelle_saison = beete.aktuelle_saison()
    aktuelle = beete.pflanzungen_nach_saison(angereichert["bepflanzungen"], jahr)
    jahre = beete.saison_jahre(angereichert["bepflanzungen"], aktuelle_saison, jahr)
    quelle = beete.vorherige_saison_mit_pflanzung(angereichert["bepflanzungen"], jahr)
    saatgut = sorted(load_data()["saatgut"], key=lambda e: (e.get("name") or "").lower())
    if jahr < aktuelle_saison:
        saison_art = "historie"
    elif jahr > aktuelle_saison:
        saison_art = "zukunft"
    else:
        saison_art = "aktuell"
    return render_template(
        "beet_detail.html",
        beet=angereichert,
        saison=jahr,
        aktuelle_pflanzungen=aktuelle,
        saison_jahre=jahre,
        historie_quelle=quelle,
        saatgut=saatgut,
        aktuelle_saison=aktuelle_saison,
        saison_art=saison_art,
        vorherige_saison=jahr - 1 if jahr > beete.SAISON_MIN else None,
        naechste_saison=jahr + 1 if jahr < beete.SAISON_MAX else None,
    )


def _beet_foto_pfad(beet: dict) -> str | None:
    foto = beet.get("foto") or {}
    dateiname = os.path.basename(str(foto.get("dateiname") or ""))
    if not dateiname:
        return None
    try:
        pfad = os.path.join(foto_verzeichnis(beet["id"]), dateiname)
    except (ValueError, KeyError):
        return None
    return pfad if os.path.isfile(pfad) else None


def _beet_foto_speichern(beet: dict, datei) -> None:
    rel_pfad = speichere_upload(datei, beet["id"], "foto")
    beet["foto"] = {
        "dateiname": rel_pfad,
        "hochgeladen_am": datetime.now().isoformat(timespec="seconds"),
    }
    beet["geaendert_am"] = beet["foto"]["hochgeladen_am"]


def _beet_foto_entfernen(beet: dict) -> None:
    pfad = _beet_foto_pfad(beet)
    if pfad:
        os.remove(pfad)
    beet["foto"] = None
    beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")


def _saison_aus_anfrage(wert, standard=None):
    return beete.parse_saison(wert, standard if standard is not None else beete.aktuelle_saison())


@app.route("/beete")
@login_erforderlich
def beete_liste():
    data = beete.load_beete()
    karte = _saatgut_karte()
    suche = request.args.get("suche", "").strip().lower()
    filter_typ = request.args.get("typ", "alle")
    if filter_typ not in ("alle",) + beete.TYP_IDS:
        filter_typ = "alle"
    jahr = beete.aktuelle_saison()
    eintraege = []
    for beet in data["beete"]:
        angereichert = beete.beet_anreichern(beet, karte)
        aktuelle = beete.pflanzungen_nach_saison(angereichert["bepflanzungen"], jahr)
        angereichert["aktuelle_pflanzungen"] = aktuelle
        eintraege.append(angereichert)
    alle = list(eintraege)
    if suche:
        eintraege = [
            b for b in eintraege
            if suche in (b.get("name") or "").lower()
            or suche in (b.get("standort") or "").lower()
            or suche in (b.get("notizen") or "").lower()
            or suche in (b.get("typ_name") or "").lower()
        ]
    if filter_typ != "alle":
        eintraege = [b for b in eintraege if b.get("typ") == filter_typ]
    eintraege.sort(key=lambda b: (b.get("name") or "").lower())
    return render_template(
        "beete.html",
        beete=eintraege,
        suche=request.args.get("suche", "").strip(),
        filter_typ=filter_typ,
        anzahl=len(alle),
        anzahl_bepflanzt=sum(1 for b in alle if b.get("aktuelle_pflanzungen")),
        anzahl_leer=sum(1 for b in alle if not b.get("aktuelle_pflanzungen")),
        aktuelle_saison=jahr,
    )


@app.route("/beete/neu", methods=["GET", "POST"])
@login_erforderlich
def beet_neu():
    if request.method == "POST":
        felder, fehler = beete.pruefe_beet(request.form)
        if fehler:
            flash(fehler, "danger")
            return render_template("beet_form.html", beet=request.form, modus="neu")
        jetzt = datetime.now().isoformat(timespec="seconds")
        with beete_sperre():
            data = beete.load_beete()
            eintrag = {
                "id": str(uuid.uuid4()),
                **felder,
                "erstellt_am": jetzt,
                "geaendert_am": jetzt,
                "foto": None,
                "bepflanzungen": [],
            }
            data["beete"].append(eintrag)
            beete.save_beete(data)
        flash(f'"{felder["name"]}" wurde angelegt.', "success")
        return redirect(url_for("beet_detail", id_=eintrag["id"]))
    return render_template("beet_form.html", beet={"typ": "beet"}, modus="neu")


@app.route("/beete/<id_>")
@login_erforderlich
def beet_detail(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    beet = beete.finde_beet(beete.load_beete(), id_)
    if beet is None:
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    saison, fehler = _saison_aus_anfrage(request.args.get("saison"))
    if fehler:
        flash(fehler, "danger")
        saison = beete.aktuelle_saison()
    return _beet_seite(beet, saison)


@app.route("/beete/<id_>/bearbeiten", methods=["GET", "POST"])
@login_erforderlich
def beet_bearbeiten(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        if request.method == "POST":
            felder, fehler = beete.pruefe_beet(request.form)
            if fehler:
                flash(fehler, "danger")
                return render_template("beet_form.html", beet={**beet, **request.form}, modus="bearbeiten")
            beet.update(felder)
            beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            beete.save_beete(data)
            flash(f'"{felder["name"]}" wurde aktualisiert.', "success")
            return redirect(url_for("beet_detail", id_=id_))
    return render_template("beet_form.html", beet=beet, modus="bearbeiten")


@app.route("/beete/<id_>/loeschen", methods=["POST"])
@login_erforderlich
def beet_loeschen(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        data["beete"] = [b for b in data["beete"] if b.get("id") != id_]
        beete.save_beete(data)
        loesche_foto_ordner(id_)
    flash(f'"{beet["name"]}" wurde gelöscht. Das Saatgut bleibt erhalten.', "success")
    return redirect(url_for("beete_liste"))


def _redirect_beet(id_, saison=None):
    if saison:
        return redirect(url_for("beet_detail", id_=id_, saison=saison))
    return redirect(url_for("beet_detail", id_=id_))


@app.route("/beete/<id_>/foto", methods=["POST"])
@login_erforderlich
def beet_foto_hochladen(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    sicht = request.form.get("saison_ansicht")
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        try:
            _beet_foto_speichern(beet, request.files.get("foto"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return _redirect_beet(id_, sicht)
        beete.save_beete(data)
    flash("Das Beetfoto wurde gespeichert.", "success")
    return _redirect_beet(id_, sicht)


@app.route("/beete/<id_>/foto/loeschen", methods=["POST"])
@login_erforderlich
def beet_foto_loeschen(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    sicht = request.form.get("saison_ansicht")
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        if not beet.get("foto"):
            flash("Foto nicht gefunden.", "danger")
            return _redirect_beet(id_, sicht)
        _beet_foto_entfernen(beet)
        beete.save_beete(data)
    flash("Das Beetfoto wurde gelöscht.", "success")
    return _redirect_beet(id_, sicht)


@app.route("/beete/<id_>/bepflanzungen", methods=["POST"])
@login_erforderlich
def pflanzungen_anlegen(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    saison, fehler = _saison_aus_anfrage(request.form.get("saison"))
    if fehler:
        flash(fehler, "danger")
        return _redirect_beet(id_)
    status, fehler = beete.pruefe_status(request.form.get("status"))
    if fehler:
        flash(fehler, "danger")
        return _redirect_beet(id_, saison)
    datum, fehler = beete.parse_datum(request.form.get("datum"))
    if fehler:
        flash(fehler, "danger")
        return _redirect_beet(id_, saison)
    notizen = str(request.form.get("notizen") or "").strip()
    if len(notizen) > beete.NOTIZ_MAX:
        flash("Die Notiz ist zu lang.", "danger")
        return _redirect_beet(id_, saison)
    ids = beete.saatgut_ids_aus(request.form)
    if not ids:
        flash("Bitte mindestens ein Saatgut auswählen.", "danger")
        return _redirect_beet(id_, saison)
    karte = _saatgut_karte()
    fehlend = [kennung for kennung in ids if kennung not in karte]
    if fehlend:
        flash("Mindestens ein gewähltes Saatgut wurde nicht gefunden.", "danger")
        return _redirect_beet(id_, saison)
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        for kennung in ids:
            beet.setdefault("bepflanzungen", []).append(
                beete.neue_pflanzung(karte[kennung], status, saison, datum, notizen)
            )
        beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beete.save_beete(data)
    flash("Die Bepflanzung wurde eingetragen.", "success")
    return _redirect_beet(id_, saison)


@app.route("/beete/<id_>/bepflanzungen/<pflanzung_id>", methods=["POST"])
@login_erforderlich
def pflanzung_aktualisieren(id_, pflanzung_id):
    if not ist_uuid(id_) or not ist_uuid(pflanzung_id):
        flash("Bepflanzung nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    sicht = request.form.get("saison_ansicht")
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        pflanzung = beete.finde_pflanzung(beet, pflanzung_id)
        if pflanzung is None:
            flash("Bepflanzung nicht gefunden.", "danger")
            return _redirect_beet(id_, sicht)
        if "status" in request.form:
            status, fehler = beete.pruefe_status(request.form.get("status"), pflanzung.get("status") or "geplant")
            if fehler:
                flash(fehler, "danger")
                return _redirect_beet(id_, sicht)
            if status != pflanzung.get("status") and not request.form.get("datum") and not pflanzung.get("datum"):
                pflanzung["datum"] = date.today().isoformat()
            pflanzung["status"] = status
        if "saison" in request.form:
            saison, fehler = beete.parse_saison(request.form.get("saison"), pflanzung.get("saison"))
            if fehler:
                flash(fehler, "danger")
                return _redirect_beet(id_, sicht)
            pflanzung["saison"] = saison
        if "datum" in request.form:
            datum, fehler = beete.parse_datum(request.form.get("datum"))
            if fehler:
                flash(fehler, "danger")
                return _redirect_beet(id_, sicht)
            pflanzung["datum"] = datum
        if "notizen" in request.form:
            notizen = str(request.form.get("notizen") or "").strip()
            if len(notizen) > beete.NOTIZ_MAX:
                flash("Die Notiz ist zu lang.", "danger")
                return _redirect_beet(id_, sicht)
            pflanzung["notizen"] = notizen
        pflanzung["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beet["geaendert_am"] = pflanzung["geaendert_am"]
        beete.save_beete(data)
    flash("Die Bepflanzung wurde aktualisiert.", "success")
    ziel_saison = pflanzung.get("saison") if "saison" in request.form else sicht
    return _redirect_beet(id_, ziel_saison)


@app.route("/beete/<id_>/bepflanzungen/<pflanzung_id>/loeschen", methods=["POST"])
@login_erforderlich
def pflanzung_loeschen(id_, pflanzung_id):
    if not ist_uuid(id_) or not ist_uuid(pflanzung_id):
        flash("Bepflanzung nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    sicht = request.form.get("saison_ansicht")
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        vorher = len(beet.get("bepflanzungen") or [])
        beet["bepflanzungen"] = [p for p in beet.get("bepflanzungen") or [] if p.get("id") != pflanzung_id]
        if len(beet["bepflanzungen"]) == vorher:
            flash("Bepflanzung nicht gefunden.", "danger")
            return _redirect_beet(id_, sicht)
        beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beete.save_beete(data)
    flash("Die Bepflanzung wurde entfernt.", "success")
    return _redirect_beet(id_, sicht)


@app.route("/beete/<id_>/saison-uebernehmen", methods=["POST"])
@login_erforderlich
def saison_uebernehmen(id_):
    if not ist_uuid(id_):
        flash("Beet nicht gefunden.", "danger")
        return redirect(url_for("beete_liste"))
    quelle, fehler = beete.parse_saison(request.form.get("quelle"))
    if fehler:
        flash(fehler, "danger")
        return _redirect_beet(id_)
    ziel, fehler = beete.parse_saison(request.form.get("ziel"))
    if fehler:
        flash(fehler, "danger")
        return _redirect_beet(id_)
    if quelle == ziel:
        flash("Quelle und Ziel der Saison müssen verschieden sein.", "danger")
        return _redirect_beet(id_, ziel)
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            flash("Beet nicht gefunden.", "danger")
            return redirect(url_for("beete_liste"))
        vorhandene = {
            p.get("saatgut_id")
            for p in beet.get("bepflanzungen") or []
            if int(p.get("saison") or 0) == ziel
        }
        kopiert = 0
        karte = _saatgut_karte()
        for pflanzung in list(beet.get("bepflanzungen") or []):
            if int(pflanzung.get("saison") or 0) != quelle:
                continue
            if pflanzung.get("saatgut_id") in vorhandene:
                continue
            saat = {
                "id": pflanzung.get("saatgut_id"),
                "name": pflanzung.get("saatgut_name") or "",
                "sorte": pflanzung.get("saatgut_sorte") or "",
            }
            lebend = karte.get(pflanzung.get("saatgut_id"))
            if lebend:
                saat = lebend
            beet.setdefault("bepflanzungen", []).append(
                beete.neue_pflanzung(saat, "geplant", ziel, "", pflanzung.get("notizen") or "")
            )
            vorhandene.add(pflanzung.get("saatgut_id"))
            kopiert += 1
        if kopiert:
            beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
            beete.save_beete(data)
    if kopiert:
        flash(f"{kopiert} Eintrag{'e' if kopiert != 1 else ''} aus Saison {quelle} als geplant übernommen.", "success")
    else:
        flash("Es gab nichts zu übernehmen.", "info")
    return _redirect_beet(id_, ziel)


@app.route("/export")
@admin_erforderlich
def exportieren():
    puffer = io.BytesIO()
    data = load_data()
    beet_daten = beete.load_beete()
    with zipfile.ZipFile(puffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("saatgut.json", json.dumps(data, ensure_ascii=False, indent=2))
        zf.writestr("beete.json", json.dumps(beet_daten, ensure_ascii=False, indent=2))
        for eintrag in data.get("saatgut", []):
            try:
                ordner = foto_verzeichnis(eintrag["id"])
            except (ValueError, KeyError):
                continue
            if not os.path.isdir(ordner):
                continue
            for filename in os.listdir(ordner):
                pfad = os.path.join(ordner, filename)
                if os.path.isfile(pfad):
                    zf.write(pfad, f"fotos/{eintrag['id']}/{filename}")
        for beet in beet_daten.get("beete", []):
            try:
                ordner = foto_verzeichnis(beet["id"])
            except (ValueError, KeyError):
                continue
            if not os.path.isdir(ordner):
                continue
            for filename in os.listdir(ordner):
                pfad = os.path.join(ordner, filename)
                if os.path.isfile(pfad):
                    zf.write(pfad, f"fotos/{beet['id']}/{filename}")
    puffer.seek(0)
    name = f"saatverwaltung-{date.today().isoformat()}.zip"
    return send_file(puffer, as_attachment=True, download_name=name, mimetype="application/zip")


@app.route("/import", methods=["POST"])
@admin_erforderlich
def importieren():
    datei = request.files.get("sicherung")
    if not datei or not datei.filename:
        flash("Bitte eine Sicherungsdatei auswählen.", "danger")
        return redirect(url_for("bestand"))
    try:
        with zipfile.ZipFile(io.BytesIO(datei.read())) as zf:
            namen = zf.namelist()
            if "saatgut.json" not in namen:
                raise ValueError("In der Sicherung fehlt saatgut.json.")
            roh = json.loads(zf.read("saatgut.json").decode("utf-8"))
            if not isinstance(roh, dict) or not isinstance(roh.get("saatgut"), list):
                raise ValueError("Die Sicherung hat ein unbekanntes Format.")
            for eintrag in roh["saatgut"]:
                if not ist_uuid(str(eintrag.get("id", ""))):
                    raise ValueError("Die Sicherung enthält eine ungültige Kennung.")
            beet_roh = None
            if "beete.json" in namen:
                beet_roh = beete.pruefe_import_daten(json.loads(zf.read("beete.json").decode("utf-8")))
            with daten_sperre():
                with beete_sperre():
                    os.makedirs(backup_dir(), exist_ok=True)
                    zeitstempel = datetime.now().strftime("%Y%m%d-%H%M%S")
                    if os.path.exists(data_file()):
                        shutil.copy2(data_file(), os.path.join(backup_dir(), f"vor-import-{zeitstempel}.json"))
                    if beet_roh is not None and os.path.exists(beete.beete_datei()):
                        shutil.copy2(beete.beete_datei(), os.path.join(backup_dir(), f"vor-import-beete-{zeitstempel}.json"))
                    for name in namen:
                        if name in {"saatgut.json", "beete.json"} or name.endswith("/"):
                            continue
                        teile = name.split("/")
                        if len(teile) != 3 or teile[0] != "fotos" or not ist_uuid(teile[1]):
                            continue
                        dateiname = os.path.basename(teile[2])
                        if not dateiname or dateiname != teile[2]:
                            continue
                        ziel = os.path.join(foto_verzeichnis(teile[1]), dateiname)
                        os.makedirs(os.path.dirname(ziel), exist_ok=True)
                        with zf.open(name) as quelle, open(ziel, "wb") as ausgabe:
                            shutil.copyfileobj(quelle, ausgabe)
                    save_data(roh)
                    if beet_roh is not None:
                        beete.save_beete(beet_roh)
    except (zipfile.BadZipFile, ValueError, json.JSONDecodeError, KeyError):
        flash("Die Sicherung konnte nicht gelesen werden.", "danger")
        return redirect(url_for("bestand"))
    flash("Die Sicherung wurde eingespielt.", "success")
    return redirect(url_for("bestand"))


def _api_eintrag(eintrag: dict) -> dict:
    return anreichern(eintrag)


def _als_formular(payload: dict) -> dict:
    if not isinstance(payload, dict):
        payload = {}
    return {str(k): "" if v is None else str(v) for k, v in payload.items()}


def saatgut_suchen(suche: str = "") -> list:
    suche = (suche or "").strip().lower()
    eintraege = load_data()["saatgut"]
    if suche:
        eintraege = [
            e for e in eintraege
            if suche in e.get("name", "").lower()
            or suche in e.get("sorte", "").lower()
            or suche in e.get("herkunft", "").lower()
            or suche in e.get("notizen", "").lower()
        ]
    return [_api_eintrag(e) for e in eintraege]


def saatgut_eintrag_lesen(id_: str) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Saatgut nicht gefunden.", 404
    eintrag = find_by_id(load_data()["saatgut"], id_)
    if eintrag is None:
        return None, "Saatgut nicht gefunden.", 404
    return _api_eintrag(eintrag), None, 200


def saatgut_eintrag_anlegen(payload: dict) -> tuple[dict | None, str | None, int]:
    felder, fehler = pruefe_stammdaten(_als_formular(payload))
    if fehler:
        return None, fehler, 400
    jetzt = datetime.now().isoformat(timespec="seconds")
    with daten_sperre():
        data = load_data()
        eintrag = {
            "id": str(uuid.uuid4()),
            **felder,
            "erstellt_am": jetzt,
            "geaendert_am": jetzt,
            "verbrauch": [],
            "fotos": [],
        }
        data["saatgut"].append(eintrag)
        save_data(data)
    return _api_eintrag(eintrag), None, 201


def saatgut_eintrag_aktualisieren(id_: str, payload: dict) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Saatgut nicht gefunden.", 404
    if not isinstance(payload, dict):
        payload = {}
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            return None, "Saatgut nicht gefunden.", 404
        zusammen = {
            "name": payload.get("name", eintrag.get("name", "")),
            "sorte": payload.get("sorte", eintrag.get("sorte", "")),
            "menge": payload.get("menge", eintrag.get("menge", "")),
            "einheit": payload.get("einheit", eintrag.get("einheit", "")),
            "ablaufdatum": payload.get("ablaufdatum", eintrag.get("ablaufdatum") or ""),
            "herkunft": payload.get("herkunft", eintrag.get("herkunft", "")),
            "notizen": payload.get("notizen", eintrag.get("notizen", "")),
        }
        felder, fehler = pruefe_stammdaten(_als_formular(zusammen))
        if fehler:
            return None, fehler, 400
        verbraucht = sum(float(v.get("menge", 0)) for v in eintrag.get("verbrauch", []))
        if felder["menge"] + 1e-9 < verbraucht:
            return None, "Die Menge darf nicht unter dem schon gebuchten Verbrauch liegen.", 400
        eintrag.update(felder)
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        return _api_eintrag(eintrag), None, 200


def saatgut_eintrag_loeschen(id_: str) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Saatgut nicht gefunden.", 404
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            return None, "Saatgut nicht gefunden.", 404
        data["saatgut"] = [e for e in data["saatgut"] if e["id"] != id_]
        save_data(data)
        loesche_foto_ordner(id_)
    return {"ok": True}, None, 200


def saatgut_verbrauch_buchen(id_: str, payload: dict) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Saatgut nicht gefunden.", 404
    if not isinstance(payload, dict):
        payload = {}
    datum = str(payload.get("datum", "")).strip()
    zweck = str(payload.get("zweck", "")).strip()
    try:
        menge = parse_menge(str(payload.get("menge", "")))
        datetime.strptime(datum, "%Y-%m-%d")
    except ValueError:
        return None, "Datum und Menge müssen gültig sein.", 400
    if menge <= 0:
        return None, "Menge muss größer als 0 sein.", 400
    with daten_sperre():
        data = load_data()
        eintrag = find_by_id(data["saatgut"], id_)
        if eintrag is None:
            return None, "Saatgut nicht gefunden.", 404
        verbleibend = berechne_verbleibend(eintrag)
        if menge > verbleibend + 1e-9:
            return None, "Menge überschreitet die verbleibende Menge.", 400
        eintrag.setdefault("verbrauch", []).append({
            "id": str(uuid.uuid4()),
            "datum": datum,
            "menge": menge,
            "zweck": zweck,
        })
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        return _api_eintrag(eintrag), None, 200


def _api_beet(beet: dict) -> dict:
    angereichert = beete.beet_anreichern(beet, _saatgut_karte())
    foto = angereichert.get("foto") if isinstance(angereichert.get("foto"), dict) else None
    angereichert["foto"] = foto
    angereichert["foto_vorhanden"] = bool(foto and foto.get("dateiname"))
    return angereichert


def _api_pflanzung_felder(payload: dict, bestehend: dict | None = None) -> tuple[dict | None, str | None]:
    bestehend = bestehend or {}
    if not isinstance(payload, dict):
        payload = {}
    status, fehler = beete.pruefe_status(payload.get("status", bestehend.get("status", "geplant")))
    if fehler:
        return None, fehler
    saison, fehler = beete.parse_saison(payload.get("saison", bestehend.get("saison")))
    if fehler:
        return None, fehler
    datum, fehler = beete.parse_datum(payload.get("datum", bestehend.get("datum", "")))
    if fehler:
        return None, fehler
    notizen = str(payload.get("notizen", bestehend.get("notizen", "")) or "").strip()
    if len(notizen) > beete.NOTIZ_MAX:
        return None, "Die Notiz ist zu lang."
    return {"status": status, "saison": saison, "datum": datum, "notizen": notizen}, None


def beete_suchen(suche: str = "") -> list:
    suche = (suche or "").strip().lower()
    liste = [_api_beet(b) for b in beete.load_beete()["beete"]]
    if suche:
        liste = [
            b for b in liste
            if suche in (b.get("name") or "").lower()
            or suche in (b.get("standort") or "").lower()
            or suche in (b.get("notizen") or "").lower()
            or suche in (b.get("typ_name") or "").lower()
        ]
    return liste


def beet_anlegen(payload: dict) -> tuple[dict | None, str | None, int]:
    felder, fehler = beete.pruefe_beet(payload if isinstance(payload, dict) else {})
    if fehler:
        return None, fehler, 400
    jetzt = datetime.now().isoformat(timespec="seconds")
    with beete_sperre():
        data = beete.load_beete()
        eintrag = {
            "id": str(uuid.uuid4()),
            **felder,
            "erstellt_am": jetzt,
            "geaendert_am": jetzt,
            "bepflanzungen": [],
        }
        data["beete"].append(eintrag)
        beete.save_beete(data)
    return _api_beet(eintrag), None, 201


def beet_lesen(id_: str) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Beet nicht gefunden.", 404
    beet = beete.finde_beet(beete.load_beete(), id_)
    if beet is None:
        return None, "Beet nicht gefunden.", 404
    return _api_beet(beet), None, 200


def beet_aktualisieren(id_: str, payload: dict) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Beet nicht gefunden.", 404
    if not isinstance(payload, dict):
        payload = {}
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return None, "Beet nicht gefunden.", 404
        zusammen = {
            "name": payload.get("name", beet.get("name", "")),
            "typ": payload.get("typ", beet.get("typ", "")),
            "groesse": payload.get("groesse", beet.get("groesse", "")),
            "standort": payload.get("standort", beet.get("standort", "")),
            "notizen": payload.get("notizen", beet.get("notizen", "")),
        }
        felder, fehler = beete.pruefe_beet(zusammen)
        if fehler:
            return None, fehler, 400
        beet.update(felder)
        beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beete.save_beete(data)
        return _api_beet(beet), None, 200


def beet_loeschen(id_: str) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Beet nicht gefunden.", 404
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return None, "Beet nicht gefunden.", 404
        data["beete"] = [b for b in data["beete"] if b.get("id") != id_]
        beete.save_beete(data)
        loesche_foto_ordner(id_)
    return {"ok": True}, None, 200


def bepflanzungen_anlegen(id_: str, payload: dict) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_):
        return None, "Beet nicht gefunden.", 404
    if not isinstance(payload, dict):
        payload = {}
    felder, fehler = _api_pflanzung_felder(payload)
    if fehler:
        return None, fehler, 400
    ids = beete.saatgut_ids_aus(payload)
    if not ids:
        return None, "Bitte mindestens ein Saatgut auswählen.", 400
    karte = _saatgut_karte()
    if any(kennung not in karte for kennung in ids):
        return None, "Mindestens ein gewähltes Saatgut wurde nicht gefunden.", 400
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return None, "Beet nicht gefunden.", 404
        angelegt = []
        for kennung in ids:
            pflanzung = beete.neue_pflanzung(
                karte[kennung], felder["status"], felder["saison"], felder["datum"], felder["notizen"]
            )
            beet.setdefault("bepflanzungen", []).append(pflanzung)
            angelegt.append(pflanzung)
        beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beete.save_beete(data)
        antwort = _api_beet(beet)
    antwort["angelegt"] = [beete.pflanzung_anreichern(p, karte) for p in angelegt]
    return antwort, None, 201


def bepflanzung_aendern(id_: str, pflanzung_id: str, payload: dict) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_) or not ist_uuid(pflanzung_id):
        return None, "Bepflanzung nicht gefunden.", 404
    if not isinstance(payload, dict):
        payload = {}
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return None, "Beet nicht gefunden.", 404
        pflanzung = beete.finde_pflanzung(beet, pflanzung_id)
        if pflanzung is None:
            return None, "Bepflanzung nicht gefunden.", 404
        felder, fehler = _api_pflanzung_felder(payload, pflanzung)
        if fehler:
            return None, fehler, 400
        if felder["status"] != pflanzung.get("status") and "datum" not in payload and not pflanzung.get("datum"):
            felder["datum"] = date.today().isoformat()
        pflanzung.update(felder)
        pflanzung["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beet["geaendert_am"] = pflanzung["geaendert_am"]
        beete.save_beete(data)
        return _api_beet(beet), None, 200


def bepflanzung_loeschen(id_: str, pflanzung_id: str) -> tuple[dict | None, str | None, int]:
    if not ist_uuid(id_) or not ist_uuid(pflanzung_id):
        return None, "Bepflanzung nicht gefunden.", 404
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return None, "Beet nicht gefunden.", 404
        pflanzung = beete.finde_pflanzung(beet, pflanzung_id)
        if pflanzung is None:
            return None, "Bepflanzung nicht gefunden.", 404
        beet["bepflanzungen"] = [p for p in beet.get("bepflanzungen") or [] if p.get("id") != pflanzung_id]
        beet["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        beete.save_beete(data)
    return {"ok": True}, None, 200


def _api_ergebnis(daten, fehler, status):
    if fehler:
        return jsonify({"error": fehler}), status
    return jsonify(daten), status


@app.route("/api/v1")
def api_index():
    return jsonify({
        "name": "Saatverwaltung",
        "hinweis": "Authorization: Bearer <token>",
        "mcp": "/mcp",
        "endpunkte": [
            "GET /api/v1/saatgut",
            "POST /api/v1/saatgut",
            "GET /api/v1/saatgut/<id>",
            "PATCH /api/v1/saatgut/<id>",
            "DELETE /api/v1/saatgut/<id>",
            "POST /api/v1/saatgut/<id>/verbrauch",
            "GET /api/v1/beete",
            "POST /api/v1/beete",
            "GET /api/v1/beete/<id>",
            "PATCH /api/v1/beete/<id>",
            "DELETE /api/v1/beete/<id>",
            "POST /api/v1/beete/<id>/bepflanzungen",
            "PATCH /api/v1/beete/<id>/bepflanzungen/<pflanzung_id>",
            "DELETE /api/v1/beete/<id>/bepflanzungen/<pflanzung_id>",
            "GET /api/v1/beete/<id>/foto",
            "POST /api/v1/beete/<id>/foto",
            "DELETE /api/v1/beete/<id>/foto",
            "GET /api/v1/ki",
            "POST /mcp",
        ],
    })


@app.route("/api/v1/saatgut", methods=["GET", "POST"])
def api_saatgut():
    if request.method == "GET":
        return jsonify({"saatgut": saatgut_suchen(request.args.get("suche", ""))})
    daten, fehler, status = saatgut_eintrag_anlegen(request.get_json(silent=True) or {})
    return _api_ergebnis(daten, fehler, status)


@app.route("/api/v1/saatgut/<id_>", methods=["GET", "PATCH", "DELETE"])
def api_saatgut_eintrag(id_):
    if request.method == "GET":
        return _api_ergebnis(*saatgut_eintrag_lesen(id_))
    if request.method == "DELETE":
        return _api_ergebnis(*saatgut_eintrag_loeschen(id_))
    return _api_ergebnis(*saatgut_eintrag_aktualisieren(id_, request.get_json(silent=True) or {}))


@app.route("/api/v1/saatgut/<id_>/verbrauch", methods=["POST"])
def api_verbrauch(id_):
    return _api_ergebnis(*saatgut_verbrauch_buchen(id_, request.get_json(silent=True) or {}))


@app.route("/api/v1/beete", methods=["GET", "POST"])
def api_beete():
    if request.method == "GET":
        return jsonify({"beete": beete_suchen(request.args.get("suche", ""))})
    return _api_ergebnis(*beet_anlegen(request.get_json(silent=True) or {}))


@app.route("/api/v1/beete/<id_>", methods=["GET", "PATCH", "DELETE"])
def api_beet(id_):
    if request.method == "GET":
        return _api_ergebnis(*beet_lesen(id_))
    if request.method == "DELETE":
        return _api_ergebnis(*beet_loeschen(id_))
    return _api_ergebnis(*beet_aktualisieren(id_, request.get_json(silent=True) or {}))


@app.route("/api/v1/beete/<id_>/foto", methods=["GET", "POST", "DELETE"])
def api_beet_foto(id_):
    if not ist_uuid(id_):
        return jsonify({"error": "Beet nicht gefunden."}), 404
    if request.method == "GET":
        beet = beete.finde_beet(beete.load_beete(), id_)
        if beet is None:
            return jsonify({"error": "Beet nicht gefunden."}), 404
        pfad = _beet_foto_pfad(beet)
        if not pfad:
            return jsonify({"error": "Foto nicht gefunden."}), 404
        return send_file(pfad, mimetype="image/jpeg")
    with beete_sperre():
        data = beete.load_beete()
        beet = beete.finde_beet(data, id_)
        if beet is None:
            return jsonify({"error": "Beet nicht gefunden."}), 404
        if request.method == "DELETE":
            if not beet.get("foto"):
                return jsonify({"error": "Foto nicht gefunden."}), 404
            _beet_foto_entfernen(beet)
            beete.save_beete(data)
            return jsonify({"ok": True})
        try:
            _beet_foto_speichern(beet, request.files.get("foto"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        beete.save_beete(data)
        return jsonify(_api_beet(beet)), 201


@app.route("/api/v1/beete/<id_>/bepflanzungen", methods=["POST"])
def api_pflanzungen_anlegen(id_):
    return _api_ergebnis(*bepflanzungen_anlegen(id_, request.get_json(silent=True) or {}))


@app.route("/api/v1/beete/<id_>/bepflanzungen/<pflanzung_id>", methods=["PATCH", "DELETE"])
def api_pflanzung(id_, pflanzung_id):
    if request.method == "DELETE":
        return _api_ergebnis(*bepflanzung_loeschen(id_, pflanzung_id))
    return _api_ergebnis(*bepflanzung_aendern(id_, pflanzung_id, request.get_json(silent=True) or {}))


@app.route("/api/v1/ki")
def api_ki():
    return jsonify(konto.einstellungen_oeffentlich())


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp_endpunkt():
    return mcp_server.http_anfrage()


def _einladungslink(roh: str) -> str:
    return request.url_root.rstrip("/") + url_for("einladung_seite", token=roh)


@app.route("/fotos/<id_>/<dateiname>")
@login_erforderlich
def foto_ausliefern(id_, dateiname):
    if not ist_uuid(id_):
        abort(404)
    name = os.path.basename(dateiname or "")
    if not name or name != dateiname or name in {".", ".."}:
        abort(404)
    if "/" in dateiname or "\\" in dateiname:
        abort(404)
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS and ext != ".jpg":
        abort(404)
    try:
        ordner = foto_verzeichnis(id_)
    except (ValueError, RuntimeError):
        abort(404)
    pfad = os.path.realpath(os.path.join(ordner, name))
    wurzel = os.path.realpath(ordner)
    if pfad != wurzel and not pfad.startswith(wurzel + os.sep):
        abort(404)
    if not os.path.isfile(pfad):
        abort(404)
    return send_file(pfad)


@app.route("/benutzer", methods=["GET", "POST"])
@admin_erforderlich
def benutzer_verwalten():
    benutzer = aktueller_benutzer()
    mandant_id = aktueller_mandant_id()
    neue_einladung = session.pop("neue_einladung", None)
    if request.method == "POST":
        aktion = request.form.get("aktion", "anlegen")
        with konto_sperre():
            if aktion == "einladen":
                roh, _eintrag, fehler = konto.einladung_anlegen(
                    mandant_id,
                    request.form.get("rolle", "nutzer"),
                    benutzer["id"],
                    request.form.get("tage", konto.EINLADUNG_TAGE),
                    request.form.get("einmalig", "1") == "1",
                )
                if fehler:
                    flash(fehler, "danger")
                else:
                    session["neue_einladung"] = _einladungslink(roh)
                    flash("Einladungslink erzeugt. Bitte jetzt kopieren und teilen.", "success")
            elif aktion == "mitglied_hinzufuegen":
                ziel = konto.finde_nach_name(request.form.get("benutzername", ""))
                if not ziel:
                    flash("Benutzer nicht gefunden.", "danger")
                else:
                    fehler = konto.mitgliedschaft_setzen(
                        ziel["id"], mandant_id, request.form.get("rolle", "nutzer"), True
                    )
                    flash(fehler or "Mitgliedschaft gespeichert.", "danger" if fehler else "success")
            elif konto.ist_system_admin(benutzer):
                ziel_mandant = request.form.get("mandant_id") or mandant_id
                _, fehler = konto.benutzer_anlegen(
                    request.form.get("benutzername", ""),
                    request.form.get("passwort", ""),
                    request.form.get("rolle", "nutzer"),
                    system_admin=request.form.get("system_admin") == "1",
                    mandant_id=ziel_mandant,
                )
                flash(fehler or "Benutzer angelegt.", "danger" if fehler else "success")
            else:
                flash("Neue Konten legt der System-Administrator an oder vergibt einen Einladungslink.", "danger")
        return redirect(url_for("benutzer_verwalten"))

    if konto.ist_system_admin(benutzer):
        liste = konto.lade_benutzer()
    else:
        liste = [
            b for b in konto.lade_benutzer()
            if konto.mitgliedschaft(b, mandant_id)
        ]
    einladungen = [
        e for e in konto.lade_einladungen()
        if e.get("mandant_id") == mandant_id
    ]
    return render_template(
        "benutzer.html",
        benutzer=liste,
        mandanten=konto.lade_mandanten(),
        einladungen=einladungen,
        neue_einladung=neue_einladung,
        mandant_id=mandant_id,
    )


@app.route("/benutzer/<benutzer_id>/aktiv", methods=["POST"])
@admin_erforderlich
def benutzer_aktiv(benutzer_id):
    aktiv = request.form.get("aktiv") == "1"
    benutzer = aktueller_benutzer()
    mandant_id = aktueller_mandant_id()
    with konto_sperre():
        if konto.ist_system_admin(benutzer) and request.form.get("ebene") == "konto":
            fehler = konto.benutzer_aktiv_setzen(benutzer_id, aktiv)
        else:
            ziel = konto.finde_benutzer(benutzer_id)
            mit = konto.mitgliedschaft(ziel, mandant_id) if ziel else None
            if not mit:
                fehler = "Mitgliedschaft nicht gefunden."
            else:
                fehler = konto.mitgliedschaft_setzen(
                    benutzer_id, mandant_id, mit.get("rolle") or "nutzer", aktiv
                )
    flash(fehler or "Benutzer aktualisiert.", "danger" if fehler else "success")
    return redirect(url_for("benutzer_verwalten"))


@app.route("/benutzer/<benutzer_id>/passwort", methods=["POST"])
@system_admin_erforderlich
def benutzer_passwort(benutzer_id):
    with konto_sperre():
        fehler = konto.passwort_setzen(benutzer_id, request.form.get("passwort", ""))
    flash(fehler or "Passwort gesetzt.", "danger" if fehler else "success")
    return redirect(url_for("benutzer_verwalten"))


@app.route("/benutzer/<benutzer_id>/rolle", methods=["POST"])
@admin_erforderlich
def benutzer_rolle(benutzer_id):
    mandant_id = aktueller_mandant_id()
    rolle = request.form.get("rolle", "nutzer")
    with konto_sperre():
        ziel = konto.finde_benutzer(benutzer_id)
        mit = konto.mitgliedschaft(ziel, mandant_id) if ziel else None
        aktiv = True if not mit else mit.get("aktiv", True)
        fehler = konto.mitgliedschaft_setzen(benutzer_id, mandant_id, rolle, aktiv)
        if konto.ist_system_admin(aktueller_benutzer()) and request.form.get("system_admin") is not None:
            sys_fehler = konto.system_admin_setzen(benutzer_id, request.form.get("system_admin") == "1")
            fehler = fehler or sys_fehler
    flash(fehler or "Rolle aktualisiert.", "danger" if fehler else "success")
    return redirect(url_for("benutzer_verwalten"))


@app.route("/benutzer/<benutzer_id>/entfernen", methods=["POST"])
@admin_erforderlich
def benutzer_entfernen(benutzer_id):
    with konto_sperre():
        fehler = konto.mitgliedschaft_entfernen(benutzer_id, aktueller_mandant_id())
    flash(fehler or "Mitgliedschaft entfernt.", "danger" if fehler else "success")
    return redirect(url_for("benutzer_verwalten"))


@app.route("/einladungen/<einladung_id>/widerrufen", methods=["POST"])
@admin_erforderlich
def einladung_widerrufen(einladung_id):
    benutzer = aktueller_benutzer()
    mandant_id = None if konto.ist_system_admin(benutzer) else aktueller_mandant_id()
    with konto_sperre():
        ok = konto.einladung_widerrufen(einladung_id, mandant_id)
    flash("Einladung widerrufen." if ok else "Einladung nicht gefunden.", "success" if ok else "danger")
    return redirect(url_for("benutzer_verwalten"))


@app.route("/einladung/<token>", methods=["GET", "POST"])
def einladung_seite(token):
    eintrag = konto.einladung_nach_token(token)
    fehler = konto.einladung_fehler(eintrag)
    mandant = konto.finde_mandant(eintrag["mandant_id"]) if eintrag else None
    if request.method == "POST":
        if fehler:
            return render_template("einladung.html", fehler=fehler, einladung=eintrag, mandant=mandant, token=token)
        aktion = request.form.get("aktion", "registrieren")
        with konto_sperre():
            eintrag = konto.einladung_nach_token(token)
            fehler = konto.einladung_fehler(eintrag)
            if fehler:
                return render_template("einladung.html", fehler=fehler, einladung=eintrag, mandant=mandant, token=token)
            if aktion == "annehmen":
                benutzer = aktueller_benutzer()
                if not benutzer:
                    return redirect(url_for("anmelden", next=request.path))
                vorhandene = konto.mitgliedschaft_setzen(
                    benutzer["id"], eintrag["mandant_id"], eintrag.get("rolle") or "nutzer", True
                )
                if vorhandene:
                    flash(vorhandene, "danger")
                    return redirect(url_for("bestand"))
                konto.einladung_verbrauchen(eintrag["id"], benutzer["id"])
                session["mandant_id"] = eintrag["mandant_id"]
                flash("Einladung angenommen.", "success")
                return redirect(url_for("bestand"))
            if aktueller_benutzer():
                flash("Du bist schon angemeldet. Bitte die Einladung annehmen.", "danger")
                return redirect(url_for("einladung_seite", token=token))
            neu, anlege_fehler = konto.benutzer_anlegen(
                request.form.get("benutzername", ""),
                request.form.get("passwort", ""),
                eintrag.get("rolle") or "nutzer",
                system_admin=False,
                mandant_id=eintrag["mandant_id"],
            )
            if anlege_fehler:
                flash(anlege_fehler, "danger")
                return render_template("einladung.html", fehler=None, einladung=eintrag, mandant=mandant, token=token)
            konto.einladung_verbrauchen(eintrag["id"], neu["id"])
        session["benutzer_id"] = neu["id"]
        session["mandant_id"] = eintrag["mandant_id"]
        flash("Konto angelegt und Mandant beigetreten.", "success")
        return redirect(url_for("bestand"))
    return render_template(
        "einladung.html",
        fehler=fehler,
        einladung=eintrag,
        mandant=mandant,
        token=token,
    )


@app.route("/mandanten", methods=["GET", "POST"])
@system_admin_erforderlich
def mandanten_verwalten():
    if request.method == "POST":
        with konto_sperre():
            _, fehler = konto.mandant_anlegen(request.form.get("name", ""))
        flash(fehler or "Mandant angelegt.", "danger" if fehler else "success")
        return redirect(url_for("mandanten_verwalten"))
    return render_template("mandanten.html", mandanten=konto.lade_mandanten())


@app.route("/mandanten/<mandant_id>/name", methods=["POST"])
@system_admin_erforderlich
def mandant_name(mandant_id):
    with konto_sperre():
        fehler = konto.mandant_umbenennen(mandant_id, request.form.get("name", ""))
    flash(fehler or "Mandant umbenannt.", "danger" if fehler else "success")
    return redirect(url_for("mandanten_verwalten"))


@app.route("/mandanten/<mandant_id>/aktiv", methods=["POST"])
@system_admin_erforderlich
def mandant_aktiv(mandant_id):
    with konto_sperre():
        fehler = konto.mandant_aktiv_setzen(mandant_id, request.form.get("aktiv") == "1")
    flash(fehler or "Mandant aktualisiert.", "danger" if fehler else "success")
    return redirect(url_for("mandanten_verwalten"))


@app.route("/konto", methods=["GET", "POST"])
@login_erforderlich
def konto_seite():
    benutzer = aktueller_benutzer()
    if request.method == "POST":
        aktuell = request.form.get("aktuell", "")
        neu = request.form.get("neu", "")
        if not konto.anmelden(benutzer["benutzername"], aktuell):
            flash("Das aktuelle Passwort stimmt nicht.", "danger")
        else:
            with konto_sperre():
                fehler = konto.passwort_setzen(benutzer["id"], neu)
            flash(fehler or "Passwort geändert.", "danger" if fehler else "success")
        return redirect(url_for("konto_seite"))
    return render_template("konto.html")


@app.route("/token", methods=["GET", "POST"])
@login_erforderlich
def token_verwalten():
    benutzer = aktueller_benutzer()
    neuer_token = session.pop("neuer_token", None)
    mandant_id = aktueller_mandant_id()
    if request.method == "POST":
        ziel_mandant = request.form.get("mandant_id") or mandant_id
        with konto_sperre():
            roh, fehler = konto.token_anlegen(benutzer["id"], request.form.get("name", ""), ziel_mandant)
        if fehler:
            flash(fehler, "danger")
            return redirect(url_for("token_verwalten"))
        session["neuer_token"] = roh
        return redirect(url_for("token_verwalten"))
    tokens = [t for t in konto.lade_tokens() if t.get("mandant_id") == mandant_id]
    if not konto.ist_mandanten_admin(benutzer, mandant_id):
        tokens = [t for t in tokens if t.get("benutzer_id") == benutzer["id"]]
    namen = {b["id"]: b["benutzername"] for b in konto.lade_benutzer()}
    mandanten_namen = {m["id"]: m["name"] for m in konto.lade_mandanten()}
    return render_template(
        "token.html",
        tokens=tokens,
        namen=namen,
        neuer_token=neuer_token,
        mandanten=konto.mandanten_fuer_benutzer(benutzer),
        mandanten_namen=mandanten_namen,
        mandant_id=mandant_id,
        mcp_url=request.url_root.rstrip("/") + "/mcp",
    )


@app.route("/token/<token_id>/widerrufen", methods=["POST"])
@login_erforderlich
def token_widerrufen(token_id):
    with konto_sperre():
        ok = konto.token_widerrufen(token_id, aktueller_benutzer(), aktueller_mandant_id())
    flash("Token widerrufen." if ok else "Token nicht gefunden.", "success" if ok else "danger")
    return redirect(url_for("token_verwalten"))


@app.route("/einstellungen", methods=["GET", "POST"])
@admin_erforderlich
def einstellungen():
    if request.method == "POST":
        anbieter = request.form.get("anbieter", "anthropic")
        if anbieter not in konto.ANBIETER:
            flash("Unbekannter Anbieter.", "danger")
            return redirect(url_for("einstellungen"))
        with konto_sperre():
            data = konto.lade_einstellungen()
            data["anbieter"] = anbieter
            for kennung in konto.ANBIETER:
                modell = request.form.get(f"modell_{kennung}", "").strip()
                if modell:
                    data["modelle"][kennung] = modell
                if request.form.get(f"loeschen_{kennung}") == "1":
                    data.get("schluessel", {}).pop(kennung, None)
                    continue
                wert = request.form.get(f"schluessel_{kennung}", "").strip()
                if wert:
                    data["schluessel"][kennung] = konto._fernet().encrypt(wert.encode("utf-8")).decode("ascii")
            konto.speichere_einstellungen(data)
        flash("Einstellungen gespeichert.", "success")
        return redirect(url_for("einstellungen"))
    return render_template(
        "einstellungen.html",
        einstellungen=konto.einstellungen_oeffentlich(),
        anbieter=konto.ANBIETER,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8765, debug=False)
