"""Benutzer, Mandanten, Einladungen, API-Token und verschlüsselte KI-Zugänge."""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import uuid
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

BENUTZER_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")
MANDANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
ROLLEN = ("admin", "nutzer")
EINLADUNG_TAGE = 7
STANDARD_MANDANT_ID = "standard"
STANDARD_MANDANT_NAME = "Mein Garten"
ANBIETER = {
    "anthropic": {
        "name": "Claude",
        "env": "ANTHROPIC_API_KEY",
        "modell": "claude-haiku-4-5-20251001",
    },
    "openai": {
        "name": "OpenAI",
        "env": "OPENAI_API_KEY",
        "modell": "gpt-4o-mini",
    },
    "openrouter": {
        "name": "OpenRouter",
        "env": "OPENROUTER_API_KEY",
        "modell": "openai/gpt-4o-mini",
    },
}


def _app():
    import app as saat

    return saat


def _pfad(name: str) -> str:
    return os.path.join(_app().DATA_DIR, name)


def _lesen_pfad(pfad: str, fallback):
    if not os.path.exists(pfad):
        return fallback
    with open(pfad, "r", encoding="utf-8") as f:
        return json.load(f)


def _schreiben_pfad(pfad: str, data) -> None:
    verzeichnis = os.path.dirname(pfad)
    os.makedirs(verzeichnis, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=verzeichnis, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, pfad)
        os.chmod(pfad, 0o600)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _lesen(name: str, fallback):
    return _lesen_pfad(_pfad(name), fallback)


def _schreiben(name: str, data) -> None:
    os.makedirs(_app().DATA_DIR, exist_ok=True)
    _schreiben_pfad(_pfad(name), data)


def _jetzt() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ist_mandant_id(wert: str) -> bool:
    return bool(wert and MANDANT_ID_RE.fullmatch(wert))


def lade_mandanten() -> list:
    data = _lesen("mandanten.json", {"mandanten": []})
    return data.get("mandanten", []) if isinstance(data, dict) else []


def speichere_mandanten(mandanten: list) -> None:
    _schreiben("mandanten.json", {"mandanten": mandanten})


def finde_mandant(mandant_id: str) -> dict | None:
    return next((m for m in lade_mandanten() if m.get("id") == mandant_id), None)


def aktive_mandanten() -> list:
    return [m for m in lade_mandanten() if m.get("aktiv")]


def mandant_verzeichnis(mandant_id: str) -> str:
    if not ist_mandant_id(mandant_id):
        raise ValueError("Ungültige Mandantenkennung.")
    saat = _app()
    wurzel = os.path.realpath(os.path.join(saat.DATA_DIR, "mandanten"))
    pfad = os.path.realpath(os.path.join(wurzel, mandant_id))
    if pfad != wurzel and not pfad.startswith(wurzel + os.sep):
        raise ValueError("Ungültiger Mandantenpfad.")
    return pfad


def mandant_anlegen(name: str, mandant_id: str | None = None) -> tuple[dict | None, str | None]:
    name = (name or "").strip()
    if not name:
        return None, "Bitte einen Namen für den Mandanten angeben."
    if len(name) > 80:
        return None, "Der Mandantenname ist zu lang."
    if mandant_id:
        mandant_id = mandant_id.strip().lower()
        if not ist_mandant_id(mandant_id):
            return None, "Die Mandantenkennung ist ungültig."
        if finde_mandant(mandant_id):
            return None, "Diese Mandantenkennung ist schon vergeben."
    else:
        mandant_id = str(uuid.uuid4())
    eintrag = {
        "id": mandant_id,
        "name": name,
        "erstellt_am": _jetzt(),
        "aktiv": True,
    }
    liste = lade_mandanten()
    liste.append(eintrag)
    speichere_mandanten(liste)
    os.makedirs(mandant_verzeichnis(mandant_id), exist_ok=True)
    os.makedirs(os.path.join(mandant_verzeichnis(mandant_id), "fotos"), exist_ok=True)
    os.makedirs(os.path.join(mandant_verzeichnis(mandant_id), "sicherungen"), exist_ok=True)
    return eintrag, None


def mandant_umbenennen(mandant_id: str, name: str) -> str | None:
    name = (name or "").strip()
    if not name:
        return "Bitte einen Namen für den Mandanten angeben."
    if len(name) > 80:
        return "Der Mandantenname ist zu lang."
    liste = lade_mandanten()
    eintrag = next((m for m in liste if m.get("id") == mandant_id), None)
    if eintrag is None:
        return "Mandant nicht gefunden."
    eintrag["name"] = name
    speichere_mandanten(liste)
    return None


