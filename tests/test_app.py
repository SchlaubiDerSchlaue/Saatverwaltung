import io
import json
import os
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as saat


@pytest.fixture()
def client(tmp_path, monkeypatch):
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
    with saat.app.test_client() as client:
        client.get("/anmelden")
        with client.session_transaction() as sess:
            token = sess["csrf_token"]
        client.post("/anmelden", data={
            "csrf_token": token,
            "benutzername": "admin",
            "passwort": "geheim123",
        })
        yield client


def csrf(client):
    client.get("/bestand")
    with client.session_transaction() as sess:
        return sess["csrf_token"]


def anlegen(client, **felder):
    daten = {
        "csrf_token": csrf(client),
        "name": "Tomate",
        "menge": "10",
        "einheit": "g",
        "sorte": "Harzfeuer",
        "herkunft": "Quedlinburger",
        "ablaufdatum": "2027-03",
        "notizen": "Fensterbank",
    }
    daten.update(felder)
    return client.post("/saatgut/neu", data=daten, follow_redirects=False)


def erster_eintrag():
    return saat.load_data()["saatgut"][0]


def test_negative_menge_wird_abgelehnt(client):
    antwort = anlegen(client, menge="-3")
    assert antwort.status_code == 200
    assert saat.load_data()["saatgut"] == []


def test_suche_findet_herkunft(client):
    anlegen(client)
    seite = client.get("/bestand?suche=Quedlinburger").get_data(as_text=True)
    assert "Tomate" in seite
    assert "Keine Einträge" not in seite


def test_menge_unter_verbrauch_wird_abgelehnt(client):
    anlegen(client)
    eintrag = erster_eintrag()
    token = csrf(client)
    client.post(
        f"/saatgut/{eintrag['id']}/verbrauch",
        data={"csrf_token": token, "datum": "2026-04-01", "menge": "4", "zweck": "Aussaat"},
    )
    antwort = client.post(
        f"/saatgut/{eintrag['id']}/bearbeiten",
        data={
            "csrf_token": csrf(client),
            "name": "Tomate",
            "menge": "2",
            "einheit": "g",
            "sorte": "Harzfeuer",
            "herkunft": "Quedlinburger",
            "ablaufdatum": "2027-03",
            "notizen": "",
        },
    )
    assert antwort.status_code == 200
    assert "schon gebuchten Verbrauch" in antwort.get_data(as_text=True)
    assert erster_eintrag()["menge"] == 10


def test_loeschen_entfernt_fotos(client):
    anlegen(client)
    eintrag = erster_eintrag()
    ordner = saat.foto_verzeichnis(eintrag["id"])
    os.makedirs(ordner, exist_ok=True)
    with open(os.path.join(ordner, "vorne.jpg"), "wb") as f:
        f.write(b"foto")
    client.post(
        f"/saatgut/{eintrag['id']}/loeschen",
        data={"csrf_token": csrf(client)},
    )
    assert saat.load_data()["saatgut"] == []
    assert not os.path.exists(ordner)


def test_verbrauch_kann_zurueckgenommen_werden(client):
    anlegen(client)
    eintrag = erster_eintrag()
    client.post(
        f"/saatgut/{eintrag['id']}/verbrauch",
        data={"csrf_token": csrf(client), "datum": "2026-04-01", "menge": "1.5", "zweck": "Test"},
    )
    client.get(f"/saatgut/{eintrag['id']}/verbrauch")
    buchung = erster_eintrag()["verbrauch"][0]
    client.post(
        f"/saatgut/{eintrag['id']}/verbrauch/{buchung['id']}/loeschen",
        data={"csrf_token": csrf(client)},
    )
    assert erster_eintrag()["verbrauch"] == []
    assert saat.berechne_verbleibend(erster_eintrag()) == 10


def test_ohne_csrf_wird_nichts_gespeichert(client):
    antwort = client.post("/saatgut/neu", data={"name": "Tomate", "menge": "1", "einheit": "g"})
    assert antwort.status_code == 400
    assert saat.load_data()["saatgut"] == []


