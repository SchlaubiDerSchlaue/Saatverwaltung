import json
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as saat


WERKZEUGE = {
    "saatgut_auflisten",
    "saatgut_holen",
    "saatgut_anlegen",
    "saatgut_aktualisieren",
    "saatgut_verbrauch",
    "beete_auflisten",
    "beet_holen",
    "bepflanzung_anlegen",
    "bepflanzung_status",
}


@pytest.fixture()
def umgebung(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    fotos = tmp_path / "fotos"
    data_dir.mkdir()
    fotos.mkdir()
    monkeypatch.setattr(saat, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(saat, "SECRET_FILE", str(data_dir / ".secret"))
    monkeypatch.setattr(saat, "LEGACY_DATA_FILE", str(data_dir / "saatgut.json"))
    monkeypatch.setattr(saat, "LEGACY_DRAFT_FILE", str(data_dir / "entwuerfe.json"))
    monkeypatch.setattr(saat, "LEGACY_SETTINGS_FILE", str(data_dir / "einstellungen.json"))
    monkeypatch.setattr(saat, "LEGACY_BACKUP_DIR", str(data_dir / "sicherungen"))
    monkeypatch.setattr(saat, "LEGACY_FOTOS_DIR", str(fotos))
    monkeypatch.setattr(saat, "KONTO_LOCK_FILE", str(data_dir / "konto.lock"))
    monkeypatch.setattr(saat, "MIGRATION_LOCK_FILE", str(data_dir / "migration.lock"))
    saat.app.config["TESTING"] = True
    saat.konto.mandant_anlegen("Mein Garten", "standard")
    saat.konto.benutzer_anlegen("admin", "geheim123", "admin", system_admin=True, mandant_id="standard")
    return data_dir


def csrf(client, pfad="/bestand"):
    client.get(pfad)
    with client.session_transaction() as sess:
        return sess["csrf_token"]


def anmelden(client, name="admin", passwort="geheim123"):
    client.get("/anmelden")
    with client.session_transaction() as sess:
        token = sess["csrf_token"]
    return client.post("/anmelden", data={
        "csrf_token": token,
        "benutzername": name,
        "passwort": passwort,
    })


def client_fuer(name="admin", passwort="geheim123"):
    client = saat.app.test_client()
    anmelden(client, name, passwort)
    return client


def token_kopf(client, name="MCP"):
    client.post("/token", data={"csrf_token": csrf(client, "/token"), "name": name})
    seite = client.get("/token").get_data(as_text=True)
    roh = seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    return {"Authorization": f"Bearer {roh}", "Accept": "application/json, text/event-stream"}


def mcp(client, kopf, methode, params=None, req_id=1, extra_headers=None):
    nutzlast = {"jsonrpc": "2.0", "id": req_id, "method": methode}
    if params is not None:
        nutzlast["params"] = params
    headers = dict(kopf)
    if extra_headers:
        headers.update(extra_headers)
    return client.post("/mcp", json=nutzlast, headers=headers)


def mcp_notify(client, kopf, methode="notifications/initialized"):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": methode},
        headers=kopf,
    )


def tool(client, kopf, name, arguments=None, req_id=10):
    antwort = mcp(client, kopf, "tools/call", {"name": name, "arguments": arguments or {}}, req_id=req_id)
    assert antwort.status_code == 200, antwort.get_data(as_text=True)
    koerper = antwort.get_json()
    assert "error" not in koerper, koerper
    return koerper["result"]


def tool_daten(ergebnis):
    assert ergebnis.get("isError") is False, ergebnis
    if "structuredContent" in ergebnis:
        return ergebnis["structuredContent"]
    return json.loads(ergebnis["content"][0]["text"])


def test_mcp_ohne_token_401(umgebung):
    client = saat.app.test_client()
    antwort = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert antwort.status_code == 401
    assert "WWW-Authenticate" in antwort.headers
    assert "Bearer" in antwort.headers["WWW-Authenticate"]
    ungueltig = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Authorization": "Bearer saat_ungueltig"},
    )
    assert ungueltig.status_code == 401
    assert "Bearer" in ungueltig.headers.get("WWW-Authenticate", "")


