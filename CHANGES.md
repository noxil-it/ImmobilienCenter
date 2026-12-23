# ImmobilienCenter – Änderungen

## 0.16.0 (23.12.2026)

- Übersicht: unter den Häusern stehen die Nebenkosten je Haus im gewählten Zeitraum – Vorauszahlungen, umlagefähige
  Kosten, Saldo und die letzte Abrechnung mit Stand und Ergebnis
- Haus: neuer Abschnitt „Nebenkosten“ mit denselben Zahlen je Jahr und den umlagefähigen Kosten nach Kostenart für
  die letzten drei Jahre
- Vorauszahlungen zählen im Monat der Miete, Betriebskosten in ihrem Abrechnungsjahr. Sind für ein Jahr keine
  Betriebskosten gebucht, stehen die Beträge der Abrechnung da („laut Abrechnung“)

## 0.15.1 (23.12.2026)

- Neues Zeichen: I und C als zwei Baukörper unter einem gemeinsamen Dach statt des Haus-Symbols – in der
  Seitenleiste, in der Leiste oben am Handy, im Browser-Tab und als Symbol auf dem Startbildschirm. Wer die Anwendung
  dort schon abgelegt hat, sieht das neue Symbol je nach Gerät erst nach erneutem Hinzufügen

## 0.15.0 (22.12.2026)

Bedienung auf dem Handy. Ab Tabletbreite und auf Papier bleibt alles, wie es war.

- Menü: Unter „Mehr“ ließ sich nicht bis „Abmelden“ rollen – das Ende des Menüs lag hinter der Leiste unten. Es
  endet jetzt über ihr
- Listen als Karten: Buchungen, Instandhaltung und Tätigkeiten, Wohnungen, Häuser der Übersicht, im Haus Wohnungen
  und Eigentümer, in der Wohnung Zahlungen, Mietverlauf, Nebenkosten und Dokumente. Oben stehen Bezeichnung und
  Betrag, darunter klein das Übrige; die ganze Karte öffnet den Eintrag. Jahresvergleiche bleiben Tabellen: Die
  erste Spalte steht, der rechte Rand läuft aus, solange dort noch etwas folgt
- Lange Listen zeigen 25 Einträge und „Mehr laden“, Buchungen, Arbeiten und Zahlungen unter dem Monat
- „Neu“ steht in der Mitte der Leiste unten (Buchung, Arbeit, Dokument, Nebenkostenabrechnung, Haus, Termin) für
  alle, die etwas anlegen dürfen; die Suche bleibt oben. Die Beschriftung der Leiste ist 12 statt 11 px groß
- Filter: Über der Liste bleibt die Suche, alles Weitere öffnet „Filter“ von unten. Zeitraum, Reiter und die Knöpfe
  im Kopf einer Seite stehen in einer Zeile zum Wischen; Reiter sehen anders aus als die Wahl des Zeitraums.
  Kennzahlen stehen zu zweit nebeneinander, das Haus hat Sprungmarken zu seinen Abschnitten
- Nebenkosten: je Kostenposition eine Karte, der laufende Schritt als „Schritt 2 von 4“, „Weiter“ und „Speichern“
  bleiben über der Leiste unten stehen, „Abrechnung abschließen“ steht abgesetzt unter „Speichern“
- Felder sind am Handy 16 px groß und 44 px hoch (das iPhone vergrößert die Seite sonst beim Antippen), Verweise
  und kleine Knöpfe haben eine Tippfläche von 44 px
- Datum ohne Punkte: `24122026` wird beim Tippen zu `24.12.2026`, ein Monat `122026` zu `12.2026`
- Buchung erfassen: „Beleg fotografieren“ öffnet am Handy die Kamera, daneben lässt sich eine Datei wählen. Der
  Beleg liegt am Haus der Buchung; eine Aufnahme heißt nach Bezeichnung und Tag. Hat die Buchung schon einen Beleg,
  kommt die Datei zu den weiteren Belegen
- Diagramme: Über viele Jahre stehen die Jahre zweistellig und nur unter jeder zweiten oder dritten Säule
  (12, 15, 18 …), lange Hausnamen als Kürzel in zwei Zeilen. Die Tabelle hinter einem Diagramm (für
  Vorleseprogramme) machte Übersicht und Statistiken bei 360 px breiter als den Schirm
- Als App auf dem Startbildschirm: eigenes Symbol (180, 192 und 512 px, eins davon „maskable“). Ohne Verbindung
  erscheint „Keine Verbindung“ mit „Erneut versuchen“ statt der Fehlerseite des Browsers; ein kleiner Service
  Worker hebt dafür nur diese Seite auf, keine Seite mit Daten (nur über HTTPS)
- Telefonnummern in der Wohnung wählen beim Antippen; Telefon, PLZ und Stunden öffnen die passende Tastatur
- Kleinigkeiten: In der Häuserliste bricht die Adresse um, statt abgeschnitten zu werden; die Suche schließt am
  Handy mit „Schließen“; von der nächsten Zählerkachel ist mehr zu sehen; die grünen, gelben und roten Marken
  („Voll vermietet“) haben im hellen Modus genug Kontrast (mindestens 4,5:1)

## 0.14.1 (22.12.2026)

Ergebnis einer Sicherheitsprüfung des Standes 0.14.0. Von außen und ohne Anmeldung war nichts zu erreichen; die
Befunde betreffen angemeldete Benutzer mit eingeschränkten Rechten und die Anmeldung selbst.

- Zugänge der Mieter: Wer nur einzelne Häuser bearbeitet, konnte den Zugang eines Mieters aus einem anderen Haus über
  dessen Benutzernamen an ein eigenes Mietverhältnis hängen, ihm ein Kennwort geben und sich als dieser Mieter
  anmelden. Verbinden lässt sich ein vorhandener Zugang jetzt nur noch, wenn alle seine Mietverhältnisse in Häusern
  liegen, die man selbst bearbeitet; sonst heißt es wie bei jedem vergebenen Namen „Diesen Benutzernamen gibt es
  schon“. Kennwort und Sperre eines Zugangs, der auch zu einem fremden Haus gehört, ändert nur, wer alle seine Häuser
  bearbeitet; vom eigenen Mietverhältnis lösen geht weiter
- Anmeldung: Fünf falsche Kennwörter sperrten den Namen für alle – wer einen Benutzernamen kannte, hielt dessen
  Inhaber so von außen dauerhaft draußen. Die Sperre gilt jetzt je Name und Adresse des Aufrufers. Erst ab
  50 Fehlversuchen über alle Adressen (`LOGIN_NAME_FAILURES`, 0 schaltet es ab) ist der Name überall gesperrt, außer
  an der Adresse, von der zuletzt eine richtige Anmeldung kam. Die Sperre je Adresse bleibt