def test_export_enthaelt_bestand(client):
    anlegen(client)
    antwort = client.get("/export")
    assert antwort.status_code == 200
    assert antwort.mimetype == "application/zip"
    assert antwort.data[:2] == b"PK"


def test_ocr_dreht_handyfoto_und_findet_ablauf():
    pfad = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "fotos", "57590ae8-1adb-471e-92d8-625cbfa7596e", "hinten.jpg")
    text = saat.ocr_text_von_pfad(pfad)
    assert "Andenbeeren" in text or "Physalis" in text
    vorschlag = saat.analysiere_text(text)
    assert vorschlag["ablaufdatum"] == "2023-01"


def test_ablauf_im_aktuellen_monat_gilt_noch():
    heute = saat.date.today().strftime("%Y-%m")
    assert saat.ist_abgelaufen({"ablaufdatum": heute}) is False
    assert saat.ist_abgelaufen({"ablaufdatum": "2020-01"}) is True


def test_saatgut_formular_zeigt_ablaufdatum_format(client):
    neu = client.get("/saatgut/neu").get_data(as_text=True)
    assert "Format: JJJJ-MM" in neu
    assert "2027-03" in neu
    assert 'placeholder="JJJJ-MM, z. B. 2027-03"' in neu
    assert 'id="ablaufdatum-hilfe"' in neu
    anlegen(client)
    eintrag = erster_eintrag()
    bearbeiten = client.get(f"/saatgut/{eintrag['id']}/bearbeiten").get_data(as_text=True)
    assert "Format: JJJJ-MM" in bearbeiten
    assert 'placeholder="JJJJ-MM, z. B. 2027-03"' in bearbeiten
    assert 'id="ablaufdatum-hilfe"' in bearbeiten


def test_ungueltiges_ablaufdatum_nennt_format(client):
    antwort = anlegen(client, ablaufdatum="03.2027")
    assert antwort.status_code == 200
    seite = antwort.get_data(as_text=True)
    assert "Ablaufdatum bitte im Format JJJJ-MM angeben, zum Beispiel 2027-03." in seite
    assert saat.load_data()["saatgut"] == []


def test_ablaufdatum_im_format_jjjj_mm_wird_gespeichert(client):
    antwort = anlegen(client, ablaufdatum="2027-03")
    assert antwort.status_code == 302
    assert erster_eintrag()["ablaufdatum"] == "2027-03"


def test_ohne_anmeldung_kein_bestand(client):
    client.post("/abmelden", data={"csrf_token": csrf(client)})
    antwort = client.get("/bestand", follow_redirects=False)
    assert antwort.status_code == 302
    assert "/anmelden" in antwort.headers["Location"]


def test_api_token_liest_und_schreibt(client):
    antwort = client.post("/token", data={"csrf_token": csrf(client), "name": "Test"})
    assert antwort.status_code == 302
    seite = client.get("/token").get_data(as_text=True)
    roh = seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    assert roh.startswith("saat_")
    ohne = client.get("/api/v1/saatgut")
    assert ohne.status_code == 401
    kopf = {"Authorization": f"Bearer {roh}"}
    angelegt = client.post("/api/v1/saatgut", json={
        "name": "Basilikum",
        "menge": 2,
        "einheit": "Pkg",
        "herkunft": "Sperli",
    }, headers=kopf)
    assert angelegt.status_code == 201
    liste = client.get("/api/v1/saatgut?suche=Sperli", headers=kopf).get_json()
    assert liste["saatgut"][0]["name"] == "Basilikum"


def test_einstellungen_zeigen_schluessel_nicht(client):
    antwort = client.post("/einstellungen", data={
        "csrf_token": csrf(client),
        "anbieter": "openai",
        "modell_openai": "gpt-4o-mini",
        "schluessel_openai": "sk-test-geheim",
        "modell_anthropic": "claude-haiku-4-5-20251001",
        "modell_openrouter": "openai/gpt-4o-mini",
    })
    assert antwort.status_code == 302
    seite = client.get("/einstellungen").get_data(as_text=True)
    assert "sk-test-geheim" not in seite
    assert "Schlüssel ist hinterlegt." in seite
    gespeichert = open(saat.konto.einstellungen_pfad("standard"), encoding="utf-8").read()
    assert "sk-test-geheim" not in gespeichert
    assert saat.konto.schluessel_lesen("openai") == "sk-test-geheim"
    oeffentlich = client.get("/api/v1/ki")
    assert oeffentlich.status_code == 401


