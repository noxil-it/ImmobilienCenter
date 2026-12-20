# Entwicklung

## Aufbau des Codes

| Ordner | Inhalt |
|---|---|
| `app/` | Anwendung (FastAPI). Fachlogik in `estate.py` (Häuser, Wohnungen, Verträge), `ledger.py` (Buchungen, Auswertung), `rents.py` (Mieten von selbst buchen), `nk.py` und `nkpdf.py` (Nebenkosten), `docs.py` (Dokumente, Suche), `shares.py` (Speicherorte), `meters.py` (Zähler), `claims.py` (offene Posten), `works.py` (Instandhaltung und Tätigkeiten), `importer.py` (Import von Buchungen), `audit.py` (Änderungsprotokoll), `hints.py` (Fristen) |
| `app/web/` | Seiten (`*_pages.py`), Vorlagen (`templates/`), Stylesheet und Skripte (`static/`) |
| `app/db/migrations/` | Schema als Alembic-Migrationen in SQL |
| `indexer/` | Abgleich der Freigaben und Lesen der Dokumente (`service.py`); das Lesen einer Datei läuft in einem eigenen Prozess (`extract.py`) |
| `shared/` | von beiden genutzt: SMB (`smb.py`), Verschlüsselung (`secretbox.py`), Zuordnung nach Namen und Text (`match.py`) |
| `tests/`, `tools/` | Tests und Werkzeuge; nicht im Image der Anwendung |

Datenbankzugriffe sind SQL (`sqlalchemy.text`), kein ORM. Das Stylesheet `app/web/static/css/input.css` wird beim
Bau des Images mit Tailwind zu `app.css`; Farben und Abstände stehen dort als Variablen (`--ic-…`).

Die Entwicklung läuft ohne HTTPS: in `.env` `HTTPS=false` setzen.

## Tests und Lint

```bash
docker compose build app
```

```bash
docker compose -f compose.yml -f compose.dev.yml --profile test build tests
```

```bash
docker compose -f compose.yml -f compose.dev.yml --profile test run --rm tests
```

```bash
docker compose -f compose.yml -f compose.dev.yml --profile test run --rm --no-deps tests ruff check --no-cache app indexer shared tests tools
```

Immer im Projekt der Anwendung bleiben: kein eigener Projektname (`-p`), kein `docker compose down`. Ein zweites
Projekt legt eigene Netze an, die sich mit denen des Hosts überschneiden können.

Die Tests laufen gegen `testdb`, eine Wegwerf-Datenbank im Arbeitsspeicher in einem eigenen Netz; die echte Datenbank
ist von dort nicht erreichbar. Code und Tests sind in den Test-Container eingehängt, neu gebaut werden muss er nur
nach Änderungen an den Abhängigkeiten oder an `ruff.toml`.

## Beispieldaten

Drei Häuser mit Wohnungen, Mietern und Buchungen mehrerer Jahre, nur in eine leere Datenbank:

```bash
docker compose -f compose.yml -f compose.dev.yml --profile werkzeug run --rm werkzeug python -m tools.beispieldaten daten
```

## Übungsfreigabe

Ein Samba-Dienst nur im Netz der Container, gefüllt mit Beispieldateien (Rechnungen, Mietverträge, Scans):

```bash
docker compose -f compose.yml -f compose.dev.yml --profile werkzeug run --rm werkzeug python -m tools.beispieldaten dateien /freigabe
```

```bash
docker compose -f compose.yml -f compose.dev.yml --profile smb up -d smb
```

In der Oberfläche unter „Speicherorte“ einbinden: Server `smb`, Freigabe `immobilien`, Benutzer `verwalter`, Kennwort
`verwalter`. Die Dateien liegen in `SMB_DEV_DIR` (Vorgabe `./data/smb`) und müssen `PUID`/`PGID` gehören.

## Läufe ohne Oberfläche

Das Änderungsprotokoll entsteht aus den Anfragen der Oberfläche. Wer Daten über die Funktionen der App schreibt
(Nachpflege per Skript), hält den Lauf mit einer Zeile fest:

```python
await audit.note(conn, "Nachpflege Zähler", "18 Zähler, 168 Ablesungen", username="nachpflege")
```

```bash
docker compose exec app python -m app.audit "Nachpflege Zähler" "18 Zähler, 168 Ablesungen"
```

Eine früher verschickte Abrechnung hält `nk.save_manual` fest, dieselbe Funktion wie hinter „Festhalten“ (ersetzt
die Ergebnisse der Abrechnung, schließt sie ab, führt die offenen Posten nach):

```python
await nk.save_manual(conn, statement_id, [
    nk.ManualIn(unit_id=3, lease_id=7, costs=Decimal("1500"), credits=Decimal("60"), surcharges=Decimal("50"),
                advances=Decimal("1200"), issued_on=date(2026, 3, 15), open=True),
    nk.ManualIn(unit_id=4, costs=Decimal("70")),  # Leerstand: ohne lease_id
], issued_on=date(2026, 3, 15))
```

Arbeiten (Instandhaltung, Tätigkeiten) trägt `works.save` ein, dieselbe Funktion wie hinter dem Formular; `works.book`
bucht eine Fremdleistung als Ausgabe:

```python
await works.save(conn, None, house_id=1, done_on=date(2025, 3, 4), kind="wartung", title="Dachrinnen gereinigt",
                 party="R. Muster", hours=works.parse_hours("2:30"), rate=await works.default_rate(conn))
work_id = await works.save(conn, None, unit_id=3, house_id=None, done_on=date(2025, 6, 12), kind="reparatur",
                           title="Dachrinne erneuert", external=True, party="Dachdecker Franke", amount=Decimal("1250"),
                           invoice_id=41, document_ids=[42, 43], folders=[("2", "Lindenstraße 12/Rechnungen/2025")])
await works.book(conn, work_id)
```

## Abhängigkeiten

Direkte Abhängigkeiten stehen in `requirements.in` und `requirements-dev.in`, gepinnt mit Prüfsummen wird so:

```bash
docker run --rm -v "$PWD":/w -w /w python:3.12.16-slim-bookworm sh -c 'pip install -q uv && uv pip compile --generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 -q requirements.in -o requirements.txt && uv pip compile --generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 -q requirements-dev.in -o requirements-dev.txt'
```

## Veröffentlichen

`VERSION` anheben, Eintrag in `CHANGES.md`, nach `main` schieben: Die Aktion `.github/workflows/docker-publish.yml`
baut das Image und legt es als `ghcr.io/noxil-it/immobiliencenter` mit `latest` und der Version ab.

## Regeln der Zuordnung ändern

Wohnung, Haus und Art eines Dokuments ergeben sich aus `shared/match.py`. Wer dort etwas ändert oder einen Dateityp
lesbar macht (`indexer/extract.py`), setzt `RULES` in `indexer/service.py` eine Zahl höher: Der Indexer ordnet dann
beim nächsten Start alle bekannten Dateien einmal neu ein, aus Pfad und gespeichertem Text, ohne sie erneut zu lesen.
Von Hand Zugeordnetes bleibt unberührt.
