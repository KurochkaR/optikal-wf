# Social-Media-Workflow für einen fiktiven Optiker (Prototyp)

Alle Daten sind synthetisch („Blickwerk Beispiel“, Links unter `example.com`). Es gibt keine echten Konten, keinen Versand, keine Veröffentlichung.

## Status: was ist ausgeführt, simuliert, nur konzipiert?

| Bereich | Status                                                                                                                     |
|---|----------------------------------------------------------------------------------------------------------------------------|
| Wochenplan (5 Ideen, 3 Prio, 2 Reserve), Kapazitätsprüfung, Validierung | **ausgeführt** (Tests grün)                                                                                                |
| Produktionsbriefing W-01 (vollständig), W-02/W-03 (kurz) | **ausgeführt** (Inhalt kommt aus festen Testantworten, Struktur wird validiert)                                            |
| Zustände Entwurf → zur Prüfung → freigegeben → übergeben, versionsgebundene Freigabe | **ausgeführt**                                                                                                             |
| Idempotente Übergabe, Wochenübersicht als Textdatei | **ausgeführt** (Datei in `outbox/`, Text-Datei)                                                                            |
| KI-Ausgaben (Plan, Briefing) | **simuliert** (`MockAIProvider`, feste Antworten, austauschbar)                                                            |
| Publishing-Schnittstelle | **simuliert** (JSON-Payload in `outbox/`, Status `UEBERGEBEN_SIMULIERT`)                                                   |
| E-Mail-Versand | **nicht umgesetzt** (nur Textdatei)                                                                                        |
| FastAPI-Schicht (`app/main.py`, `tests/test_api.py`) | Implementiert und über Docker **ausgeführt**. API-Endpunkte und Anwendungsstart innerhalb der Containerumgebung überprüft. |
| Erfolgsmessung, Wirtschaftlichkeit, Kommentare, Betrieb, Kapazität/Beratungstermine | **nur konzipiert** (siehe unten)                                                                                           |

## Start

### Mit Docker & Docker Compose (empfohlen, inkl. PostgreSQL)

```bash
cp .env.example .env                    # optional
docker compose up --build               # App: http://127.0.0.1:8000/docs, DB: localhost:5432
```

### Lokal (Python)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload          # Doku: http://127.0.0.1:8000/docs
python -m unittest -v                  # Kern-, Validierungs-, DB- und API-Tests
python -m scripts.demo                 # Beispiellauf ohne Server, schreibt beispielausgaben/
```

Ist `DATABASE_URL` gesetzt (z. B. `postgresql+psycopg://optiker:optiker@localhost:5432/optiker_workflow`), speichert der Workflow Pläne, Briefings, Beiträge, Übergaben (idempotent per Primary Key) und Berichte in PostgreSQL (`scripts/init_db.py` legt Tabellen bei Bedarf manuell an; der Server übernimmt das automatisch beim Start). Ohne `DATABASE_URL` wird lokal in `WORKFLOW_DATA_DIR` (`runtime/state.json` + `outbox/`) gespeichert.

Typischer Ablauf über die API: `POST /plan/generate` → `POST /posts/W-01/draft` → `PATCH /posts/W-01` (Medienreferenzen) → `POST /posts/W-01/submit` → `POST /posts/W-01/approve` (mit `content_hash` aus `GET /posts/W-01`) → `POST /posts/W-01/publish` → `GET /report/week`.

## Architektur

```
data/input.json            strukturierte Eingabe (validiert über Pydantic InputConfig)
data/mock_ai/*.json        feste, gekennzeichnete Testantworten der „KI“
app/config.py              Pydantic-Settings (DATABASE_URL, Pfade, AI_PROVIDER)
app/schemas.py             Pydantic-v2-Schemas für Eingabe, Plan, Briefing, Übergabe und API
app/models.py              normalisiertes SQLAlchemy-ORM-Schema mit Foreign Keys (employees, weekly_plans, plan_ideas, briefings, posts, post_variants, post_versions, approvals, post_history_events, handovers, handover_items, weekly_reports)
app/db.py                  Engine, Session-Factory, Verbindungsprüfung, Schema-Initialisierung
app/repository.py          Repository-Schicht (PostgresRepository und JsonFileRepository)
app/ai.py                  AIProvider-Schnittstelle + MockAIProvider (austauschbar über AI_PROVIDER)
app/planner.py             Kapazitätsprüfung, Alternativen, Pydantic-Validierung von Plan und Briefing
app/workflow.py            Zustandsautomat, Freigabe, idempotente Übergabe, Persistenz
app/domain.py              Pydantic-Datenmodell (Variant, Post), Inhalts-Hash, Vollständigkeitsprüfung, WorkflowError
app/report.py              Wochenübersicht als Text
app/main.py                FastAPI-Schicht mit Pydantic-Request/Response-Modellen und DB-Lifespan
Dockerfile                 Container-Image (Python 3.13-slim, Non-Root-User, Healthcheck)
docker-compose.yml         FastAPI-App + PostgreSQL 16 mit Healthcheck und persistentem Volume
```

## Freigaberegeln