def test_normaler_benutzer_sieht_keine_einstellungen(client):
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer")
    client.post("/abmelden", data={"csrf_token": csrf(client)})
    client.get("/anmelden")
    with client.session_transaction() as sess:
        token = sess["csrf_token"]
    client.post("/anmelden", data={"csrf_token": token, "benutzername": "gaertner", "passwort": "geheim123"})
    antwort = client.get("/einstellungen", follow_redirects=False)
    assert antwort.status_code == 302
    assert antwort.headers["Location"].endswith("/bestand")


def test_foto_wird_aufrecht_gespeichert(tmp_path):
    quelle = Image.new("RGB", (40, 20), "green")
    exif = quelle.getexif()
    exif[274] = 6
    puffer = io.BytesIO()
    quelle.save(puffer, format="JPEG", exif=exif)
    puffer.seek(0)
    bild = saat.bild_oeffnen(puffer)
    assert bild.size[1] > bild.size[0]


def csrf_anmelden(client, **kwargs):
    client.get("/anmelden", **kwargs)
    with client.session_transaction() as sess:
        return sess["csrf_token"]


def frische_anmeldeseite(client, **kwargs):
    with client.session_transaction() as sess:
        sess.clear()
    return client.get("/anmelden", **kwargs)


def anmeldeversuch(client, benutzername="admin", passwort="falsch", **kwargs):
    token = csrf_anmelden(client, **kwargs)
    return client.post("/anmelden", data={
        "csrf_token": token,
        "benutzername": benutzername,
        "passwort": passwort,
    }, **kwargs)


def session_cookie(antwort):
    for eintrag in antwort.headers.getlist("Set-Cookie"):
        if eintrag.startswith("session="):
            return eintrag
    return ""


def cookie_attribute(kopf):
    attribute = {}
    for teil in kopf.split(";")[1:]:
        teil = teil.strip()
        if not teil:
            continue
        if "=" in teil:
            name, wert = teil.split("=", 1)
            attribute[name.lower()] = wert
        else:
            attribute[teil.lower()] = True
    return attribute


def abmelden(client):
    client.post("/abmelden", data={"csrf_token": csrf(client)})


def test_sitzungscookie_ist_httponly_und_lax(client):
    abmelden(client)
    antwort = frische_anmeldeseite(client)
    attribute = cookie_attribute(session_cookie(antwort))
    assert attribute.get("httponly") is True
    assert attribute.get("samesite") == "Lax"
    assert "secure" not in attribute
    assert saat.app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert saat.app.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_sitzungscookie_secure_bei_https_hinter_proxy(client):
    abmelden(client)
    antwort = frische_anmeldeseite(client, headers={"X-Forwarded-Proto": "https"})
    attribute = cookie_attribute(session_cookie(antwort))
    assert attribute.get("secure") is True
    assert attribute.get("httponly") is True
    assert attribute.get("samesite") == "Lax"


def test_sitzungscookie_secure_kann_per_umgebung_gesetzt_werden(client, monkeypatch):
    abmelden(client)
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "1")
    antwort = frische_anmeldeseite(client)
    assert cookie_attribute(session_cookie(antwort)).get("secure") is True
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    antwort = frische_anmeldeseite(client, headers={"X-Forwarded-Proto": "https"})
    assert "secure" not in cookie_attribute(session_cookie(antwort))


def test_anmeldung_sperrt_nach_fehlversuchen(client):
    abmelden(client)
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE - 1):
        antwort = anmeldeversuch(client)
        assert antwort.status_code == 200
        assert "Benutzername oder Passwort stimmt nicht." in antwort.get_data(as_text=True)
    antwort = anmeldeversuch(client)
    assert antwort.status_code == 429
    seite = antwort.get_data(as_text=True)
    assert saat.ANMELDUNG_GESPERRT_TEXT in seite
    assert antwort.headers.get("Retry-After")
    gesperrt = anmeldeversuch(client, passwort="geheim123")
    assert gesperrt.status_code == 429
    assert saat.ANMELDUNG_GESPERRT_TEXT in gesperrt.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert "benutzer_id" not in sess
    gespeichert = json.loads(open(saat._anmeldeversuche_pfad(), encoding="utf-8").read())
    assert gespeichert["eintraege"]["ip:127.0.0.1"]["gesperrt_bis"]
    assert gespeichert["eintraege"]["name:admin"]["gesperrt_bis"]


