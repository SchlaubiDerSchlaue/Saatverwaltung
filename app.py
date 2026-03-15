import json
import os
import re
import tempfile
import uuid
from datetime import date, datetime

from flask import Flask, flash, redirect, render_template, request, url_for

app = Flask(__name__)
app.secret_key = "saatverwaltung-secret-key"
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

DATA_FILE = os.path.join(os.path.dirname(__file__), "data", "saatgut.json")
FOTOS_DIR = os.path.join(os.path.dirname(__file__), "static", "fotos")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
        data = {"saatgut": []}
        save_data(data)
        return data
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    for e in data.get("saatgut", []):
        e.setdefault("fotos", [])
    return data


def save_data(data: dict) -> None:
    dir_ = os.path.dirname(DATA_FILE)
    fd, tmp_path = tempfile.mkstemp(dir=dir_, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, DATA_FILE)
    except Exception:
        os.unlink(tmp_path)
        raise


def find_by_id(liste: list, id_: str) -> dict | None:
    return next((e for e in liste if e["id"] == id_), None)


def berechne_verbleibend(eintrag: dict) -> float:
    verbraucht = sum(v["menge"] for v in eintrag.get("verbrauch", []))
    return eintrag["menge"] - verbraucht


def ist_niedrig(eintrag: dict) -> bool:
    verbleibend = berechne_verbleibend(eintrag)
    return verbleibend <= 0.2 * eintrag["menge"]


def ist_abgelaufen(eintrag: dict) -> bool:
    if not eintrag.get("ablaufdatum"):
        return False
    return eintrag["ablaufdatum"] < date.today().isoformat()


# --- Routen ---

@app.route("/")
def index():
    return redirect(url_for("bestand"))


@app.route("/bestand")
def bestand():
    data = load_data()
    suche = request.args.get("suche", "").strip().lower()
    filter_status = request.args.get("filter_status", "alle")
    eintraege = data["saatgut"]
    if suche:
        eintraege = [
            e for e in eintraege
            if suche in e["name"].lower() or suche in e.get("sorte", "").lower()
        ]
    if filter_status == "abgelaufen":
        eintraege = [e for e in eintraege if ist_abgelaufen(e)]
    elif filter_status == "niedrig":
        eintraege = [e for e in eintraege if ist_niedrig(e)]
    eintraege_angereichert = []
    for e in eintraege:
        verbleibend = berechne_verbleibend(e)
        eintraege_angereichert.append({
            **e,
            "verbleibend": verbleibend,
            "niedrig": ist_niedrig(e),
            "abgelaufen": ist_abgelaufen(e),
        })
    return render_template("index.html", eintraege=eintraege_angereichert, suche=suche,
                           filter_status=filter_status)


@app.route("/saatgut/neu", methods=["GET", "POST"])
def saatgut_neu():
    if request.method == "POST":
        foto_id = request.form.get("foto_id", "").strip()
        batch = request.form.get("batch", "0").strip()
        try:
            batch_count = int(request.form.get("batch_count", "0"))
        except ValueError:
            batch_count = 0
        name = request.form.get("name", "").strip()
        menge_str = request.form.get("menge", "").strip()
        einheit = request.form.get("einheit", "").strip()
        if not name or not menge_str or not einheit:
            flash("Name, Menge und Einheit sind Pflichtfelder.", "danger")
            return render_template("saatgut_form.html", eintrag=request.form, modus="neu",
                                   foto_id=foto_id, batch=batch, batch_count=batch_count,
                                   form_action=url_for("saatgut_neu"))
        try:
            menge = float(menge_str.replace(",", "."))
        except ValueError:
            flash("Menge muss eine Zahl sein.", "danger")
            return render_template("saatgut_form.html", eintrag=request.form, modus="neu",
                                   foto_id=foto_id, batch=batch, batch_count=batch_count,
                                   form_action=url_for("saatgut_neu"))
        ablaufdatum_raw = request.form.get("ablaufdatum", "").strip()
        ablaufdatum = (ablaufdatum_raw + "-01") if ablaufdatum_raw else None
        jetzt = datetime.now().isoformat(timespec="seconds")
        entry_id = foto_id if foto_id else str(uuid.uuid4())
        fotos = []
        if foto_id:
            foto_dir = os.path.join(FOTOS_DIR, foto_id)
            if os.path.isdir(foto_dir):
                for filename in sorted(os.listdir(foto_dir)):
                    ext = os.path.splitext(filename)[1].lower()
                    if ext in ALLOWED_EXTENSIONS:
                        seite = "vorne" if filename.startswith("vorne") else "hinten"
                        fotos.append({
                            "seite": seite,
                            "dateiname": f"fotos/{foto_id}/{filename}",
                            "hochgeladen_am": jetzt,
                        })
        eintrag = {
            "id": entry_id,
            "name": name,
            "sorte": request.form.get("sorte", "").strip(),
            "menge": menge,
            "einheit": einheit,
            "ablaufdatum": ablaufdatum,
            "herkunft": request.form.get("herkunft", "").strip(),
            "notizen": request.form.get("notizen", "").strip(),
            "erstellt_am": jetzt,
            "geaendert_am": jetzt,
            "verbrauch": [],
            "fotos": fotos,
        }
        data = load_data()
        data["saatgut"].append(eintrag)
        save_data(data)
        if batch == "1":
            new_count = batch_count + 1
            flash(f"Eintrag {new_count} gespeichert – weiter mit nächstem oder Fertig drücken.", "success")
            return redirect(url_for("saatgut_neu_via_foto", batch=1, count=new_count))
        flash(f'"{name}" wurde erfasst.', "success")
        return redirect(url_for("bestand"))
    return render_template("saatgut_form.html", eintrag={}, modus="neu")