- **Version = Inhalts-Hash.** SHA-256 über Text, Medienreferenz, Kanäle, Termine und Einblendungen aller Kanalvarianten. `approve` verlangt den Hash der geprüften Version; passt er nicht, wird abgelehnt.
- **Vier-Augen-Prinzip.** Autor:in (Owner der Idee) darf nicht selbst freigeben.
- **Vollständigkeit.** Einreichen, Freigeben und Übergeben prüfen jeweils: Text, Medienreferenz und Termin je Kanal vorhanden.
- **Änderung nach Prüfung/Freigabe** setzt den Beitrag auf `entwurf`, erhöht die Version und löscht die Freigabe.
- **Übergabe** nur aus `freigegeben`, nur wenn der Freigabe-Hash zum aktuellen Inhalt passt. Eine Datei wird exklusiv angelegt (`open(..., "x")`, Schlüssel = Idee + Hash). Ein zweiter Lauf, auch nach Neustart, ändert nichts (`bereits_uebergeben`).
- **Fehler** erscheinen als HTTP 4xx mit Code (`NICHT_FREIGEGEBEN`, `UNVOLLSTAENDIG`, `HASH_ABWEICHUNG`, …), nie als Erfolg.
- Nach der Übergabe ist der Beitrag eingefroren; Änderungen wären ein neuer Beitrag.

## Kapazität

Je Person werden die Minuten der ausgewählten Ideen summiert und mit dem Budget verglichen (A 90, B 150). Bei Überschreitung gibt es eine Warnung und bis zu vier begründete Alternativen (Reserve verschieben, Tausch, Priorität verschieben). Das Budget wird nie verändert. Genau am Limit gilt nicht als Überschreitung. Bei Budget 0 wird keine Quote ausgegeben.

## Annahmen

- Planungswoche KW 49; Personen heißen „Person A/B“; die Freigabe übernimmt jeweils die andere Person, deren Zeit im Aufwand der Idee enthalten ist.
- Zeiten gelten für die Wochenplanung; Reserven zählen nur bei Aktivierung.
- Der Mock kennt nur KW 49 und Briefings für W-01 bis W-03. Für Reserven meldet er `MOCK_GRENZE`, statt etwas zu erfinden.
- Inspirationsfunde sind Einzelfunde ohne Kennzahlen (`null` = unbekannt). Evidenz `bestaetigt` wird vom Validator nur zugelassen, wenn mindestens zwei Funde vollständige Kennzahlen haben.
- Persistenz ist eine JSON-Datei mit Thread-Sperre; für mehrere Prozesse schützt nur die exklusive Outbox-Datei vor doppelter Übergabe.

## Werkzeuge und KI-Einsatz

Code, Testantworten und Texte dieses Prototyps wurden mit Unterstützung von Claude (Anthropic) erstellt. Ich habe die generierten Inhalte und API-Endpunkte manuell getestet, die Datenbankoperationen überprüft und den gesamten Workflow von der Beitragserstellung über die Freigabe bis zur Vorbereitung der Veröffentlichung durchgespielt. Inhaltliche Antworten der „KI“ im Prototyp sind feste Testdaten. Grenzen: kein Nachweis, dass eine echte KI gleich gute Ausgaben liefert; geprüft wird nur Struktur und Regelkonformität.

## Teil 2: Ausbau (nur konzipiert, nicht umgesetzt)

- **Erfolgsmessung:** Links mit UTM-Parametern je Kanal und Kampagne (`utm_source`, `utm_campaign=kw49-…`, im Briefing schon vorbereitet). Tabellen für Reichweite, Klicks, Anfragen, Termine, Käufe mit eindeutiger Anfrage-ID, damit nichts doppelt zählt. Fehlende Werte bleiben `null` und werden im Dashboard als „keine Daten“ angezeigt, nicht als 0. Zuordnung heißt „zugeordnet“, nicht „verursacht“.
- **Wirtschaftlichkeit:** Kosten je Anfrage/Kunde erst ab einer Mindestzahl (z. B. 10 Anfragen) und vollständigen Kosten; Umsatz und Deckungsbeitrag getrennt; bei Nenner 0 oder fehlenden Daten keine Quote.
- **Kommentare:** KI erstellt nur Antwortentwürfe; ein Mensch prüft jeden. Beschwerden, Gesundheitsfragen und unklare Anliegen gehen mit Hinweis an das Team. Keine automatische Antwort.
- **Betrieb:** Zeitgesteuerter zentraler Lauf (Scheduler oder Cron), Zugangsdaten nur in Secret-Verwaltung bzw. Umgebungsvariablen, Fehlerhinweise per E-Mail/Chat, manueller Ersatzweg (Payload exportieren und von Hand posten).
- **Kapazität:** Produktionszeiten pro Beitrag mit dem Wochenplan verknüpfen. Freie Beratungstermine separat führen; beworben werden nur Termine, die im Kalender frei sind.

## Bearbeitungszeit und offene Punkte

- Tatsächliche Bearbeitungszeit: ca. 4 Stunden
- Offen: echte Authentifizierung (Personenname wird nur geprüft, nicht belegt), Mehrprozess-Sperre, Briefings für Reserven, Rücknahme einer Übergabe, E-Mail-Versand, Dashboard.