def test_erfolgreiche_anmeldung_setzt_fehlversuche_zurueck(client):
    abmelden(client)
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE - 1):
        assert anmeldeversuch(client).status_code == 200
    erfolg = anmeldeversuch(client, passwort="geheim123")
    assert erfolg.status_code == 302
    abmelden(client)
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE - 1):
        antwort = anmeldeversuch(client)
        assert antwort.status_code == 200
        assert "Benutzername oder Passwort stimmt nicht." in antwort.get_data(as_text=True)
    erfolg = anmeldeversuch(client, passwort="geheim123")
    assert erfolg.status_code == 302
    bestand = client.get("/bestand")
    assert bestand.status_code == 200


def test_anmeldesperre_laeuft_ab(client):
    abmelden(client)
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE):
        anmeldeversuch(client)
    assert anmeldeversuch(client, passwort="geheim123").status_code == 429
    pfad = saat._anmeldeversuche_pfad()
    data = json.loads(open(pfad, encoding="utf-8").read())
    abgelaufen = (saat.datetime.now() - saat.timedelta(minutes=1)).isoformat(timespec="seconds")
    for eintrag in data["eintraege"].values():
        eintrag["gesperrt_bis"] = abgelaufen
        eintrag["fehlversuche"] = [abgelaufen]
    with open(pfad, "w", encoding="utf-8") as f:
        json.dump(data, f)
    erfolg = anmeldeversuch(client, passwort="geheim123")
    assert erfolg.status_code == 302
    assert client.get("/bestand").status_code == 200


def test_fehlversuche_ausserhalb_des_fensters_zaehlen_nicht(client):
    abmelden(client)
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE - 1):
        assert anmeldeversuch(client).status_code == 200
    pfad = saat._anmeldeversuche_pfad()
    data = json.loads(open(pfad, encoding="utf-8").read())
    alt = (
        saat.datetime.now() - saat.timedelta(seconds=saat.ANMELDUNG_FENSTER_SEKUNDEN + 5)
    ).isoformat(timespec="seconds")
    for eintrag in data["eintraege"].values():
        eintrag["fehlversuche"] = [alt] * len(eintrag.get("fehlversuche") or [])
        eintrag["gesperrt_bis"] = None
    with open(pfad, "w", encoding="utf-8") as f:
        json.dump(data, f)
    antwort = anmeldeversuch(client)
    assert antwort.status_code == 200
    assert "Benutzername oder Passwort stimmt nicht." in antwort.get_data(as_text=True)
    erfolg = anmeldeversuch(client, passwort="geheim123")
    assert erfolg.status_code == 302


def test_anmeldesperre_gilt_pro_weitergeleiteter_adresse(client):
    abmelden(client)
    erste = {"X-Forwarded-For": "203.0.113.10"}
    zweite = {"X-Forwarded-For": "203.0.113.20"}
    for _ in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE):
        anmeldeversuch(client, benutzername="anderer", headers=erste)
    assert anmeldeversuch(client, benutzername="anderer", headers=erste).status_code == 429
    frei = anmeldeversuch(client, passwort="geheim123", headers=zweite)
    assert frei.status_code == 302