- Namen der Mieter: An Mietbuchungen und Zahlungen auf Forderungen steht der Mieter als Zahler, an Forderungen als
  Schuldner. Liste, Suche, Formular und CSV der Buchungen und der offenen Forderungen zeigten ihn auch ohne das Modul
  Objekt. Dort bleibt das Feld jetzt leer („Mieter“), die Suche findet den Namen nicht, und beim Speichern ohne
  Eingabe bleibt er, wie er ist. Handwerker und Versorger stehen unverändert da
- Änderungsprotokoll: Eine Anfrage mit einem halben Zeichenpaar im Feldnamen wurde ausgeführt, die Zeile im
  Protokoll fehlte aber. Solche Zeichen werden ersetzt, und lässt sich eine Zeile trotzdem nicht schreiben, entsteht
  sie ohne Einzelheiten. Ein Formular, das als Formular mit Dateien geschickt wird, steht jetzt mit seinen Feldern da
  statt nur als „Datei-Upload“. Passen nicht alle Felder in die Zeile, nennt ihr Schluss, wie viele fehlen
- Dokumente: Die Fehlerseite einer Buchung oder Arbeit nannte den Namen des Dokuments zu jeder mitgeschickten
  Nummer, auch ohne das Modul Dokumente. Sie nennt jetzt nur, was schon am Eintrag hängt, sonst nur mit dem Modul
- Datum: Eingaben gelten von 1900 bis 2199. Ein Mietbeginn im Jahr 1 legte für jeden Monat seither eine Mietbuchung
  an (über 24.000) und hielt den Abgleich der Mieten fast eine Minute auf
- Angaben, die keine Zahl sind (hochgestellte Ziffern, endlose Zahlen als Seite oder Nummer, ein Monat im Jahr 1,
  eine Liste als Nummer einer Position), enden nicht mehr als Serverfehler
- Der Import von Zählerständen liest Excel-Dateien und die Kennwortänderung prüft das alte Kennwort in einem eigenen
  Thread; beides hielt bis dahin alle anderen Anfragen auf
- Dateien: Wird ein Eintrag mit Dateien nicht gespeichert (Fehler in der Eingabe, fehlendes Recht zum Buchen),
  bleiben seine Dateien nicht mehr ohne Eintrag in der Ablage liegen; das Recht zum Buchen wird vor dem Ablegen
  geprüft. Beim Löschen geht die Datei erst, wenn der Eintrag sicher gelöscht ist
- Indexer: Scheitert ein Upload an der Lesefrist, stehen die übrigen Uploads desselben Benutzers einen Tag lang
  hinter allen anderen Dateien. Viele kleine, nicht lesbare Dateien halten so nur noch die eigenen auf
- CSV, PDF und Antworten für die Oberfläche tragen wie die Seiten `Cache-Control: no-store`; nur feste Dateien und
  Vorschaubilder nicht
- Das Kennwort eines Speicherorts steht in keiner Ausgabe des Programms mehr (Verbindungsdaten in Meldungen)
- `.env.example`: `APP_BIND=127.0.0.1` als Vorgabe, der Port ist dann nur für den Proxy auf demselben Server offen.
  Bestehende `.env` bleiben, wie sie sind
- Offen: Pillow 13.0.0 hat eine gemeldete Lücke (CVE-2026-137940, Absturz in `ImageMath`) ohne korrigierte Version.
  Die Anwendung benutzt diese Funktion nicht. `SMB_ENCRYPT` bleibt in der Vorgabe aus, weil ältere Dateiserver
  SMB 3 nicht anbieten; wo der Server es kann, auf `true` stellen

## 0.14.0 (22.12.2026)

Freie Zeitspannen in den Auswertungen, freistehende Seitenleiste.

- „Zeitraum“ neben „Gesamt“ öffnet die Felder Von und Bis. Sie nehmen ein Jahr (2025 bis 2026), einen Monat (03.2025)
  oder einen Tag; bleibt eine Seite leer, reicht der Zeitraum vom Beginn der Daten bzw. bis zum laufenden Monat.
  Das gilt für Übersicht, Häuser, Wohnungen und Statistiken samt CSV, und die Wahl geht beim Wechsel zu einem Haus oder
  einer Wohnung mit
- Verglichen wird mit dem gleich langen Zeitraum davor. In den Zahlungen einer Wohnung grenzt die Zeitspanne auch die
  Liste der Buchungen ein
- Diagramme je Jahr zählen angebrochene Jahre am Rand der Zeitspanne nur mit ihrem Teil
- Die Seitenleiste steht frei auf der Fläche, mit etwas Abstand zum Rand und runden Ecken, auch eingeklappt. Farben
  und Platz des Inhalts bleiben, ebenso das Menü am Handy
- Nach der Anmeldung öffnet sich die Oberfläche einmal als Kreis vom Logo her. Sonst nie, und nicht bei „Bewegung
  reduzieren“

## 0.13.0 (21.12.2026)

Mieter-Bereich: Mieter melden sich mit einem eigenen Zugang an und sehen unter `/mein` ihre Wohnung – und nur sie.

- Zugänge: Im neuen Punkt „Mieterbereich“ (Reiter „Zugänge“, auch über „Mieterzugang“ am Mietvertrag) legt die
  Verwaltung je Mietverhältnis einen oder mehrere Zugänge an, sperrt sie, setzt ein neues Kennwort oder löscht sie.
  Das vergebene Kennwort gilt bis zur ersten Anmeldung. Ein Zugang kann zu mehreren Mietverhältnissen gehören
  (Wohnung und Garage, Umzug im Haus); der Mieter wechselt dann oben zwischen ihnen. Die Konten der Mieter stehen
  nicht bei den Benutzern in den Einstellungen und bekommen dort nie eine Rolle oder ein Haus
- Übersicht und „Vertrag & Miete“: Wohnung, Mietbeginn, Kaution, Kündigungsfrist, die aktuelle Miete mit ihren
  Bestandteilen und ihr Verlauf, offene Posten mit Betrag und Fälligkeit, dazu der Ansprechpartner (Vermieter des
  Hauses aus den Stammdaten). Notizen und Vermerke der Verwaltung stehen dort nicht
