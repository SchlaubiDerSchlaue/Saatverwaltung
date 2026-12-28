import io
import json
import os
import sys
import zipfile
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as saat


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


def csrf(client, pfad="/beete"):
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


def saatgut_anlegen(client, name="Tomate", sorte="Harzfeuer"):
    return client.post("/saatgut/neu", data={
        "csrf_token": csrf(client, "/bestand"),
        "name": name,
        "menge": "10",
        "einheit": "g",
        "sorte": sorte,
        "herkunft": "",
        "ablaufdatum": "",
        "notizen": "",
    })


def beet_anlegen(client, name="Hochbeet Nord", typ="hochbeet", **felder):
    daten = {
        "csrf_token": csrf(client, "/beete/neu"),
        "name": name,
        "typ": typ,
        "groesse": "2 x 1 m",
        "standort": "hinten",
        "notizen": "Sonne",
    }
    daten.update(felder)
    return client.post("/beete/neu", data=daten, follow_redirects=False)


def erstes_beet(mandant_id="standard"):
    return saat.beete.load_beete(mandant_id)["beete"][0]


def erstes_saatgut(mandant_id="standard"):
    return saat.load_data(mandant_id)["saatgut"][0]


def token_kopf(client):
    client.post("/token", data={"csrf_token": csrf(client, "/token"), "name": "Beete"})
    seite = client.get("/token").get_data(as_text=True)
    roh = seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    return {"Authorization": f"Bearer {roh}"}


def test_navigation_zeigt_beete(umgebung):
    client = client_fuer()
    seite = client.get("/bestand").get_data(as_text=True)
    assert ">Beete<" in seite
    antwort = client.get("/beete")
    assert antwort.status_code == 200
    assert "Noch keine Beete" in antwort.get_data(as_text=True)


def test_beet_anlegen_bearbeiten_und_loeschen(umgebung):
    client = client_fuer()
    antwort = beet_anlegen(client)
    assert antwort.status_code == 302
    beet = erstes_beet()
    assert beet["name"] == "Hochbeet Nord"
    assert beet["typ"] == "hochbeet"
    assert os.path.exists(saat.beete.beete_datei("standard"))

    seite = client.get(f"/beete/{beet['id']}").get_data(as_text=True)
    assert "Hochbeet Nord" in seite
    assert "Hochbeet" in seite

    bearbeitet = client.post(f"/beete/{beet['id']}/bearbeiten", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}/bearbeiten"),
        "name": "Kübel Terrasse",
        "typ": "kuebel",
        "groesse": "30 l",
        "standort": "Terrasse",
        "notizen": "",
    })
    assert bearbeitet.status_code == 302
    beet = erstes_beet()
    assert beet["name"] == "Kübel Terrasse"
    assert beet["typ"] == "kuebel"

    saatgut_anlegen(client)
    saat_id = erstes_saatgut()["id"]
    geloescht = client.post(f"/beete/{beet['id']}/loeschen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
    })
    assert geloescht.status_code == 302
    assert saat.beete.load_beete("standard")["beete"] == []
    assert saat.load_data("standard")["saatgut"][0]["id"] == saat_id


def test_ungueltige_beetart_wird_abgelehnt(umgebung):
    client = client_fuer()
    antwort = beet_anlegen(client, typ="teich")
    assert antwort.status_code == 200
    assert "Beetart" in antwort.get_data(as_text=True)
    assert saat.beete.load_beete("standard")["beete"] == []