def mandant_aktiv_setzen(mandant_id: str, aktiv: bool) -> str | None:
    liste = lade_mandanten()
    eintrag = next((m for m in liste if m.get("id") == mandant_id), None)
    if eintrag is None:
        return "Mandant nicht gefunden."
    if not aktiv:
        andere = [m for m in liste if m.get("aktiv") and m.get("id") != mandant_id]
        if not andere:
            return "Der letzte aktive Mandant kann nicht deaktiviert werden."
    eintrag["aktiv"] = bool(aktiv)
    speichere_mandanten(liste)
    return None


def lade_benutzer() -> list:
    data = _lesen("benutzer.json", {"benutzer": []})
    return data.get("benutzer", []) if isinstance(data, dict) else []


def speichere_benutzer(benutzer: list) -> None:
    _schreiben("benutzer.json", {"benutzer": benutzer})


def hat_benutzer() -> bool:
    return any(b.get("aktiv") for b in lade_benutzer())


def finde_benutzer(benutzer_id: str) -> dict | None:
    return next((b for b in lade_benutzer() if b.get("id") == benutzer_id), None)


def finde_nach_name(name: str) -> dict | None:
    gesucht = name.strip().lower()
    return next((b for b in lade_benutzer() if b.get("benutzername", "").lower() == gesucht), None)


def ist_system_admin(benutzer: dict | None) -> bool:
    return bool(benutzer and benutzer.get("aktiv") and benutzer.get("system_admin"))


def aktive_system_admins(benutzer: list | None = None) -> list:
    liste = lade_benutzer() if benutzer is None else benutzer
    return [b for b in liste if b.get("system_admin") and b.get("aktiv")]


def mitgliedschaft(benutzer: dict | None, mandant_id: str) -> dict | None:
    if not benutzer:
        return None
    return next(
        (
            m
            for m in benutzer.get("mitgliedschaften") or []
            if m.get("mandant_id") == mandant_id
        ),
        None,
    )


def aktive_mitgliedschaft(benutzer: dict | None, mandant_id: str) -> dict | None:
    eintrag = mitgliedschaft(benutzer, mandant_id)
    if not eintrag or not eintrag.get("aktiv", True):
        return None
    mandant = finde_mandant(mandant_id)
    if not mandant or not mandant.get("aktiv"):
        return None
    return eintrag


def rolle_im_mandanten(benutzer: dict | None, mandant_id: str) -> str | None:
    if ist_system_admin(benutzer):
        mandant = finde_mandant(mandant_id)
        if mandant and mandant.get("aktiv"):
            return "admin"
    eintrag = aktive_mitgliedschaft(benutzer, mandant_id)
    if not eintrag:
        return None
    rolle = eintrag.get("rolle")
    return rolle if rolle in ROLLEN else "nutzer"


def ist_mandanten_admin(benutzer: dict | None, mandant_id: str) -> bool:
    return rolle_im_mandanten(benutzer, mandant_id) == "admin"


def darf_mandant_nutzen(benutzer: dict | None, mandant_id: str) -> bool:
    return rolle_im_mandanten(benutzer, mandant_id) is not None


def mandanten_fuer_benutzer(benutzer: dict | None) -> list:
    if not benutzer or not benutzer.get("aktiv"):
        return []
    if ist_system_admin(benutzer):
        return aktive_mandanten()
    erlaubt = []
    for mandant in aktive_mandanten():
        if aktive_mitgliedschaft(benutzer, mandant["id"]):
            erlaubt.append(mandant)
    return erlaubt


def erste_mandant_id(benutzer: dict | None) -> str | None:
    mandanten = mandanten_fuer_benutzer(benutzer)
    return mandanten[0]["id"] if mandanten else None


def aktive_admins(benutzer: list | None = None) -> list:
    """Abwärtskompatibel: aktive System-Administratoren."""
    return aktive_system_admins(benutzer)


def pruefe_passwort(passwort: str) -> str | None:
    if len(passwort) < 8:
        return "Das Passwort muss mindestens 8 Zeichen haben."
    return None


def _mitgliedschaft_eintrag(mandant_id: str, rolle: str, aktiv: bool = True) -> dict:
    return {
        "mandant_id": mandant_id,
        "rolle": rolle if rolle in ROLLEN else "nutzer",
        "aktiv": bool(aktiv),
    }


