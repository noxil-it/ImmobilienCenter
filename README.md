# NOXIL ImmobilienCenter

Zentrale Anlaufstelle für die Verwaltung von Mietshäusern: Häuser, Wohnungen und Mietverträge, Einnahmen und Ausgaben,
Nebenkostenabrechnungen und alle Dokumente mit Volltextsuche. Die Anwendung läuft vollständig in Docker auf einem
eigenen Server.

## Was es kann

| Bereich | Kurz |
|---|---|
| Übersicht | Einnahmen, Ausgaben und Ergebnis im gewählten Zeitraum (zwölf Monate, jedes Jahr seit dem ersten mit Daten, gesamt oder eine freie Zeitspanne von – bis; ebenso bei Häusern, Wohnungen und Statistiken), Belegung, Verlauf je Monat oder Jahr, Fristen und Hinweise |
| Häuser | Kennzahlen je Haus, Wohnungen mit Mieter, Miete je m², Mietdauer und Ergebnis; Gewinn und Verlust je Jahr; Stammdaten (Grundbuch, Grundsteuer, Energieausweis, Heizung), Eigentümer und Vermieter im Zeitverlauf |
| Wohnungen & Mieter | Mietvertrag auf einen Blick (Miete mit weiteren Bestandteilen, Vorauszahlungen, Kaution, Kündigung, Rechtsstreit), Personen und Personenzahl im Verlauf, Mietanpassungen, Zahlungen, Abrechnungen und Dokumente der Wohnung; Garagen und Stellplätze als Nebenobjekt |
| Instandhaltung | Verzeichnis der Arbeiten je Haus und Wohnung: Instandhaltungsübersicht (wann wurde was gemacht, mit zugeordneten Dokumenten und Verzeichnissen) und Tätigkeitsübersicht (Dauer, Stundensatz, Betrag; Fremdleistungen mit Rechnung, auf Wunsch gleich als Ausgabe gebucht), je Arbeit eine Seite mit ihren Unterlagen, Export als CSV |
| Drucken | Jede Seite als Bericht: Knopf „Drucken“ oben, Querformat mit Berichtskopf (Stand, Benutzer, Filter) und Seitenzahl; lange Listen vollständig |
| Zähler | Zähler je Haus und Wohnung mit Eichfrist, Zählerwechsel in einem Schritt (auch ohne bekanntes Datum, mit Beleg) oder nachträglich über „Vorgänger zuweisen“, Zählerstände einzeln, als Ableseliste oder als Tabelle „Zähler × Datum“ importiert, Stände und Verbräuche der Jahre im Überblick (fehlende Stände geschätzt, mit Prognose zum nächsten Jahresende), der Verbrauch aller Zähler eines Hauses im Verlauf als Diagramm (mit Durchschnitt pro Jahr), Export als CSV |
| Buchungen | Mieten (aufgeteilt in Kaltmiete und Vorauszahlungen), Betriebskosten, Instandhaltung, Modernisierung, Reparaturen, Verwaltung; Beleg an der Buchung; Abrechnungsjahr bei Betriebskosten, Gutschriften und Rückzahlungen; ein Beleg auf mehrere Kostenarten, mehrere Belege je Buchung; Verlauf der gefilterten Auswahl als Diagramm; Import aus CSV (eigene Liste oder Kontoauszug) und Export als CSV |
| Offene Posten | Mietrückstände mit Mahnstufe, Forderungen mit Fälligkeit, Aktenzeichen, Teilzahlungen und Ausbuchen; Nachzahlungen aus Abrechnungen von selbst |
| Mieten | Jede Monatsmiete eines laufenden Vertrags wird von selbst als Einnahme gebucht, ab Mietbeginn (oder ab „Auswertung und Mieten ab“ des Hauses) und zum Zahltag des Vertrags (Vorgabe: Monatserster; ein geänderter Zahltag gilt ab einem wählbaren Monat). Wer nicht gezahlt hat, wird für den Monat oder einen Zeitraum gekennzeichnet: Die Buchung entfällt, und der Monat steht bei den Hinweisen, bis er als gezahlt gilt. Teilzahlungen lassen den Rest offen; eine Miete lässt sich mit Guthaben oder Kaution verrechnen. Die Buchungen folgen dem Vertrag (Mietanpassung auch mitten im Monat, Mietende); eine von Hand geänderte Buchung bleibt |
| Nebenkosten | Abrechnung je Haus in vier Schritten: Zeitraum, Kosten, Verteilung, Abschluss. Positionen frei wählbar (Bezeichnung, Umlageschlüssel, umlagefähig ja/nein, Beleg), eigener Katalog der Kostenarten. Verteilung nach Wohnfläche, Personen, Einheiten, Verbrauch, Miteigentumsanteilen oder direkt je Wohnung, bei Mieterwechsel nach Tagen; Leerstand trägt der Eigentümer. Gutschriften je Wohnung als Position „Direkt“ mit negativem Betrag. Ergebnis als PDF je Mietverhältnis mit wählbarem Datum, auf Wunsch mit Belegübersicht und Ablage im Ordner des Hauses; Schlüssel je Haus, Position nur für gewählte Wohnungen, Zwischenablesung, Zeitanteile nach Tagen oder Monaten, Verbrauch aus Zählerständen (auch auf den Hauptzähler hochgerechnet), Leerstand mit eigenen Werten, neue Vorauszahlung, Abzug je Wohnung beim Verbrauch (fest oder in Prozent, vor oder nach der Hochrechnung), Gesamtmenge von Hand statt des Hauptzählers; frühere Abrechnungen nacherfassen, auch aus einem Entwurf oder per Skript, mit Abzügen, Zuschlägen, Leerstand, Datum je Schreiben, offener Nachzahlung und einem Ergebnis über einen Mieterwechsel |
| Dokumente | Die Ordner der Speicherorte zum Durchblättern, mit Vorschau; Volltextsuche über alle Dateien der Speicherorte und alle hochgeladenen Dateien (PDF, Word, Excel, LibreOffice, Text, Bilder; Scans über Texterkennung), Filter nach Art, Haus und Jahr, Zuordnung zu Haus und Wohnung; Liste der Belege ohne Buchung, einzelne Belege lassen sich als „nicht buchen“ kennzeichnen |
| Statistiken | Auswertung über alle Häuser, je Haus und je Wohnung: Ergebnis im Vergleich, Kostenstruktur, Ergebnis je m², Gewinn und Verlust der Jahre; Export als CSV |
| Mieterbereich | Zugänge für Mieter: Sie sehen unter `/mein` ihre Wohnung, Miete und offene Posten, ihre abgeschlossenen Nebenkostenabrechnungen (ohne Belege und Dokumente) und die Zähler der Wohnung, melden Zählerstände, führen eigene Zähler (Strom, Gas), die nur sie sehen, schreiben der Verwaltung und lesen deren Mitteilungen. Die Verwaltung beantwortet Anliegen, veröffentlicht Mitteilungen je Haus und verwaltet die Zugänge je Mietverhältnis |
| Speicherorte | SMB-Freigaben in der Oberfläche einbinden, mit Verbindungstest; die Ordner der obersten Ebene werden den Häusern zugeordnet |
| Änderungsprotokoll | Wer wann was geändert hat, mit Suche und Export (Administratoren) |

