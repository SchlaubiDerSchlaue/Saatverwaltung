import os
import sys
from html.parser import HTMLParser

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as saat


TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
BILD_ACCEPT = "image/jpeg,image/png,image/webp"


class DateiFelder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.felder = []
        self._wahl = None
        self._tiefe = 0

    def handle_starttag(self, tag, attrs):
        werte = dict(attrs)
        if self._wahl is not None and tag == "div":
            self._tiefe += 1
        if tag == "div" and "data-foto-wahl" in werte:
            self._wahl = {"kamera": [], "galerie": [], "ziel": []}
            self._tiefe = 1
        if tag != "input" or werte.get("type") != "file":
            return
        self.felder.append(werte)
        if self._wahl is None:
            return
        if "data-foto-kamera" in werte:
            self._wahl["kamera"].append(werte)
        elif "data-foto-galerie" in werte:
            self._wahl["galerie"].append(werte)
        elif "foto-wahl-datei" in (werte.get("class") or ""):
            self._wahl["ziel"].append(werte)

    def handle_endtag(self, tag):
        if tag != "div" or self._wahl is None:
            return
        self._tiefe -= 1
        if self._tiefe <= 0:
            self.felder.append({"_gruppe": self._wahl})
            self._wahl = None
            self._tiefe = 0


def parse_dateifelder(html):
    parser = DateiFelder()
    parser.feed(html)
    gruppen = [feld["_gruppe"] for feld in parser.felder if "_gruppe" in feld]
    felder = [feld for feld in parser.felder if "_gruppe" not in feld]
    return felder, gruppen


def bildfelder(felder):
    return [feld for feld in felder if "image/" in (feld.get("accept") or "")]


def test_vorlagen_zwingen_kein_foto_nur_per_kamera():
    for name in os.listdir(TEMPLATES):
        if not name.endswith(".html"):
            continue
        html = open(os.path.join(TEMPLATES, name), encoding="utf-8").read()
        if 'type="file"' not in html and "foto_wahl(" not in html:
            continue
        if name == "_foto_wahl.html":
            assert 'capture="environment"' in html
            assert "data-foto-galerie" in html
            assert "data-foto-kamera" in html
            assert "Foto aufnehmen" in html
            assert "Aus Galerie wählen" in html
            assert BILD_ACCEPT in html
            continue
        if "foto_wahl(" in html:
            assert 'capture="' not in html
            continue
        felder, _gruppen = parse_dateifelder(html)
        for feld in bildfelder(felder):
            assert "capture" not in feld, f"{name} erzwingt die Kamera ohne Galerie-Alternative"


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


def csrf(client, pfad="/bestand"):
    client.get(pfad)
    with client.session_transaction() as sess:
        return sess["csrf_token"]


def saatgut_anlegen(client):
    antwort = client.post("/saatgut/neu", data={
        "csrf_token": csrf(client),
        "name": "Tomate",
        "menge": "10",
        "einheit": "g",
        "sorte": "Harzfeuer",
        "herkunft": "",
        "ablaufdatum": "",
        "notizen": "",
    })
    assert antwort.status_code == 302
    return saat.load_data()["saatgut"][0]


def beet_anlegen(client):
    antwort = client.post("/beete/neu", data={
        "csrf_token": csrf(client, "/beete/neu"),
        "name": "Hochbeet Nord",
        "typ": "hochbeet",
        "groesse": "",
        "standort": "",
        "notizen": "",
    })
    assert antwort.status_code == 302
    return saat.beete.load_beete()["beete"][0]


def pruefe_foto_seite(html, erwartete_ziele):
    assert "Foto aufnehmen" in html
    assert "Aus Galerie wählen" in html
    felder, gruppen = parse_dateifelder(html)
    fotos = bildfelder(felder)
    assert fotos
    for feld in fotos:
        assert feld.get("accept") == BILD_ACCEPT
        if "capture" in feld:
            assert "data-foto-kamera" in feld
            assert "name" not in feld
    assert len(gruppen) == erwartete_ziele
    ziele = []
    for gruppe in gruppen:
        assert len(gruppe["ziel"]) == 1
        assert len(gruppe["kamera"]) == 1
        assert len(gruppe["galerie"]) == 1
        ziel = gruppe["ziel"][0]
        kamera = gruppe["kamera"][0]
        galerie = gruppe["galerie"][0]
        assert "capture" not in ziel
        assert kamera.get("capture") == "environment"
        assert "capture" not in galerie
        assert ziel.get("accept") == BILD_ACCEPT
        ziele.append(ziel)
    return ziele


def test_saatgut_neu_bietet_kamera_und_galerie(client):
    html = client.get("/saatgut/neu").get_data(as_text=True)
    ziele = pruefe_foto_seite(html, 2)
    ids = {ziel.get("id") for ziel in ziele}
    assert ids == {"foto_vorne", "foto_hinten"}
    assert 'id="foto_vorne"' in html
    assert 'id="foto_hinten"' in html
    assert "preview_vorne" in html
    js = client.get("/static/app.js").get_data(as_text=True)
    assert "data-foto-galerie" in js
    assert "Aus Galerie wählen" in html
    assert "DataTransfer" in js


def test_saatgut_bearbeiten_und_fotoseite_bieten_galerie(client):
    eintrag = saatgut_anlegen(client)
    bearbeiten = client.get(f"/saatgut/{eintrag['id']}/bearbeiten").get_data(as_text=True)
    fotos = client.get(f"/saatgut/{eintrag['id']}/fotos").get_data(as_text=True)
    for html in (bearbeiten, fotos):
        ziele = pruefe_foto_seite(html, 2)
        assert all(ziel.get("name") == "foto" for ziel in ziele)


def test_beetfoto_bietet_kamera_und_galerie(client):
    beet = beet_anlegen(client)
    html = client.get(f"/beete/{beet['id']}").get_data(as_text=True)
    ziele = pruefe_foto_seite(html, 1)
    assert ziele[0].get("name") == "foto"
    assert ziele[0].get("id") == "beet_foto"
