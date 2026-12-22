# Entwicklung

## Aufbau des Codes

| Ordner | Inhalt |
|---|---|
| `app/` | Anwendung (FastAPI). Fachlogik in `estate.py` (Häuser, Wohnungen, Verträge), `ledger.py` (Buchungen, Auswertung), `rents.py` (Mieten von selbst buchen), `nk.py` und `nkpdf.py` (Nebenkosten), `docs.py` (Dokumente, Suche), `shares.py` (Speicherorte), `meters.py` (Zähler), `claims.py` (offene Posten), `works.py` (Instandhaltung und Tätigkeiten), `portal.py` (Mieter-Bereich), `importer.py` (Import von Buchungen), `audit.py` (Änderungsprotokoll), `hints.py` (Fristen) |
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
`access.ALL` ist der Geltungsbereich für Läufe ohne Benutzer (Skripte, Beispieldaten, Tests). Eine fremde Nummer
gibt 404 wie eine, die es nicht gibt.

Je Haus gilt das Recht je Modul (`access.MODULES`: objekt, buchungen, nebenkosten, zaehler, dokumente,
instandhaltung) in den Stufen kein Recht, lesen, bearbeiten (`user_houses.module`, `user_houses.write`). Die Rolle
bleibt die Obergrenze: Leser schreiben nie. Administratoren und Benutzer mit „alle Häuser“ haben alles.

- `session.user.scope_of("zaehler")` ist der Geltungsbereich zum Lesen eines Moduls, `scope_of("zaehler", write=True)`
  der zum Bearbeiten. Seiten für `Reader` nehmen den ersten, Seiten und Formulare für `Manager` den zweiten.
- `session.user.scope` sind die Häuser mit irgendeinem Recht. Er taugt nur für Beschriftungen (Hausname,
  Wohnungsbezeichnung), nie für Inhalte eines Moduls.
- `user.can(modul, house_id)` und `user.edits(modul, house_id)` fragen ein einzelnes Haus ab (ohne Haus: irgendeins);
  Vorlagen blenden damit Knöpfe und Teile aus. `access.demand(user, modul, house_id)` lehnt mit 403 ab.
- Hausname und Wohnungsbezeichnung dürfen an jedem Eintrag stehen. Der Verweis auf die Seite des Hauses oder der
  Wohnung kommt über `place(house_id, unit_id)` in der Vorlage: Er erscheint nur mit dem Modul Objekt. Namen von
  Mietern aus den Verträgen kommen nur mit dem Modul Objekt am Haus mit (`tenants=user.scope_of("objekt")`,
  `scope.only(…)`).

Eine neue Route:

- hängt an `Reader`, `Manager` oder `Admin` (alle über `need()`); sonst steht sie mit Grund in `access.OPEN_ROUTES`.
- gehört über den Anfang ihres Pfads zu einem Modul (`access.ROUTE_MODULES`). `need()` verlangt das Modul an
  mindestens einem Haus (sonst 403) und für jede Nummer aus Pfad und Adresse am Haus des Eintrags (sonst 404);
  `Manager` und alles außer GET verlangen „bearbeiten“. Eine Route unter einem neuen Pfadanfang kommt nach
  `ROUTE_MODULES`; ohne Eintrag ist sie für Beschränkte zu.
- Nummern im Pfad und in der Adresse prüft `need()` von selbst, wenn ihr Name in `access.PATH_KINDS` oder
  `access.QUERY_KINDS` steht. Ein neuer Name kommt dorthin oder mit Grund nach `PATH_FREE` bzw. `QUERY_FREE`.
- Nummern aus dem Formular oder aus JSON prüft die Route selbst, bevor sie etwas damit tut:
  `access.require(conn, scope, "lease", lease_id)`, für Dokumente `access.require_document` oder, wenn ein Eintrag
  schon an einem Dokument hängt, `access.kept_document`.
- Eigenes SQL in der Seite bekommt `scope.where("x.house_id", params)`; ein Dokument wird nur über einen JOIN mit
  dieser Bedingung auf `d.house_id` gezeigt.