- Nebenkostenabrechnungen: jede abgeschlossene Abrechnung des Mietverhältnisses mit Kosten, Vorauszahlungen,
  Nachzahlung oder Guthaben und der neuen Vorauszahlung; bei hier gerechneten Abrechnungen die Anteile je Kostenart
  mit Schlüssel und Bezugsgrößen wie im Schreiben. Belege, das Schreiben als Datei und alle anderen Dokumente bleiben
  der Verwaltung vorbehalten; Entwürfe sieht der Mieter nicht
- Zähler der Wohnung: Stände und Verbrauch seit dem Einzug als Liste und Diagramm. Der Mieter meldet selbst
  Zählerstände: im laufenden Mietverhältnis, höchstens 31 Tage zurück, nicht kleiner als der vorige Stand und nie
  über eine Ablesung der Verwaltung hinweg. Eine eigene Meldung nimmt er sieben Tage lang zurück. Bei der Verwaltung
  trägt eine solche Ablesung die Marke „Mieter“
- Zählerwechsel: Den Wechsel trägt weiter die Verwaltung ein. Danach sieht der Mieter beide Zähler: den alten als
  „ausgebaut“ mit Ausbaustand und ohne Meldung, den neuen mit Einbaustand und eigener Reihe – sein erster Stand darf
  kleiner sein als der letzte des alten. Das gilt auch für den Wechsel ohne Datum; der Verbrauch rechnet dort das
  Stück bis zum Ausbaustand und ab dem Einbaustand mit. Meldet ein Mieter einen kleineren Stand, bevor der Wechsel
  eingetragen ist, kommt er nicht an, und die Meldung bittet ihn, der Verwaltung zu schreiben. Wer nach einem
  Wechsel einzieht, sieht den alten Zähler nicht
- Eigene Zähler: Der Mieter führt beliebige eigene Zähler (Strom, Gas beim Versorger) mit Ständen, Verbrauch und
  Hochrechnung aufs Jahr. Sie gehören ihm allein: Die Verwaltung sieht sie auf keiner Seite, und das
  Änderungsprotokoll hält nur fest, dass etwas geändert wurde, nicht was
- Nachrichten: Der Mieter schreibt der Verwaltung zu einem Thema (Allgemeines, Schaden oder Mangel, Abrechnung,
  Vertrag, Zähler), die Verwaltung antwortet im Mieterbereich oder schreibt von sich aus. Neue Nachrichten stehen
  mit Zahl in der Navigation und bei den Hinweisen; ein Anliegen lässt sich erledigen, eine neue Nachricht öffnet
  es wieder. Höchstens 30 Nachrichten je Stunde und Mietverhältnis, je 4.000 Zeichen
- Mitteilungen: Die Verwaltung veröffentlicht Mitteilungen für die Mieter eines Hauses oder aller Häuser, auf
  Wunsch als wichtig hervorgehoben, mit Erscheinungs- und Ablaufdatum. Der Mieter sieht, was in seiner Mietzeit
  erschienen ist; die Verwaltung sieht, wie viele Mietverhältnisse eine Mitteilung gelesen haben
- Rechte: Der Mieterbereich der Verwaltung gehört zum Modul Objekt (lesen: ansehen; bearbeiten: antworten,
  veröffentlichen, Zugänge). Wer auf Häuser beschränkt ist, sieht nur deren Mieter und schreibt nur ihnen;
  Mitteilungen an alle Häuser verfasst nur, wer nicht beschränkt ist
- Sicherheit: Mieter sind eine eigene Rolle unter allen anderen. Jede Seite der Verwaltung lehnt sie ab, jede Nummer
  in einer Adresse des Mieter-Bereichs ist an das eigene Mietverhältnis gebunden (fremde geben 404), Anfragen sind
  auf 1 MB begrenzt
- Datenbank: Migration 0014 (Rolle `mieter`, `user_leases`, `tenant_meters`, `tenant_meter_readings`,
  `tenant_threads`, `tenant_messages`, `notices`, `notice_reads`, Spalte `meter_readings.by_tenant`)

## 0.12.0 (21.12.2026)

- Zähler: Schätzung und Prognose in der Übersicht. Hinter den Jahren steht die Spalte „Prognose“ für das nächste
  Jahresende: der erwartete Stand, darunter der erwartete Verbrauch. Fortgeschrieben wird ab der jüngsten Ablesung
  mit dem mittleren Verbrauch der letzten drei Jahre, für die sich einer ergibt; eine Ablesung im laufenden Jahr
  zählt mit, dann kommt nur der Rest des Jahres dazu. Ausgebaute Zähler und Zähler ohne gemessenen Verbrauch
  bekommen keine Prognose, weiter als zwei Jahre über die letzte Ablesung reicht sie nicht
- Fehlt in einem Jahr der Übersicht der Stand zum Jahresende, liegt aber eine Ablesung davor und eine danach, steht
  dort der Stand auf der Geraden dazwischen, mit dem Verbrauch, der sich daraus ergibt. Geschätzte Werte tragen
  ein „≈“ und sind blasser; der Zeiger nennt, woraus geschätzt ist. Fehlt nach einem Zählerwechsel der Ausbau- oder
  Einbaustand, bleibt der Hinweis stehen: Dort ist der Stand nachzutragen
- Im Diagramm „Zählerstände im Verlauf“ führen gestrichelte Linien zu den geschätzten Ständen und zur Prognose;
  Durchschnitt und Zuwachs rechnen weiter nur mit gemessenen Ständen
- Die Schätzung gilt nur der Übersicht: Nebenkosten und CSV-Export rechnen und nennen allein Ablesungen

## 0.11.2 (21.12.2026)

Folge der Sicherheitsprüfung aus 0.11.1. An Aussehen und Bedienung ändert sich nichts.

- Content-Security-Policy: Der Browser führt nur noch Skripte aus den Dateien der Anwendung aus
  (`script-src 'self'`, ohne `'unsafe-inline'` und `'unsafe-eval'`). Text, der es als Skript in eine Seite schafft –
  wie beim Fund in 0.11.1 –, wird damit nicht mehr ausgeführt: weder als `<script>`, noch als `on…`-Attribut, noch
  über `eval`. Für Stile bleibt `'unsafe-inline'`, weil Diagramme und Balken ihre Lage als `style`-Attribut tragen
- Alpine ist jetzt der CSP-Build (`@alpinejs/csp` 3.17.5, dieselbe Version wie bisher): Er wertet die Ausdrücke der
  Vorlagen mit einem eigenen Parser aus statt als Programmtext. Jede Komponente steht mit Namen in `app.js`; was
  der Server ihr mitgibt (Positionen einer Abrechnung, Rechte je Haus, die Auswahl einer Arbeit), kommt als
  `data-`Attribut und nie mehr als Text in einem ausgewerteten Ausdruck
