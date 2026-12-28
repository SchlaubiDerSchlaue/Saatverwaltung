"""Beete und Bepflanzungen je Mandant."""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime

TYPEN = (
    ("beet", "Normales Beet"),
    ("hochbeet", "Hochbeet"),
    ("gewaechshaus", "Gewächshaus"),
    ("kuebel", "Kübel"),
)
TYP_IDS = tuple(t[0] for t in TYPEN)
TYP_NAMEN = dict(TYPEN)

STATUS = (
    ("geplant", "Geplant"),
    ("ausgesaet", "Ausgesät"),
    ("ausgepflanzt", "Ausgepflanzt"),
    ("abgeerntet", "Abgeerntet"),
)
STATUS_IDS = tuple(s[0] for s in STATUS)
STATUS_NAMEN = dict(STATUS)

NAME_MAX = 80
TEXT_MAX = 80
NOTIZ_MAX = 1000
SAISON_MIN = 1990
SAISON_MAX = 2100


def _app():
    import app as saat

    return saat


def beete_datei(mandant_id: str | None = None) -> str:
    saat = _app()
    return os.path.join(saat.mandant_daten_dir(mandant_id), "beete.json")


def beete_lock_datei(mandant_id: str | None = None) -> str:
    saat = _app()
    return os.path.join(saat.mandant_daten_dir(mandant_id), "beete.lock")


def aktuelle_saison() -> int:
    return date.today().year


def leere_daten() -> dict:
    return {"beete": []}


