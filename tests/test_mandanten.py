import io
import json
import os
import sys
import zipfile
from datetime import datetime, timedelta

import pytest
from PIL import Image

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


def saatgut_anlegen(client, name="Tomate"):
    return client.post("/saatgut/neu", data={
        "csrf_token": csrf(client),
        "name": name,
        "menge": "10",
        "einheit": "g",
        "sorte": "",
        "herkunft": "",
        "ablaufdatum": "",
        "notizen": "",
    })


def foto_bytes():
    bild = Image.new("RGB", (40, 40), "green")
    puffer = io.BytesIO()
    bild.save(puffer, format="JPEG")
    puffer.seek(0)
    return puffer


def zweiter_mandant():
    mandant, fehler = saat.konto.mandant_anlegen("Zweiter Garten")
    assert fehler is None
    return mandant


def test_mandantentrennung_bestand_und_entwuerfe(umgebung):
    admin = client_fuer()
    saatgut_anlegen(admin, "Tomate")
    erster = saat.load_data("standard")["saatgut"][0]
    zweiter = zweiter_mandant()
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])

    anderer = client_fuer("gaertner")
    seite = anderer.get("/bestand").get_data(as_text=True)
    assert "Tomate" not in seite
    assert anderer.get(f"/saatgut/{erster['id']}").status_code == 302
    saatgut_anlegen(anderer, "Basilikum")
    assert [e["name"] for e in saat.load_data("standard")["saatgut"]] == ["Tomate"]
    assert [e["name"] for e in saat.load_data(zweiter["id"])["saatgut"]] == ["Basilikum"]

    saat.merke_entwurf("11111111-1111-4111-8111-111111111111", "standard")
    assert "11111111-1111-4111-8111-111111111111" in saat.load_entwuerfe("standard")
    assert saat.load_entwuerfe(zweiter["id"]) == {}


def test_mandantentrennung_export_import_und_einstellungen(umgebung):
    admin = client_fuer()
    saatgut_anlegen(admin, "Tomate")
    saat.konto.schluessel_setzen("openai", "sk-garten-eins", "standard")
    zweiter = zweiter_mandant()
    saat.konto.mitgliedschaft_setzen(
        saat.konto.finde_nach_name("admin")["id"], zweiter["id"], "admin", True
    )
    saat.konto.schluessel_setzen("openai", "sk-garten-zwei", zweiter["id"])

    export = admin.get("/export")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.data)) as zf:
        daten = json.loads(zf.read("saatgut.json"))
    assert daten["saatgut"][0]["name"] == "Tomate"

    wechsel = admin.post("/mandant/wechseln", data={
        "csrf_token": csrf(admin),
        "mandant_id": zweiter["id"],
    })
    assert wechsel.status_code == 302
    seite = admin.get("/bestand").get_data(as_text=True)
    assert "Tomate" not in seite
    assert saat.konto.schluessel_lesen("openai", zweiter["id"]) == "sk-garten-zwei"
    assert saat.konto.schluessel_lesen("openai", "standard") == "sk-garten-eins"

    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as zf:
        zf.writestr("saatgut.json", json.dumps({"saatgut": daten["saatgut"]}))
    puffer.seek(0)
    antwort = admin.post("/import", data={
        "csrf_token": csrf(admin),
        "sicherung": (puffer, "sicherung.zip"),
    }, content_type="multipart/form-data")
    assert antwort.status_code == 302
    assert saat.load_data(zweiter["id"])["saatgut"][0]["name"] == "Tomate"
    assert saat.load_data("standard")["saatgut"][0]["name"] == "Tomate"
    sicherungen = os.listdir(saat.backup_dir(zweiter["id"]))
    assert sicherungen