def test_weitergeleitete_adresse_wird_ohne_lokalen_proxy_ignoriert(client):
    abmelden(client)
    direkt = {"environ_base": {"REMOTE_ADDR": "198.51.100.20"}}
    for i in range(saat.ANMELDUNG_MAX_FEHLVERSUCHE - 1):
        antwort = anmeldeversuch(
            client,
            headers={"X-Forwarded-For": f"203.0.113.{i+1}"},
            **direkt,
        )
        assert antwort.status_code == 200
    gesperrt = anmeldeversuch(
        client,
        headers={"X-Forwarded-For": "203.0.113.99"},
        **direkt,
    )
    assert gesperrt.status_code == 429
    gespeichert = json.loads(open(saat._anmeldeversuche_pfad(), encoding="utf-8").read())
    assert "ip:198.51.100.20" in gespeichert["eintraege"]
    assert "ip:203.0.113.99" not in gespeichert["eintraege"]
    assert all(not schluessel.startswith("ip:203.0.113.") for schluessel in gespeichert["eintraege"])


ANDENBEEREN_JSON = {
    "name": "Andenbeeren",
    "sorte": "Kap-Stachelbeere",
    "herkunft": "Quedlinburger",
    "ablaufdatum": "01/2023",
    "menge": "ca. 20 Pflanzen",
    "einheit": "Pflanzen",
}


def ki_zugang_setzen(anbieter="openrouter", modell="mistralai/mistral-5-nano"):
    saat.konto.schluessel_setzen(anbieter, "sk-test-ki")
    data = saat.konto.lade_einstellungen()
    data["anbieter"] = anbieter
    data.setdefault("modelle", {})[anbieter] = modell
    saat.konto.speichere_einstellungen(data)


def foto_hochladen(client, name="vorne.jpg"):
    bild = Image.new("RGB", (80, 120), "green")
    puffer = io.BytesIO()
    bild.save(puffer, format="JPEG")
    puffer.seek(0)
    return puffer, name


def test_ki_json_aus_markdown_und_fliesstext():
    fenced = '```json\n{"name":"Andenbeeren","sorte":"Kap-Stachelbeere"}\n```'
    prose = (
        "Hier die erkannten Felder:\n"
        '{"name":"Andenbeeren","sorte":"Kap-Stachelbeere","herkunft":"Quedlinburger"}\n'
        "Die Tüte ist schon abgelaufen."
    )
    trailing = '{"name":"Andenbeeren","sorte":"Kap-Stachelbeere",}'
    liste = '[{"name":"Andenbeeren","herkunft":"Quedlinburger"}]'
    assert saat._json_aus_antwort(fenced)["name"] == "Andenbeeren"
    assert saat._json_aus_antwort(prose)["herkunft"] == "Quedlinburger"
    assert saat._json_aus_antwort(trailing)["sorte"] == "Kap-Stachelbeere"
    assert saat._json_aus_antwort(liste)["name"] == "Andenbeeren"


def test_ki_json_aus_inhaltsbloecken_und_denken():
    bloecke = [
        {"type": "thinking", "text": "Ich lese die Rückseite."},
        {"type": "text", "text": '{"name":"Andenbeeren","ablaufdatum":"01/2023"}'},
    ]
    daten = saat._json_aus_antwort(bloecke)
    assert daten["name"] == "Andenbeeren"
    assert daten["ablaufdatum"] == "01/2023"


def test_ki_chat_antwort_mit_leeren_reasoning_tokens():
    leer = {
        "choices": [{
            "finish_reason": "length",
            "message": {"content": "", "reasoning": "Die Tüte zeigt Andenbeeren."},
        }]
    }
    try:
        saat._ki_text_aus_chat_antwort(leer)
        assert False, "Leere Reasoning-Antwort muss scheitern"
    except saat.KiFehler as exc:
        assert "abgeschnitten" in exc.nachricht

    nur_denken = {
        "choices": [{
            "finish_reason": "stop",
            "message": {
                "content": None,
                "reasoning": '{"name":"Andenbeeren","herkunft":"Quedlinburger"}',
            },
        }]
    }
    text = saat._ki_text_aus_chat_antwort(nur_denken)
    assert saat._json_aus_antwort(text)["name"] == "Andenbeeren"

    bloecke = {
        "choices": [{
            "finish_reason": "stop",
            "message": {
                "content": [
                    {"type": "text", "text": '{"name":"Andenbeeren","sorte":"Kap-Stachelbeere"}'},
                ]
            },
        }]
    }
    assert saat._json_aus_antwort(saat._ki_text_aus_chat_antwort(bloecke))["sorte"] == "Kap-Stachelbeere"