def benutzer_anlegen(
    name: str,
    passwort: str,
    rolle: str = "nutzer",
    *,
    system_admin: bool | None = None,
    mandant_id: str | None = None,
) -> tuple[dict | None, str | None]:
    name = name.strip()
    if not BENUTZER_RE.fullmatch(name):
        return None, "Der Benutzername darf 3 bis 40 Zeichen haben: Buchstaben, Zahlen, Punkt, Unterstrich, Bindestrich."
    fehler = pruefe_passwort(passwort)
    if fehler:
        return None, fehler
    if rolle not in ROLLEN:
        return None, "Unbekannte Rolle."
    if finde_nach_name(name):
        return None, "Dieser Benutzername ist schon vergeben."
    if system_admin is None:
        system_admin = rolle == "admin" and not mandant_id and not lade_mandanten()
        if rolle == "admin" and mandant_id:
            system_admin = False
        elif rolle == "admin" and not mandant_id:
            # Alte Aufrufe ohne Mandant: erster Admin wird System-Admin.
            system_admin = not any(b.get("system_admin") for b in lade_benutzer())
    if mandant_id is None:
        mandanten = aktive_mandanten() or lade_mandanten()
        if len(mandanten) == 1:
            mandant_id = mandanten[0]["id"]
    mitgliedschaften = []
    if mandant_id:
        if not finde_mandant(mandant_id):
            return None, "Mandant nicht gefunden."
        tenant_rolle = "admin" if rolle == "admin" or system_admin else "nutzer"
        mitgliedschaften.append(_mitgliedschaft_eintrag(mandant_id, tenant_rolle))
    eintrag = {
        "id": str(uuid.uuid4()),
        "benutzername": name,
        "passwort_hash": generate_password_hash(passwort),
        "system_admin": bool(system_admin),
        "aktiv": True,
        "erstellt_am": _jetzt(),
        "mitgliedschaften": mitgliedschaften,
    }
    liste = lade_benutzer()
    liste.append(eintrag)
    speichere_benutzer(liste)
    return eintrag, None


def passwort_setzen(benutzer_id: str, passwort: str) -> str | None:
    fehler = pruefe_passwort(passwort)
    if fehler:
        return fehler
    liste = lade_benutzer()
    eintrag = next((b for b in liste if b.get("id") == benutzer_id), None)
    if eintrag is None:
        return "Benutzer nicht gefunden."
    eintrag["passwort_hash"] = generate_password_hash(passwort)
    speichere_benutzer(liste)
    return None


def anmelden(name: str, passwort: str) -> dict | None:
    eintrag = finde_nach_name(name)
    if not eintrag or not eintrag.get("aktiv"):
        return None
    if not check_password_hash(eintrag.get("passwort_hash", ""), passwort):
        return None
    return eintrag


def mitgliedschaft_setzen(benutzer_id: str, mandant_id: str, rolle: str, aktiv: bool = True) -> str | None:
    if rolle not in ROLLEN:
        return "Unbekannte Rolle."
    if not finde_mandant(mandant_id):
        return "Mandant nicht gefunden."
    liste = lade_benutzer()
    eintrag = next((b for b in liste if b.get("id") == benutzer_id), None)
    if eintrag is None:
        return "Benutzer nicht gefunden."
    mitgliedschaften = list(eintrag.get("mitgliedschaften") or [])
    vorhanden = next((m for m in mitgliedschaften if m.get("mandant_id") == mandant_id), None)
    if vorhanden:
        if (
            vorhanden.get("rolle") == "admin"
            and vorhanden.get("aktiv", True)
            and (rolle != "admin" or not aktiv)
            and _letzte_mandanten_admins(mandant_id, liste) <= 1
        ):
            return "Der letzte Administrator dieses Mandanten kann nicht entfernt werden."
        vorhanden["rolle"] = rolle
        vorhanden["aktiv"] = bool(aktiv)
    else:
        mitgliedschaften.append(_mitgliedschaft_eintrag(mandant_id, rolle, aktiv))
    eintrag["mitgliedschaften"] = mitgliedschaften
    speichere_benutzer(liste)
    return None


