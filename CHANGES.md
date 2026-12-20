# ImmobilienCenter – Änderungen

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