def test_mehrere_saaten_status_und_saisonhistorie(umgebung):
    client = client_fuer()
    saatgut_anlegen(client, "Tomate", "Harzfeuer")
    saatgut_anlegen(client, "Basilikum", "Genoveser")
    tomate = saat.load_data()["saatgut"][0]
    basilikum = saat.load_data()["saatgut"][1]
    beet_anlegen(client, "Beet Süd", "beet")
    beet = erstes_beet()
    jahr = date.today().year

    antwort = client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": [tomate["id"], basilikum["id"]],
        "status": "geplant",
        "saison": str(jahr),
        "datum": f"{jahr}-04-01",
        "notizen": "Mischkultur",
    })
    assert antwort.status_code == 302
    pflanzungen = erstes_beet()["bepflanzungen"]
    assert len(pflanzungen) == 2
    assert {p["saatgut_name"] for p in pflanzungen} == {"Tomate", "Basilikum"}
    assert all(p["status"] == "geplant" for p in pflanzungen)

    tomaten_pflanzung = next(p for p in pflanzungen if p["saatgut_id"] == tomate["id"])
    status = client.post(
        f"/beete/{beet['id']}/bepflanzungen/{tomaten_pflanzung['id']}",
        data={
            "csrf_token": csrf(client, f"/beete/{beet['id']}"),
            "status": "ausgesaet",
            "saison_ansicht": str(jahr),
        },
    )
    assert status.status_code == 302
    aktuell = next(p for p in erstes_beet()["bepflanzungen"] if p["id"] == tomaten_pflanzung["id"])
    assert aktuell["status"] == "ausgesaet"

    vorjahr = client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": [tomate["id"]],
        "status": "abgeerntet",
        "saison": str(jahr - 1),
        "datum": f"{jahr - 1}-09-01",
        "notizen": "Vorjahr",
    })
    assert vorjahr.status_code == 302
    seite = client.get(f"/beete/{beet['id']}").get_data(as_text=True)
    assert f"Saison {jahr}" in seite or f">{jahr}<" in seite or str(jahr) in seite
    assert "Aktuelles Jahr" in seite
    assert "Tomate" in seite
    assert "Basilikum" in seite
    assert f"Auswahl für {jahr} eintragen" in seite
    historie = client.get(f"/beete/{beet['id']}?saison={jahr - 1}").get_data(as_text=True)
    assert "Historie" in historie
    assert f"Saison {jahr - 1}" in historie or str(jahr - 1) in historie
    assert f"?saison={jahr - 1}" in seite
    assert saat.berechne_verbleibend(saat.load_data()["saatgut"][0]) == 10


def test_saatgut_loeschen_haelt_historie_lesbar(umgebung):
    client = client_fuer()
    saatgut_anlegen(client, "Möhre", "Nantaise")
    samen = erstes_saatgut()
    beet_anlegen(client)
    beet = erstes_beet()
    jahr = date.today().year
    client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": samen["id"],
        "status": "ausgepflanzt",
        "saison": str(jahr - 1),
    })
    client.post(f"/saatgut/{samen['id']}/loeschen", data={"csrf_token": csrf(client, "/bestand")})
    assert saat.load_data()["saatgut"] == []
    seite = client.get(f"/beete/{beet['id']}?saison={jahr - 1}").get_data(as_text=True)
    assert "Möhre" in seite
    assert "Nantaise" in seite
    assert "Saatgut gelöscht" in seite
    pflanzung = erstes_beet()["bepflanzungen"][0]
    assert pflanzung["saatgut_name"] == "Möhre"
    assert pflanzung["saatgut_sorte"] == "Nantaise"


def test_saatgut_detail_zeigt_beete(umgebung):
    client = client_fuer()
    saatgut_anlegen(client)
    samen = erstes_saatgut()
    beet_anlegen(client, "Gewächshaus", "gewaechshaus")
    beet = erstes_beet()
    client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": samen["id"],
        "status": "geplant",
        "saison": str(date.today().year),
    })
    seite = client.get(f"/saatgut/{samen['id']}").get_data(as_text=True)
    assert "Gewächshaus" in seite
    assert "Geplant" in seite


def test_nutzer_darf_beete_verwalten(umgebung):
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id="standard")
    client = client_fuer("gaertner")
    antwort = beet_anlegen(client, "Nutzerbeet", "beet")
    assert antwort.status_code == 302
    assert erstes_beet()["name"] == "Nutzerbeet"
    assert client.get("/export", follow_redirects=False).status_code == 302