def mitgliedschaft_entfernen(benutzer_id: str, mandant_id: str) -> str | None:
    liste = lade_benutzer()
    eintrag = next((b for b in liste if b.get("id") == benutzer_id), None)
    if eintrag is None:
        return "Benutzer nicht gefunden."
    vorhanden = mitgliedschaft(eintrag, mandant_id)
    if not vorhanden:
        return "Mitgliedschaft nicht gefunden."
    if (
        vorhanden.get("rolle") == "admin"
        and vorhanden.get("aktiv", True)
        and _letzte_mandanten_admins(mandant_id, liste) <= 1
    ):
        return "Der letzte Administrator dieses Mandanten kann nicht entfernt werden."
    eintrag["mitgliedschaften"] = [
        m for m in eintrag.get("mitgliedschaften") or [] if m.get("mandant_id") != mandant_id
    ]
    speichere_benutzer(liste)
    return None


def _letzte_mandanten_admins(mandant_id: str, benutzer: list | None = None) -> int:
    liste = lade_benutzer() if benutzer is None else benutzer
    anzahl = 0
    for eintrag in liste:
        if not eintrag.get("aktiv"):
            continue
        mit = mitgliedschaft(eintrag, mandant_id)
        if mit and mit.get("aktiv", True) and mit.get("rolle") == "admin":
            anzahl += 1
    return anzahl


def benutzer_aktiv_setzen(benutzer_id: str, aktiv: bool) -> str | None:
    liste = lade_benutzer()
    eintrag = next((b for b in liste if b.get("id") == benutzer_id), None)
    if eintrag is None:
        return "Benutzer nicht gefunden."
    if not aktiv and eintrag.get("system_admin") and len(aktive_system_admins(liste)) <= 1:
        return "Der letzte System-Administrator kann nicht deaktiviert werden."
    eintrag["aktiv"] = bool(aktiv)
    speichere_benutzer(liste)
    return None


def system_admin_setzen(benutzer_id: str, system_admin: bool) -> str | None:
    liste = lade_benutzer()
    eintrag = next((b for b in liste if b.get("id") == benutzer_id), None)
    if eintrag is None:
        return "Benutzer nicht gefunden."
    if (
        not system_admin
        and eintrag.get("system_admin")
        and eintrag.get("aktiv")
        and len(aktive_system_admins(liste)) <= 1
    ):
        return "Der letzte System-Administrator kann nicht herabgestuft werden."
    eintrag["system_admin"] = bool(system_admin)
    speichere_benutzer(liste)
    return None


def lade_einladungen() -> list:
    data = _lesen("einladungen.json", {"einladungen": []})
    return data.get("einladungen", []) if isinstance(data, dict) else []


def speichere_einladungen(einladungen: list) -> None:
    _schreiben("einladungen.json", {"einladungen": einladungen})


def einladung_hash(roh: str) -> str:
    return hashlib.sha256(roh.encode("utf-8")).hexdigest()


def einladung_anlegen(
    mandant_id: str,
    rolle: str,
    erstellt_von: str,
    tage: int = EINLADUNG_TAGE,
    einmalig: bool = True,
) -> tuple[str | None, dict | None, str | None]:
    if not finde_mandant(mandant_id):
        return None, None, "Mandant nicht gefunden."
    if rolle not in ROLLEN:
        return None, None, "Unbekannte Rolle."
    try:
        tage = int(tage)
    except (TypeError, ValueError):
        return None, None, "Die Gültigkeit muss eine Zahl in Tagen sein."
    if tage < 1 or tage > 90:
        return None, None, "Die Gültigkeit muss zwischen 1 und 90 Tagen liegen."
    roh = "einladung_" + secrets.token_urlsafe(32)
    jetzt = datetime.now()
    eintrag = {
        "id": str(uuid.uuid4()),
        "mandant_id": mandant_id,
        "rolle": rolle,
        "hash": einladung_hash(roh),
        "anfang": roh[:16],
        "erstellt_von": erstellt_von,
        "erstellt_am": jetzt.isoformat(timespec="seconds"),
        "laeuft_ab_am": (jetzt + timedelta(days=tage)).isoformat(timespec="seconds"),
        "einmalig": bool(einmalig),
        "verwendet": False,
        "verwendet_am": None,
        "verwendet_von": None,
        "widerrufen": False,
    }
    liste = lade_einladungen()
    liste.append(eintrag)
    speichere_einladungen(liste)
    return roh, eintrag, None


def einladung_nach_token(roh: str) -> dict | None:
    if not roh or not roh.startswith("einladung_"):
        return None
    gesucht = einladung_hash(roh)
    return next((e for e in lade_einladungen() if e.get("hash") == gesucht), None)