def load_beete(mandant_id: str | None = None) -> dict:
    saat = _app()
    pfad = beete_datei(mandant_id)
    if not os.path.exists(pfad):
        data = leere_daten()
        save_beete(data, mandant_id)
        return data
    with open(pfad, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = leere_daten()
    data.setdefault("beete", [])
    if not isinstance(data["beete"], list):
        data["beete"] = []
    for beet in data["beete"]:
        if not isinstance(beet, dict):
            continue
        beet.setdefault("groesse", "")
        beet.setdefault("standort", "")
        beet.setdefault("notizen", "")
        beet.setdefault("foto", None)
        beet.setdefault("bepflanzungen", [])
        if not isinstance(beet["bepflanzungen"], list):
            beet["bepflanzungen"] = []
        for pflanzung in beet["bepflanzungen"]:
            if not isinstance(pflanzung, dict):
                continue
            pflanzung.setdefault("saatgut_name", "")
            pflanzung.setdefault("saatgut_sorte", "")
            pflanzung.setdefault("status", "geplant")
            pflanzung.setdefault("saison", aktuelle_saison())
            pflanzung.setdefault("datum", "")
            pflanzung.setdefault("notizen", "")
    return data


def save_beete(data: dict, mandant_id: str | None = None) -> None:
    _app()._json_atomar_schreiben(beete_datei(mandant_id), data)


def finde_beet(data: dict, id_: str) -> dict | None:
    return next((b for b in data.get("beete", []) if b.get("id") == id_), None)


def finde_pflanzung(beet: dict, pflanzung_id: str) -> dict | None:
    return next((p for p in beet.get("bepflanzungen", []) if p.get("id") == pflanzung_id), None)


def _text(wert, maximum: int) -> str:
    text = "" if wert is None else str(wert).strip()
    return text[:maximum] if len(text) > maximum else text


def pruefe_beet(form) -> tuple[dict | None, str | None]:
    name = _text(form.get("name"), NAME_MAX)
    typ = str(form.get("typ") or "").strip()
    if not name:
        return None, "Bitte einen Namen für das Beet angeben."
    if len(str(form.get("name") or "").strip()) > NAME_MAX:
        return None, "Der Beetname ist zu lang."
    if typ not in TYP_IDS:
        return None, "Bitte eine Beetart wählen: normales Beet, Hochbeet, Gewächshaus oder Kübel."
    groesse = str(form.get("groesse") or "").strip()
    standort = str(form.get("standort") or "").strip()
    notizen = str(form.get("notizen") or "").strip()
    if len(groesse) > TEXT_MAX:
        return None, "Die Größenangabe ist zu lang."
    if len(standort) > TEXT_MAX:
        return None, "Die Standortangabe ist zu lang."
    if len(notizen) > NOTIZ_MAX:
        return None, "Die Notiz ist zu lang."
    return {
        "name": name,
        "typ": typ,
        "groesse": groesse,
        "standort": standort,
        "notizen": notizen,
    }, None


def parse_saison(wert, standard: int | None = None) -> tuple[int | None, str | None]:
    if wert is None or str(wert).strip() == "":
        return (standard if standard is not None else aktuelle_saison()), None
    try:
        saison = int(str(wert).strip())
    except (TypeError, ValueError):
        return None, "Die Saison muss ein Jahr sein, zum Beispiel 2026."
    if saison < SAISON_MIN or saison > SAISON_MAX:
        return None, "Die Saison muss zwischen 1990 und 2100 liegen."
    return saison, None


def parse_datum(wert) -> tuple[str, str | None]:
    roh = "" if wert is None else str(wert).strip()
    if not roh:
        return "", None
    try:
        datetime.strptime(roh, "%Y-%m-%d")
    except ValueError:
        return "", "Das Datum bitte im Format JJJJ-MM-TT angeben."
    return roh, None


def pruefe_status(wert, standard: str = "geplant") -> tuple[str | None, str | None]:
    status = str(wert or standard).strip() or standard
    if status not in STATUS_IDS:
        return None, "Bitte einen Status wählen: geplant, ausgesät, ausgepflanzt oder abgeerntet."
    return status, None


def saatgut_ids_aus(form) -> list[str]:
    if hasattr(form, "getlist"):
        werte = form.getlist("saatgut_ids") or form.getlist("saatgut_id")
        if not werte and form.get("saatgut_ids"):
            werte = [form.get("saatgut_ids")]
    else:
        roh = form.get("saatgut_ids", form.get("saatgut_id"))
        if roh is None:
            werte = []
        elif isinstance(roh, (list, tuple)):
            werte = list(roh)
        else:
            werte = [roh]
    ids = []
    gesehen = set()
    for wert in werte:
        kennung = str(wert or "").strip()
        if not kennung or kennung in gesehen:
            continue
        gesehen.add(kennung)
        ids.append(kennung)
    return ids


def saatgut_karte(saatgut_liste: list) -> dict:
    return {e.get("id"): e for e in saatgut_liste if e.get("id")}


def pflanzung_anreichern(pflanzung: dict, saatgut_nach_id: dict) -> dict:
    saat = saatgut_nach_id.get(pflanzung.get("saatgut_id"))
    name = (saat.get("name") if saat else None) or pflanzung.get("saatgut_name") or "Unbekanntes Saatgut"
    sorte = (saat.get("sorte") if saat else None)
    if sorte is None:
        sorte = pflanzung.get("saatgut_sorte") or ""
    return {
        **pflanzung,
        "anzeige_name": name,
        "anzeige_sorte": sorte or "",
        "saatgut_vorhanden": bool(saat),
        "status_name": STATUS_NAMEN.get(pflanzung.get("status"), pflanzung.get("status") or ""),
    }


def beet_anreichern(beet: dict, saatgut_nach_id: dict | None = None) -> dict:
    saatgut_nach_id = saatgut_nach_id or {}
    pflanzungen = [pflanzung_anreichern(p, saatgut_nach_id) for p in beet.get("bepflanzungen", [])]
    return {
        **beet,
        "typ_name": TYP_NAMEN.get(beet.get("typ"), beet.get("typ") or ""),
        "bepflanzungen": pflanzungen,
    }


def pflanzungen_nach_saison(pflanzungen: list, saison: int) -> list:
    return [p for p in pflanzungen if int(p.get("saison") or 0) == saison]


def saison_jahre(pflanzungen: list, aktuelle: int, ausgewaehlt: int) -> list[int]:
    jahre = {aktuelle, ausgewaehlt}
    for pflanzung in pflanzungen:
        try:
            jahre.add(int(pflanzung.get("saison") or 0))
        except (TypeError, ValueError):
            continue
    return sorted((jahr for jahr in jahre if jahr), reverse=True)


def vorherige_saison_mit_pflanzung(pflanzungen: list, saison: int) -> int | None:
    jahre = []
    for pflanzung in pflanzungen:
        try:
            jahr = int(pflanzung.get("saison") or 0)
        except (TypeError, ValueError):
            continue
        if jahr and jahr < saison:
            jahre.append(jahr)
    return max(jahre) if jahre else None


def historie_gruppen(pflanzungen: list, aktuelle: int) -> list[tuple[int, list]]:
    gruppen: dict[int, list] = {}
    for pflanzung in pflanzungen:
        try:
            jahr = int(pflanzung.get("saison") or 0)
        except (TypeError, ValueError):
            continue
        if jahr == aktuelle:
            continue
        gruppen.setdefault(jahr, []).append(pflanzung)
    return sorted(gruppen.items(), key=lambda eintrag: eintrag[0], reverse=True)


def neue_pflanzung(
    saat: dict,
    status: str,
    saison: int,
    datum: str = "",
    notizen: str = "",
) -> dict:
    jetzt = datetime.now().isoformat(timespec="seconds")
    return {
        "id": str(uuid.uuid4()),
        "saatgut_id": saat.get("id"),
        "saatgut_name": saat.get("name") or "",
        "saatgut_sorte": saat.get("sorte") or "",
        "status": status,
        "saison": saison,
        "datum": datum,
        "notizen": notizen,
        "erstellt_am": jetzt,
        "geaendert_am": jetzt,
    }


def beete_fuer_saatgut(beete_liste: list, saatgut_id: str, saatgut_nach_id: dict | None = None) -> list:
    saatgut_nach_id = saatgut_nach_id or {}
    treffer = []
    for beet in beete_liste:
        passende = [
            pflanzung_anreichern(p, saatgut_nach_id)
            for p in beet.get("bepflanzungen", [])
            if p.get("saatgut_id") == saatgut_id
        ]
        if not passende:
            continue
        passende.sort(key=lambda p: (int(p.get("saison") or 0), p.get("datum") or ""), reverse=True)
        treffer.append({
            "id": beet.get("id"),
            "name": beet.get("name"),
            "typ": beet.get("typ"),
            "typ_name": TYP_NAMEN.get(beet.get("typ"), beet.get("typ") or ""),
            "pflanzungen": passende,
        })
    treffer.sort(key=lambda b: (b.get("name") or "").lower())
    return treffer


def pruefe_import_daten(roh) -> dict:
    if not isinstance(roh, dict) or not isinstance(roh.get("beete"), list):
        raise ValueError("Die Beet-Sicherung hat ein unbekanntes Format.")
    saat = _app()
    for beet in roh["beete"]:
        if not isinstance(beet, dict) or not saat.ist_uuid(str(beet.get("id", ""))):
            raise ValueError("Die Beet-Sicherung enthält eine ungültige Kennung.")
        if beet.get("typ") not in TYP_IDS:
            raise ValueError("Die Beet-Sicherung enthält eine unbekannte Beetart.")
        pflanzungen = beet.get("bepflanzungen", [])
        if pflanzungen is None:
            beet["bepflanzungen"] = []
            continue
        if not isinstance(pflanzungen, list):
            raise ValueError("Die Beet-Sicherung hat ein unbekanntes Format.")
        for pflanzung in pflanzungen:
            if not isinstance(pflanzung, dict) or not saat.ist_uuid(str(pflanzung.get("id", ""))):
                raise ValueError("Die Beet-Sicherung enthält eine ungültige Bepflanzung.")
    return roh