def test_mandantentrennung_beete(umgebung):
    admin = client_fuer()
    beet_anlegen(admin, "Nur Garten Eins", "beet")
    erster = erstes_beet()
    zweiter, fehler = saat.konto.mandant_anlegen("Zweiter Garten")
    assert fehler is None
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])

    anderer = client_fuer("gaertner")
    seite = anderer.get("/beete").get_data(as_text=True)
    assert "Nur Garten Eins" not in seite
    assert anderer.get(f"/beete/{erster['id']}").status_code == 302
    beet_anlegen(anderer, "Nur Garten Zwei", "kuebel")
    assert [b["name"] for b in saat.beete.load_beete("standard")["beete"]] == ["Nur Garten Eins"]
    assert [b["name"] for b in saat.beete.load_beete(zweiter["id"])["beete"]] == ["Nur Garten Zwei"]

    fremd = anderer.post(f"/beete/{erster['id']}/loeschen", data={
        "csrf_token": csrf(anderer, "/beete"),
    })
    assert fremd.status_code == 302
    assert saat.beete.load_beete("standard")["beete"][0]["name"] == "Nur Garten Eins"


def test_export_import_mit_und_ohne_beete(umgebung):
    client = client_fuer()
    saatgut_anlegen(client)
    beet_anlegen(client, "Exportbeet", "hochbeet")
    export = client.get("/export")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.data)) as zf:
        assert "beete.json" in zf.namelist()
        daten = json.loads(zf.read("beete.json"))
    assert daten["beete"][0]["name"] == "Exportbeet"

    leer = io.BytesIO()
    with zipfile.ZipFile(leer, "w") as zf:
        zf.writestr("saatgut.json", json.dumps({"saatgut": saat.load_data()["saatgut"]}))
    leer.seek(0)
    antwort = client.post("/import", data={
        "csrf_token": csrf(client, "/bestand"),
        "sicherung": (leer, "alt.zip"),
    }, content_type="multipart/form-data")
    assert antwort.status_code == 302
    assert saat.beete.load_beete()["beete"][0]["name"] == "Exportbeet"

    neu = io.BytesIO()
    with zipfile.ZipFile(neu, "w") as zf:
        zf.writestr("saatgut.json", json.dumps({"saatgut": []}))
        zf.writestr("beete.json", json.dumps({"beete": []}))
    neu.seek(0)
    antwort = client.post("/import", data={
        "csrf_token": csrf(client, "/bestand"),
        "sicherung": (neu, "neu.zip"),
    }, content_type="multipart/form-data")
    assert antwort.status_code == 302
    assert saat.beete.load_beete()["beete"] == []
    assert saat.load_data()["saatgut"] == []


def test_api_beete_und_bepflanzungen(umgebung):
    client = client_fuer()
    saatgut_anlegen(client, "Tomate")
    saatgut_anlegen(client, "Salat", "Kopfsalat")
    kopf = token_kopf(client)
    ohne = client.get("/api/v1/beete")
    assert ohne.status_code == 401

    index = client.get("/api/v1", headers=kopf).get_json()
    assert "GET /api/v1/beete" in index["endpunkte"]
    assert "POST /api/v1/beete/<id>/bepflanzungen" in index["endpunkte"]

    angelegt = client.post("/api/v1/beete", json={
        "name": "API-Beet",
        "typ": "gewaechshaus",
        "standort": "West",
    }, headers=kopf)
    assert angelegt.status_code == 201
    beet_id = angelegt.get_json()["id"]

    liste = client.get("/api/v1/beete?suche=West", headers=kopf).get_json()
    assert liste["beete"][0]["name"] == "API-Beet"

    saat_ids = [e["id"] for e in saat.load_data()["saatgut"]]
    bepflanzt = client.post(f"/api/v1/beete/{beet_id}/bepflanzungen", json={
        "saatgut_ids": saat_ids,
        "status": "geplant",
        "saison": date.today().year,
    }, headers=kopf)
    assert bepflanzt.status_code == 201
    pflanzung_id = bepflanzt.get_json()["angelegt"][0]["id"]

    geaendert = client.patch(
        f"/api/v1/beete/{beet_id}/bepflanzungen/{pflanzung_id}",
        json={"status": "ausgepflanzt"},
        headers=kopf,
    )
    assert geaendert.status_code == 200
    status = {p["id"]: p["status"] for p in geaendert.get_json()["bepflanzungen"]}
    assert status[pflanzung_id] == "ausgepflanzt"

    umbenannt = client.patch(f"/api/v1/beete/{beet_id}", json={"name": "API-Haus"}, headers=kopf)
    assert umbenannt.get_json()["name"] == "API-Haus"

    entfernt = client.delete(
        f"/api/v1/beete/{beet_id}/bepflanzungen/{pflanzung_id}",
        headers=kopf,
    )
    assert entfernt.status_code == 200
    geloescht = client.delete(f"/api/v1/beete/{beet_id}", headers=kopf)
    assert geloescht.status_code == 200
    assert saat.beete.load_beete()["beete"] == []
    assert len(saat.load_data()["saatgut"]) == 2