def einladung_fehler(eintrag: dict | None) -> str | None:
    if eintrag is None:
        return "Dieser Einladungslink ist ungültig."
    if eintrag.get("widerrufen"):
        return "Dieser Einladungslink wurde widerrufen."
    if eintrag.get("einmalig") and eintrag.get("verwendet"):
        return "Dieser Einladungslink wurde schon verwendet."
    try:
        ablauf = datetime.fromisoformat(str(eintrag.get("laeuft_ab_am")))
    except ValueError:
        return "Dieser Einladungslink ist ungültig."
    if ablauf <= datetime.now():
        return "Dieser Einladungslink ist abgelaufen."
    mandant = finde_mandant(eintrag.get("mandant_id", ""))
    if not mandant:
        return "Der Mandant zu dieser Einladung wurde nicht gefunden."
    if not mandant.get("aktiv"):
        return "Dieser Mandant ist deaktiviert."
    return None


def einladung_widerrufen(einladung_id: str, mandant_id: str | None = None) -> bool:
    liste = lade_einladungen()
    eintrag = next((e for e in liste if e.get("id") == einladung_id), None)
    if eintrag is None or eintrag.get("widerrufen"):
        return False
    if mandant_id and eintrag.get("mandant_id") != mandant_id:
        return False
    eintrag["widerrufen"] = True
    eintrag["widerrufen_am"] = _jetzt()
    speichere_einladungen(liste)
    return True


def einladung_verbrauchen(einladung_id: str, benutzer_id: str) -> None:
    liste = lade_einladungen()
    eintrag = next((e for e in liste if e.get("id") == einladung_id), None)
    if eintrag is None:
        return
    eintrag["verwendet"] = True
    eintrag["verwendet_am"] = _jetzt()
    eintrag["verwendet_von"] = benutzer_id
    speichere_einladungen(liste)


def lade_tokens() -> list:
    data = _lesen("tokens.json", {"tokens": []})
    return data.get("tokens", []) if isinstance(data, dict) else []


def speichere_tokens(tokens: list) -> None:
    _schreiben("tokens.json", {"tokens": tokens})


def token_hash(roh: str) -> str:
    return hashlib.sha256(roh.encode("utf-8")).hexdigest()


def token_anlegen(benutzer_id: str, name: str, mandant_id: str | None = None) -> tuple[str | None, str | None]:
    name = name.strip()
    if not name:
        return None, "Bitte einen Namen für den Token angeben."
    if len(name) > 60:
        return None, "Der Token-Name ist zu lang."
    benutzer = finde_benutzer(benutzer_id)
    if not benutzer:
        return None, "Benutzer nicht gefunden."
    if not mandant_id:
        mandant_id = erste_mandant_id(benutzer)
    if not mandant_id or not darf_mandant_nutzen(benutzer, mandant_id):
        return None, "Bitte einen gültigen Mandanten für den Token wählen."
    roh = "saat_" + secrets.token_urlsafe(32)
    eintrag = {
        "id": str(uuid.uuid4()),
        "benutzer_id": benutzer_id,
        "mandant_id": mandant_id,
        "name": name,
        "hash": token_hash(roh),
        "anfang": roh[:12],
        "erstellt_am": _jetzt(),
        "zuletzt_am": None,
        "widerrufen": False,
    }
    tokens = lade_tokens()
    tokens.append(eintrag)
    speichere_tokens(tokens)
    return roh, None


def token_widerrufen(token_id: str, benutzer: dict, mandant_id: str | None = None) -> bool:
    tokens = lade_tokens()
    eintrag = next((t for t in tokens if t.get("id") == token_id), None)
    if eintrag is None or eintrag.get("widerrufen"):
        return False
    if mandant_id and eintrag.get("mandant_id") != mandant_id:
        return False
    ist_admin = ist_system_admin(benutzer) or (
        mandant_id and ist_mandanten_admin(benutzer, mandant_id)
    )
    if not ist_admin and eintrag.get("benutzer_id") != benutzer.get("id"):
        return False
    eintrag["widerrufen"] = True
    eintrag["widerrufen_am"] = _jetzt()
    speichere_tokens(tokens)
    return True