- Was allen Häusern gilt (Haus anlegen, Katalog der Kostenarten), beginnt mit `access.unlimited(scope)`.
- Zeigt oder ändert sie etwas aus einem anderen Modul (aus einer Arbeit buchen, gebuchte Beträge in der Abrechnung,
  Mieter an einer Buchung), gilt: Das Modul der Seite muss erlaubt sein, das fremde Modul liefert ohne eigenes Recht
  höchstens die Beschriftung des verlinkten Eintrags. Der fremde Teil hängt an `user.can(…)` bzw. `user.edits(…)` am
  Haus des Eintrags, in der Vorlage und im Server.

Eine neue Seite mit Teilen mehrerer Module (wie Übersicht, Fristen, Schnellzugriff, Haus- und Wohnungsseite):

- Steht sie jedem offen, kommt ihr Pfad mit Begründung nach `access.MIXED` (nur GET); liegt sie unter dem Pfad
  eines Moduls, verlangt sie dieses Modul und zeigt die übrigen Teile dazu.
- Jeder Teil wird nur mit dem Geltungsbereich seines Moduls gerechnet (`scope_of`) und in der Vorlage nur mit
  `user.can(modul, house_id)` gezeigt – auch Zahlen, Zähler und Verweise auf die Seiten des Moduls.
- Ein neuer Punkt der Seitenleiste bekommt in `common.NAV` sein Modul, ein neuer Hinweis in `app/hints.py` seines.

Ein neuer Verweis auf ein Dokument (eine Spalte, die auf `documents` zeigt):

- kommt mit dem Modul seines Eintrags nach `access.LINKS`. Damit öffnet Datei und Vorschaubild, wer den Eintrag
  lesen darf, auch ohne das Modul Dokumente (`access.document_open`); das Dokument muss zu einem Haus gehören, an
  dem er das Modul des Eintrags hat.
- Die Vorlage zeigt den Namen und verweist mit `doc_href(document_id, house_id)`: mit dem Modul Dokumente auf die
  Einzelheiten, sonst auf die Datei. Die Abfrage liefert den Namen nur über einen JOIN mit
  `scope.where("d.house_id", …)`.
- Ein vorhandenes Dokument aus dem Bestand wählen (Auswahlliste, Suche, Ordner) verlangt das Modul Dokumente:
  `scope.documents`, `access.require_document`. Was im Formular hochgeladen wird, gilt als verlinkt (`linked=True`);
  ein Verweis, den das Formular nicht mitschickt, bleibt beim Speichern (`access.kept_document`).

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
Textspalten) und `TABLE_MODULE` oder nach `GLOBAL`, ein neues Formular mit einer Nummer nach `_cases`, eine neue Seite
mit Bereichen oder Filtern nach `SEARCHES`. Die Tests je Modul geben einem Benutzer reihum genau ein Modul und
verlangen, dass keine Antwort einen Text der anderen enthält, sich nicht ändert, wenn dort Daten dazukommen, und
dass nur die Schreibwege des eigenen Moduls ankommen.

## Mieter-Bereich

Mieter sind Konten der Rolle `mieter` (`auth.service.TENANT`). Die Rolle steht nicht in `ROLES`: `User.has()` ist für
sie immer falsch, ihre Rechte sind leer, und `need()` lehnt sie auf jeder Seite der Verwaltung ab (ein GET führt
zurück nach `/mein`). In den Einstellungen tauchen sie nicht auf und lassen sich dort nicht ändern.

- Ein Zugang gehört über `user_leases` zu einem oder mehreren Mietverhältnissen. Angelegt wird er an einem
  Mietverhältnis (`POST /vertraege/{lease_id}/zugang`, Modul Objekt mit „bearbeiten“).