@app.route("/saatgut/<id_>/bearbeiten", methods=["GET", "POST"])
def saatgut_bearbeiten(id_):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        menge_str = request.form.get("menge", "").strip()
        einheit = request.form.get("einheit", "").strip()
        if not name or not menge_str or not einheit:
            flash("Name, Menge und Einheit sind Pflichtfelder.", "danger")
            return render_template("saatgut_form.html", eintrag={**eintrag, **request.form}, modus="bearbeiten")
        try:
            menge = float(menge_str.replace(",", "."))
        except ValueError:
            flash("Menge muss eine Zahl sein.", "danger")
            return render_template("saatgut_form.html", eintrag={**eintrag, **request.form}, modus="bearbeiten")
        eintrag["name"] = name
        eintrag["sorte"] = request.form.get("sorte", "").strip()
        eintrag["menge"] = menge
        eintrag["einheit"] = einheit
        ablaufdatum_raw = request.form.get("ablaufdatum", "").strip()
        eintrag["ablaufdatum"] = (ablaufdatum_raw + "-01") if ablaufdatum_raw else None
        eintrag["herkunft"] = request.form.get("herkunft", "").strip()
        eintrag["notizen"] = request.form.get("notizen", "").strip()
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        flash(f'"{name}" wurde aktualisiert.', "success")
        return redirect(url_for("bestand"))
    return render_template("saatgut_form.html", eintrag=eintrag, modus="bearbeiten")


@app.route("/saatgut/<id_>/loeschen", methods=["POST"])
def saatgut_loeschen(id_):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    data["saatgut"] = [e for e in data["saatgut"] if e["id"] != id_]
    save_data(data)
    flash(f'"{eintrag["name"]}" wurde gelöscht.', "success")
    return redirect(url_for("bestand"))


@app.route("/saatgut/<id_>/verbrauch", methods=["GET", "POST"])
def verbrauch_buchen(id_):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    verbleibend = berechne_verbleibend(eintrag)
    if request.method == "POST":
        datum = request.form.get("datum", "").strip()
        menge_str = request.form.get("menge", "").strip()
        zweck = request.form.get("zweck", "").strip()
        if not datum or not menge_str:
            flash("Datum und Menge sind Pflichtfelder.", "danger")
            return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend,
                                   today=date.today().isoformat())
        try:
            menge = float(menge_str.replace(",", "."))
        except ValueError:
            flash("Menge muss eine Zahl sein.", "danger")
            return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend,
                                   today=date.today().isoformat())
        if menge <= 0:
            flash("Menge muss größer als 0 sein.", "danger")
            return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend,
                                   today=date.today().isoformat())
        if menge > verbleibend:
            flash(f"Menge überschreitet die verbleibende Menge ({verbleibend} {eintrag['einheit']}).", "danger")
            return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend,
                                   today=date.today().isoformat())
        eintrag.setdefault("verbrauch", []).append({
            "datum": datum,
            "menge": menge,
            "zweck": zweck,
        })
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        flash(f"Verbrauch von {menge} {eintrag['einheit']} wurde gebucht.", "success")
        return redirect(url_for("bestand"))
    return render_template("verbrauch_form.html", eintrag=eintrag, verbleibend=verbleibend,
                           today=date.today().isoformat())


