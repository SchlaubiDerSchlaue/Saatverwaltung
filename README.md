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

Danach im Browser `http://127.0.0.1:8765` öffnen. Beim ersten Start legst du den ersten System-Administrator und den ersten Mandanten (Garten oder Haushalt) an. Es gibt keine offene Selbstregistrierung. Weitere Mandanten und Konten legt der System-Administrator an oder verschickt Einladungslinks. Ein Mandant kann mehrere Benutzer haben, damit sich mehrere Personen einen Garten teilen. Wer mehreren Mandanten angehört, wechselt den aktiven Garten in der Navigation.

Unter „Beete“ verwaltest du normale Beete, Hochbeete, Gewächshäuser und Kübel. Zu jedem Beet lässt sich ein Foto ablegen, damit du es wiedererkennst. In einem Beet trägst du Saatgut aus dem eigenen Bestand ein, auch mehrere Sorten gleichzeitig. Jede Bepflanzung hat einen Status: geplant, ausgesät, ausgepflanzt oder abgeerntet. Die Einträge gehören zu einer Saison. Über den Jahreswechsler siehst du die aktuelle Saison und die Historie früherer Jahre. Das Anlegen einer Bepflanzung verringert den Saatgutbestand nicht.

Globale Dateien liegen in `data/`: `mandanten.json`, `benutzer.json`, `einladungen.json`, `tokens.json`. Bestand, Beete, Entwürfe, KI-Einstellungen, Sicherungen und Fotos liegen getrennt unter `data/mandanten/<mandant_id>/`. Fotos sind nur nach Anmeldung und nur im eigenen Mandanten über `/fotos/...` erreichbar. Über „Sicherung“ lädt ein Mandanten-Administrator ein ZIP mit Bestand, Beeten und Fotos herunter und spielt es später wieder ein. Ältere Sicherungen ohne `beete.json` bleiben einspielbar und lassen vorhandene Beete unverändert.

Beim ersten Start nach dem Update übernimmt die App vorhandene Einzelbestände automatisch in den Mandanten „Mein Garten“.

## Optionale Erkennung

Für Textvorschläge aus Fotos:

```bash
sudo apt install tesseract-ocr tesseract-ocr-deu
```

Die App dreht Handyfotos vor dem Lesen und übernimmt Vorschläge erst nach Bestätigung.

Für „Mit KI auslesen“ hinterlegt der Mandanten-Administrator unter Einstellungen den Schlüssel für Claude, OpenAI oder OpenRouter und wählt den aktiven Anbieter. Die Zugänge gelten nur für den aktuellen Mandanten. Alternativ gelten `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` und `OPENROUTER_API_KEY`. Die alte Datei `.env/claude-key.txt` bleibt für Claude möglich. Ohne Schlüssel funktioniert die manuelle Erfassung.

## API

Unter API-Token einen Token erzeugen. Der Token gilt nur für den gewählten Mandanten. Die API erwartet `Authorization: Bearer <token>`.

- `GET /api/v1/saatgut` listet den Bestand, optional mit `?suche=`
- `POST /api/v1/saatgut` legt einen Eintrag an
- `GET`, `PATCH` und `DELETE /api/v1/saatgut/<id>`
- `POST /api/v1/saatgut/<id>/verbrauch`
- `GET /api/v1/beete` listet die Beete, optional mit `?suche=`
- `POST /api/v1/beete` legt ein Beet an
- `GET`, `PATCH` und `DELETE /api/v1/beete/<id>`
- `POST /api/v1/beete/<id>/bepflanzungen` trägt eine oder mehrere Saaten ein
- `PATCH` und `DELETE /api/v1/beete/<id>/bepflanzungen/<pflanzung_id>`
- `GET`, `POST` und `DELETE /api/v1/beete/<id>/foto`
- `GET /api/v1/ki` zeigt Anbieter und Modell, ohne Schlüssel

## MCP

Dieselben API-Token gelten für MCP unter `/mcp` (Streamable HTTP, JSON-RPC per POST). Die Verbindung bleibt in der Flask-App, ohne Extra-Prozess. Antworten sind zustandslos als JSON, passend zu Gunicorn. Ohne gültigen Token antwortet der Endpunkt mit `401` und `WWW-Authenticate`.

Werkzeuge: Saatgut auflisten, holen, anlegen, aktualisieren und Verbrauch buchen; Beete mit Bepflanzungen je Saison listen, ein Beet holen, Bepflanzung anlegen und den Status setzen. Löschen ist über MCP nicht möglich.

Cursor und andere Clients mit URL und Header:

```json
{
  "mcpServers": {
    "saatverwaltung": {
      "url": "https://saat.truthfinancial.de/mcp",
      "headers": {
        "Authorization": "Bearer saat_DEIN_TOKEN"
      }
    }
  }
}
```

Claude Desktop über `npx mcp-remote`:

```json
{
  "mcpServers": {
    "saatverwaltung": {
      "command": "npx",
      "args": [
        "mcp-remote",
        "https://saat.truthfinancial.de/mcp",
        "--header",
        "Authorization: Bearer saat_DEIN_TOKEN"
      ]
    }
  }
}
```

Lokal die URL `http://127.0.0.1:8765/mcp` verwenden. Unter Windows den Header in `args` ohne Leerzeichen um den Doppelpunkt schreiben: `Authorization:Bearer saat_DEIN_TOKEN`.

## Schutz

Nach dem ersten Administrator ist die Oberfläche nur nach Anmeldung erreichbar. Passwörter, API-Token und Einladungslinks werden nur als Hash gespeichert. KI-Schlüssel liegen verschlüsselt je Mandant unter `data/mandanten/`. `SECRET_KEY` kann gesetzt werden, sonst erzeugt die App einen lokalen Schlüssel unter `data/`. Derselbe Schlüssel entschlüsselt die gespeicherten KI-Zugänge.

Die Sitzungscookies sind `HttpOnly` und `SameSite=Lax`. Bei HTTPS setzt die App zusätzlich `Secure`. Hinter Caddy erkennt sie HTTPS über `X-Forwarded-Proto`. Lokal unter `http://127.0.0.1` bleibt `Secure` aus, damit die Anmeldung im Browser funktioniert. Mit `SESSION_COOKIE_SECURE=1` oder `SESSION_COOKIE_SECURE=0` lässt sich das Flag erzwingen.

Caddy beendet TLS und reicht `X-Forwarded-For` sowie `X-Forwarded-Proto` an Gunicorn weiter. Die App übernimmt diese Angaben, wenn die Verbindung von `127.0.0.1` oder `::1` kommt. Steht der Proxy auf einem anderen Rechner, `TRUST_PROXY=1` setzen. `TRUST_PROXY=0` ignoriert die Header.

Nach fünf fehlgeschlagenen Anmeldungen innerhalb von 15 Minuten ist die Anmeldung für diese Adresse und diesen Benutzernamen 15 Minuten gesperrt. Die Zähler liegen unter `data/anmeldeversuche.json` und gelten für alle Worker. Eine erfolgreiche Anmeldung setzt sie zurück. Nach Ablauf der Sperre ist ein neuer Versuch möglich.