- Die drei Skripte in der Seite selbst (Farbmodus und eingeklappte Seitenleiste vor dem ersten Zeichnen, Stand der
  rollenden Seitenleiste) stehen in `theme.js`; Filter, die sofort gelten, hängen an `data-auto` statt an `onchange`
- `tests/test_csp.py` prüft die Kopfzeile und hält fest, dass keine Vorlage ein Skript oder ein `on…`-Attribut
  enthält, jedes `x-data` eine Komponente aus `app.js` nennt und kein Alpine-Ausdruck Text vom Server trägt. Die
  Regeln für neue Vorlagen stehen in `docs/ENTWICKLUNG.md` („Skripte und Content-Security-Policy“)

## 0.11.1 (21.12.2026)

- Zähler: Über der Tabelle steht „Zählerstände im Verlauf“ – die Stände zum Jahresende, wie sie in der Tabelle
  stehen, als Linien mit Fläche (bisher: die Veränderung des Jahresverbrauchs in Prozent, was bei sinkendem
  Verbrauch fallende Linien ergab). Je Zählerart ein kleines Diagramm mit eigener Achse, die Zähler des Hauses
  getrennt von denen der Wohnungen: Ein Hauptzähler drückt die Wohnungen nicht an den Boden, m³ und kWh teilen sich
  keine Achse. Die Farbe gehört zur Wohnung, in jedem Diagramm dieselbe. Nach einem Zählerwechsel setzt die Linie
  neu an. Unter jedem Diagramm der Durchschnitt pro Jahr je Zähler: der Zuwachs als Zahl und das Wachstum des
  Stands in Prozent (nach einem Zählerwechsel nur die Zahl). Zeiger oder Klick heben einen Zähler hervor und
  nennen seine Stände. Am Telefon stehen die Diagramme einer Reihe nebeneinander zum Wischen

Ergebnis einer Sicherheitsprüfung. Für den Betrieb ändert sich nur, was unter „Betrieb“ steht.

- Nebenkosten, Schritt „Werte je Wohnung“: Die Zählerart einer Position nimmt nur noch die bekannten Arten an und
  steht nicht mehr als Text in einem Attribut, das der Browser als Skript auswertet. Ein Verwalter konnte dort Code
  hinterlegen, der in der Sitzung jedes anderen lief, der die Abrechnung öffnet
- CSV-Exporte (Buchungen, offene Posten, Tätigkeiten, Zähler, Statistik): Text, der wie eine Formel beginnt
  (`=`, `+`, `-`, `@`), bekommt ein Hochkomma davor, wie bisher schon im Änderungsprotokoll; Zahlen bleiben Zahlen.
  Der Import nimmt das Hochkomma wieder ab, ein Export lässt sich also weiter unverändert einlesen
- Anmeldung: Namen über 64 und Kennwörter über 200 Zeichen werden nicht mehr geprüft, und die Sperre nach
  Fehlversuchen merkt sich nur den Anfang des Namens. Vorher ließ sich ihr Speicher ohne Anmeldung füllen
- Uploads: Anfragen mit Dateien über `REQUEST_MAX_MB` (20 MB) nimmt die Anwendung erst ab der Rolle Verwalter an.
  Anhänge einer Arbeit werden einzeln gelesen statt alle zugleich in den Arbeitsspeicher
- Indexer: Text je Datei ist begrenzt (10 Mio. Zeichen, 20.000 Seiten; der Rest bleibt ohne Text). Ein Dokument,
  bei dem das Lesen dreimal abbricht, wird mit Fehler übersprungen, statt nach jedem Neustart wieder als Erstes
  dranzukommen. Nach der Frist endet auch eine laufende Texterkennung; der Leseprozess bekommt die Zugangsdaten zur
  Datenbank und `SETTINGS_KEY` nicht mehr mit; Dateien von einer Freigabe werden beim Kopieren mitgezählt
  (`INDEX_MAX_MB`); Bilder nur in den Formaten ihrer Endungen
- Rechte je Modul, vier Stellen, an denen ein Modul Angaben eines anderen desselben Hauses zeigte: gebuchter Betrag
  in der Ordneransicht der Dokumente (jetzt nur mit Buchungen), „mit Miete verrechnet“ im Hinweis zur Kaution (nur
  mit Buchungen), Name des Mieters als Schuldner einer Forderung (nur mit Objekt), Teile einer aufgeteilten Buchung
  aus einem anderen Haus
- Speicherorte: Das gespeicherte Kennwort gilt nur für den Server, für den es eingegeben wurde; wer den Server
  ändert, gibt es neu ein (auch bei „Verbindung prüfen“). Jede Anfrage an einen Dateiserver hat eine Frist von
  60 Sekunden
- Seiten der Anwendung tragen `Cache-Control: no-store`: Browser und Proxys heben sie nicht auf, „Zurück“ nach dem
  Abmelden zeigt nichts mehr. Die Umleitung von HTTP auf HTTPS ebenso

Betrieb:

- `compose.yml`: Der Dienst `app` hat ein Speicherlimit (`APP_MEM_LIMIT`, Vorgabe 2g), wie Datenbank und Indexer
- Neu in `.env`: `SMB_ENCRYPT=true` lässt nur verschlüsselte Verbindungen zu den Speicherorten zu (SMB 3). Vorgabe
  `false`, weil ein Dateiserver ohne Verschlüsselung sonst nicht mehr erreichbar wäre

## 0.11.0 (21.12.2026)

- Buchungen: Unter der Suche steht der Verlauf der gefilterten Auswahl als Diagramm (Einnahmen und Ausgaben, wie sie
  in der Liste stehen): je Tag, wenn ein Monat gewählt ist, je Monat für ein Jahr oder bis zu zwei Jahre, sonst je
  Jahr. Ein Klick auf einen Monat oder ein Jahr grenzt die Liste darauf ein, die übrigen Filter bleiben
- Zähler: Über der Tabelle eines Hauses steht „Verbrauch im Verlauf“, ein Diagramm mit allen Zählern des Hauses.
  Weil Einheiten und Größen verschieden sind (m³, kWh; Hauptzähler und Wohnung), steht jede Linie als Veränderung
  in Prozent gegenüber ihrem ersten Jahr da, in der Farbe ihrer Zählerart. Die Liste darunter nennt je Zähler den
  Durchschnitt pro Jahr als Prozent und als Zahl (vom ersten zum letzten Jahr mit Verbrauch); Zeiger oder Klick
  heben einen Zähler hervor und zeigen seinen Verbrauch je Jahr