def test_fotos_sind_geschuetzt(umgebung):
    admin = client_fuer()
    saatgut_anlegen(admin)
    eintrag = saat.load_data("standard")["saatgut"][0]
    hoch = admin.post(
        f"/saatgut/{eintrag['id']}/fotos",
        data={"csrf_token": csrf(admin), "seite": "vorne", "foto": (foto_bytes(), "vorne.jpg")},
        content_type="multipart/form-data",
    )
    assert hoch.status_code == 302
    foto_pfad = f"/fotos/{eintrag['id']}/vorne.jpg"
    erlaubt = admin.get(foto_pfad)
    assert erlaubt.status_code == 200
    assert erlaubt.data[:2] == b"\xff\xd8"

    anonym = saat.app.test_client()
    ohne = anonym.get(foto_pfad, follow_redirects=False)
    assert ohne.status_code == 302
    assert "/anmelden" in ohne.headers["Location"]

    traversal = admin.get(f"/fotos/{eintrag['id']}/../{eintrag['id']}/vorne.jpg")
    assert traversal.status_code in (400, 404)
    punkt = admin.get(f"/fotos/{eintrag['id']}/..%2Fvorne.jpg")
    assert punkt.status_code == 404

    zweiter = zweiter_mandant()
    saat.konto.benutzer_anlegen("fremd", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])
    fremd = client_fuer("fremd")
    verboten = fremd.get(foto_pfad)
    assert verboten.status_code == 404

    seite = admin.get(f"/saatgut/{eintrag['id']}").get_data(as_text=True)
    assert foto_pfad in seite
    assert "/static/fotos/" not in seite


def test_einladung_legt_konto_an_und_ist_danach_verbraucht(umgebung):
    admin = client_fuer()
    antwort = admin.post("/benutzer", data={
        "csrf_token": csrf(admin, "/benutzer"),
        "aktion": "einladen",
        "rolle": "nutzer",
        "tage": "7",
        "einmalig": "1",
    })
    assert antwort.status_code == 302
    seite = admin.get("/benutzer").get_data(as_text=True)
    assert "Neuer Einladungslink" in seite
    link = seite.split('id="neue-einladung" value="', 1)[1].split('"', 1)[0]
    token = link.rsplit("/", 1)[-1]

    gast = saat.app.test_client()
    formular = gast.get(f"/einladung/{token}")
    assert formular.status_code == 200
    assert "Konto anlegen" in formular.get_data(as_text=True)
    csrf_token = csrf(gast, f"/einladung/{token}")
    angelegt = gast.post(f"/einladung/{token}", data={
        "csrf_token": csrf_token,
        "aktion": "registrieren",
        "benutzername": "nachbar",
        "passwort": "geheim123",
    })
    assert angelegt.status_code == 302
    bestand = gast.get("/bestand")
    assert bestand.status_code == 200
    nachbar = saat.konto.finde_nach_name("nachbar")
    assert saat.konto.aktive_mitgliedschaft(nachbar, "standard")

    erneut = saat.app.test_client().get(f"/einladung/{token}")
    assert "schon verwendet" in erneut.get_data(as_text=True)


def test_bestehender_benutzer_nimmt_einladung_an(umgebung):
    zweiter = zweiter_mandant()
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id="standard")
    admin = client_fuer()
    admin.post("/mandant/wechseln", data={"csrf_token": csrf(admin), "mandant_id": "standard"})
    roh, eintrag, fehler = saat.konto.einladung_anlegen(zweiter["id"], "admin", saat.konto.finde_nach_name("admin")["id"])
    assert fehler is None

    gast = client_fuer("gaertner")
    seite = gast.get(f"/einladung/{roh}")
    assert "Einladung annehmen" in seite.get_data(as_text=True)
    angenommen = gast.post(f"/einladung/{roh}", data={
        "csrf_token": csrf(gast, f"/einladung/{roh}"),
        "aktion": "annehmen",
    })
    assert angenommen.status_code == 302
    gaertner = saat.konto.finde_nach_name("gaertner")
    assert saat.konto.rolle_im_mandanten(gaertner, zweiter["id"]) == "admin"
    with gast.session_transaction() as sess:
        assert sess["mandant_id"] == zweiter["id"]