def test_api_token_sieht_keine_fremden_beete(umgebung):
    admin = client_fuer()
    beet_anlegen(admin, "Geheimbeet", "beet")
    zweiter, fehler = saat.konto.mandant_anlegen("Zweiter Garten")
    assert fehler is None
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])
    anderer = client_fuer("gaertner")
    kopf = token_kopf(anderer)
    liste = anderer.get("/api/v1/beete", headers=kopf).get_json()
    assert liste["beete"] == []
    fremd_id = erstes_beet("standard")["id"]
    assert anderer.get(f"/api/v1/beete/{fremd_id}", headers=kopf).status_code == 404


def beet_foto_bytes(farbe="green"):
    from PIL import Image
    bild = Image.new("RGB", (60, 40), farbe)
    puffer = io.BytesIO()
    bild.save(puffer, format="JPEG")
    puffer.seek(0)
    return puffer


def test_beetfoto_hochladen_anzeigen_ersetzen_loeschen(umgebung):
    client = client_fuer()
    beet_anlegen(client, "Fotobeet", "hochbeet")
    beet = erstes_beet()
    liste = client.get("/beete").get_data(as_text=True)
    assert "beet-icon-liste" in liste

    hoch = client.post(
        f"/beete/{beet['id']}/foto",
        data={
            "csrf_token": csrf(client, f"/beete/{beet['id']}"),
            "foto": (beet_foto_bytes(), "beet.jpg"),
        },
        content_type="multipart/form-data",
    )
    assert hoch.status_code == 302
    beet = erstes_beet()
    assert beet["foto"]["dateiname"] == f"fotos/{beet['id']}/foto.jpg"
    pfad = os.path.join(saat.foto_verzeichnis(beet["id"]), "foto.jpg")
    assert os.path.isfile(pfad)

    foto_url = f"/fotos/{beet['id']}/foto.jpg"
    antwort = client.get(foto_url)
    assert antwort.status_code == 200
    assert antwort.data[:2] == b"\xff\xd8"
    liste = client.get("/beete").get_data(as_text=True)
    assert foto_url in liste
    detail = client.get(f"/beete/{beet['id']}").get_data(as_text=True)
    assert foto_url in detail
    assert "foto-zoom" in detail
    assert "Ersetzen" in detail

    ersetzt = client.post(
        f"/beete/{beet['id']}/foto",
        data={
            "csrf_token": csrf(client, f"/beete/{beet['id']}"),
            "foto": (beet_foto_bytes("blue"), "neu.jpg"),
        },
        content_type="multipart/form-data",
    )
    assert ersetzt.status_code == 302
    assert os.path.isfile(pfad)

    geloescht = client.post(
        f"/beete/{beet['id']}/foto/loeschen",
        data={"csrf_token": csrf(client, f"/beete/{beet['id']}")},
    )
    assert geloescht.status_code == 302
    assert erstes_beet().get("foto") in (None, {})
    assert not os.path.isfile(pfad)
    liste = client.get("/beete").get_data(as_text=True)
    assert foto_url not in liste
    assert "beet-icon-liste" in liste


def test_beetfoto_ist_mandantengetrennt(umgebung):
    admin = client_fuer()
    beet_anlegen(admin, "Nur Eins", "beet")
    beet = erstes_beet()
    admin.post(
        f"/beete/{beet['id']}/foto",
        data={"csrf_token": csrf(admin, f"/beete/{beet['id']}"), "foto": (beet_foto_bytes(), "beet.jpg")},
        content_type="multipart/form-data",
    )
    foto_url = f"/fotos/{beet['id']}/foto.jpg"
    anonym = saat.app.test_client()
    ohne = anonym.get(foto_url, follow_redirects=False)
    assert ohne.status_code == 302
    assert "/anmelden" in ohne.headers["Location"]

    zweiter, fehler = saat.konto.mandant_anlegen("Zweiter Garten")
    assert fehler is None
    saat.konto.benutzer_anlegen("fremd", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])
    fremd = client_fuer("fremd")
    assert fremd.get(foto_url).status_code == 404
    assert fremd.post(
        f"/beete/{beet['id']}/foto",
        data={"csrf_token": csrf(fremd, "/beete"), "foto": (beet_foto_bytes(), "x.jpg")},
        content_type="multipart/form-data",
        follow_redirects=False,
    ).status_code == 302
    assert os.path.isfile(os.path.join(saat.foto_verzeichnis(beet["id"], "standard"), "foto.jpg"))