def token_und_benutzer(roh: str) -> tuple[dict | None, dict | None]:
    if not roh or not roh.startswith("saat_"):
        return None, None
    gesucht = token_hash(roh)
    tokens = lade_tokens()
    eintrag = next((t for t in tokens if t.get("hash") == gesucht and not t.get("widerrufen")), None)
    if eintrag is None:
        return None, None
    benutzer = finde_benutzer(eintrag.get("benutzer_id", ""))
    if not benutzer or not benutzer.get("aktiv"):
        return None, None
    mandant_id = eintrag.get("mandant_id")
    if not mandant_id or not darf_mandant_nutzen(benutzer, mandant_id):
        return None, None
    eintrag["zuletzt_am"] = _jetzt()
    speichere_tokens(tokens)
    return benutzer, eintrag


def benutzer_fuer_token(roh: str) -> dict | None:
    benutzer, _token = token_und_benutzer(roh)
    return benutzer


def _fernet() -> Fernet:
    saat = _app()
    schluessel = base64.urlsafe_b64encode(hashlib.sha256(saat.app.secret_key.encode("utf-8")).digest())
    return Fernet(schluessel)


def _aktueller_mandant_id(mandant_id: str | None = None) -> str:
    if mandant_id:
        if not ist_mandant_id(mandant_id):
            raise ValueError("Ungültige Mandantenkennung.")
        return mandant_id
    saat = _app()
    aktuell = saat.aktueller_mandant_id()
    if not aktuell:
        raise RuntimeError("Kein aktiver Mandant.")
    return aktuell


def einstellungen_pfad(mandant_id: str | None = None) -> str:
    return os.path.join(mandant_verzeichnis(_aktueller_mandant_id(mandant_id)), "einstellungen.json")


def lade_einstellungen(mandant_id: str | None = None) -> dict:
    data = _lesen_pfad(einstellungen_pfad(mandant_id), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("anbieter", "anthropic")
    data.setdefault("modelle", {})
    data.setdefault("schluessel", {})
    if data["anbieter"] not in ANBIETER:
        data["anbieter"] = "anthropic"
    return data


def speichere_einstellungen(data: dict, mandant_id: str | None = None) -> None:
    _schreiben_pfad(einstellungen_pfad(mandant_id), data)


def schluessel_setzen(anbieter: str, wert: str, mandant_id: str | None = None) -> None:
    data = lade_einstellungen(mandant_id)
    data["schluessel"][anbieter] = _fernet().encrypt(wert.encode("utf-8")).decode("ascii")
    speichere_einstellungen(data, mandant_id)


def schluessel_loeschen(anbieter: str, mandant_id: str | None = None) -> None:
    data = lade_einstellungen(mandant_id)
    data.get("schluessel", {}).pop(anbieter, None)
    speichere_einstellungen(data, mandant_id)


def schluessel_lesen(anbieter: str, mandant_id: str | None = None) -> str:
    data = lade_einstellungen(mandant_id)
    gespeichert = data.get("schluessel", {}).get(anbieter)
    if gespeichert:
        try:
            return _fernet().decrypt(gespeichert.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""
    env_name = ANBIETER[anbieter]["env"]
    env_key = os.environ.get(env_name, "").strip()
    if env_key:
        return env_key
    if anbieter == "anthropic":
        key_file = os.path.join(_app().BASE_DIR, ".env", "claude-key.txt")
        try:
            with open(key_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""
    return ""


def modell_lesen(anbieter: str, mandant_id: str | None = None) -> str:
    data = lade_einstellungen(mandant_id)
    modell = str(data.get("modelle", {}).get(anbieter, "")).strip()
    return modell or ANBIETER[anbieter]["modell"]


def ki_zugang(mandant_id: str | None = None) -> dict:
    """Aktiver Anbieter für die App. MCP nutzt dieselben Mandanten-Token wie die API."""
    data = lade_einstellungen(mandant_id)
    anbieter = data.get("anbieter", "anthropic")
    return {
        "anbieter": anbieter,
        "modell": modell_lesen(anbieter, mandant_id),
        "schluessel": schluessel_lesen(anbieter, mandant_id),
        "schluessel_hinterlegt": bool(schluessel_lesen(anbieter, mandant_id)),
    }


def einstellungen_oeffentlich(mandant_id: str | None = None) -> dict:
    data = lade_einstellungen(mandant_id)
    anbieter = []
    for kennung, info in ANBIETER.items():
        anbieter.append({
            "id": kennung,
            "name": info["name"],
            "modell": modell_lesen(kennung, mandant_id),
            "schluessel_hinterlegt": bool(data.get("schluessel", {}).get(kennung)) or bool(os.environ.get(info["env"], "").strip()),
        })
    return {"aktiv": data.get("anbieter", "anthropic"), "anbieter": anbieter}