## 0.10.0 (20.12.2026)

- Instandhaltung und Tätigkeiten: Jede Arbeit hat eine eigene Seite mit Rechnung, Dokumenten (ein Klick öffnet die
  Datei) und Verzeichnissen; die Zeilen beider Übersichten und der Kachel auf der Hausseite führen dorthin. In den
  Tätigkeiten zeigt eine Büroklammer mit Zahl, wie viele Unterlagen hinterlegt sind; lange Notizen stehen in den
  Listen gekürzt, auf der Seite der Arbeit ganz
- Diagramme sind anklickbar: Eine Säule des Verlaufs öffnet die Buchungen ihres Monats (über mehr als zwei Jahre:
  ihres Jahres), im Vergleich die Buchungen des Hauses oder der Wohnung. Die Buchungsliste hat dafür den Filter
  „Monat“, eine Spalte „Beleg“ (ein Klick öffnet die Datei auf der gebuchten Seite) und nennt Einnahmen und Ausgaben
  getrennt, solange die Auswahl auf eine Seite passt
- Berechtigung je Haus und Modul: In den Einstellungen (Benutzer, „Zugriff auf Häuser“) steht je Benutzer eine
  Tabelle Häuser × Module mit den Stufen kein Recht, lesen, bearbeiten. Module: Objekt (Häuser, Wohnungen, Mieter,
  Verträge, Termine), Buchungen (mit Mieten, offenen Posten, Bankimport, Statistiken), Nebenkosten, Zähler,
  Dokumente, Instandhaltung (mit Tätigkeiten). Die Rolle bleibt Obergrenze: Leser schreiben nie. Bisherige
  Zuweisungen gelten weiter für alle Module mit „bearbeiten“ (Migration 0013)
- Ein Modul, das jemand an keinem Haus hat, fehlt in der Navigation und gibt „kein Zugriff“. Zusammengesetzte Seiten
  (Übersicht, Hausseite, Wohnungsseite, Fristen, Schnellzugriff, Statistik) zeigen jeden Teil nur mit seinem Modul.
  Ohne das Modul Objekt stehen Haus und Wohnung nur als Beschriftung da, Mieternamen gar nicht
- Verlinkte Dokumente: Wer einen Eintrag lesen darf, öffnet die Dokumente, die daran hängen (Rechnung und Unterlagen
  einer Arbeit, Belege einer Buchung, einer Abrechnung, eines Zählers, eines Vertrags, eines Termins), auch ohne das
  Modul Dokumente. Dokumentenseite, Ordner, Suche und die Auswahl vorhandener Dokumente verlangen das Modul
  Dokumente. „Als Ausgabe buchen“ an einer Arbeit verlangt Buchungen mit „bearbeiten“
- Abrechnung: Abschließen und das PDF je Mietverhältnis verlangen zusätzlich das Modul Objekt (Namen und Anschrift
  der Mieter)

## 0.9.0 (20.12.2026)

- Berechtigung je Haus: Leser und Verwalter lassen sich in den Einstellungen (Benutzer, „Zugriff auf Häuser“) auf
  einzelne Häuser beschränken. Sie sehen und ändern dann nur, was zu diesen Häusern gehört, auch in Summen, Suche,
  Statistik, Hinweisen, Exporten, Auswahllisten und beim Öffnen von Dateien; eine fremde Nummer in der Adresse gibt
  „nicht gefunden“. Administratoren sehen immer alles. Ohne angekreuztes Haus sieht ein beschränkter Benutzer nichts
- Für beschränkte Benutzer unsichtbar: Dokumente ohne Zuordnung, Termine ohne Haus, Hinweise zum Betrieb
  (Speicherorte, Index). Nur Unbeschränkte legen Häuser an und ändern den Katalog der Kostenarten. Der Bankimport
  schlägt nur eigene Häuser, Verträge und Empfänger vor
- Schließt ein beschränkter Benutzer eine Abrechnung ab, nennt die Belegübersicht nur Belege, die er sehen darf
- Drucken: Knopf „Drucken“ oben auf jeder Seite. Jede Seite kommt als Bericht im Querformat aufs Papier, mit
  Berichtskopf (Stand, Benutzer, gewählte Filter) und Seitenzahl, ohne Navigation, Knöpfe und Eingabeformulare;
  Tabellen stehen mit allen Spalten, der Kopf wiederholt sich auf jedem Blatt. Listen, die am Bildschirm blättern
  (Buchungen, Instandhaltung, Tätigkeiten, Dokumente, Protokoll), werden vollständig gedruckt (bis 5.000 Zeilen)
- Instandhaltung und Tätigkeiten: Beschriftungen „Arbeit“ und „Ausgeführt von“ statt „Was“ und „Wer“
- Für Entwickler: Listen- und Summenfunktionen verlangen `scope` (docs/ENTWICKLUNG.md, „Berechtigung je Haus“);
  Skripte geben `access.ALL` an

## 0.8.0 (20.12.2026)

- Instandhaltungsübersicht (`/instandhaltung`, neuer Eintrag in der Seitenleiste): wann was am Gebäude gemacht wurde,
  je Haus und Wohnung, mit zugeordneten Dokumenten und Verzeichnissen; Filter nach Haus, Jahr, Art und Suche. Auf
  der Hausseite stehen die letzten fünf Arbeiten
- Tätigkeitsübersicht (`/taetigkeiten`): alle Arbeiten mit Dauer, Stundensatz und Betrag, Summen für Stunden,
  Eigenleistung und Fremdleistung, Export als CSV. Die Dauer nimmt „1,5“ und „1:30“; die Vorgabe des Stundensatzes
  steht in den Einstellungen (Stammdaten), der Satz bleibt am Eintrag
- Fremdleistung: Firma, Rechnungsbetrag und die Rechnung (Dokument des Hauses wählen oder hochladen); ohne Rechnung
  steht „Rechnung fehlt“ am Eintrag. Auf Wunsch „als Ausgabe buchen“: legt die Ausgabe mit der Rechnung als Beleg
  an. Spätere Änderungen an der Arbeit ändern die Buchung nicht; Löschen der Arbeit lässt Buchung und Dokumente
- Für Skripte: `works.save` und die übrigen Funktionen in `app/works.py` (docs/ENTWICKLUNG.md)
- Abrechnung, Schritt 3: Einheit, Zähler und Hochrechnung stehen je Position in einem eigenen Feld über der
  Tabelle; der Tabellenkopf nennt nur noch Position und Einheit

## 0.7.0 (20.12.2026)

