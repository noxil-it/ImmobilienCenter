"""Dateien einordnen: Haus und Wohnung aus Ordnernamen und Text, Art des Dokuments, Datum aus dem Namen.

Verglichen wird ohne feste Namensregeln: Groß- und Kleinschreibung, Umlaute, Leer- und Trennzeichen, führende
Nullen und die Abkürzung von „Straße“ spielen keine Rolle („Lindenstr12“ = „Lindenstraße 12“, „WE03“ = „WE 3“).
Was sich nicht eindeutig zuordnen lässt, bleibt ohne Zuordnung und kann in der Oberfläche zugeordnet werden.
"""

import re
from datetime import date

# Art eines Dokuments: Schlüssel -> Anzeige (Reihenfolge der Filter)
CATEGORIES = {
    "vertrag": "Verträge", "rechnung": "Rechnungen", "abrechnung": "Abrechnungen", "schriftverkehr": "Schriftverkehr",
    "protokoll": "Protokolle", "versicherung": "Versicherung", "gutachten": "Gutachten", "bescheid": "Bescheide",
    "foto": "Fotos", "sonstiges": "Sonstiges",
}
CATEGORY_SINGULAR = {
    "vertrag": "Vertrag", "rechnung": "Rechnung", "abrechnung": "Abrechnung", "schriftverkehr": "Schriftverkehr",
    "protokoll": "Protokoll", "versicherung": "Versicherung", "gutachten": "Gutachten", "bescheid": "Bescheid",
    "foto": "Foto", "sonstiges": "Sonstiges",
}
IMAGE_EXTS = frozenset({"jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "webp", "heic"})
# Wörter im Namen oder Pfad, an denen die Art zu erkennen ist; die erste passende Zeile gilt
_NAME_HINTS = (
    ("abrechnung", ("nebenkostenabrechnung", "betriebskostenabrechnung", "heizkostenabrechnung", "nk-abrechnung",
                    "nkabrechnung", "abrechnung")),
    ("vertrag", ("mietvertrag", "vertrag", "nachtrag", "vereinbarung")),
    ("protokoll", ("protokoll", "uebergabe", "abnahme", "zaehlerstand")),
    ("gutachten", ("gutachten", "expertise", "energieausweis")),
    ("versicherung", ("versicherung", "police", "schadenmeldung", "schadensmeldung")),
    ("bescheid", ("bescheid", "grundsteuer", "gebuehren")),
    ("rechnung", ("rechnung", "invoice", "beleg", "quittung", "angebot")),
    ("schriftverkehr", ("schreiben", "brief", "anschreiben", "kuendigung", "mahnung", "mieterhoehung", "anpassung",
                        "mitteilung", "schriftverkehr", "korrespondenz", "email", "e-mail")),
    ("foto", ("foto", "fotos", "bild", "bilder", "img", "dsc")),
)
# Wörter im Text der ersten Seite, falls der Name nichts verrät
_TEXT_HINTS = (
    ("abrechnung", ("nebenkostenabrechnung", "betriebskostenabrechnung", "heizkostenabrechnung")),
    ("vertrag", ("mietvertrag", "zwischen dem vermieter", "wird folgender vertrag")),
    ("protokoll", ("übergabeprotokoll", "wohnungsübergabe", "abnahmeprotokoll")),
    ("gutachten", ("gutachten", "sachverständig")),
    ("versicherung", ("versicherungsschein", "versicherungsnummer", "schadennummer", "schadenmeldung")),
    ("bescheid", ("bescheid", "rechtsbehelfsbelehrung")),
    ("rechnung", ("rechnungsnummer", "rechnungsdatum", "rechnung nr", "zahlbar bis", "umsatzsteuer", "ust-id")),
    ("schriftverkehr", ("sehr geehrte", "mit freundlichen grüßen")),
)
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def fold(value: str) -> str:
    """Kleinbuchstaben ohne Umlaute, Trennzeichen und führende Nullen; „strasse“ wird zu „str“."""
    value = (value or "").lower().translate(_UMLAUTS)
    value = re.sub(r"strasse|str\.", "str", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    value = re.sub(r"\b0+(\d)", r"\1", value)  # WE03 -> WE3, auch nach einem Leerzeichen
    value = re.sub(r"(?<=[a-z])0+(?=\d)", "", value)
    return value.replace(" ", "")


def words(value: str) -> str:
    """Wie fold, aber mit einem Leerzeichen zwischen den Wörtern (für die Suche nach ganzen Wörtern im Text)."""
    value = (value or "").lower().translate(_UMLAUTS)
    value = re.sub(r"strasse|str\.", "str", value)
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def house_for_folder(folder: str, houses: list[tuple[int, str, str]]) -> int | None:
    """Das Haus zu einem Ordnernamen: houses = [(Nummer, Name, Straße)]. Nur bei genau einem Treffer."""
    target = fold(folder)
    if not target:
        return None
    found = {house_id for house_id, name, street in houses
             if target in {fold(name), fold(street)} - {""}}
    if not found:  # „12_Lindenstrasse 12 Archiv“: der Name des Hauses steckt im Ordnernamen
        found = {house_id for house_id, name, street in houses
                 if any(len(key) >= 5 and key in target for key in {fold(name), fold(street)} - {""})}
    return found.pop() if len(found) == 1 else None


def unit_for_path(path: str, units: list[tuple[int, str]]) -> int | None:
    """Die Wohnung zu einem Pfad innerhalb des Hausordners: units = [(Nummer, Bezeichnung)]. Ein Ordner oder der
    Dateiname muss die Bezeichnung enthalten („WE03“, „Whg 3 Becker“, „…_WE3.pdf“); nur bei genau einem Treffer."""
    # Bezeichnungen mit Buchstaben („we3“) werden als Ganzes gesucht; eine bloße Nummer wäre in jedem Datum zu finden
    keys = {unit_id: fold(label) for unit_id, label in units if re.search(r"[a-z]", fold(label))}
    numbers = {unit_id: match.group(1) for unit_id, label in units
               if (match := re.fullmatch(r"\D*?(\d+)\D*", fold(label)))}
    found: set[int] = set()
    for part in reversed([p for p in path.replace("\\", "/").split("/") if p]):
        folded = fold(part.rsplit(".", 1)[0] if "." in part else part)
        hits = {unit_id for unit_id, key in keys.items() if re.search(rf"{re.escape(key)}(?![0-9])", folded)}
        if not hits:  # „Wohnung 3“, „Whg3“, „Top 3“ für „WE 3“ oder „3“
            hits = {unit_id for unit_id, number in numbers.items()
                    if re.search(rf"(?:we|whg|wohnung|top|einheit|apartment|app){number}(?![0-9])", folded)}
        if hits:
            found = hits
            break
    return found.pop() if len(found) == 1 else None


def house_in_text(body: str, houses: list[tuple[int, str, str]]) -> int | None:
    """Das Haus, dessen Straße mit Hausnummer im Text steht (Posteingang ohne Ordner je Haus)."""
    haystack = f" {words(body)} "
    found = set()
    for house_id, name, street in houses:
        for key in {words(street), words(name)} - {""}:
            if len(key) >= 5 and re.search(r"\d", key) and f" {key} " in haystack:
                found.add(house_id)
    return found.pop() if len(found) == 1 else None


def tenant_in_text(body: str, tenants: list[tuple[int, str]]) -> int | None:
    """Die Wohnung, deren Mieter mit vollem Namen im Text steht: tenants = [(Nummer der Wohnung, Name)]."""
    haystack = f" {words(body)} "
    found = set()
    for unit_id, tenant in tenants:
        key = words(tenant)
        if len(key) >= 6 and " " in key and f" {key} " in haystack:
            found.add(unit_id)
    return found.pop() if len(found) == 1 else None


def classify(path: str, ext: str, first_page: str = "") -> str:
    """Art des Dokuments aus Name und Ordnern, sonst aus dem Text der ersten Seite; Bilder ohne Hinweis sind Fotos."""
    name = words(path)
    tokens = set(name.split())
    joined = name.replace(" ", "")
    for category, hints in _NAME_HINTS:
        for hint in hints:
            plain = hint.replace("-", "")
            if hint in tokens or (len(plain) >= 5 and plain in joined):
                return category
    lowered = (first_page or "").lower()
    for category, hints in _TEXT_HINTS:
        if any(hint in lowered for hint in hints):
            return category
    return "foto" if ext.lower() in IMAGE_EXTS else "sonstiges"


_DATE_PATTERNS = (
    (re.compile(r"(?<!\d)(20\d{2}|19\d{2})[-_.](0[1-9]|1[0-2])[-_.](0[1-9]|[12]\d|3[01])(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(0[1-9]|[12]\d|3[01])[-_.](0[1-9]|1[0-2])[-_.](20\d{2}|19\d{2})(?!\d)"), "dmy"),
    (re.compile(r"(?<!\d)(20\d{2}|19\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(20\d{2}|19\d{2})[-_.](0[1-9]|1[0-2])(?!\d)"), "ym"),
)


def date_in_name(name: str) -> date | None:
    """Datum aus dem Dateinamen: 2024-03-14, 14.03.2024, 20240314 oder 2024-03 (dann der Monatserste)."""
    for pattern, order in _DATE_PATTERNS:
        match = pattern.search(name)
        if not match:
            continue
        try:
            if order == "ymd":
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            if order == "dmy":
                return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
            return date(int(match.group(1)), int(match.group(2)), 1)
        except ValueError:
            continue
    return None