def test_export_enthaelt_beetfoto(umgebung):
    client = client_fuer()
    beet_anlegen(client)
    beet = erstes_beet()
    client.post(
        f"/beete/{beet['id']}/foto",
        data={"csrf_token": csrf(client, f"/beete/{beet['id']}"), "foto": (beet_foto_bytes(), "beet.jpg")},
        content_type="multipart/form-data",
    )
    export = client.get("/export")
    with zipfile.ZipFile(io.BytesIO(export.data)) as zf:
        assert f"fotos/{beet['id']}/foto.jpg" in zf.namelist()


def test_api_beetfoto(umgebung):
    client = client_fuer()
    beet_anlegen(client, "API-Foto", "kuebel")
    beet = erstes_beet()
    kopf = token_kopf(client)
    fehlt = client.get(f"/api/v1/beete/{beet['id']}/foto", headers=kopf)
    assert fehlt.status_code == 404
    hoch = client.post(
        f"/api/v1/beete/{beet['id']}/foto",
        data={"foto": (beet_foto_bytes(), "beet.jpg")},
        headers=kopf,
        content_type="multipart/form-data",
    )
    assert hoch.status_code == 201
    assert hoch.get_json()["foto_vorhanden"] is True
    bild = client.get(f"/api/v1/beete/{beet['id']}/foto", headers=kopf)
    assert bild.status_code == 200
    assert bild.data[:2] == b"\xff\xd8"
    weg = client.delete(f"/api/v1/beete/{beet['id']}/foto", headers=kopf)
    assert weg.status_code == 200
    assert client.get(f"/api/v1/beete/{beet['id']}/foto", headers=kopf).status_code == 404


def test_saison_url_und_jahreswechsel(umgebung):
    client = client_fuer()
    saatgut_anlegen(client)
    samen = erstes_saatgut()
    beet_anlegen(client)
    beet = erstes_beet()
    jahr = date.today().year
    client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": samen["id"],
        "status": "abgeerntet",
        "saison": str(jahr - 1),
    })
    aktuell = client.get(f"/beete/{beet['id']}?saison={jahr}")
    assert aktuell.status_code == 200
    html = aktuell.get_data(as_text=True)
    assert "Ausgewählte Saison" in html
    assert "Aktuelles Jahr" in html
    assert f"Saatgut für Saison {jahr} eintragen" in html
    assert f'href="/beete/{beet["id"]}?saison={jahr - 1}"' in html
    vergangen = client.get(f"/beete/{beet['id']}?saison={jahr - 1}").get_data(as_text=True)
    assert "Historie" in vergangen
    assert f"Status für Saison {jahr - 1}" in vergangen
    assert "Tomate" in vergangen
    assert f"als geplant nach {jahr - 1} übernehmen" not in vergangen


def test_saison_uebernehmen(umgebung):
    client = client_fuer()
    saatgut_anlegen(client)
    samen = erstes_saatgut()
    beet_anlegen(client)
    beet = erstes_beet()
    jahr = date.today().year
    client.post(f"/beete/{beet['id']}/bepflanzungen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "saatgut_ids": samen["id"],
        "status": "abgeerntet",
        "saison": str(jahr - 1),
    })
    antwort = client.post(f"/beete/{beet['id']}/saison-uebernehmen", data={
        "csrf_token": csrf(client, f"/beete/{beet['id']}"),
        "quelle": str(jahr - 1),
        "ziel": str(jahr),
    })
    assert antwort.status_code == 302
    pflanzungen = erstes_beet()["bepflanzungen"]
    aktuell = [p for p in pflanzungen if p["saison"] == jahr]
    assert len(aktuell) == 1
    assert aktuell[0]["status"] == "geplant"
    assert aktuell[0]["saatgut_id"] == samen["id"]
