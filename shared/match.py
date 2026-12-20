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
    # Schreiben, die im Namen meist auch nennen, worum es geht („Mahnung Rechnung 4711“, „Kündigung Mietvertrag“)
    ("schriftverkehr", ("kuendigung", "mahnung", "zahlungserinnerung", "widerspruch", "mieterhoehung",
                        "mieterhoehungsverlangen", "abmahnung")),
    ("abrechnung", ("nebenkostenabrechnung", "betriebskostenabrechnung", "heizkostenabrechnung", "nk-abrechnung",
                    "nkabrechnung", "abrechnung")),
    ("vertrag", ("mietvertrag", "vertrag", "nachtrag", "vereinbarung")),
    ("protokoll", ("protokoll", "uebergabe", "abnahme", "zaehlerstand", "zaehlerstaende", "ablesung")),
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


_FLOORS = {"erdgeschoss": "eg", "obergeschoss": "og", "dachgeschoss": "dg", "untergeschoss": "ug",
           "kellergeschoss": "kg", "parterre": "eg"}
_UNIT_WORDS = ("we", "whg", "wohnung", "top", "einheit", "apartment", "app")


def tokens(value: str) -> list[str]:
    """Wörter und Zahlen eines Namens, einzeln: „1.OG“ -> 1, og; „WE03_Mietvertrag“ -> we, 3, mietvertrag.
    Geschosse heißen einheitlich („Erdgeschoss“ -> eg), Zahlen stehen ohne führende Nullen."""
    found = re.findall(r"[a-z]+|\d+", (value or "").lower().translate(_UMLAUTS))
    return [_FLOORS.get(token, token.lstrip("0") or "0" if token.isdigit() else token) for token in found]


def _contains(haystack: list[str], needle: list[str]) -> bool:
    size = len(needle)
    return any(haystack[index:index + size] == needle for index in range(len(haystack) - size + 1))


def unit_for_path(path: str, units: list[tuple[int, str]]) -> int | None:
    """Die Wohnung zu einem Pfad innerhalb des Hausordners: units = [(Nummer, Bezeichnung)].

    Ein Ordner oder der Dateiname muss die Bezeichnung als eigene Wörter enthalten („WE03“, „1.OG“, „EG links“,
    „…_WE3.pdf“): „EG“ steckt nicht in „Beleg“, „OG“ nicht in „Innogy“. Ordner gehen vor, der tiefste zuerst; der
    Dateiname zählt nur, wenn kein Ordner eine Wohnung nennt. Nur bei genau einem Treffer."""
    # Bezeichnungen mit Buchstaben werden als Ganzes gesucht; eine bloße Nummer wäre in jedem Datum zu finden
    keys = {unit_id: tokens(label) for unit_id, label in units if re.search(r"[a-zäöüß]", label.lower())}
    numbers = {unit_id: found[0] for unit_id, label in units
               if len(found := [token for token in tokens(label) if token.isdigit()]) == 1
               and all(token.isdigit() or token in _UNIT_WORDS for token in tokens(label))}
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if not parts:
        return None
    name = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]  # nur der Dateiname hat eine Endung
    for part in [*reversed(parts[:-1]), name]:
        words_ = tokens(part)
        hits = {unit_id for unit_id, key in keys.items() if key and _contains(words_, key)}
        if not hits:  # „Wohnung 3“, „Whg3“, „Top 3“ für „WE 3“ oder „3“
            hits = {unit_id for unit_id, number in numbers.items()
                    if any(_contains(words_, [word, number]) for word in _UNIT_WORDS)}
        if hits:
            return hits.pop() if len(hits) == 1 else None
    return None


# Wörter in Namen, die keinen Nachnamen bezeichnen, und Nachnamen, die in Ordnernamen meist etwas anderes meinen
_NAME_FILLER = {"und", "fam", "familie", "herr", "frau", "eheleute", "dr", "prof", "gmbh", "mbh", "ohg", "gbr"}
_AMBIGUOUS = {"winter", "sommer", "herbst", "garten", "keller", "haus", "bauer", "koch", "bank", "berg", "brand",
              "strom", "wasser", "hof", "markt", "schloss", "wald", "stein", "post", "schreiber", "richter", "maler"}


def tenant_for_path(path: str, tenants: list[tuple[int, str]]) -> int | None:
    """Das Mietverhältnis, das ein Ordner oder der Dateiname mit dem Namen des Mieters nennt: tenants = [(Nummer, Name)].

    Es genügt der Nachname als eigenes Wort („Mieter/Yilmaz/…“, „NK 2020 Yilmaz.pdf“); bei Namen, die auch ein
    gewöhnliches Wort sind („Winter“, „Koch“), muss der ganze Name dastehen. Ordner gehen vor, der tiefste zuerst.
    Nur bei genau einem Treffer – tragen zwei Mieter denselben Nachnamen, entscheidet der volle Name."""
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if not parts:
        return None
    name = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]
    keys = []
    for lease_id, tenant in tenants:
        first = tenant.split(",")[0] if "," in tenant else tenant  # „Nachname, Vorname“
        full = [token for token in tokens(tenant) if token not in _NAME_FILLER and not token.isdigit()]
        own = [token for token in tokens(first) if token not in _NAME_FILLER and not token.isdigit()]
        if not own:
            continue
        surname = own[0] if "," in tenant else own[-1]
        keys.append((lease_id, surname, full))
    for part in [*reversed(parts[:-1]), name]:
        found = set(tokens(part))
        whole = {lease_id for lease_id, _, full in keys if len(full) > 1 and all(token in found for token in full)}
        if len(whole) == 1:
            return whole.pop()
        hits = {lease_id for lease_id, surname, _ in keys
                if len(surname) >= 4 and surname not in _AMBIGUOUS and surname in found}
        if hits:
            return hits.pop() if len(hits) == 1 else None
    return None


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


def _by_name(value: str) -> str | None:
    name = words(value)
    found = set(name.split())
    joined = name.replace(" ", "")
    for category, hints in _NAME_HINTS:
        for hint in hints:
            plain = hint.replace("-", "")
            if hint in found or (len(plain) >= 5 and plain in joined):
                return category
    return None


def classify(path: str, ext: str, first_page: str = "") -> str:
    """Art des Dokuments: zuerst aus dem Dateinamen, dann aus den Ordnern (der tiefste zuerst), sonst aus dem Text
    der ersten Seite; Bilder ohne Hinweis sind Fotos. Eine Mahnung im Ordner „Rechnungen“ ist Schriftverkehr."""
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    name = parts[-1].rsplit(".", 1)[0] if parts and "." in parts[-1] else (parts[-1] if parts else "")
    for part in [name, *reversed(parts[:-1])]:
        category = _by_name(part)
        if category:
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