Rückmeldung nach der Nachpflege mit 0.6.0.

- Nacherfassen: Feld „Zuschläge“ je Mieter (Anteil an einer Reparatur); die Kosten stehen damit wie im Schreiben.
  Ein Abzug mit Minus gilt als Zuschlag
- Nacherfassen: Eine Leerstandszeile hat kein Ergebnis mehr (bisher −Kosten); Summen über die Ergebnisse zählen sie
  nicht als Nachzahlung. **Das Update setzt das Ergebnis vorhandener Leerstandszeilen auf 0**
- Nacherfassen ohne Oberfläche: `nk.save_manual` mit `nk.ManualIn` (docs/ENTWICKLUNG.md); „Festhalten“ ruft
  dieselbe Funktion auf
- Verbrauch aus Zählerständen, Hochrechnung: Wahl „Abzug je Wohnung danach“ (erst hochrechnen, dann je Wohnung
  abziehen; bei ganzen Einheiten rundet auch der Abzug in Prozent) und „Gesamtmenge“ von Hand, auf die statt des
  Hauptzählers hochgerechnet wird (Menge laut Bescheid; geht auch ohne Hauptzähler). Das Folgejahr übernimmt die
  Wahl, nicht die Menge
- Haus und Wohnungsliste: Spalte „Letzte Erhöhung“ mit dem Tag, ab dem die Kaltmiete zuletzt gestiegen ist (beim
  Überfahren: alte und neue Kaltmiete)
- Zähler-Import: „Gesamt“, „Hauptzähler“, „HZ“ meinen den Zähler des Hauses ohne Wohnung („Kaltwasser Gesamt“),
  wenn er eindeutig ist; eine Zeile „Summe“ wird nicht zugeordnet
- Zähler-Import: Zelle mit zwei Ständen nach einem Zählerwechsel („1002/neu 38“, „alt 1002 neu 38“, „1002 → 38“):
  Der erste Wert wird Ausbaustand des alten Zählers, der zweite Stand des neuen am Stichtag. Bei einem Wechsel
  ohne Datum legt die Zelle fest, welche Stände der Zeile an den alten und welche an den neuen Zähler gehen. Ohne
  angelegten Wechsel bleibt die Zelle abgelehnt („erst den Zählerwechsel anlegen“)
- Zahltag „gültig ab“ (Vertragsformular, MM.JJJJ): Ein geänderter Zahltag gilt ohne Angabe ab dem laufenden Monat
  und verschiebt keine vergangenen Buchungen mehr; wer ihn rückwirkend will, trägt einen früheren Monat ein. Monate
  davor behalten ihr Buchungsdatum. Bestehende Verträge bleiben, wie sie sind
- Hinweise: Teilzahlungen stehen als „N Mieten teilweise offen“ mit dem Rest, getrennt von „nicht gezahlt“; das
  Abzeichen an „Mieten“ bei den Buchungen heißt „offen“

## 0.6.0 (20.12.2026)

Was nach der Nachpflege mit 0.5.0 noch fehlte.

- Abrechnung nacherfassen: Ein Entwurf lässt sich in „nacherfasst“ umwandeln (Schritt 1, „Nacherfassen“); seine
  Positionen bleiben, seine Rechnung steht als Vorschlag in den Feldern
- Ein neuer Entwurf übernimmt die Positionen der letzten Abrechnung mit Positionen, auch einer nacherfassten
- Nacherfassen je Zeile: Abzüge und Gutschriften (die Kosten stehen davor wie im Schreiben), Datum des Schreibens,
  neue Vorauszahlung, „Nachzahlung offen“ (sie steht dann bei den offenen Posten, fällig 30 Tage nach dem Schreiben)
- Nacherfassen: Zeilen für Leerstand (Kosten, Dokument); ein Ergebnis für zwei Verträge nacheinander („ein Ergebnis
  mit …“ am Nachmieter)
- Abrechnung, Verbrauch aus Zählerständen: Abzug je Wohnung als Menge oder in Prozent (Gartenwasser beim Abwasser),
  vom gemessenen Verbrauch und vor einer Hochrechnung auf den Hauptzähler; die Erläuterung steht im Ausdruck der
  Wohnung, das Folgejahr übernimmt den Abzug
- Zähler: Vorgänger nachträglich zuweisen und die Verbindung wieder lösen (Karte „Vorgänger zuweisen“ bzw.
  „Zählerwechsel“ auf der Seite des Zählers)
- Zählerwechsel: getrennte Daten für Ausbau und Einbau, Wechsel ohne bekanntes Datum (mit Ausbau- und Einbaustand
  rechnet das Jahr trotzdem; ein Hinweis betrifft nur noch das Jahr des Wechsels), Beleg direkt am Wechsel. Als
  Ausbau- oder Einbaustand gilt auch eine Ablesung bis 14 Tage um den Wechsel
- Zähler-Import: nicht erkannte Zeilen in der Vorschau von Hand einem Zähler zuordnen; Zeilen ohne Nummer werden
  über Art und Lage erkannt („Kaltwasser OG“, „KW EG links“), wenn das eindeutig ist; eine zweite Tabelle im Blatt
  wird nicht mitgelesen (die Vorschau nennt die Zeile, ab der nicht gelesen wurde)
- Mieten: „Nicht gezahlt“ für einen Zeitraum von–bis (und wieder zurück); von Hand gebuchte Monate bleiben
- Mieten: Teilzahlung je Monat; der Rest bleibt offen (Mieten des Monats, offene Posten mit Mahnstufe, Hinweise,
  Monatsraster der Wohnung „teilweise“) und lässt sich später ausgleichen. Der gezahlte Betrag verteilt sich
  verhältnisgleich auf Kaltmiete, Nebenkosten und Heizung
- Mieten: Verrechnung mit Guthaben oder Kaution. Die Miete gilt als beglichen, der Vermerk steht an der Buchung;
  eine Gegenbuchung entsteht nicht, die Kaution im Vertrag bleibt (der Hinweis zur Kaution nennt den Betrag)
- Mieten: Zahltag je Vertrag (1–28, Vorgabe 1). Eine Miete wird erst an ihrem Buchungstag gebucht, nie mit Datum
  in der Zukunft; bis dahin steht sie als „fällig am …“ da
- Mieten: Eine Mietanpassung mitten im Monat zählt anteilig nach Tagen, bei den Buchungen und bei den vereinbarten
  Vorauszahlungen der Abrechnung. **Beim Update rechnet die App die automatischen Mietbuchungen solcher Monate
  neu**, auch in vergangenen Jahren; von Hand geänderte bleiben