def test_ungueltige_einladungen_und_keine_selbstregistrierung(umgebung):
    admin_id = saat.konto.finde_nach_name("admin")["id"]
    roh, eintrag, _ = saat.konto.einladung_anlegen("standard", "nutzer", admin_id)
    saat.konto.einladung_widerrufen(eintrag["id"])
    widerrufen = saat.app.test_client().get(f"/einladung/{roh}")
    assert "widerrufen" in widerrufen.get_data(as_text=True)

    roh2, eintrag2, _ = saat.konto.einladung_anlegen("standard", "nutzer", admin_id, tage=1)
    liste = saat.konto.lade_einladungen()
    ziel = next(e for e in liste if e["id"] == eintrag2["id"])
    ziel["laeuft_ab_am"] = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
    saat.konto.speichere_einladungen(liste)
    abgelaufen = saat.app.test_client().get(f"/einladung/{roh2}")
    assert "abgelaufen" in abgelaufen.get_data(as_text=True)

    ungueltig = saat.app.test_client().get("/einladung/einladung_ungueltig")
    assert "ungültig" in ungueltig.get_data(as_text=True)

    offen = saat.app.test_client().get("/registrieren", follow_redirects=False)
    assert offen.status_code in (302, 404)
    einrichten = saat.app.test_client().get("/einrichten", follow_redirects=False)
    assert einrichten.status_code == 302


def test_rollen_und_rechte(umgebung):
    saat.konto.benutzer_anlegen("gaertner", "geheim123", "nutzer", system_admin=False, mandant_id="standard")
    saat.konto.benutzer_anlegen("gartenadmin", "geheim123", "admin", system_admin=False, mandant_id="standard")
    zweiter = zweiter_mandant()

    nutzer = client_fuer("gaertner")
    assert nutzer.get("/einstellungen", follow_redirects=False).status_code == 302
    assert nutzer.get("/benutzer", follow_redirects=False).status_code == 302
    assert nutzer.get("/mandanten", follow_redirects=False).status_code == 302
    assert nutzer.get("/export", follow_redirects=False).status_code == 302
    saatgut_anlegen(nutzer, "Petersilie")
    assert saat.load_data("standard")["saatgut"][0]["name"] == "Petersilie"

    mandant_admin = client_fuer("gartenadmin")
    assert mandant_admin.get("/einstellungen").status_code == 200
    assert mandant_admin.get("/benutzer").status_code == 200
    assert mandant_admin.get("/mandanten", follow_redirects=False).status_code == 302
    fremd = mandant_admin.post("/mandant/wechseln", data={
        "csrf_token": csrf(mandant_admin),
        "mandant_id": zweiter["id"],
    }, follow_redirects=True)
    assert "nicht verfügbar" in fremd.get_data(as_text=True)

    system = client_fuer()
    assert system.get("/mandanten").status_code == 200
    angelegt = system.post("/mandanten", data={"csrf_token": csrf(system, "/mandanten"), "name": "Dritter Garten"})
    assert angelegt.status_code == 302
    assert any(m["name"] == "Dritter Garten" for m in saat.konto.lade_mandanten())

    letzter = system.post(
        f"/benutzer/{saat.konto.finde_nach_name('admin')['id']}/aktiv",
        data={"csrf_token": csrf(system, "/benutzer"), "aktiv": "0", "ebene": "konto"},
        follow_redirects=True,
    )
    assert "letzte System-Administrator" in letzter.get_data(as_text=True)
    assert saat.konto.finde_nach_name("admin")["aktiv"] is True