**Ergebnis** heißt überall: Kaltmiete und sonstige Einnahmen abzüglich Instandhaltung, Modernisierung, Reparaturen,
Verwaltung und nicht umlagefähiger Kosten. Umlagefähige Betriebskosten und die Vorauszahlungen der Mieter laufen durch
und zählen nicht mit.

**Rollen:** Leser sehen alles, Verwalter pflegen Daten, Administratoren verwalten zusätzlich Speicherorte, Benutzer und
Stammdaten und dürfen Häuser, Wohnungen und Verträge löschen.
Leser und Verwalter lassen sich auf einzelne Häuser beschränken (Einstellungen → Benutzer → „Zugriff auf Häuser“)
und dort je Modul auf „lesen“ oder „bearbeiten“: Objekt, Buchungen, Nebenkosten, Zähler, Dokumente, Instandhaltung.
Sie sehen und ändern dann nur, was zu diesen Häusern und Modulen gehört; Dokumente außerhalb des Moduls Dokumente
öffnen sie nur, wenn sie an einem Eintrag hängen, den sie lesen dürfen.
**Mieter** sind keine Benutzer der Verwaltung: Ihr Zugang entsteht im Mieterbereich an einem Mietverhältnis und öffnet
allein den Mieter-Bereich (`/mein`).

## Aufbau

| Dienst | Aufgabe |
|---|---|
| `app` | Oberfläche; bringt die Datenbank beim Start auf den aktuellen Stand |
| `db` | PostgreSQL 16 |
| `indexer` | gleicht die Freigaben ab und liest den Text der Dokumente, bei Scans mit Texterkennung |

`app` und `indexer` laufen aus demselben Image. Die Freigaben werden nicht am Server eingehängt: Beide Dienste
sprechen SMB 2/3 direkt, die Container brauchen dafür keine Sonderrechte. Kennwörter der Freigaben liegen
verschlüsselt in der Datenbank (Schlüssel: `SETTINGS_KEY` in `.env`).

## Installation

Voraussetzung: Linux auf x86-64 mit Docker Engine und Docker Compose v2.

```bash
cp .env.example .env
```

In `.env` mindestens setzen: `POSTGRES_PASSWORD`, `SETTINGS_KEY` (`openssl rand -base64 48`), `ADMIN_PASSWORD`,
dazu `PUID`/`PGID` des Benutzers, dem der Ordner für Uploads gehört.

```bash
docker compose up -d
```

Danach nimmt die Anwendung auf Port 8000 Anfragen an (`APP_PORT`). Sie gehört hinter einen Reverse-Proxy mit HTTPS
und rechnet in der Vorgabe damit (`HTTPS=true`): Anmelden geht dann nur über die Adresse des Proxys. Was dort und in
`.env` einzustellen ist, steht in [docs/HTTPS.md](docs/HTTPS.md). Ohne HTTPS, etwa zum Ausprobieren im eigenen Netz:
`HTTPS=false`.

Die erste Anmeldung erfolgt mit `ADMIN_USERNAME` und `ADMIN_PASSWORD`; das Kennwort muss dabei geändert werden.

Erste Schritte in der Oberfläche: Häuser und Wohnungen anlegen, Mietverträge eintragen, unter „Speicherorte“ die
Freigabe mit den Unterlagen einbinden, unter „Einstellungen“ den Absender der Abrechnungen eintragen.

## Sicherung

Zu sichern sind das Volume `pgdata` (Datenbank), der Ordner `UPLOAD_DIR` (hochgeladene Dateien und erzeugte
Abrechnungen) und die Datei `.env` (ohne `SETTINGS_KEY` sind die Kennwörter der Freigaben nicht lesbar).

```bash
docker compose exec db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > ic.sql
```

## Entwicklung

Tests, Beispieldaten und Übungsfreigabe: [docs/ENTWICKLUNG.md](docs/ENTWICKLUNG.md). Reverse-Proxy: [docs/HTTPS.md](docs/HTTPS.md). Änderungen: [CHANGES.md](CHANGES.md).