## 0.5.0 (20.12.2026)

Was bei der Nachpflege mit 0.4.0 auffiel.

- Zeitraum: Neben „12 Monate“, dem laufenden und dem vorigen Jahr lässt sich jedes Jahr seit dem ersten mit Daten
  wählen, auf der Übersicht, bei Häusern, Haus, Wohnung (Überblick und Zahlungen) und in den Statistiken. Neue Jahre
  kommen mit dem Jahreswechsel von selbst dazu; das gewählte Jahr geht vom Haus zur Wohnung mit. „Gewinn und Verlust
  je Jahr“ zeigt alle Jahre statt der letzten fünf bis acht
- Mieten werden erst ab dem Datum „Auswertung und Mieten ab“ des Hauses gebucht (bisher „Auswertung ‚Gesamt‘ ab“).
  **Beim Update entfallen die automatischen Mietbuchungen aus der Zeit davor**; von Hand geänderte bleiben. Ohne das
  Datum gilt weiter der Mietbeginn
- Zähler: Arten „Einspeisung/Erzeugung“ und „Heizöl“ (ein PV-Zähler zählt damit nicht mehr zum Allgemeinstrom)
- Zähler wechseln in einem Schritt (Datum, Ausbaustand, neue Nummer, Einbaustand); Vorgänger und Nachfolger stehen
  in der Übersicht und im Export als eine Reihe, der Verbrauch läuft über den Wechsel hinweg. Fehlt der Ausbaustand,
  steht das dort und in der Abrechnung („Zählerwechsel am …, Ausbaustand fehlt“). Schon von Hand gewechselte Zähler
  bleiben zwei Zähler
- Zählerstände vieler Stichtage auf einmal: Import einer Tabelle „Zähler × Datum“ (CSV oder .xlsx, Zähler in Zeilen
  oder Spalten) mit Vorschau; das Muster je Haus enthält die Zähler und die schon erfassten Stände. Unplausible
  Stände (kleiner als der vorige, nach dem Ausbau) werden einzeln abgelehnt und mit Grund genannt
- Abrechnung, Verbrauch aus Zählerständen: wahlweise im Verhältnis der Wohnungszähler auf den Hauptzähler
  hochgerechnet (genau oder auf ganze Einheiten), mit Abzug vom Hauptzähler (Gartenwasser beim Abwasser). Die
  Differenz steht in Schritt 3, die Erläuterung im Ausdruck
- Abrechnung, Leerstand: eigene Personenzahl je Wohnung und eigener Verbrauch oder Betrag („davon Leerstand“; 0: der
  Leerstand trägt nichts)
- Abrechnung, Ausdruck: Gutschriften und Abzüge eines Mieters stehen unter den Betriebskosten und werden dort
  abgezogen (Betriebskosten, abzüglich Gutschriften, abzüglich Vorauszahlungen)
- Verbrauchswerte behalten in Schritt 3 ihre dritte Nachkommastelle (bisher beim Speichern auf zwei gekürzt)
- Fristen: eigene Termine lassen sich ändern (Bezeichnung, Datum, Wiederholung, Notiz, Haus oder Wohnung, Dokument)
- Vormieter mit „Beginn unbekannt“: Ein eingetragener Mietbeginn gilt als „spätestens ab“; ab dann nimmt der
  Vormieter an Abrechnungen teil (auch an nacherfassten), Mieten werden für ihn weiter nicht gebucht
- Änderungsprotokoll: Eintrag für Läufe ohne Oberfläche, `audit.note(…)` oder
  `python -m app.audit "Vorgang" "Einzelheiten"` ([docs/ENTWICKLUNG.md](docs/ENTWICKLUNG.md))

## 0.4.0 (20.12.2026)

Fehler und Lücken aus der ersten Befüllung mit echten Unterlagen.

- Excel-Dateien von einer Freigabe werden gelesen (bisher endeten alle im Zustand „Fehler“)
- LibreOffice-Dateien (`.ods`, `.odt`) werden gelesen und sind durchsuchbar
- Zuordnung zur Wohnung: Ordner mit Punkt im Namen („1.OG“, „2. OG“) werden erkannt; die Bezeichnung zählt nur als
  eigenes Wort („EG“ steckt nicht mehr in „Schornsteinfeger“ oder „Beleg“); Ordner gehen vor dem Dateinamen;
  „Erdgeschoss“ und „Obergeschoss“ gelten wie „EG“ und „OG“
- Art des Dokuments: Der Dateiname geht vor dem Ordner (eine Mahnung im Ordner „Rechnungen“ ist Schriftverkehr)
- Nach dem Update ordnet der Indexer die bekannten Dateien einmal neu ein, ohne sie erneut zu lesen. Von Hand
  Zugeordnetes bleibt. Excel- und LibreOffice-Dateien werden nachgelesen
- Buchungen: Abrechnungsjahr bei Betriebskosten (ein Bescheid für 2025 mit Datum aus 2026 zählt in der Abrechnung
  2025), Gutschrift bei Ausgaben und Rückzahlung bei Einnahmen
- Dokumente: Liste „Belege ohne Buchung“; ein Beleg lässt sich mit Grund als „nicht buchen“ kennzeichnen
- Nebenkostenabrechnung: Einheit beim Verbrauch (m³, kWh), Datum der Abrechnung wählbar, direkt zugeordnete Beträge
  und Gutschriften anderer Wohnungen stehen nicht mehr in der Abrechnung eines Mieters, „Direkt“-Positionen dürfen sich
  zu null ergänzen. Bei Zeiträumen, deren Abrechnungsfrist vorbei ist, sind „PDF je Mietverhältnis“ und „Im Ordner
  des Hauses ablegen“ nicht vorgewählt
- Notizen an Haus und Mietvertrag fassen 4000 Zeichen, „Kaution hinterlegt als“ 500
- Indexer: kleine Dateien zuerst; die SMB-Bibliothek schreibt nicht mehr jede Leseantwort ins Protokoll
- Zugriffsprotokoll (`ic.access`) mit der Adresse des Aufrufers

**Abrechnung**

