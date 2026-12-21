# Eingebundene Fremddateien

Alle Dateien werden lokal ausgeliefert; zur Laufzeit gibt es keinen Abruf von CDNs oder Google Fonts.

| Datei | Quelle | Version | Lizenz |
|---|---|---|---|
| `vendor/alpine-csp-3.17.5.min.js` | npm `@alpinejs/csp`, `dist/cdn.min.js` | 3.17.5 | MIT |
| `fonts/inter-latin-wght-normal.woff2` | npm `@fontsource-variable/inter` | 5.3.0 | OFL-1.1 (`fonts/Inter-LICENSE.txt`) |
| `fonts/jetbrains-mono-latin-wght-normal.woff2` | npm `@fontsource-variable/jetbrains-mono` | 5.3.0 | OFL-1.1 (`fonts/JetBrainsMono-LICENSE.txt`) |
| `fonts/space-grotesk-latin-wght-normal.woff2` | npm `@fontsource-variable/space-grotesk` | 5.3.0 | OFL-1.1 (`fonts/SpaceGrotesk-LICENSE.txt`) |

Die Pakete wurden von registry.npmjs.org geladen und gegen deren SHA-512-Integritätswert geprüft.

Alpine ist der CSP-Build: Er wertet die Ausdrücke der Vorlagen mit einem eigenen Parser aus statt mit `new Function`,
damit die Content-Security-Policy ohne `'unsafe-eval'` auskommt (Regeln für Vorlagen: `docs/ENTWICKLUNG.md`,
„Skripte und Content-Security-Policy“). Paket `csp-3.17.5.tgz`:
`sha512-7e5lYgzJJL2eZ7esnx+E7wtxws+VDs9em9ztttZ+AQAYEng2bABHFp2SUga0wt84RyfL7hc6B+S/RGglXsPf6w==`; die Datei daraus:
SHA-256 `48c170c92032e527cbae71b8ce75cf1f96ca06fa869a6120ef0fe438d8e92c36`.

Tailwind CSS wird nicht eingecheckt, sondern beim Image-Build mit der Standalone-CLI v4.3.5 kompiliert (`Dockerfile`).
