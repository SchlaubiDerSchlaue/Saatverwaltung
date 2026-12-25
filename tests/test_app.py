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
    monkeypatch.setattr(saat, "DATA_FILE", str(data_dir / "saatgut.json"))
    monkeypatch.setattr(saat, "LOCK_FILE", str(data_dir / "saatgut.lock"))
    monkeypatch.setattr(saat, "DRAFT_FILE", str(data_dir / "entwuerfe.json"))
    monkeypatch.setattr(saat, "SECRET_FILE", str(data_dir / ".secret"))
    monkeypatch.setattr(saat, "BACKUP_DIR", str(data_dir / "sicherungen"))
    monkeypatch.setattr(saat, "FOTOS_DIR", str(fotos))
    saat.app.config["TESTING"] = True
    saat.konto.benutzer_anlegen("admin", "geheim123", "admin")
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
    gespeichert = open(saat.konto._pfad("einstellungen.json"), encoding="utf-8").read()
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