- Personenzahl mit „gültig ab“ je Mietverhältnis; der Personenschlüssel rechnet mit dem Verlauf
- Eine Position lässt sich auf einzelne Wohnungen beschränken („Beteiligte Wohnungen“)
- Umlageschlüssel je Haus, wo er vom Katalog abweicht (Kostenarten › Schlüssel je Haus)
- Zeitanteile wahlweise nach Monaten statt nach Tagen; Personen für Leerstand beim Personenschlüssel
- Zwischenablesung bei Mieterwechsel: Verbrauch oder Betrag je Mietverhältnis statt Aufteilung nach Zeit
- Verbrauch aus den Zählerständen übernehmen
- Kostenarten, die über die Heizkostenabrechnung laufen, lassen sich kennzeichnen und bleiben aus neuen Abrechnungen
- Frühere Abrechnungen nacherfassen: Kosten und Vorauszahlungen je Mietverhältnis, wie verschickt, mit Dokument
- Neue Vorauszahlung je Mietverhältnis aus dem Ergebnis, im PDF genannt und als Mietstand übernehmbar
- PDF: Empfänger sind die Vertragspartner, nach dem Auszug an die neue Anschrift; Absender ist, wer zum Datum der
  Abrechnung Eigentümer oder Vermieter des Hauses war

**Buchungen**

- Import aus CSV: die eigene Liste (Spalten des Exports) oder ein Kontoauszug der Bank, mit Vorschau; schon
  vorhandene Buchungen werden erkannt
- Ein Beleg mit mehreren Kostenarten: weitere Zeilen im Formular ergeben eigene Buchungen zum selben Beleg
- Mehrere Belege je Buchung, jeweils mit Seite
- Offene Posten: Mietrückstände mit Mahnstufe und Notiz, Forderungen (Nachzahlung, Verfahrenskosten, Schadensersatz)
  mit Fälligkeit, Aktenzeichen, Teilzahlungen und Ausbuchen; Nachzahlungen aus einer abgeschlossenen Abrechnung
  stehen dort von selbst
- Export mit Spalte „Gutschrift“

**Stammdaten**

- Haus: Grundbuch, Grundstück, Grundsteuerwert, Messbetrag, Aktenzeichen, Energieausweis, Heizung, Vermerk zum
  Kauf, „Auswertung ab“ (damit „Gesamt“ nicht beim Kaufjahr beginnt)
- Eigentümer, Nießbraucher und Verwalter je Haus mit Zeitraum, Anschrift und Bankverbindung
- Wohnung: Art (Wohnung, Gewerbe, Garage, Stellplatz …), Nebenobjekt einer Wohnung, Umlagefläche neben der Fläche
  laut Vertrag
- Mietverhältnis: Personen mit Geburtsdatum und Rolle, Konto des Mieters, neue Anschrift, Kündigung (wann, durch
  wen, Grund), Kündigungsausschluss, Rechtsstreit, Kaution mit Art, Konto, Eingang, Zinsen und Rückzahlung
- Vormieter, von denen nur das Mietende bekannt ist („Beginn unbekannt“); sie lösen keine Mietbuchungen aus
- Miete: weiterer Bestandteil mit Bezeichnung (Garage, Stellplatz), Schreiben zur Mietanpassung verknüpfbar
- Zähler je Haus und Wohnung mit Nummer, Einbau und Eichfrist; Zählerstände erfassen (einzeln oder als Ableseliste),
  Übersicht der Stände und Verbräuche über die Jahre, Export als CSV
- Dokumente gehören zu einem Mietverhältnis; der Indexer erkennt den Namen des Mieters im Pfad

**Fristen und Hinweise**

- Fristen zu einer Wohnung und zu einem Dokument
- Abgeleitete Hinweise: Energieausweis läuft ab, Eichfrist eines Zählers, Ende des Kündigungsausschlusses, Kaution
  nach Mietende nicht abgerechnet, offene Forderungen; am Mietvertrag steht, ab wann die Miete frühestens steigen kann

**Änderungsprotokoll**

- Einstellungen › Änderungsprotokoll: wer wann was geändert hat, mit Suche, Filter und Export (nur Administratoren).
  Kennwörter stehen nie darin. Aufbewahrung über `AUDIT_KEEP_DAYS` (Vorgabe 730 Tage, 0: unbegrenzt)

Nicht enthalten: ein Dokument an mehreren Wohnungen zugleich; Texterkennung für Handschrift. Der Import ist mit
Sparkassen-CSV (CAMT) und Auszügen mit Soll/Haben-Spalten geprüft, andere Banken können abweichen.

## 0.3.0 (20.12.2026)

- Mieten werden von selbst gebucht: ab Mietbeginn, jeden Monat zum Ersten, anteilig bei Beginn oder Ende im Monat.
  Unter Buchungen › Mieten lässt sich ein Monat je Mieter als „nicht gezahlt“ kennzeichnen und wieder zurücknehmen;
  offene Monate stehen bei den Hinweisen. „Mieten buchen“ von Hand entfällt
- Automatische Mietbuchungen folgen dem Vertrag (Mietanpassung, Mietbeginn, Mietende, gelöschter Vertrag); von Hand
  geänderte bleiben. Eine gelöschte Mietbuchung gilt als nicht gezahlt
- Nach dem Update werden fehlende Mieten aller Verträge rückwirkend ab Mietbeginn gebucht
- Dokumente zeigt ohne Suche die Ordner der Speicherorte zum Durchblättern; mit Suche oder Filter die Treffer wie bisher

## 0.2.0 (20.12.2026)

- Betrieb hinter einem Reverse-Proxy mit HTTPS ist die Vorgabe (`HTTPS=true`): alle Cookies nur über HTTPS,
  `Strict-Transport-Security`, Umleitung von Aufrufen über HTTP, Hinweis auf der Anmeldeseite ([docs/HTTPS.md](docs/HTTPS.md))
- `COOKIE_SECURE` entfällt. Wer ohne HTTPS arbeitet, setzt `HTTPS=false`
- Fehlgeschlagene Anmeldungen stehen mit der Adresse des Aufrufers im Protokoll

## 0.1.0 (20.12.2026)

Erster Stand.

- Häuser, Wohnungen und Mietverträge mit Mietanpassungen im Verlauf
- Buchungen mit Aufteilung der Miete in Kaltmiete und Vorauszahlungen, Mieten eines Monats in einem Schritt
- Übersicht und Statistiken über alle Häuser, je Haus und je Wohnung; Gewinn und Verlust je Jahr
- Nebenkostenabrechnung in vier Schritten mit frei wählbaren Positionen, PDF je Mietverhältnis und Ablage auf der Freigabe
- Dokumente mit Volltextsuche, Texterkennung für Scans, automatischer Zuordnung zu Haus und Wohnung
- SMB-Freigaben in der Oberfläche einbinden, Kennwörter verschlüsselt
- Fristen und Hinweise (Abrechnungsfristen, fehlende Mieten, Leerstand, eigene Termine)
- Rollen Leser, Verwalter, Administrator; heller und dunkler Modus
