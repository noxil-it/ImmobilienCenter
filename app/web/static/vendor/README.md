# Eingebundene Fremddateien

Alle Dateien werden lokal ausgeliefert; zur Laufzeit gibt es keinen Abruf von CDNs oder Google Fonts.

| Datei | Quelle | Version | Lizenz |
|---|---|---|---|
| `vendor/alpine-3.17.5.min.js` | npm `alpinejs`, `dist/cdn.min.js` | 3.17.5 | MIT |
| `fonts/inter-latin-wght-normal.woff2` | npm `@fontsource-variable/inter` | 5.3.0 | OFL-1.1 (`fonts/Inter-LICENSE.txt`) |
| `fonts/jetbrains-mono-latin-wght-normal.woff2` | npm `@fontsource-variable/jetbrains-mono` | 5.3.0 | OFL-1.1 (`fonts/JetBrainsMono-LICENSE.txt`) |
| `fonts/space-grotesk-latin-wght-normal.woff2` | npm `@fontsource-variable/space-grotesk` | 5.3.0 | OFL-1.1 (`fonts/SpaceGrotesk-LICENSE.txt`) |

Die Pakete wurden von registry.npmjs.org geladen und gegen deren SHA-512-Integritätswert geprüft.
Tailwind CSS wird nicht eingecheckt, sondern beim Image-Build mit der Standalone-CLI v4.3.5 kompiliert (`Dockerfile`).
