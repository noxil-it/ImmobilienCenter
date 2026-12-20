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

## Berechtigung je Haus

Leser und Verwalter lassen sich auf einzelne Häuser beschränken (`users.all_houses`, `user_houses`); wer beschränkt
ist, sieht und ändert nichts von den anderen Häusern und nichts ohne Haus. Die Regeln stehen in `app/access.py`.
`session.user.scope` ist der Geltungsbereich des Benutzers, `access.ALL` der für Läufe ohne Benutzer (Skripte,
Beispieldaten, Tests). Eine fremde Nummer gibt 404 wie eine, die es nicht gibt.

Eine neue Route:

- hängt an `Reader`, `Manager` oder `Admin` (alle über `need()`); sonst steht sie mit Grund in `access.OPEN_ROUTES`.
- Nummern im Pfad und in der Adresse prüft `need()` von selbst, wenn ihr Name in `access.PATH_KINDS` oder
  `access.QUERY_KINDS` steht. Ein neuer Name kommt dorthin oder mit Grund nach `PATH_FREE` bzw. `QUERY_FREE`.
- Nummern aus dem Formular oder aus JSON prüft die Route selbst, bevor sie etwas damit tut:
  `access.require(conn, scope, "lease", lease_id)`, für Dokumente `access.require_document` oder, wenn ein Eintrag
  schon an einem Dokument hängt, `access.kept_document`.
- Eigenes SQL in der Seite bekommt `scope.where("x.house_id", params)`; ein Dokument wird nur über einen JOIN mit
  dieser Bedingung auf `d.house_id` gezeigt.
- Was allen Häusern gilt (Haus anlegen, Katalog der Kostenarten), beginnt mit `access.unlimited(scope)`.

Eine neue Funktion in der Fachlogik:

- Listen, Summen und Zähler nehmen `*, scope: Scope` ohne Vorgabewert und filtern in SQL mit `scope.where(…)`. Ein
  Aufruf ohne `scope` fällt so als `TypeError` auf.
- Schreibende Funktionen, die das Haus selbst bestimmen (aus Wohnung oder Vertrag), nehmen ebenfalls `scope` und
  rufen `scope.check(house_id)`, sobald das Haus feststeht, und vor der Meldung „gibt es nicht“
  (`raise scope.unknown(Invalid(…))`).
- Funktionen zu einem Eintrag, dessen Nummer aus dem Pfad kommt (`estate.unit`, `meters.get`, `nk.statement`),
  brauchen keinen `scope`: Den Pfad hat `need()` geprüft. Unterzeilen binden sie in SQL an diese Nummer
  (`WHERE id = :id AND lease_id = :l`).
- `rents.sync`, der Baustein `rents.EXPECTED` und der Indexer arbeiten über alle Häuser.

`tests/test_haeuser_rechte.py` prüft das von außen: Eine neue Tabelle kommt dort nach `HOUSE_OF` (mit ihren
Textspalten) oder nach `GLOBAL`, ein neues Formular mit einer Nummer nach `_cases`.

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
await works.save(conn, None, scope=access.ALL, house_id=1, done_on=date(2025, 3, 4), kind="wartung",
                 title="Dachrinnen gereinigt", party="R. Muster", hours=works.parse_hours("2:30"),
                 rate=await works.default_rate(conn))
work_id = await works.save(conn, None, scope=access.ALL, unit_id=3, house_id=None, done_on=date(2025, 6, 12),
                           kind="reparatur", title="Dachrinne erneuert", external=True, party="Dachdecker Franke",
                           amount=Decimal("1250"), invoice_id=41, document_ids=[42, 43],
                           folders=[("2", "Lindenstraße 12/Rechnungen/2025")])
await works.book(conn, work_id, scope=access.ALL)
```

`scope=access.ALL` heißt: ohne Beschränkung auf Häuser (siehe „Berechtigung je Haus“).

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

## Druck

Jede Seite ist zugleich ihr Bericht; eigene Druckvorlagen gibt es nicht. Die Regeln stehen am Ende von
`app/web/static/css/input.css` („Druck“), das Skript am Ende von `app.js`.

- Querformat, weil das Blatt dann so breit ist wie ein Bildschirm ab `lg`: Tabellen stehen mit allen Spalten.
- Auf dem Papier fehlen von selbst: Seitenleiste, Knöpfe (`.btn`, `.icon-btn`), Filterformulare (`method="get"`),
  Eingabeformulare neben einer Liste, geschlossene `<details>`, nicht gewählte `.chip`. Was gefiltert ist, schreibt
  das Skript in den Berichtskopf; dafür braucht jedes Filterfeld ein `<label for>` oder `aria-label`.
- Eine Liste, die blättert, nimmt `druck: str = ""` entgegen und rechnet mit `page_window(seite, PAGE, druck)` aus
  `app/web/common.py`; der Knopf lädt die Seite dann mit `?druck=1` und druckt sie sofort.
- Prüfen: Druckvorschau des Browsers, oder mit Playwright `page.pdf(prefer_css_page_size=True)`.