def test_mandantenwechsel_und_api_token_bindung(umgebung):
    zweiter = zweiter_mandant()
    admin = saat.konto.finde_nach_name("admin")
    saat.konto.mitgliedschaft_setzen(admin["id"], zweiter["id"], "admin", True)
    client = client_fuer()
    seite = client.get("/bestand").get_data(as_text=True)
    assert "mandant_id" in seite

    saatgut_anlegen(client, "Tomate")
    client.post("/mandant/wechseln", data={
        "csrf_token": csrf(client),
        "mandant_id": zweiter["id"],
    })
    saatgut_anlegen(client, "Basilikum")

    client.post("/token", data={
        "csrf_token": csrf(client, "/token"),
        "name": "Zweiter",
        "mandant_id": zweiter["id"],
    })
    token_seite = client.get("/token").get_data(as_text=True)
    roh = token_seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    kopf = {"Authorization": f"Bearer {roh}"}
    liste = client.get("/api/v1/saatgut", headers=kopf).get_json()
    namen = [e["name"] for e in liste["saatgut"]]
    assert namen == ["Basilikum"]
    assert "Tomate" not in namen

    client.post("/mandant/wechseln", data={
        "csrf_token": csrf(client),
        "mandant_id": "standard",
    })
    client.post("/token", data={
        "csrf_token": csrf(client, "/token"),
        "name": "Erster",
        "mandant_id": "standard",
    })
    token_seite = client.get("/token").get_data(as_text=True)
    roh_eins = token_seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    liste_eins = client.get("/api/v1/saatgut", headers={"Authorization": f"Bearer {roh_eins}"}).get_json()
    assert [e["name"] for e in liste_eins["saatgut"]] == ["Tomate"]

    saat.konto.mitgliedschaft_entfernen(admin["id"], zweiter["id"])
    # System-Admin darf den Mandanten weiter nutzen; Mitgliedschaftsentzug allein sperrt den Token nicht.
    weiter = client.get("/api/v1/saatgut", headers=kopf)
    assert weiter.status_code == 200

    saat.konto.benutzer_anlegen("nurzwei", "geheim123", "nutzer", system_admin=False, mandant_id=zweiter["id"])
    zwei = client_fuer("nurzwei")
    zwei.post("/token", data={"csrf_token": csrf(zwei, "/token"), "name": "NurZwei"})
    zwei_seite = zwei.get("/token").get_data(as_text=True)
    roh_zwei = zwei_seite.split('id="neuer-token">', 1)[1].split("<", 1)[0]
    saat.konto.mitgliedschaft_setzen(saat.konto.finde_nach_name("nurzwei")["id"], zweiter["id"], "nutzer", False)
    gesperrt = zwei.get("/api/v1/saatgut", headers={"Authorization": f"Bearer {roh_zwei}"})
    assert gesperrt.status_code == 401