@app.route("/saatgut/<id_>/fotos", methods=["GET", "POST"])
def fotos_verwalten(id_):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    if request.method == "POST":
        seite = request.form.get("seite", "").strip()
        if seite not in ("vorne", "hinten"):
            flash("Ungültige Seite.", "danger")
            return redirect(url_for("fotos_verwalten", id_=id_))
        datei = request.files.get("foto")
        if not datei or datei.filename == "":
            flash("Keine Datei ausgewählt.", "danger")
            return redirect(url_for("fotos_verwalten", id_=id_))
        ext = os.path.splitext(datei.filename)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            flash("Nur JPG, PNG und WebP sind erlaubt.", "danger")
            return redirect(url_for("fotos_verwalten", id_=id_))
        zielverz = os.path.join(FOTOS_DIR, id_)
        os.makedirs(zielverz, exist_ok=True)
        dateiname = f"{seite}.jpg" if ext in (".jpg", ".jpeg") else f"{seite}{ext}"
        zielpfad = os.path.join(zielverz, dateiname)
        datei.save(zielpfad)
        rel_pfad = f"fotos/{id_}/{dateiname}"
        fotos = eintrag.setdefault("fotos", [])
        fotos[:] = [f for f in fotos if f["seite"] != seite]
        fotos.append({
            "seite": seite,
            "dateiname": rel_pfad,
            "hochgeladen_am": datetime.now().isoformat(timespec="seconds"),
        })
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        flash(f"Foto ({seite}) wurde hochgeladen.", "success")
        return redirect(url_for("fotos_verwalten", id_=id_))
    return render_template("fotos_form.html", eintrag=eintrag)