def test_andenbeeren_felder_werden_normalisiert():
    felder = saat.normalisiere_ki_daten(ANDENBEEREN_JSON)
    assert felder["name"] == "Andenbeeren"
    assert felder["sorte"] == "Kap-Stachelbeere"
    assert felder["herkunft"] == "Quedlinburger"
    assert felder["ablaufdatum"] == "2023-01"
    assert felder["menge"] == ""
    assert felder["einheit"] == ""

    deutsche_schluessel = saat.normalisiere_ki_daten({
        "Pflanzenname": "Andenbeeren",
        "Sorte": "Physalis peruviana",
        "Marke": "Quedlinburger Saatgut",
        "Haltbar bis": "01.2023",
        "Menge": "1",
        "Einheit": "Tüte",
    })
    assert deutsche_schluessel["name"] == "Andenbeeren"
    assert deutsche_schluessel["sorte"] == "Physalis peruviana"
    assert deutsche_schluessel["herkunft"] == "Quedlinburger Saatgut"
    assert deutsche_schluessel["ablaufdatum"] == "2023-01"
    assert deutsche_schluessel["menge"] == "1"
    assert deutsche_schluessel["einheit"] == "Pkg"

    samen = saat.normalisiere_ki_daten({"menge": "20 Samen", "einheit": "Samen"})
    assert samen["menge"] == "20"
    assert samen["einheit"] == "Stück"


def test_ki_foto_wird_vor_dem_senden_verkleinert():
    pfad = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "static",
        "fotos",
        "57590ae8-1adb-471e-92d8-625cbfa7596e",
        "hinten.jpg",
    )
    media_type, daten = saat.ki_bild_kodieren(pfad)
    assert media_type == "image/jpeg"
    roh = __import__("base64").standard_b64decode(daten)
    bild = Image.open(io.BytesIO(roh))
    assert max(bild.size) <= saat.KI_BILD_KANTE
    assert bild.size[0] < 4032


def test_ki_liest_vorderseite_vor_rueckseite(tmp_path):
    ordner = tmp_path / "fotos"
    ordner.mkdir()
    (ordner / "hinten.jpg").write_bytes(b"h")
    (ordner / "vorne.jpg").write_bytes(b"v")
    pfade = saat.ki_bild_pfade_im_ordner(str(ordner))
    assert [os.path.basename(p) for p in pfade] == ["vorne.jpg", "hinten.jpg"]


def test_ki_route_uebernimmt_andenbeeren_antwort(client, monkeypatch):
    ki_zugang_setzen()
    antwort = anlegen(client)
    assert antwort.status_code == 302
    eintrag = erster_eintrag()
    puffer, name = foto_hochladen(client)
    hoch = client.post(
        f"/saatgut/{eintrag['id']}/fotos",
        data={"csrf_token": csrf(client), "seite": "vorne", "foto": (puffer, name)},
        content_type="multipart/form-data",
    )
    assert hoch.status_code == 302
    monkeypatch.setattr(saat, "ki_bilder_lesen", lambda pfade: ANDENBEEREN_JSON)
    gelesen = client.post(
        "/saatgut/ki",
        data={"foto_id": eintrag["id"]},
        headers={"X-CSRF-Token": csrf(client)},
    )
    assert gelesen.status_code == 200
    daten = gelesen.get_json()
    assert daten["name"] == "Andenbeeren"
    assert daten["sorte"] == "Kap-Stachelbeere"
    assert daten["herkunft"] == "Quedlinburger"
    assert daten["ablaufdatum"] == "2023-01"
    assert daten["menge"] == ""
    assert daten["einheit"] == ""


def test_ki_route_zeigt_deutschen_fehler(client, monkeypatch):
    ki_zugang_setzen()
    antwort = anlegen(client)
    eintrag = erster_eintrag()
    puffer, name = foto_hochladen(client)
    client.post(
        f"/saatgut/{eintrag['id']}/fotos",
        data={"csrf_token": csrf(client), "seite": "hinten", "foto": (puffer, name)},
        content_type="multipart/form-data",
    )

    def boom(_pfade):
        raise saat.KiFehler("Die KI-Antwort wurde abgeschnitten, bevor die Felder fertig waren. Bitte erneut versuchen.")

    monkeypatch.setattr(saat, "ki_bilder_lesen", boom)
    gelesen = client.post(
        "/saatgut/ki",
        data={"foto_id": eintrag["id"]},
        headers={"X-CSRF-Token": csrf(client)},
    )
    assert gelesen.status_code == 502
    assert "abgeschnitten" in gelesen.get_json()["error"]