- Jede Route unter `/mein` (`app/web/tenant_pages.py`) hängt an `Tenant` (`need_tenant()` in `common.py`) statt an
  `need()`. Die Abhängigkeit bestimmt das Mietverhältnis des Kontos (bei mehreren das gewählte, Cookie `ic_lease`)
  und bindet jede Nummer im Pfad daran: `portal.PATHS` nennt je Parameter die Abfrage, die nur beim eigenen
  Mietverhältnis eine Zeile liefert. Ein Parameter, der dort fehlt, gibt 404 – eine neue Route mit Nummer braucht
  also einen Eintrag. `reading_id` steht mit `None` da: Die Funktionen binden die Ablesung selbst an den Zähler aus
  dem Pfad und an das Konto.
- Was ein Mieter sieht, liefert allein `app/portal.py`, jede Abfrage mit der Nummer des Mietverhältnisses: Miete und
  Verlauf ohne Anlass und Schreiben, offene Posten ohne Vermerke, abgeschlossene Abrechnungen (das festgehaltene
  Ergebnis; die Anteile je Kostenart nur, wenn die Rechnung noch dazu passt), Zähler der Wohnung mit den Ablesungen
  der Mietzeit. Dokumente gibt es dort nicht: keine Route unter `/mein` liefert eine Datei oder einen Verweis.
- Zählerwechsel: Der Mieter meldet nur an Zählern, die eingebaut sind (`Meter.open`: nicht ausgebaut und ohne
  Nachfolger). Welche Zähler in die Mietzeit fallen, sagt `portal._METER` – für den Wechsel ohne Datum mit derselben
  Regel wie `meters.listing(on=…)`. `swap_final` und `swap_initial` des Wechsels ohne Datum zählen im Verbrauch des
  Mieters nur mit, wenn beide Zähler der Reihe in seine Mietzeit fallen.
- Eigene Zähler der Mieter (`tenant_meters`, `tenant_meter_readings`) liest keine Funktion der Verwaltung. Für ihre
  Routen schreibt das Änderungsprotokoll keine Einzelheiten (`audit.PRIVATE_PATH`).
- Die Seite der Verwaltung (`/mieterbereich`, `app/web/portal_pages.py`) gehört zum Modul Objekt und folgt den
  Regeln oben: Listen mit `scope`, `thread_id` und `notice_id` stehen in `PATH_KINDS`, Nummern aus Formularen prüft
  `portal.house_access` oder `scope.check`. Eine Mitteilung ohne Haus gilt allen Häusern und ist für Beschränkte
  wie ein Eintrag ohne Haus: nicht zu sehen, nicht anzulegen.
- Grenzen stehen als Konstanten in `portal.py` (`BACK_DAYS`, `UNDO_DAYS`, `HOURLY`, `BODY_MAX`, `OWN_METERS`).

`tests/test_mieter.py` prüft den Bereich von außen: Jede Route unter `/mein` hängt an `need_tenant()` und nur diese,
ein Mieter bekommt von keiner Route der Verwaltung eine Antwort mit Inhalt, die Nummern anderer Mieter geben 404 und
ändern nichts, und die eigenen Zähler stehen auf keiner Seite der Verwaltung und nicht im Protokoll.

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

## Skripte und Content-Security-Policy

Die Seiten tragen `script-src 'self'` (`CSP` in `app/main.py`): Der Browser führt nur Skripte aus Dateien der
Anwendung aus. Ein `<script>` mit Inhalt, ein `on…`-Attribut und `eval` laufen nicht – auch nicht, wenn sie als
eingeschleuster Text in eine Seite geraten. `tests/test_csp.py` hält die Regeln fest.

- Kein Skript in einer Vorlage. Verhalten steht in `app/web/static/js/app.js` und hängt an `data-`Attributen
  (`data-frage`, `data-auto="submit"` für Filter, die sofort gelten, `data-auto="go"` für eine Auswahl von Adressen)
  oder an einer Komponente. Was vor dem ersten Zeichnen laufen muss, steht in `theme.js`; base.html gibt ihm seine
  Angaben als `data-`Attribute am `<script>` mit.
