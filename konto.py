"""Benutzer, API-Token und verschlüsselte KI-Zugänge."""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import uuid
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

BENUTZER_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")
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


def _lesen(name: str, fallback):
    pfad = _pfad(name)
    if not os.path.exists(pfad):
        return fallback
    with open(pfad, "r", encoding="utf-8") as f:
        return json.load(f)


def _schreiben(name: str, data) -> None:
    saat = _app()
    os.makedirs(saat.DATA_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=saat.DATA_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, _pfad(name))
        os.chmod(_pfad(name), 0o600)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _jetzt() -> str:
    return datetime.now().isoformat(timespec="seconds")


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


def aktive_admins(benutzer: list | None = None) -> list:
    liste = lade_benutzer() if benutzer is None else benutzer
    return [b for b in liste if b.get("rolle") == "admin" and b.get("aktiv")]


def pruefe_passwort(passwort: str) -> str | None:
    if len(passwort) < 8:
        return "Das Passwort muss mindestens 8 Zeichen haben."
    return None


def benutzer_anlegen(name: str, passwort: str, rolle: str) -> tuple[dict | None, str | None]:
    name = name.strip()
    if not BENUTZER_RE.fullmatch(name):
        return None, "Der Benutzername darf 3 bis 40 Zeichen haben: Buchstaben, Zahlen, Punkt, Unterstrich, Bindestrich."
    fehler = pruefe_passwort(passwort)
    if fehler:
        return None, fehler
    if rolle not in ("admin", "nutzer"):
        return None, "Unbekannte Rolle."
    if finde_nach_name(name):
        return None, "Dieser Benutzername ist schon vergeben."
    eintrag = {
        "id": str(uuid.uuid4()),
        "benutzername": name,
        "passwort_hash": generate_password_hash(passwort),
        "rolle": rolle,
        "aktiv": True,
        "erstellt_am": _jetzt(),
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


def lade_tokens() -> list:
    data = _lesen("tokens.json", {"tokens": []})
    return data.get("tokens", []) if isinstance(data, dict) else []


def speichere_tokens(tokens: list) -> None:
    _schreiben("tokens.json", {"tokens": tokens})


def token_hash(roh: str) -> str:
    return hashlib.sha256(roh.encode("utf-8")).hexdigest()


def token_anlegen(benutzer_id: str, name: str) -> tuple[str | None, str | None]:
    name = name.strip()
    if not name:
        return None, "Bitte einen Namen für den Token angeben."
    if len(name) > 60:
        return None, "Der Token-Name ist zu lang."
    roh = "saat_" + secrets.token_urlsafe(32)
    eintrag = {
        "id": str(uuid.uuid4()),
        "benutzer_id": benutzer_id,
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


def token_widerrufen(token_id: str, benutzer: dict) -> bool:
    tokens = lade_tokens()
    eintrag = next((t for t in tokens if t.get("id") == token_id), None)
    if eintrag is None or eintrag.get("widerrufen"):
        return False
    if benutzer.get("rolle") != "admin" and eintrag.get("benutzer_id") != benutzer.get("id"):
        return False
    eintrag["widerrufen"] = True
    eintrag["widerrufen_am"] = _jetzt()
    speichere_tokens(tokens)
    return True


def benutzer_fuer_token(roh: str) -> dict | None:
    if not roh or not roh.startswith("saat_"):
        return None
    gesucht = token_hash(roh)
    tokens = lade_tokens()
    eintrag = next((t for t in tokens if t.get("hash") == gesucht and not t.get("widerrufen")), None)
    if eintrag is None:
        return None
    benutzer = finde_benutzer(eintrag.get("benutzer_id", ""))
    if not benutzer or not benutzer.get("aktiv"):
        return None
    eintrag["zuletzt_am"] = _jetzt()
    speichere_tokens(tokens)
    return benutzer


def _fernet() -> Fernet:
    saat = _app()
    schluessel = base64.urlsafe_b64encode(hashlib.sha256(saat.app.secret_key.encode("utf-8")).digest())
    return Fernet(schluessel)


def lade_einstellungen() -> dict:
    data = _lesen("einstellungen.json", {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("anbieter", "anthropic")
    data.setdefault("modelle", {})
    data.setdefault("schluessel", {})
    if data["anbieter"] not in ANBIETER:
        data["anbieter"] = "anthropic"
    return data


def speichere_einstellungen(data: dict) -> None:
    _schreiben("einstellungen.json", data)


def schluessel_setzen(anbieter: str, wert: str) -> None:
    data = lade_einstellungen()
    data["schluessel"][anbieter] = _fernet().encrypt(wert.encode("utf-8")).decode("ascii")
    speichere_einstellungen(data)


def schluessel_loeschen(anbieter: str) -> None:
    data = lade_einstellungen()
    data.get("schluessel", {}).pop(anbieter, None)
    speichere_einstellungen(data)


def schluessel_lesen(anbieter: str) -> str:
    data = lade_einstellungen()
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


def modell_lesen(anbieter: str) -> str:
    data = lade_einstellungen()
    modell = str(data.get("modelle", {}).get(anbieter, "")).strip()
    return modell or ANBIETER[anbieter]["modell"]


def ki_zugang() -> dict:
    """Aktiver Anbieter für die App und für eine spätere MCP-Anbindung."""
    data = lade_einstellungen()
    anbieter = data.get("anbieter", "anthropic")
    return {
        "anbieter": anbieter,
        "modell": modell_lesen(anbieter),
        "schluessel": schluessel_lesen(anbieter),
        "schluessel_hinterlegt": bool(schluessel_lesen(anbieter)),
    }


def einstellungen_oeffentlich() -> dict:
    data = lade_einstellungen()
    anbieter = []
    for kennung, info in ANBIETER.items():
        anbieter.append({
            "id": kennung,
            "name": info["name"],
            "modell": modell_lesen(kennung),
            "schluessel_hinterlegt": bool(data.get("schluessel", {}).get(kennung)) or bool(os.environ.get(info["env"], "").strip()),
        })
    return {"aktiv": data.get("anbieter", "anthropic"), "anbieter": anbieter}
