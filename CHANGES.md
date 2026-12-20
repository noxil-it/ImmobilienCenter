# ImmobilienCenter – Änderungen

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