def test_mcp_ohne_csrf_mit_token(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    antwort = mcp(client, kopf, "ping")
    assert antwort.status_code == 200
    assert antwort.get_json()["result"] == {}


def test_initialize_und_tools_list(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    init = mcp(client, kopf, "initialize", {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1.0"},
    })
    assert init.status_code == 200
    assert init.headers.get("Content-Type", "").startswith("application/json")
    ergebnis = init.get_json()["result"]
    assert ergebnis["protocolVersion"] == "2025-06-18"
    assert "tools" in ergebnis["capabilities"]
    assert ergebnis["serverInfo"]["name"] == "saatverwaltung"

    bereit = mcp_notify(client, kopf)
    assert bereit.status_code == 202
    assert bereit.get_data() == b""

    liste = mcp(client, kopf, "tools/list", extra_headers={"MCP-Protocol-Version": "2025-06-18"})
    namen = {w["name"] for w in liste.get_json()["result"]["tools"]}
    assert namen == WERKZEUGE
    for werkzeug in liste.get_json()["result"]["tools"]:
        assert werkzeug["description"]
        assert werkzeug["inputSchema"]["type"] == "object"
        assert "loesch" not in werkzeug["name"]
        assert "delete" not in werkzeug["name"]


def test_unbekannte_protokollversion_wird_abgelehnt(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    antwort = mcp(
        client,
        kopf,
        "tools/list",
        extra_headers={"MCP-Protocol-Version": "1999-01-01"},
    )
    assert antwort.status_code == 400


def test_get_mcp_ohne_sse(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    antwort = client.get("/mcp", headers=kopf)
    assert antwort.status_code == 405


def test_ungueltiger_origin(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    kopf["Origin"] = "https://boese.example"
    antwort = mcp(client, kopf, "ping")
    assert antwort.status_code == 403


def test_tools_saatgut_und_verbrauch(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    mcp(client, kopf, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    mcp_notify(client, kopf)

    angelegt = tool_daten(tool(client, kopf, "saatgut_anlegen", {
        "name": "Basilikum",
        "menge": 4,
        "einheit": "Pkg",
        "sorte": "Genoveser",
        "herkunft": "Sperli",
    }))
    assert angelegt["name"] == "Basilikum"
    assert angelegt["einheit"] == "Pkg"
    saatgut_id = angelegt["id"]

    liste = tool_daten(tool(client, kopf, "saatgut_auflisten", {"suche": "Sperli"}))
    assert liste["saatgut"][0]["id"] == saatgut_id

    geholt = tool_daten(tool(client, kopf, "saatgut_holen", {"id": saatgut_id}))
    assert geholt["sorte"] == "Genoveser"

    aktualisiert = tool_daten(tool(client, kopf, "saatgut_aktualisieren", {
        "id": saatgut_id,
        "notizen": "Fensterbank",
    }))
    assert aktualisiert["notizen"] == "Fensterbank"
    assert aktualisiert["name"] == "Basilikum"

    verbrauch = tool_daten(tool(client, kopf, "saatgut_verbrauch", {
        "id": saatgut_id,
        "menge": 1,
        "datum": "2026-04-01",
        "zweck": "Aussaat",
    }))
    assert verbrauch["verbleibend"] == 3


def test_tools_beete_und_bepflanzung(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    saatgut = tool_daten(tool(client, kopf, "saatgut_anlegen", {
        "name": "Tomate",
        "menge": 10,
        "einheit": "g",
    }))
    beet_api = client.post("/api/v1/beete", json={"name": "Hochbeet Nord", "typ": "hochbeet"}, headers=kopf)
    assert beet_api.status_code == 201
    beet_id = beet_api.get_json()["id"]

    saison = date.today().year
    angelegt = tool_daten(tool(client, kopf, "bepflanzung_anlegen", {
        "beet_id": beet_id,
        "saatgut_id": saatgut["id"],
        "saison": saison,
        "status": "geplant",
    }))
    pflanzung_id = angelegt["angelegt"][0]["id"]

    liste = tool_daten(tool(client, kopf, "beete_auflisten", {"saison": saison, "suche": "Nord"}))
    assert liste["beete"][0]["id"] == beet_id
    assert liste["beete"][0]["bepflanzungen"][0]["id"] == pflanzung_id

    beet = tool_daten(tool(client, kopf, "beet_holen", {"id": beet_id, "saison": saison}))
    assert beet["name"] == "Hochbeet Nord"
    assert beet["bepflanzungen"][0]["status"] == "geplant"

    geaendert = tool_daten(tool(client, kopf, "bepflanzung_status", {
        "beet_id": beet_id,
        "pflanzung_id": pflanzung_id,
        "status": "ausgesaet",
    }))
    status = {p["id"]: p["status"] for p in geaendert["bepflanzungen"]}
    assert status[pflanzung_id] == "ausgesaet"


def test_mcp_sieht_keine_fremden_daten(umgebung):
    admin = client_fuer()
    kopf_admin = token_kopf(admin, "Admin")
    saatgut = tool_daten(tool(admin, kopf_admin, "saatgut_anlegen", {
        "name": "Geheimkraut",
        "menge": 2,
        "einheit": "g",
    }))
    beet = admin.post("/api/v1/beete", json={"name": "Geheimbeet", "typ": "beet"}, headers=kopf_admin).get_json()

    zweiter, fehler = saat.konto.mandant_anlegen("Zweiter Garten")
    assert fehler is None
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])
    anderer = client_fuer("gaertner")
    kopf = token_kopf(anderer, "Fremd")

    liste = tool_daten(tool(anderer, kopf, "saatgut_auflisten"))
    assert liste["saatgut"] == []
    fehlt = tool(anderer, kopf, "saatgut_holen", {"id": saatgut["id"]})
    assert fehlt["isError"] is True

    beete = tool_daten(tool(anderer, kopf, "beete_auflisten"))
    assert beete["beete"] == []
    beet_fehlt = tool(anderer, kopf, "beet_holen", {"id": beet["id"]})
    assert beet_fehlt["isError"] is True


def test_token_seite_zeigt_mcp(umgebung):
    client = client_fuer()
    seite = client.get("/token").get_data(as_text=True)
    assert "/mcp" in seite
    assert "mcp-remote" in seite
    assert "Authorization" in seite
    assert "saat_DEIN_TOKEN" in seite


def test_pflichtfelder_saatgut_anlegen(umgebung):
    client = client_fuer()
    kopf = token_kopf(client)
    ergebnis = tool(client, kopf, "saatgut_anlegen", {"name": "Ohne Menge"})
    assert ergebnis["isError"] is True