@app.route("/saatgut/<id_>/fotos/<seite>/loeschen", methods=["POST"])
def foto_loeschen(id_, seite):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    fotos = eintrag.get("fotos", [])
    foto = next((f for f in fotos if f["seite"] == seite), None)
    if foto:
        dateipfad = os.path.join(os.path.dirname(__file__), "static", foto["dateiname"])
        if os.path.exists(dateipfad):
            os.remove(dateipfad)
        eintrag["fotos"] = [f for f in fotos if f["seite"] != seite]
        eintrag["geaendert_am"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        flash(f"Foto ({seite}) wurde gelöscht.", "success")
    return redirect(url_for("fotos_verwalten", id_=id_))


@app.route("/saatgut/<id_>/fotos/analysieren", methods=["POST"])
def fotos_analysieren(id_):
    data = load_data()
    eintrag = find_by_id(data["saatgut"], id_)
    if eintrag is None:
        flash("Saatgut nicht gefunden.", "danger")
        return redirect(url_for("bestand"))
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        flash("Tesseract/pytesseract ist nicht installiert. Bitte 'pip install pytesseract Pillow' und 'sudo apt install tesseract-ocr tesseract-ocr-deu' ausführen.", "danger")
        return redirect(url_for("fotos_verwalten", id_=id_))

    fotos = eintrag.get("fotos", [])
    if not fotos:
        flash("Keine Fotos vorhanden für OCR-Analyse.", "danger")
        return redirect(url_for("fotos_verwalten", id_=id_))

    rohtext_teile = []
    for foto in fotos:
        pfad = os.path.join(os.path.dirname(__file__), "static", foto["dateiname"])
        if os.path.exists(pfad):
            try:
                img = Image.open(pfad)
                text = pytesseract.image_to_string(img, lang="deu")
                rohtext_teile.append(text)
            except Exception as e:
                flash(f"OCR-Fehler bei {foto['seite']}: {e}", "warning")

    if not rohtext_teile:
        flash("OCR konnte keinen Text erkennen.", "danger")
        return redirect(url_for("fotos_verwalten", id_=id_))

    rohtext = "\n".join(rohtext_teile)
    zeilen = [z.strip() for z in rohtext.splitlines() if z.strip()]

    # Ablaufdatum extrahieren (YYYY-MM für type="month")
    ablaufdatum = ""
    for m in re.finditer(r"(\d{2})[./](\d{4})", rohtext):
        ablaufdatum = f"{m.group(2)}-{m.group(1)}"
        break
    if not ablaufdatum:
        for m in re.finditer(r"(\d{2})[./](\d{2})[./](\d{4})", rohtext):
            ablaufdatum = f"{m.group(3)}-{m.group(2)}"
            break

    # Herkunft: erste Zeile als Markenname-Kandidat
    herkunft = zeilen[0] if zeilen else eintrag.get("herkunft", "")

    # Name + Sorte: längster zusammenhängender Block
    name = eintrag.get("name", "")
    sorte = eintrag.get("sorte", "")
    if len(zeilen) > 1:
        name = zeilen[1]
    if len(zeilen) > 2:
        sorte = zeilen[2]

    ablaufdatum_existing = eintrag.get("ablaufdatum", "") or ""
    vorausgefuellt = {
        **eintrag,
        "name": name,
        "sorte": sorte,
        "ablaufdatum": ablaufdatum or ablaufdatum_existing[:7],
        "herkunft": herkunft,
    }
    return render_template(
        "saatgut_form.html",
        eintrag=vorausgefuellt,
        modus="bearbeiten",
        ocr_text=rohtext,
        form_action=url_for("saatgut_bearbeiten", id_=id_),
    )


@app.route("/saatgut/batch")
def saatgut_batch():
    return render_template("batch_start.html")


@app.route("/saatgut/neu/via-foto", methods=["GET", "POST"])
def saatgut_neu_via_foto():
    if request.method == "POST":
        foto_id = request.form.get("foto_id", "").strip() or str(uuid.uuid4())
        batch = request.form.get("batch", "0").strip()
        try:
            batch_count = int(request.form.get("batch_count", "0"))
        except ValueError:
            batch_count = 0

        vorne = request.files.get("foto_vorne")
        hinten = request.files.get("foto_hinten")
        if (not vorne or vorne.filename == "") and (not hinten or hinten.filename == ""):
            flash("Mindestens ein Foto ist erforderlich.", "danger")
            return render_template("foto_neu_form.html", foto_id=foto_id, batch=batch,
                                   batch_count=batch_count)

        zielverz = os.path.join(FOTOS_DIR, foto_id)
        os.makedirs(zielverz, exist_ok=True)
        gespeicherte_pfade = []
        for seite, datei in [("vorne", vorne), ("hinten", hinten)]:
            if not datei or datei.filename == "":
                continue
            ext = os.path.splitext(datei.filename)[1].lower()
            if ext not in ALLOWED_EXTENSIONS:
                ext = ".jpg"
            dateiname = f"{seite}{ext}"
            zielpfad = os.path.join(zielverz, dateiname)
            datei.save(zielpfad)
            gespeicherte_pfade.append(zielpfad)

        # OCR
        name, sorte, herkunft, ablaufdatum, rohtext = "", "", "", "", ""
        try:
            import pytesseract
            from PIL import Image
            rohtext_teile = []
            for pfad in gespeicherte_pfade:
                try:
                    img = Image.open(pfad)
                    text = pytesseract.image_to_string(img, lang="deu")
                    rohtext_teile.append(text)
                except Exception as e:
                    flash(f"OCR-Fehler: {e}", "warning")
            if rohtext_teile:
                rohtext = "\n".join(rohtext_teile)
                zeilen = [z.strip() for z in rohtext.splitlines() if z.strip()]
                for m in re.finditer(r"(\d{2})[./](\d{4})", rohtext):
                    ablaufdatum = f"{m.group(2)}-{m.group(1)}"
                    break
                if not ablaufdatum:
                    for m in re.finditer(r"(\d{2})[./](\d{2})[./](\d{4})", rohtext):
                        ablaufdatum = f"{m.group(3)}-{m.group(2)}"
                        break
                herkunft = zeilen[0] if zeilen else ""
                if len(zeilen) > 1:
                    name = zeilen[1]
                if len(zeilen) > 2:
                    sorte = zeilen[2]
        except ImportError:
            flash("Tesseract nicht installiert – Felder bitte manuell ausfüllen.", "warning")

        vorausgefuellt = {
            "name": name,
            "sorte": sorte,
            "herkunft": herkunft,
            "ablaufdatum": ablaufdatum,
            "menge": "",
            "einheit": "g",
            "notizen": "",
        }
        return render_template(
            "saatgut_form.html",
            eintrag=vorausgefuellt,
            modus="neu",
            ocr_text=rohtext or None,
            foto_id=foto_id,
            batch=batch,
            batch_count=batch_count,
            form_action=url_for("saatgut_neu"),
        )

    # GET
    foto_id = str(uuid.uuid4())
    batch = request.args.get("batch", "0")
    try:
        batch_count = int(request.args.get("count", "0"))
    except ValueError:
        batch_count = 0
    return render_template("foto_neu_form.html", foto_id=foto_id, batch=batch,
                           batch_count=batch_count)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