def test_migration_uebernimmt_altbestand(tmp_path, monkeypatch):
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

    saatgut_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    (data_dir / "saatgut.json").write_text(json.dumps({
        "saatgut": [{
            "id": saatgut_id,
            "name": "Tomate",
            "sorte": "Harzfeuer",
            "menge": 10,
            "einheit": "g",
            "fotos": [{"seite": "vorne", "dateiname": f"fotos/{saatgut_id}/vorne.jpg"}],
            "verbrauch": [],
        }]
    }), encoding="utf-8")
    (data_dir / "entwuerfe.json").write_text(json.dumps({
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb": "2026-04-01T10:00:00"
    }), encoding="utf-8")
    (data_dir / "einstellungen.json").write_text(json.dumps({
        "anbieter": "openai",
        "modelle": {"openai": "gpt-4o-mini"},
        "schluessel": {},
    }), encoding="utf-8")
    (data_dir / "benutzer.json").write_text(json.dumps({
        "benutzer": [
            {
                "id": "admin-1",
                "benutzername": "admin",
                "passwort_hash": "x",
                "rolle": "admin",
                "aktiv": True,
                "erstellt_am": "2026-01-01T00:00:00",
            },
            {
                "id": "nutzer-1",
                "benutzername": "gaertner",
                "passwort_hash": "x",
                "rolle": "nutzer",
                "aktiv": True,
                "erstellt_am": "2026-01-01T00:00:00",
            },
        ]
    }), encoding="utf-8")
    (data_dir / "tokens.json").write_text(json.dumps({
        "tokens": [{
            "id": "tok-1",
            "benutzer_id": "admin-1",
            "name": "Alt",
            "hash": "abc",
            "anfang": "saat_alt",
            "widerrufen": False,
        }]
    }), encoding="utf-8")
    sicherungen = data_dir / "sicherungen"
    sicherungen.mkdir()
    (sicherungen / "vor-import.json").write_text("{}", encoding="utf-8")
    foto_ordner = fotos / saatgut_id
    foto_ordner.mkdir()
    (foto_ordner / "vorne.jpg").write_bytes(b"foto")
    extra = fotos / "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    extra.mkdir()
    (extra / "vorne.jpg").write_bytes(b"extra")
    (fotos / "nicht-uuid").mkdir()

    saat.migriere_mandanten()
    saat.migriere_mandanten()

    mandanten = saat.konto.lade_mandanten()
    assert len(mandanten) == 1
    assert mandanten[0]["id"] == "standard"
    assert mandanten[0]["name"] == "Mein Garten"

    admin = saat.konto.finde_nach_name("admin")
    gaertner = saat.konto.finde_nach_name("gaertner")
    assert admin["system_admin"] is True
    assert saat.konto.rolle_im_mandanten(admin, "standard") == "admin"
    assert gaertner.get("system_admin") is False
    assert saat.konto.rolle_im_mandanten(gaertner, "standard") == "nutzer"

    daten = saat.load_data("standard")
    assert daten["saatgut"][0]["name"] == "Tomate"
    assert saat.load_entwuerfe("standard")["bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"]
    assert saat.konto.lade_einstellungen("standard")["anbieter"] == "openai"
    assert saat.konto.lade_tokens()[0]["mandant_id"] == "standard"
    assert os.path.isfile(os.path.join(saat.fotos_dir("standard"), saatgut_id, "vorne.jpg"))
    assert os.path.isfile(os.path.join(saat.fotos_dir("standard"), extra.name, "vorne.jpg"))
    assert os.path.isfile(os.path.join(saat.backup_dir("standard"), "vor-import.json"))
    assert os.path.isfile(data_dir / "saatgut.json")
    assert os.path.isfile(foto_ordner / "vorne.jpg")


def test_einrichten_legt_systemadmin_und_mandant_an(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(saat, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(saat, "SECRET_FILE", str(data_dir / ".secret"))
    monkeypatch.setattr(saat, "LEGACY_DATA_FILE", str(data_dir / "saatgut.json"))
    monkeypatch.setattr(saat, "LEGACY_DRAFT_FILE", str(data_dir / "entwuerfe.json"))
    monkeypatch.setattr(saat, "LEGACY_SETTINGS_FILE", str(data_dir / "einstellungen.json"))
    monkeypatch.setattr(saat, "LEGACY_BACKUP_DIR", str(data_dir / "sicherungen"))
    monkeypatch.setattr(saat, "LEGACY_FOTOS_DIR", str(tmp_path / "fotos"))
    monkeypatch.setattr(saat, "KONTO_LOCK_FILE", str(data_dir / "konto.lock"))
    monkeypatch.setattr(saat, "MIGRATION_LOCK_FILE", str(data_dir / "migration.lock"))
    saat.app.config["TESTING"] = True
    client = saat.app.test_client()
    start = client.get("/einrichten")
    assert start.status_code == 200
    with client.session_transaction() as sess:
        token = sess["csrf_token"]
    antwort = client.post("/einrichten", data={
        "csrf_token": token,
        "mandant_name": "Familiengarten",
        "benutzername": "chefin",
        "passwort": "geheim123",
    })
    assert antwort.status_code == 302
    mandant = saat.konto.finde_mandant("standard")
    assert mandant["name"] == "Familiengarten"
    chefin = saat.konto.finde_nach_name("chefin")
    assert chefin["system_admin"] is True
    assert saat.konto.rolle_im_mandanten(chefin, "standard") == "admin"
