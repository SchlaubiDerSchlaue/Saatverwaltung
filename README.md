# Saatverwaltung

Flask-App für den eigenen Saatgutbestand. Tütchen lassen sich erfassen, suchen, verbrauchen und mit Fotos der Vorder- und Rückseite ablegen. Name, Sorte, Herkunft und Notizen sind durchsuchbar. Abgelaufene Tütchen und niedriger Bestand werden markiert.

Ein Ablaufmonat gilt bis zum Monatsende. Als niedriger Bestand gilt, wenn höchstens 20 % der Ausgangsmenge übrig sind.

## Lokal starten

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run -h 127.0.0.1 -p 8765
```

Danach im Browser `http://127.0.0.1:8765` öffnen. Beim ersten Start legst du einen Administrator an. Weitere Benutzer, API-Token und KI-Zugänge stehen danach in der Navigation.

Der Bestand liegt in `data/saatgut.json`, die Fotos unter `static/fotos/`. Beides bleibt lokal. Über „Sicherung“ lässt sich ein ZIP mit Bestand und Fotos herunterladen und später wieder einspielen.

## Optionale Erkennung

Für Textvorschläge aus Fotos:

```bash
sudo apt install tesseract-ocr tesseract-ocr-deu
```

Die App dreht Handyfotos vor dem Lesen und übernimmt Vorschläge erst nach Bestätigung.

Für „Mit KI auslesen“ unter Einstellungen den Schlüssel für Claude, OpenAI oder OpenRouter hinterlegen und den aktiven Anbieter wählen. Alternativ gelten `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` und `OPENROUTER_API_KEY`. Die alte Datei `.env/claude-key.txt` bleibt für Claude möglich. Ohne Schlüssel funktioniert die manuelle Erfassung.

## API

Unter API-Token einen Token erzeugen. Die API erwartet `Authorization: Bearer <token>`.

- `GET /api/v1/saatgut` listet den Bestand, optional mit `?suche=`
- `POST /api/v1/saatgut` legt einen Eintrag an
- `GET`, `PATCH` und `DELETE /api/v1/saatgut/<id>`
- `POST /api/v1/saatgut/<id>/verbrauch`
- `GET /api/v1/ki` zeigt Anbieter und Modell, ohne Schlüssel

## Schutz

Nach dem ersten Administrator ist die Oberfläche nur nach Anmeldung erreichbar. Passwörter und API-Token werden nur als Hash gespeichert. KI-Schlüssel liegen verschlüsselt unter `data/`. `SECRET_KEY` kann gesetzt werden, sonst erzeugt die App einen lokalen Schlüssel unter `data/`. Derselbe Schlüssel entschlüsselt die gespeicherten KI-Zugänge.

Die Sitzungscookies sind `HttpOnly` und `SameSite=Lax`. Bei HTTPS setzt die App zusätzlich `Secure`. Hinter Caddy erkennt sie HTTPS über `X-Forwarded-Proto`. Lokal unter `http://127.0.0.1` bleibt `Secure` aus, damit die Anmeldung im Browser funktioniert. Mit `SESSION_COOKIE_SECURE=1` oder `SESSION_COOKIE_SECURE=0` lässt sich das Flag erzwingen.

Caddy beendet TLS und reicht `X-Forwarded-For` sowie `X-Forwarded-Proto` an Gunicorn weiter. Die App übernimmt diese Angaben, wenn die Verbindung von `127.0.0.1` oder `::1` kommt. Steht der Proxy auf einem anderen Rechner, `TRUST_PROXY=1` setzen. `TRUST_PROXY=0` ignoriert die Header.

Nach fünf fehlgeschlagenen Anmeldungen innerhalb von 15 Minuten ist die Anmeldung für diese Adresse und diesen Benutzernamen 15 Minuten gesperrt. Die Zähler liegen unter `data/anmeldeversuche.json` und gelten für alle Worker. Eine erfolgreiche Anmeldung setzt sie zurück. Nach Ablauf der Sperre ist ein neuer Versuch möglich.
