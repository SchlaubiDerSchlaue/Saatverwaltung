"""MCP Streamable HTTP für die Saatverwaltung.

Stateless JSON-RPC über POST /mcp, damit Gunicorn mit Sync-Workern auskommt.
Kein SSE, keine Session-IDs. Auth und Mandantenbindung kommen aus der Flask-App.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

from flask import Response, jsonify, request

PROTOKOLL_VERSIONEN = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
STANDARD_VERSION = PROTOKOLL_VERSIONEN[0]
FALLBACK_VERSION = "2025-03-26"
SERVER_NAME = "saatverwaltung"
SERVER_VERSION = "1.0.0"

JSONRPC_PARSE = -32700
JSONRPC_INVALID = -32600
JSONRPC_METHOD = -32601
JSONRPC_PARAMS = -32602
JSONRPC_INTERNAL = -32603


def _app():
    import app as saat

    return saat


def origin_pruefen():
    """Ungültigen Origin mit 403 ablehnen. Fehlender Origin ist für MCP-Clients üblich."""
    origin = (request.headers.get("Origin") or "").strip()
    if not origin:
        return None
    if _origin_erlaubt(origin):
        return None
    return _http_jsonrpc_fehler(None, JSONRPC_INVALID, "Ungültiger Origin.", 403)


def _origin_erlaubt(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    req_host = (request.host or "").split(":")[0].lower()
    return host == req_host


def http_anfrage():
    if request.method == "GET":
        return Response(status=405, headers={"Allow": "POST"})
    if request.method == "DELETE":
        return Response(status=405, headers={"Allow": "POST"})
    if request.method != "POST":
        return Response(status=405, headers={"Allow": "POST"})
    return _post_jsonrpc()


def _post_jsonrpc():
    version_fehler = _protokoll_header_pruefen()
    if version_fehler:
        return version_fehler

    roh = request.get_data(cache=False, as_text=True)
    if not roh or not roh.strip():
        return _http_jsonrpc_fehler(None, JSONRPC_PARSE, "JSON-RPC-Nachricht fehlt.", 400)
    try:
        nachricht = json.loads(roh)
    except json.JSONDecodeError:
        return _http_jsonrpc_fehler(None, JSONRPC_PARSE, "Ungültiges JSON.", 400)

    if isinstance(nachricht, list):
        return _http_jsonrpc_fehler(None, JSONRPC_INVALID, "JSON-RPC-Batches werden nicht unterstützt.", 400)
    if not isinstance(nachricht, dict):
        return _http_jsonrpc_fehler(None, JSONRPC_INVALID, "Ungültige JSON-RPC-Nachricht.", 400)
    if nachricht.get("jsonrpc") != "2.0":
        return _http_jsonrpc_fehler(nachricht.get("id"), JSONRPC_INVALID, "jsonrpc muss \"2.0\" sein.", 400)

    hat_methode = isinstance(nachricht.get("method"), str) and nachricht.get("method")
    hat_id = "id" in nachricht
    ist_antwort = "result" in nachricht or "error" in nachricht

    if ist_antwort and not hat_methode:
        return Response(status=202)
    if hat_methode and not hat_id:
        return _notification(nachricht)
    if hat_methode and hat_id:
        return _request(nachricht)
    return _http_jsonrpc_fehler(nachricht.get("id"), JSONRPC_INVALID, "Ungültige JSON-RPC-Nachricht.", 400)


def _protokoll_header_pruefen():
    if request.method != "POST":
        return None
    # initialize trägt die Version im JSON-RPC-Körper.
    version = (request.headers.get("MCP-Protocol-Version") or "").strip()
    if not version:
        return None
    if version not in PROTOKOLL_VERSIONEN:
        return _http_jsonrpc_fehler(None, JSONRPC_INVALID, "Nicht unterstützte MCP-Protokollversion.", 400)
    return None


def _notification(nachricht: dict):
    methode = nachricht.get("method")
    if methode in {
        "notifications/initialized",
        "notifications/cancelled",
        "notifications/progress",
        "notifications/roots/list_changed",
    }:
        return Response(status=202)
    # Unbekannte Notifications trotzdem annehmen, damit Clients nicht hängen.
    if str(methode).startswith("notifications/"):
        return Response(status=202)
    return _http_jsonrpc_fehler(None, JSONRPC_METHOD, f"Unbekannte Notification: {methode}", 400)


def _request(nachricht: dict):
    req_id = nachricht.get("id")
    if req_id is None or isinstance(req_id, (dict, list, bool)):
        return _http_jsonrpc_fehler(None, JSONRPC_INVALID, "JSON-RPC-id fehlt oder ist ungültig.", 400)
    methode = nachricht.get("method")
    params = nachricht.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_PARAMS, "message": "params muss ein Objekt sein."})

    try:
        if methode == "initialize":
            return _jsonrpc_antwort(req_id, result=_initialize(params), extra_headers=_initialize_header(params))
        if methode == "ping":
            return _jsonrpc_antwort(req_id, result={})
        if methode == "tools/list":
            return _jsonrpc_antwort(req_id, result={"tools": _werkzeuge_oeffentlich()})
        if methode == "tools/call":
            return _tools_call(req_id, params)
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_METHOD, "message": f"Methode nicht gefunden: {methode}"})
    except Exception:
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_INTERNAL, "message": "Interner Serverfehler."})


def _initialize(params: dict) -> dict:
    angefragt = str(params.get("protocolVersion") or "").strip()
    version = angefragt if angefragt in PROTOKOLL_VERSIONEN else STANDARD_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {
            "tools": {"listChanged": False},
        },
        "serverInfo": {
            "name": SERVER_NAME,
            "title": "Saatverwaltung",
            "version": SERVER_VERSION,
        },
        "instructions": (
            "Werkzeuge für den Saatgutbestand und die Beete des Mandanten, "
            "der zum API-Token gehört. Es gibt keine Lösch-Werkzeuge."
        ),
    }


def _initialize_header(params: dict) -> dict:
    angefragt = str(params.get("protocolVersion") or "").strip()
    version = angefragt if angefragt in PROTOKOLL_VERSIONEN else STANDARD_VERSION
    return {"MCP-Protocol-Version": version}


def _tools_call(req_id, params: dict):
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_PARAMS, "message": "Werkzeugname fehlt."})
    argumente = params.get("arguments")
    if argumente is None:
        argumente = {}
    if not isinstance(argumente, dict):
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_PARAMS, "message": "arguments muss ein Objekt sein."})
    werkzeug = WERKZEUGE.get(name)
    if werkzeug is None:
        return _jsonrpc_antwort(req_id, fehler={"code": JSONRPC_PARAMS, "message": f"Unbekanntes Werkzeug: {name}"})
    try:
        daten = werkzeug["handler"](argumente)
        return _jsonrpc_antwort(req_id, result=_tool_ok(daten))
    except WerkzeugFehler as exc:
        return _jsonrpc_antwort(req_id, result=_tool_fehler(exc.nachricht))
    except Exception:
        return _jsonrpc_antwort(req_id, result=_tool_fehler("Das Werkzeug ist fehlgeschlagen."))


class WerkzeugFehler(Exception):
    def __init__(self, nachricht: str):
        super().__init__(nachricht)
        self.nachricht = nachricht


def _pflicht(argumente: dict, *namen: str) -> None:
    fehlend = [name for name in namen if argumente.get(name) in (None, "")]
    if fehlend:
        raise WerkzeugFehler("Pflichtfelder fehlen: " + ", ".join(fehlend) + ".")


def _als_api(daten, fehler, status):
    if fehler:
        raise WerkzeugFehler(fehler)
    return daten


def _saatgut_auflisten(argumente: dict):
    saat = _app()
    suche = str(argumente.get("suche") or "")
    return {"saatgut": saat.saatgut_suchen(suche)}


def _saatgut_holen(argumente: dict):
    _pflicht(argumente, "id")
    saat = _app()
    return _als_api(*saat.saatgut_eintrag_lesen(str(argumente.get("id"))))


def _saatgut_anlegen(argumente: dict):
    _pflicht(argumente, "name", "menge", "einheit")
    saat = _app()
    return _als_api(*saat.saatgut_eintrag_anlegen(argumente))


def _saatgut_aktualisieren(argumente: dict):
    _pflicht(argumente, "id")
    saat = _app()
    payload = {k: v for k, v in argumente.items() if k != "id"}
    return _als_api(*saat.saatgut_eintrag_aktualisieren(str(argumente.get("id")), payload))


def _saatgut_verbrauch(argumente: dict):
    _pflicht(argumente, "id", "menge", "datum")
    saat = _app()
    payload = {
        "menge": argumente.get("menge"),
        "datum": argumente.get("datum"),
        "zweck": argumente.get("zweck", ""),
    }
    return _als_api(*saat.saatgut_verbrauch_buchen(str(argumente.get("id")), payload))


def _saison_filtern(beet: dict, saison) -> dict:
    if saison in (None, ""):
        return beet
    saat = _app()
    jahr, fehler = saat.beete.parse_saison(saison)
    if fehler:
        raise WerkzeugFehler(fehler)
    gefiltert = dict(beet)
    gefiltert["bepflanzungen"] = saat.beete.pflanzungen_nach_saison(beet.get("bepflanzungen") or [], jahr)
    gefiltert["saison"] = jahr
    return gefiltert


def _beete_auflisten(argumente: dict):
    saat = _app()
    suche = str(argumente.get("suche") or "")
    liste = [_saison_filtern(b, argumente.get("saison")) for b in saat.beete_suchen(suche)]
    antwort = {"beete": liste}
    if argumente.get("saison") not in (None, ""):
        jahr, fehler = saat.beete.parse_saison(argumente.get("saison"))
        if fehler:
            raise WerkzeugFehler(fehler)
        antwort["saison"] = jahr
    return antwort


def _beet_holen(argumente: dict):
    _pflicht(argumente, "id")
    saat = _app()
    beet = _als_api(*saat.beet_lesen(str(argumente.get("id"))))
    return _saison_filtern(beet, argumente.get("saison"))


def _bepflanzung_anlegen(argumente: dict):
    _pflicht(argumente, "beet_id", "saison")
    saatgut_id = argumente.get("saatgut_id")
    saatgut_ids = argumente.get("saatgut_ids")
    if not saatgut_id and not saatgut_ids:
        raise WerkzeugFehler("Pflichtfelder fehlen: saatgut_id.")
    payload = {
        "status": argumente.get("status", "geplant"),
        "saison": argumente.get("saison"),
        "datum": argumente.get("datum", ""),
        "notizen": argumente.get("notizen", ""),
    }
    if saatgut_ids:
        payload["saatgut_ids"] = saatgut_ids
    else:
        payload["saatgut_id"] = saatgut_id
    saat = _app()
    return _als_api(*saat.bepflanzungen_anlegen(str(argumente.get("beet_id")), payload))


def _bepflanzung_status(argumente: dict):
    _pflicht(argumente, "beet_id", "pflanzung_id", "status")
    saat = _app()
    payload = {"status": argumente.get("status")}
    if "datum" in argumente:
        payload["datum"] = argumente.get("datum")
    if "notizen" in argumente:
        payload["notizen"] = argumente.get("notizen")
    if "saison" in argumente:
        payload["saison"] = argumente.get("saison")
    return _als_api(*saat.bepflanzung_aendern(
        str(argumente.get("beet_id")),
        str(argumente.get("pflanzung_id")),
        payload,
    ))


EINHEITEN_SCHEMA = {"type": "string", "enum": ["g", "Stück", "ml", "Pkg"]}
STATUS_SCHEMA = {
    "type": "string",
    "enum": ["geplant", "ausgesaet", "ausgepflanzt", "abgeerntet"],
    "description": "Status der Bepflanzung: geplant, ausgesät, ausgepflanzt oder abgeerntet.",
}

WERKZEUGE = {
    "saatgut_auflisten": {
        "title": "Saatgut auflisten",
        "description": "Listet den Saatgutbestand des Mandanten. Optional nach Text in Name, Sorte, Herkunft oder Notizen filtern.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "suche": {
                    "type": "string",
                    "description": "Suchtext für Name, Sorte, Herkunft oder Notizen.",
                },
            },
            "additionalProperties": False,
        },
        "handler": _saatgut_auflisten,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    "saatgut_holen": {
        "title": "Saatgut holen",
        "description": "Liefert einen Saatgut-Eintrag anhand seiner Kennung, inklusive Restmenge.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Kennung des Saatguts."},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "handler": _saatgut_holen,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    "saatgut_anlegen": {
        "title": "Saatgut anlegen",
        "description": "Legt neues Saatgut an. Name, Menge und Einheit sind Pflicht. Einheiten: g, Stück, ml, Pkg.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Name des Saatguts."},
                "menge": {"type": ["number", "string"], "description": "Ausgangsmenge, größer als 0."},
                "einheit": EINHEITEN_SCHEMA,
                "sorte": {"type": "string"},
                "herkunft": {"type": "string"},
                "ablaufdatum": {
                    "type": "string",
                    "description": "Ablaufmonat im Format JJJJ-MM.",
                },
                "notizen": {"type": "string"},
            },
            "required": ["name", "menge", "einheit"],
            "additionalProperties": False,
        },
        "handler": _saatgut_anlegen,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    "saatgut_aktualisieren": {
        "title": "Saatgut aktualisieren",
        "description": "Aktualisiert Stammdaten eines Saatgut-Eintrags. Weggelassene Felder bleiben unverändert.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Kennung des Saatguts."},
                "name": {"type": "string"},
                "menge": {"type": ["number", "string"]},
                "einheit": EINHEITEN_SCHEMA,
                "sorte": {"type": "string"},
                "herkunft": {"type": "string"},
                "ablaufdatum": {"type": "string", "description": "Ablaufmonat im Format JJJJ-MM."},
                "notizen": {"type": "string"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "handler": _saatgut_aktualisieren,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    "saatgut_verbrauch": {
        "title": "Verbrauch buchen",
        "description": "Bucht einen Verbrauch für ein Saatgut. Menge und Datum (JJJJ-MM-TT) sind Pflicht.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Kennung des Saatguts."},
                "menge": {"type": ["number", "string"], "description": "Verbrauchte Menge, größer als 0."},
                "datum": {"type": "string", "description": "Datum im Format JJJJ-MM-TT."},
                "zweck": {"type": "string", "description": "Optionaler Zweck, zum Beispiel Aussaat."},
            },
            "required": ["id", "menge", "datum"],
            "additionalProperties": False,
        },
        "handler": _saatgut_verbrauch,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    "beete_auflisten": {
        "title": "Beete auflisten",
        "description": "Listet Beete mit Bepflanzungen. Optional nach Text und Saison (Jahr) filtern.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "suche": {"type": "string", "description": "Suchtext für Name, Standort, Notizen oder Beetart."},
                "saison": {
                    "type": ["integer", "string"],
                    "description": "Saisonjahr. Wenn gesetzt, nur Bepflanzungen dieser Saison.",
                },
            },
            "additionalProperties": False,
        },
        "handler": _beete_auflisten,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    "beet_holen": {
        "title": "Beet holen",
        "description": "Liefert ein Beet mit seinen Bepflanzungen. Optional auf eine Saison eingrenzen.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Kennung des Beets."},
                "saison": {
                    "type": ["integer", "string"],
                    "description": "Saisonjahr. Wenn gesetzt, nur Bepflanzungen dieser Saison.",
                },
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "handler": _beet_holen,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    "bepflanzung_anlegen": {
        "title": "Bepflanzung anlegen",
        "description": (
            "Trägt Saatgut aus dem Bestand in ein Beet ein. "
            "Das Anlegen verringert den Bestand nicht. "
            "Status: geplant, ausgesaet, ausgepflanzt oder abgeerntet."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "beet_id": {"type": "string", "description": "Kennung des Beets."},
                "saatgut_id": {"type": "string", "description": "Kennung eines Saatguts aus dem Bestand."},
                "saatgut_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Mehrere Saatgut-Kennungen auf einmal.",
                },
                "saison": {"type": ["integer", "string"], "description": "Saisonjahr, zum Beispiel 2026."},
                "status": STATUS_SCHEMA,
                "datum": {"type": "string", "description": "Optionales Datum im Format JJJJ-MM-TT."},
                "notizen": {"type": "string"},
            },
            "required": ["beet_id", "saison"],
            "additionalProperties": False,
        },
        "handler": _bepflanzung_anlegen,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    "bepflanzung_status": {
        "title": "Bepflanzungsstatus setzen",
        "description": "Setzt den Status einer Bepflanzung: geplant, ausgesaet, ausgepflanzt oder abgeerntet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "beet_id": {"type": "string", "description": "Kennung des Beets."},
                "pflanzung_id": {"type": "string", "description": "Kennung der Bepflanzung."},
                "status": STATUS_SCHEMA,
                "datum": {"type": "string", "description": "Optionales Datum im Format JJJJ-MM-TT."},
                "notizen": {"type": "string"},
                "saison": {"type": ["integer", "string"]},
            },
            "required": ["beet_id", "pflanzung_id", "status"],
            "additionalProperties": False,
        },
        "handler": _bepflanzung_status,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
}


def _werkzeuge_oeffentlich() -> list:
    liste = []
    for name, werkzeug in WERKZEUGE.items():
        liste.append({
            "name": name,
            "title": werkzeug["title"],
            "description": werkzeug["description"],
            "inputSchema": werkzeug["inputSchema"],
            "annotations": werkzeug.get("annotations") or {},
        })
    return liste


def _tool_ok(daten) -> dict:
    text = json.dumps(daten, ensure_ascii=False, indent=2)
    ergebnis = {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }
    if isinstance(daten, dict):
        ergebnis["structuredContent"] = daten
    return ergebnis


def _tool_fehler(nachricht: str) -> dict:
    return {
        "content": [{"type": "text", "text": nachricht}],
        "isError": True,
    }


def _jsonrpc_antwort(req_id, result=None, fehler=None, extra_headers=None):
    koerper = {"jsonrpc": "2.0", "id": req_id}
    if fehler is not None:
        koerper["error"] = fehler
    else:
        koerper["result"] = result if result is not None else {}
    antwort = jsonify(koerper)
    antwort.headers["Content-Type"] = "application/json"
    version = request.headers.get("MCP-Protocol-Version") or STANDARD_VERSION
    antwort.headers["MCP-Protocol-Version"] = version if version in PROTOKOLL_VERSIONEN else STANDARD_VERSION
    if extra_headers:
        for name, wert in extra_headers.items():
            antwort.headers[name] = wert
    return antwort


def _http_jsonrpc_fehler(req_id, code: int, message: str, status: int):
    koerper = {"jsonrpc": "2.0", "error": {"code": code, "message": message}}
    if req_id is not None:
        koerper["id"] = req_id
    antwort = jsonify(koerper)
    antwort.status_code = status
    return antwort