- Alpine ist der CSP-Build (`vendor/alpine-csp-…`). Er wertet Ausdrücke mit einem eigenen Parser aus: Vergleiche,
  `!`, `&&`, `||`, `?:`, Zuweisungen, Aufrufe mit Argumenten, `$el`, `$event`, `$refs`. Er kennt keine
  Pfeilfunktionen, keine Folgen mit `;`, kein `+=`, kein `??`, und weder `document` noch `window` oder `location`.
  Was mehr braucht, wird eine Methode der Komponente.
- `x-data` nennt nur den Namen einer Komponente, die `app.js` mit `Alpine.data` anmeldet (`x-data="icNk"`).
- Angaben vom Server stehen nie in einem Alpine-Ausdruck (`x-…`, `@…`, `:…`), sondern in `data-`Attributen:
  mehrere als JSON in `data-config="{{ {…} | tojson | forceescape }}"` am Element der Komponente (`withConfig` in
  `app.js` liest es), einzelne am Element, das den Ausdruck trägt (`data-key="{{ s.key }}"` und im Ausdruck
  `$el.dataset.key`; in einer Methode `this.$el.dataset…`). Werte aus `dataset` sind immer Text.
- Datumsfelder einer Zeitspanne tragen `data-rand="anfang"` oder `"ende"`: Sie nehmen auch ein Jahr oder einen Monat
  und setzen dessen ersten oder letzten Tag. Seiten mit dem Umschalter für den Zeitraum (`period_switch`) nehmen ihn als
  `zeitraum: PeriodKey` entgegen (`app/web/common.py`); er darf nicht in einem anderen Formular stehen.
- Stile: `style-src` erlaubt `'unsafe-inline'`, weil Diagramme und Balken ihre Lage als `style`-Attribut tragen.
- Prüfen im Browser: Die Konsole zeigt jeden Verstoß („violates the following Content Security Policy directive“)
  und jeden Ausdruck, den der CSP-Build nicht versteht („Alpine Expression Error“).

## Öffnen nach der Anmeldung

Das Formular mit `data-oeffnen` merkt den Kreis vor (`app.js`), `theme.js` löst ihn auf der nächsten Seite ein und setzt
`html[data-open]`, das Aussehen steht in `input.css` (`ic-open`). Der Kreis beginnt in der Mitte des Logos: `--ic-open`
hat je einen festen Wert für Handy, Seitenleiste und eingeklappte Leiste. Wer Abstand oder Kopf der Leiste ändert, passt
ihn an.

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

## Handy

Unter 768 px (`width < 48rem`) gilt der Abschnitt „Handy“ in `input.css`; die Vorlagen sind dieselben. Wer eine Liste
oder ein Formular baut, nimmt die Bausteine von dort:

- Tabelle als Karten: `class="data-table cards"`. Je Zelle: `c-title` (erste Zeile links), `c-value` (erste Zeile
  rechts), ohne Klasse eine kleine Angabe der zweiten Zeile (`data-label="…"` stellt eine Beschriftung davor),
  `c-wide` eigene Zeile, `c-off` fehlt in der Karte, `c-end` rückt nach rechts. Ein Verweis mit `row-go` macht die
  ganze Karte antippbar; steht er allein in seiner Zelle („Ändern“), bekommt die Zelle `c-go`. Für Zeilen mit
  Feldern `cards cards-form` (`c-half`, `c-fit`, `data-label` über dem Feld).
- `data-more="25"` an der Tabelle zeigt am Handy so viele Zeilen und „Mehr laden“ (alle Zeilen stehen in der Seite,
  Druck und breite Schirme zeigen sie). Eine Zeile `class="group-row"` ist die Überschrift einer Gruppe (Monat) und
  nur in den Karten zu sehen.
- Tabelle, die Tabelle bleibt (Jahresvergleich): `class="table-wrap table-keep"` – die erste Spalte steht.
- Filter: Makro `filter_form` (`{% call(part) filter_form(aktive) %}`), Teil `main` für die Suche, alles andere
  öffnet „Filter“ von unten. Knöpfe im Seitenkopf in `head-actions`, Kennzahlen in `kpi-grid`, Knöpfe am Ende eines
  langen Formulars in `stick-actions`.