def test_ki_openrouter_anfrage_und_antwort(client, monkeypatch):
    ki_zugang_setzen()
    pfad = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "static",
        "fotos",
        "57590ae8-1adb-471e-92d8-625cbfa7596e",
        "vorne.jpg",
    )
    gesehen = {}

    class FakeAntwort:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(anfrage, timeout=90):
        gesehen["timeout"] = timeout
        gesehen["url"] = anfrage.full_url
        gesehen["nutzlast"] = json.loads(anfrage.data.decode("utf-8"))
        gesehen["titel"] = anfrage.headers.get("X-Title") or anfrage.headers.get("X-title")
        return FakeAntwort({
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "```json\n"
                                '{"name":"Andenbeeren","sorte":"Kap-Stachelbeere",'
                                '"herkunft":"Quedlinburger","ablaufdatum":"01/2023",'
                                '"menge":"","einheit":"Pkg"}\n'
                                "```"
                            ),
                        }
                    ]
                },
            }]
        })

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    daten = saat.ki_bilder_lesen([pfad])
    felder = saat.normalisiere_ki_daten(daten)
    assert gesehen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert gesehen["nutzlast"]["model"] == "mistralai/mistral-5-nano"
    assert gesehen["nutzlast"]["max_tokens"] == saat.KI_MAX_TOKENS
    assert gesehen["nutzlast"]["reasoning"]["effort"] == "low"
    assert gesehen["nutzlast"]["messages"][0]["content"][0]["type"] == "text"
    assert "YYYY-MM" in gesehen["nutzlast"]["messages"][0]["content"][0]["text"]
    bild_url = gesehen["nutzlast"]["messages"][0]["content"][1]["image_url"]["url"]
    assert bild_url.startswith("data:image/jpeg;base64,")
    assert felder["name"] == "Andenbeeren"
    assert felder["ablaufdatum"] == "2023-01"
    assert felder["einheit"] == "Pkg"


def test_ki_http_fehler_sind_verstaendlich():
    assert "Schlüssel" in saat._api_fehlermeldung(401, '{"error":{"message":"invalid"}}')
    assert "Guthaben" in saat._api_fehlermeldung(402, "")
    assert "Modell" in saat._api_fehlermeldung(404, "")
    assert "ausgelastet" in saat._api_fehlermeldung(429, "")
    text = saat._api_fehlermeldung(400, '{"error":{"message":"reasoning is required"}}')
    assert "400" in text
    assert "reasoning is required" in text


def test_fotos_lassen_sich_vergroessern(client):
    anlegen(client)
    eintrag = erster_eintrag()
    puffer, name = foto_hochladen(client)
    client.post(
        f"/saatgut/{eintrag['id']}/fotos",
        data={"csrf_token": csrf(client), "seite": "vorne", "foto": (puffer, name)},
        content_type="multipart/form-data",
    )
    bearbeiten = client.get(f"/saatgut/{eintrag['id']}/bearbeiten").get_data(as_text=True)
    fotos = client.get(f"/saatgut/{eintrag['id']}/fotos").get_data(as_text=True)
    detail = client.get(f"/saatgut/{eintrag['id']}").get_data(as_text=True)
    for seite in (bearbeiten, fotos, detail):
        assert 'class="foto-zoom' in seite or "foto-zoom" in seite
        assert 'id="foto-zoom"' in seite
        assert "foto-zoom-bild" in seite
    neu = client.get("/saatgut/neu").get_data(as_text=True)
    assert "preview_vorne" in neu
    assert "foto-zoom" in neu
    js = client.get("/static/app.js").get_data(as_text=True)
    assert "oeffneFotoZoom" in js
    assert "Escape" in js