- Breiten und Abstände der Vorlage (`min-w-…`, `flex-wrap`, `p-6`) schlagen die Regeln aus `@layer components`;
  wo das Handy sie anders braucht, steht dort `!important` mit dem Grund dabei.
- Monatsfelder (`MM.JJJJ`) bekommen `data-maske="monat"`, Datumsfelder setzen ihre Punkte selbst.
- `/sw.js` (Quelle `static/js/sw.js`) hebt nur `/offline` und deren Aussehen auf. Seiten mit Daten gehören nie in
  seinen Zwischenspeicher.
- Prüfen: mit Playwright (`is_mobile=True`, 402, 360 und 320 px breit) auf jeder Seite
  `document.documentElement.scrollWidth` gegen `clientWidth` – ist die Seite breiter als der Schirm, zoomt das Handy
  heraus, und die Leiste unten sitzt nicht mehr.

## Diagramme

Gezeichnet wird ohne Diagramm-Bibliothek: `app/charts.py` rechnet Skala und Lage in Prozent, die Makros in
`app/web/templates/_macros.html` setzen sie als HTML und SVG, das Aussehen steht in `input.css`.

- `charts.bars` + `bar_chart`: Säulen von einer Nulllinie, höchstens drei Reihen. Eine Gruppe mit Adresse (viertes
  Element) ist ein Verweis – so öffnen Übersicht, Statistik und Buchungen die Buchungen eines Monats oder Jahres.
  `sparse` beschriftet nur einzelne Säulen (Tage eines Monats).
- `ledger.trend`: der Verlauf der Buchungsliste nach denselben Filtern wie die Liste (`ledger._filter`). Ein neuer
  Filter der Liste gehört in `_filter`, sonst zeigen Liste und Diagramm Verschiedenes.
- `charts.lines` + `multi_lines`: mehrere Reihen derselben Einheit als Linien mit auslaufender Fläche auf einer
  Achse. Die Zählerseite zeichnet damit die Stände zum Jahresende (`_trends` in `meter_pages.py`): je Zählerart
  ein kleines Diagramm, Haus und Wohnungen getrennt – nie zwei Achsen oder zwei Einheiten in einem, und nichts auf
  einer Achse, was um Größenordnungen auseinanderliegt. Mit `zero=False` beginnt die Achse nur dann bei null, wenn
  die Werte nahe an null liegen; ein Stand von 12.449 steigt sonst unsichtbar. Wo Stand und Verbrauch nicht
  zusammenpassen (Zählerwechsel), setzt die Linie neu an (`_stands`). Geschätzte Stände (`meters._guesses`,
  `Line.guess`: zwischen zwei Ablesungen auf der Geraden, danach mit dem Mittel der letzten drei Jahre
  fortgeschrieben) nennt `_stands` als dritte Menge; `charts.lines` zeichnet dorthin eine eigene Linie (`soft`,
  gestrichelt, ohne Fläche). Schätzungen gehören nur in die Übersicht, nie in `meters.consumption`: Die Nebenkosten
  rechnen allein mit Ablesungen. Die Kachel darum führt `on` und `pin`
  (`icSeries` in `app.js`) für die hervorgehobene Reihe; ohne Skript stehen alle Linien gleich da. Die Breite der
  Reihen richtet sich nach der Kachel (`@container`), nicht nach dem Fenster.
- Farben: `--ic-s1` … `--ic-s8` in fester Reihenfolge, je für Hell und Dunkel eigene Werte; die Reihenfolge ist
  auf Unterscheidbarkeit bei Farbfehlsichtigkeit geprüft und wird nicht umsortiert oder erweitert. Die Farbe hängt
  an der Sache (Einnahmen/Ausgaben; bei den Zählern an der Wohnung, das Haus ist grau), nicht an der Reihenfolge der
  Daten. Text steht in den Textfarben, die Farbe trägt nur die Marke daneben.
- Unsichtbare Hilfstabellen (`sr-only`) in einen Block setzen und den rollenden Kasten darum `relative` machen,
  sonst ragen sie aus der Seite.
