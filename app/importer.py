"""Buchungen aus einer CSV-Datei übernehmen: Datei lesen, Zuordnung vorschlagen, auf Vorhandenes prüfen, buchen.

Zwei Arten von Dateien werden erkannt:

- die eigene Liste im Format des Exports der Buchungen. Die Spalten werden an ihren Namen erkannt; Pflicht sind
  Datum, Haus, Art und Betrag. Haus, Wohnung, Art und Kostenart stehen mit ihrem Namen in der Datei.
- der Kontoauszug einer Bank als CSV (Buchungstag, Betrag oder Soll und Haben, Verwendungszweck, Zahlungsbeteiligter,
  IBAN). Wohin eine Zahlung gehört, wird vorgeschlagen: eine Miete, wenn Zahler oder Verwendungszweck einen Mieter
  nennen, sonst wie die jüngste Buchung mit demselben Empfänger oder Zahler.

Der Inhalt der Datei sind fremde Daten: Jede Zelle wird gekürzt, in SQL gehen nur Parameter. Das Lesen (read, assign,
suggest, from_form) kommt ohne Datenbank aus; catalog, assess und book greifen zu.
"""

import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt, ledger
from app.access import Scope
from app.estate import Invalid
from shared import match

MAX_BYTES = 2 << 20
MAX_ROWS = 500  # je Datei; mehr passt nicht in das Formular der Übernahme
HEAD_LINES = 30  # so weit oben muss die Kopfzeile stehen: Banken schreiben Angaben zum Konto davor
KINDS = {"liste": "Eigene Liste", "konto": "Kontoauszug"}
# Stand einer Zeile -> (Beschriftung, Klasse der Marke)
STATES = {"bereit": ("bereit", "badge-ok"), "offen": ("unvollständig", "badge-warn"),
          "vorhanden": ("schon vorhanden", "badge-off"), "gebucht": ("schon gebucht", "badge-off"),
          "fehler": ("Fehler", "badge-bad")}
RENT_OUT = "Eine Abbuchung kann keine Miete sein."

# Spalten der eigenen Liste: Name ohne Groß- und Kleinschreibung und Sonderzeichen -> Feld
LIST_COLUMNS = {"datum": "date", "haus": "house", "wohnung": "unit", "art": "category", "bezeichnung": "label",
                "empfaengerzahler": "party", "empfaenger": "party", "zahler": "party", "betrag": "amount",
                "kaltmiete": "rent_cold", "nebenkosten": "rent_nk", "heizung": "rent_heat", "mietmonat": "rent_month",
                "kostenart": "cost_type", "abrechnungsjahr": "cost_year", "gutschrift": "credit"}
LIST_REQUIRED = (("date", "Datum"), ("house", "Haus"), ("category", "Art"), ("amount", "Betrag"))
# Spalten eines Kontoauszugs; beim Datum gilt die erste vorhandene in dieser Reihenfolge
BANK_DATES = ("buchungstag", "buchungsdatum", "buchung", "datum", "valutadatum", "valuta", "wertstellung",
              "wertstellungstag")
BANK_TEXTS = ("buchungstext", "beschreibung", "text", "umsatztext", "buchungsdetails", "info")
_BANK_AMOUNT = re.compile(r"(betrag|umsatz)(in)?(eur|euro)?")
_BANK_DEBIT = re.compile(r"soll(in)?(eur|euro)?")
_BANK_CREDIT = re.compile(r"haben(in)?(eur|euro)?")
_NO_NAME = ("iban", "bic", "konto", "blz", "bank", "referenz")  # Spalten mit Nummern, nicht mit Namen
_YES = frozenset({"ja", "j", "x", "1", "true", "wahr", "yes", "y"})
# Wörter, die in „Mieter“ stehen, aber nicht auf dem Kontoauszug („Familie“, „und“)
_FILLER = frozenset({"und", "u", "herr", "herrn", "frau", "familie", "fam", "eheleute", "dr", "prof", "geb"})
_CATEGORY = {}
for _key, (_label, _income) in ledger.CATEGORIES.items():
    _CATEGORY.update({match.fold(_key): _key, match.fold(_label): _key, match.fold(_label.split("(")[0]): _key})


class Unreadable(ValueError):
    """Die Datei lässt sich nicht als Liste oder Kontoauszug lesen; die Meldung geht an die Oberfläche."""


@dataclass
class Row:
    """Eine Zeile der Datei, so weit sie gelesen und zugeordnet ist."""

    line: int  # Zeile in der Datei
    booked_on: date | None = None
    amount: Decimal | None = None  # ohne Vorzeichen
    flow: str = ""  # Kontoauszug: „in“ Eingang, „out“ Ausgang; eigene Liste: leer
    credit: bool = False  # eigene Liste: Gutschrift bei einer Ausgabe, Rückzahlung bei einer Einnahme
    text: str = ""  # Verwendungszweck
    party: str = ""
    iban: str = ""
    label: str = ""
    house_id: int | None = None
    unit_id: int | None = None
    category: str = ""
    cost_type_id: int | None = None
    cost_year: int | None = None
    rent_month: date | None = None
    rent_cold: Decimal | None = None
    rent_nk: Decimal | None = None
    rent_heat: Decimal | None = None
    names: dict = field(default_factory=dict)  # eigene Liste: Haus, Wohnung und Kostenart, wie sie in der Datei stehen
    error: str = ""  # nicht lesbar oder nicht zuzuordnen
    note: str = ""  # woher der Vorschlag kommt
    state: str = ""  # Schlüssel aus STATES
    pick: bool = False  # zum Übernehmen angehakt

    @property
    def target(self) -> str:
        """Wert der Auswahl „Objekt“: u:<Wohnung> oder h:<Haus>."""
        return f"u:{self.unit_id}" if self.unit_id else (f"h:{self.house_id}" if self.house_id else "")

    @property
    def booked_credit(self) -> bool:
        """Läuft das Geld gegen die Art? Beim Kontoauszug sagt es die Richtung der Zahlung, sonst die Angabe."""
        if self.flow and self.category in ledger.CATEGORIES:
            return ledger.CATEGORIES[self.category][1] != (self.flow == "in")
        return self.credit

    @property
    def signed(self) -> Decimal | None:
        """Der Betrag, wie er in den Buchungen stünde; None, solange Betrag oder Art fehlen."""
        if self.amount is None:
            return None
        if self.flow:
            return self.amount if self.flow == "in" else -self.amount
        if self.category not in ledger.CATEGORIES:
            return None
        income = ledger.CATEGORIES[self.category][1]
        return self.amount if self.category == "miete" or income != self.credit else -self.amount

    @property
    def month(self) -> date | None:
        """Der Monat, für den eine Miete gilt: der angegebene, sonst der des Datums."""
        day = self.rent_month or self.booked_on
        return fmt.month_start(day) if day else None

    def fail(self, message: str) -> None:
        self.error = f"{self.error}; {message}" if self.error else message


@dataclass
class Lease:
    id: int
    unit_id: int
    house_id: int
    tenant: str
    iban: str
    start_on: date
    end_on: date | None
    keys: list  # Namen der Mieter als Mengen von Wörtern

    def runs(self, month: date) -> bool:
        return self.start_on <= fmt.month_end(month) and (self.end_on is None or self.end_on >= month)


@dataclass
class Known:
    """Die jüngste Buchung eines Empfängers oder Zahlers in einer Richtung."""

    key: str
    positive: bool
    house_id: int
    unit_id: int | None
    category: str
    cost_type_id: int | None
    booked_on: date
    id: int


@dataclass
class Catalog:
    """Was die Zuordnung aus der Datenbank braucht."""

    houses: list = field(default_factory=list)  # (Nummer, Name, Straße)
    units: list = field(default_factory=list)  # (Nummer, Haus, Bezeichnung)
    cost_types: list = field(default_factory=list)  # (Nummer, Name)
    leases: list = field(default_factory=list)
    parties: list = field(default_factory=list)

    def house_of(self, row: Row) -> int | None:
        if row.unit_id is not None:
            return next((house_id for unit_id, house_id, _ in self.units if unit_id == row.unit_id), None)
        return row.house_id

    def lease_for(self, unit_id: int, month: date) -> Lease | None:
        """Der Vertrag der Wohnung in dem Monat, der jüngste zuerst (wie ledger.save)."""
        running = [lease for lease in self.leases if lease.unit_id == unit_id and lease.runs(month)]
        return max(running, key=lambda lease: lease.start_on, default=None)


# --- Zellen lesen ----------------------------------------------------------------------------------------------------

def decode(data: bytes) -> str:
    """UTF-8 (mit oder ohne Kennung), sonst die westeuropäische Kodierung von Windows, wie Excel sie schreibt."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def clean(value, limit: int = 200) -> str:
    """Eine Zelle: ohne Steuerzeichen und Zeilenumbrüche, auf eine sinnvolle Länge gekürzt. Das Hochkomma, das der
    Export vor Text setzt, der wie eine Formel beginnt (app.web.common.csv_text), fällt wieder weg."""
    cell = " ".join("".join(ch for ch in str(value or "") if ch >= " " or ch in "\t\n\r").split())
    if cell[:1] == "'" and cell[1:2] in ("=", "+", "-", "@"):
        cell = cell[1:]
    return cell[:limit].strip()


def _plain(value: str) -> str:
    """Zum Vergleichen: ohne Groß- und Kleinschreibung, Leerzeichen einfach."""
    return " ".join((value or "").casefold().split())


def parse_day(raw: str) -> date | None:
    """14.03.2026, 14.03.26 (so schreiben es Sparkassen), 2026-03-14 oder 14/03/2026. Leer: None."""
    value = (raw or "").strip().split(" ")[0].split("T")[0]
    if not value:
        return None
    for pattern in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            found = datetime.strptime(value, pattern).date()
        except ValueError:
            continue
        if 1900 <= found.year <= 2200:
            return found
    raise ValueError(f"„{raw}“ ist kein Datum.")


def parse_amount(raw: str) -> Decimal | None:
    """Betrag mit Vorzeichen: „-1.234,56“, „1234.56“, „1,234.56“, „45,50-“, „12,00 EUR“. Leer: None."""
    value = (raw or "").upper().replace("EUR", "").replace("€", "").replace("\u00a0", "").replace(" ", "")
    value = value.replace(fmt.MINUS, "-")
    if not value:
        return None
    sign = 1
    if value.endswith("-"):  # Vorzeichen hinter der Zahl
        value, sign = value[:-1], -1
    elif value.endswith("+"):
        value = value[:-1]
    if "," in value and "." in value and value.rfind(".") > value.rfind(","):
        value = value.replace(",", "")  # englische Schreibweise mit Komma als Tausenderzeichen
    number = fmt.parse_decimal(value)
    return None if number is None else number * sign


def parse_month(raw: str) -> date | None:
    """Mietmonat: „03.2026“, „3/2026“, „2026-03“ oder ein Datum -> Monatserster."""
    value = (raw or "").strip()
    if not value:
        return None
    found = re.fullmatch(r"(\d{1,2})[./-](\d{4})", value)
    if found:
        month, year = int(found.group(1)), int(found.group(2))
    else:
        found = re.fullmatch(r"(\d{4})[./-](\d{1,2})", value)
        if not found:
            return fmt.month_start(parse_day(value))
        month, year = int(found.group(2)), int(found.group(1))
    if not (1 <= month <= 12 and 1900 <= year <= 2200):
        raise ValueError(f"„{raw}“ ist kein Monat.")
    return date(year, month, 1)


# --- Datei lesen -----------------------------------------------------------------------------------------------------

def _list_columns(keys: list[str]) -> dict | None:
    """Die Spalten der eigenen Liste, wenn die Zeile ihre Kopfzeile ist. Fehlt eine Pflichtspalte: Unreadable."""
    own = "haus" in keys or ("art" in keys and "datum" in keys
                             and not any(key.startswith("verwendungszweck") for key in keys))
    if not own:
        return None
    columns: dict = {}
    for index, key in enumerate(keys):
        if key in LIST_COLUMNS:
            columns.setdefault(LIST_COLUMNS[key], index)
    missing = [f"„{label}“" for name, label in LIST_REQUIRED if name not in columns]
    if missing:
        raise Unreadable(f"In der Datei fehlt die Spalte {missing[0]}." if len(missing) == 1 else
                         f"In der Datei fehlen die Spalten {', '.join(missing[:-1])} und {missing[-1]}.")
    return columns


def _bank_columns(keys: list[str]) -> dict | None:
    """Die Spalten eines Kontoauszugs, wenn die Zeile seine Kopfzeile ist."""
    def first(found) -> int | None:
        return next((index for index, key in enumerate(keys) if found(key)), None)

    day = next((keys.index(name) for name in BANK_DATES if name in keys), None)
    columns = {
        "date": day, "amount": first(lambda key: bool(_BANK_AMOUNT.fullmatch(key))),
        "debit": first(lambda key: bool(_BANK_DEBIT.fullmatch(key))),
        "credit": first(lambda key: bool(_BANK_CREDIT.fullmatch(key))),
        "sign": first(lambda key: key in ("sollhaben", "sh", "sollhabenkennzeichen")),
        "purpose": [index for index, key in enumerate(keys) if key.startswith(("verwendungszweck", "vorgangverwend"))],
        "text": next((keys.index(name) for name in BANK_TEXTS if name in keys), None),
        "iban": first(lambda key: ("iban" in key or key == "kontonummer") and "auftragskonto" not in key),
        "payer": [], "payee": [], "both": [],
    }
    if day is None or (columns["amount"] is None and columns["debit"] is None and columns["credit"] is None):
        return None
    for index, key in enumerate(keys):
        if any(word in key for word in _NO_NAME):
            continue
        payer = any(word in key for word in ("zahlungspflichtig", "auftraggeber", "zahler"))
        payee = any(word in key for word in ("beguenstigt", "empfaenger"))
        if (payer and payee) or "zahlungsbeteiligt" in key or key == "name":
            columns["both"].append(index)
        elif payer:
            columns["payer"].append(index)
        elif payee:
            columns["payee"].append(index)
    return columns


def _list_row(line: int, cell, columns: dict) -> Row:
    def get(name: str, limit: int = 200) -> str:
        return cell(columns.get(name), limit)

    row = Row(line=line, label=get("label"), party=get("party"))
    row.names = {"house": get("house", 120), "unit": get("unit", 120), "cost_type": get("cost_type", 120)}
    try:
        row.booked_on = parse_day(get("date", 40))
        if row.booked_on is None:
            row.fail("Datum fehlt")
    except ValueError:
        row.fail(f"Datum „{get('date', 40)}“ nicht lesbar")
    raw_category = get("category", 80)
    row.category = _CATEGORY.get(match.fold(raw_category), "")
    if not row.category:
        row.fail(f"Art „{raw_category}“ unbekannt" if raw_category else "Art fehlt")
    value = None
    try:
        value = parse_amount(get("amount", 40))
        if row.category == "miete":
            parts = [parse_amount(get(name, 40)) for name in ("rent_cold", "rent_nk", "rent_heat")]
            if any(part is not None for part in parts):
                row.rent_cold, row.rent_nk, row.rent_heat = (fmt.cents(abs(part or 0)) for part in parts)
                total = row.rent_cold + row.rent_nk + row.rent_heat
                if value is not None and fmt.cents(abs(value)) != total:
                    row.fail("Kaltmiete, Nebenkosten und Heizung ergeben nicht den Betrag")
                value = total if value is None else value
    except ValueError:
        row.fail(f"Betrag „{get('amount', 40)}“ nicht lesbar")
    else:
        if not value:
            row.fail("Betrag fehlt")
        else:
            row.amount = fmt.cents(abs(value))
            income = ledger.CATEGORIES.get(row.category, ("", False))[1]
            if value < 0 and row.category == "miete":
                row.fail("Eine Miete kann nicht negativ sein")
            # eine Ausgabe steht mit oder ohne Minus in der Liste; eine Einnahme mit Minus ist eine Rückzahlung
            row.credit = match.fold(get("credit", 10)) in _YES or (value < 0 and income)
    try:
        row.rent_month = parse_month(get("rent_month", 20)) if row.category == "miete" else None
    except ValueError:
        row.fail(f"Mietmonat „{get('rent_month', 20)}“ nicht lesbar")
    try:
        row.cost_year = fmt.parse_int(get("cost_year", 10))
    except ValueError:
        row.fail(f"Abrechnungsjahr „{get('cost_year', 10)}“ nicht lesbar")
    return row


def _bank_row(line: int, cell, columns: dict) -> Row | None:
    """Eine Zeile des Kontoauszugs; None für Zeilen ohne Datum und Betrag (Salden, Fußzeilen)."""
    raw_day = cell(columns["date"], 40)
    raw = {name: cell(columns[name], 40) for name in ("amount", "debit", "credit")}
    if not raw_day and not any(raw.values()):
        return None
    row = Row(line=line, iban=cell(columns["iban"], 40))
    try:
        row.booked_on = parse_day(raw_day)
        if row.booked_on is None:
            row.fail("Datum fehlt")
    except ValueError:
        row.fail(f"Datum „{raw_day}“ nicht lesbar")
    try:
        if columns["amount"] is not None:
            value = parse_amount(raw["amount"])
            letter = cell(columns["sign"], 10)[:1].upper()
            if value is not None and letter in ("S", "H"):
                value = -abs(value) if letter == "S" else abs(value)
        else:
            value = abs(parse_amount(raw["credit"]) or 0) - abs(parse_amount(raw["debit"]) or 0)
    except ValueError:
        row.fail(f"Betrag „{raw['amount'] or raw['debit'] or raw['credit']}“ nicht lesbar")
    else:
        if not value:
            row.fail("Betrag fehlt")
        else:
            row.amount, row.flow = fmt.cents(abs(value)), "in" if value > 0 else "out"
    row.text = clean(" ".join(cell(index, 300) for index in columns["purpose"]), 300) or cell(columns["text"], 300)

    def name(kind: str) -> str:
        return next((found for found in (cell(index) for index in columns[kind]) if found), "")

    sides = (name("payer"), name("payee")) if row.flow != "out" else (name("payee"), name("payer"))
    row.party = name("both") or sides[0] or sides[1]
    row.label = row.text[:200]
    return row


def _delimiters(content: str) -> list[str]:
    """Die möglichen Trennzeichen, das häufigste im Anfang der Datei zuerst."""
    head = "\n".join(content.splitlines()[:HEAD_LINES])
    return sorted((";", "\t", ","), key=lambda sign: -head.count(sign))


def read(data: bytes) -> tuple[str, list[Row]]:
    """Datei lesen: („liste“ oder „konto“, Zeilen). Was sich nicht lesen lässt, kommt als Unreadable."""
    if len(data) > MAX_BYTES:
        raise Unreadable(f"Die Datei ist größer als {MAX_BYTES >> 20} MB. Bitte die Datei teilen.")
    content = decode(data).replace("\x00", "")
    if not content.strip():
        raise Unreadable("Die Datei ist leer.")
    problem: Unreadable | None = None
    for delimiter in _delimiters(content):
        reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter)
        lines: list[tuple[int, list[str]]] = []
        try:
            for cells in reader:
                lines.append((reader.line_num, cells))
        except csv.Error:
            continue
        for index, (_, cells) in enumerate(lines[:HEAD_LINES]):
            keys = [match.fold(value) for value in cells]
            try:
                columns, kind = _list_columns(keys), "liste"
            except Unreadable as exc:
                problem = problem or exc
                break
            if columns is None:
                columns, kind = _bank_columns(keys), "konto"
            if columns is not None:
                return kind, _rows(kind, lines[index + 1:], columns)
    raise problem or Unreadable(
        "Die Datei ist weder eine Liste mit den Spalten Datum, Haus, Art und Betrag noch der Kontoauszug einer Bank "
        "als CSV.")


def _rows(kind: str, lines: list, columns: dict) -> list[Row]:
    filled = [(number, cells) for number, cells in lines if any(value.strip() for value in cells)]
    too_many = f"je Datei gehen höchstens {MAX_ROWS}. Bitte die Datei teilen."
    if kind == "liste" and len(filled) > MAX_ROWS:
        raise Unreadable(f"Die Datei hat {len(filled)} Zeilen; {too_many}")
    rows = []
    for number, cells in filled:
        def cell(index: int | None, limit: int = 200, cells=cells) -> str:
            return clean(cells[index], limit) if index is not None and index < len(cells) else ""

        row = _list_row(number, cell, columns) if kind == "liste" else _bank_row(number, cell, columns)
        if row is not None:
            rows.append(row)
        if len(rows) > MAX_ROWS:
            raise Unreadable(f"Die Datei hat mehr als {MAX_ROWS} Zeilen; {too_many}")
    if not rows:
        raise Unreadable("Die Datei enthält unter der Kopfzeile keine Zeilen.")
    return rows


# --- Zuordnen --------------------------------------------------------------------------------------------------------

def name_keys(name: str) -> list[frozenset]:
    """Die Personen eines Mieternamens, je als Menge ihrer Wörter: „Anton und Greta Vogel“ -> {anton, vogel},
    {greta, vogel}; „Winter, Carla“ -> {winter, carla}. Ein einzelnes Wort zählt nur, wenn es lang genug ist."""
    parts = [[word for word in match.words(part).split() if word not in _FILLER and len(word) > 1]
             for part in re.split(r"[,;/&+]|\bund\b|\bu\.", name or "", flags=re.IGNORECASE)]
    parts = [part for part in parts if part]
    if not parts:
        return []
    last = parts[-1][-1]
    keys = []
    for part in parts:
        if len(part) == 1 and len(parts) > 1 and part[0] != last:
            part = [part[0], last]  # „Anton und Greta Vogel“: der Nachname steht nur einmal
        if len(part) >= 2:
            keys.append(frozenset(part))
    if not keys and len(parts) == 1 and len(parts[0][0]) >= 5:
        keys.append(frozenset(parts[0]))
    return keys


def _iban(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def tenant_for(row: Row, leases: list[Lease]) -> Lease | None:
    """Der Vertrag, dessen Mieter die Zahlung nennt (Name in Zahler oder Verwendungszweck, oder seine IBAN) und der
    im Monat der Zahlung läuft. Nur wenn es auf genau eine Wohnung zeigt."""
    if row.booked_on is None:
        return None
    month = fmt.month_start(row.booked_on)
    found_words = set(match.words(f"{row.party} {row.text}").split())
    iban = _iban(row.iban)
    found = [lease for lease in leases if lease.runs(month)
             and ((len(iban) >= 15 and lease.iban == iban) or any(key <= found_words for key in lease.keys))]
    if len({lease.unit_id for lease in found}) != 1:
        return None
    return max(found, key=lambda lease: lease.start_on)


def party_for(row: Row, parties: list[Known]) -> Known | None:
    """Die jüngste Buchung in derselben Richtung mit diesem Empfänger oder Zahler; der gleiche Name geht vor einem,
    der den anderen nur enthält."""
    key = _plain(row.party)
    if len(key) < 3 or not row.flow:
        return None
    best, best_rank = None, None
    for known in parties:
        if known.positive != (row.flow == "in"):
            continue
        if known.key == key:
            rank = 2
        elif min(len(known.key), len(key)) >= 4 and (known.key in key or key in known.key):
            rank = 1
        else:
            continue
        if best_rank is None or (rank, known.booked_on, known.id) > best_rank:
            best, best_rank = known, (rank, known.booked_on, known.id)
    return best


def suggest(rows: list[Row], catalog: Catalog) -> None:
    """Kontoauszug: je Zeile Haus, Wohnung, Art und Kostenart vorschlagen; ohne Anhaltspunkt bleibt die Zeile offen."""
    for row in rows:
        if row.booked_on is None or row.amount is None:
            continue
        lease = tenant_for(row, catalog.leases) if row.flow == "in" else None
        if lease is not None:
            row.house_id, row.unit_id, row.category = lease.house_id, lease.unit_id, "miete"
            row.rent_month = fmt.month_start(row.booked_on)
            row.label = f"Miete {fmt.MONTHS[row.booked_on.month - 1]}"
            row.note = f"Mieter: {lease.tenant}"[:200]
            continue
        known = party_for(row, catalog.parties)
        if known is not None:
            row.house_id, row.unit_id, row.category = known.house_id, known.unit_id, known.category
            if known.cost_type_id in {type_id for type_id, _ in catalog.cost_types}:
                row.cost_type_id = known.cost_type_id
            row.note = f"wie Buchung vom {fmt.day(known.booked_on)}"
            if row.category == "miete":
                row.rent_month = fmt.month_start(row.booked_on)


def assign(rows: list[Row], catalog: Catalog) -> None:
    """Eigene Liste: Haus, Wohnung und Kostenart über ihre Namen finden („Lindenstr. 12“ = „Lindenstraße 12“)."""
    for row in rows:
        house, unit, cost_type = (row.names.get(name, "") for name in ("house", "unit", "cost_type"))
        key = match.fold(house)
        found = {house_id for house_id, name, street in catalog.houses if key and key in (match.fold(name), match.fold(street))}
        if len(found) == 1:
            row.house_id = found.pop()
        else:
            row.fail(f"Haus „{house}“ {'nicht eindeutig' if found else 'unbekannt'}" if house else "Haus fehlt")
        if unit and row.house_id is not None:
            key = match.fold(unit)
            units = [unit_id for unit_id, house_id, label in catalog.units
                     if house_id == row.house_id and match.fold(label) == key]
            if len(units) == 1:
                row.unit_id = units[0]
            else:
                row.fail(f"Wohnung „{unit}“ unbekannt")
        if cost_type and row.category == "betriebskosten":
            key = match.fold(cost_type)
            row.cost_type_id = next((type_id for type_id, name in catalog.cost_types if match.fold(name) == key), None)
            if row.cost_type_id is None:
                row.fail(f"Kostenart „{cost_type}“ unbekannt")


def from_form(form) -> list[Row]:
    """Die Zeilen aus dem Formular der Vorschau (Felder r0_date, r0_amount, r0_target, …)."""
    rows = []
    for index in range(MAX_ROWS):
        prefix = f"r{index}_"
        if form.get(prefix + "date") is None and form.get(prefix + "amount") is None:
            continue

        def get(name: str, limit: int = 200, prefix=prefix) -> str:
            return clean(form.get(prefix + name) or "", limit)

        line = get("line", 9)
        flow = get("flow", 3)
        row = Row(line=int(line) if line.isdigit() else index + 1, flow=flow if flow in ("in", "out") else "",
                  credit=bool(get("credit", 3)), text=get("text", 300), party=get("party"), label=get("label"),
                  note=get("note"), category=get("category", 40), pick=bool(form.get(prefix + "pick")))
        try:
            row.booked_on = parse_day(get("date", 40))
        except ValueError:
            row.booked_on = None
        if row.booked_on is None:
            row.fail("Datum fehlt oder nicht lesbar")
        try:
            value = parse_amount(get("amount", 40))
            row.rent_cold, row.rent_nk, row.rent_heat = (
                None if part is None else fmt.cents(abs(part))
                for part in (parse_amount(get(name, 40)) for name in ("cold", "nk", "heat")))
        except ValueError:
            value = None
        if value is None or value <= 0:
            row.fail("Betrag fehlt oder nicht lesbar")
        else:
            row.amount = fmt.cents(value)
        kind, _, number = get("target", 30).partition(":")
        if kind in ("h", "u") and number.isdigit() and len(number) < 16:
            row.house_id, row.unit_id = (int(number), None) if kind == "h" else (None, int(number))
        cost_type = get("cost_type", 20)
        row.cost_type_id = int(cost_type) if cost_type.isdigit() and len(cost_type) < 16 else None
        try:
            row.cost_year = fmt.parse_int(get("cost_year", 10))
        except ValueError:
            row.fail("Abrechnungsjahr nicht lesbar")
        try:
            row.rent_month = parse_month(get("month", 20))
        except ValueError:
            row.rent_month = None
        rows.append(row)
    return rows


# --- Datenbank -------------------------------------------------------------------------------------------------------

async def catalog(conn: AsyncConnection, *, scope: Scope, tenants: Scope | None = None) -> Catalog:
    """Was sich Zeilen zuordnen lässt: Häuser, Wohnungen, Mietverhältnisse und bekannte Empfänger, nur aus den
    Häusern des Benutzers. tenants: die Häuser, an denen er das Modul Objekt hat (ohne Angabe: dieselben); nur deren
    Mietverhältnisse (Namen, IBAN) dienen der Zuordnung."""
    found = Catalog()
    params: dict = {}
    own = {alias: scope.where(f"{alias}.{'id' if alias == 'h' else 'house_id'}", params) for alias in ("h", "u", "b")}
    if tenants is not None:
        own["u"] += f" AND {tenants.where('u.house_id', params)}"
    found.houses = [(row.id, row.name, row.street) for row in await conn.execute(text(
        f"SELECT h.id, h.name, h.street FROM houses h WHERE {own['h']} ORDER BY h.name, h.id"), params)]
    found.units = [(row.id, row.house_id, row.label) for row in await conn.execute(text(
        f"SELECT u.id, u.house_id, u.label FROM units u WHERE {scope.where('u.house_id', params)} ORDER BY u.id"),
        params)]
    found.cost_types = [(row.id, row.name) for row in await conn.execute(text(
        "SELECT id, name FROM cost_types WHERE active AND allocable ORDER BY sort, name, id"))]
    people = defaultdict(list)  # weitere Personen des Mietverhältnisses
    for row in await conn.execute(text(
            "SELECT t.lease_id, t.name FROM tenants t JOIN leases l ON l.id = t.lease_id "
            f"JOIN units u ON u.id = l.unit_id WHERE {own['u']}"), params):
        people[row.lease_id].append(row.name)
    for row in await conn.execute(text(
            "SELECT l.id, l.unit_id, u.house_id, l.tenant, l.iban, l.start_on, l.end_on "
            f"FROM leases l JOIN units u ON u.id = l.unit_id WHERE {own['u']}"), params):
        keys = [key for name in (row.tenant, *people[row.id]) for key in name_keys(name)]
        found.leases.append(Lease(row.id, row.unit_id, row.house_id, row.tenant, _iban(row.iban), row.start_on,
                                  row.end_on, keys))
    latest: dict = {}
    for row in await conn.execute(text(
            "SELECT DISTINCT ON (lower(btrim(b.party)), (b.amount > 0)) b.party, (b.amount > 0) AS positive, b.house_id, "
            "b.unit_id, b.category, b.cost_type_id, b.booked_on, b.id FROM bookings b WHERE btrim(b.party) <> '' "
            f"AND {own['b']} ORDER BY lower(btrim(b.party)), (b.amount > 0), b.booked_on DESC, b.id DESC"), params):
        known = Known(_plain(row.party), row.positive, row.house_id, row.unit_id, row.category, row.cost_type_id,
                      row.booked_on, row.id)
        before = latest.get((known.key, known.positive))
        if before is None or (known.booked_on, known.id) > (before.booked_on, before.id):
            latest[known.key, known.positive] = known
    found.parties = list(latest.values())
    return found


async def assess(conn: AsyncConnection, rows: list[Row], known: Catalog, *, scope: Scope, pick: bool = True) -> None:
    """Den Stand jeder Zeile bestimmen: bereit, unvollständig, schon vorhanden, Miete schon gebucht oder Fehler.

    „Schon vorhanden“: Es gibt eine Buchung mit gleichem Datum, Haus und Betrag und gleicher Bezeichnung oder gleichem
    Empfänger. pick hakt an, was bereit ist; ohne pick bleibt die Auswahl, wie sie ist."""
    days = [row.booked_on for row in rows if row.booked_on is not None]
    months = [row.month for row in rows if row.category == "miete" and row.month is not None]
    existing = defaultdict(list)
    rents: set = set()
    if days:
        params = {"first": min(days), "last": max(days)}
        for booking in await conn.execute(text(
                "SELECT b.booked_on, b.house_id, b.amount, b.label, b.party FROM bookings b "
                f"WHERE b.booked_on BETWEEN :first AND :last AND {scope.where('b.house_id', params)}"), params):
            existing[booking.booked_on, booking.house_id, booking.amount].append(
                (_plain(booking.label), _plain(booking.party)))
    if months:
        params = {"first": min(months), "last": max(months)}
        rents = {(booking.lease_id, booking.rent_month) for booking in await conn.execute(text(
            "SELECT b.lease_id, b.rent_month FROM bookings b WHERE b.category = 'miete' AND b.lease_id IS NOT NULL "
            f"AND b.rent_month BETWEEN :first AND :last AND {scope.where('b.house_id', params)}"), params)}
    for row in rows:
        row.state = _state(row, known, existing, rents)
        if pick:
            row.pick = row.state == "bereit"


def _state(row: Row, known: Catalog, existing: dict, rents: set) -> str:
    if row.error or row.booked_on is None or row.amount is None:
        return "fehler"
    house_id = known.house_of(row)
    if house_id is None or row.category not in ledger.CATEGORIES:
        return "offen"
    if row.category == "miete":
        if row.flow == "out":
            row.error = RENT_OUT
            return "fehler"
        if row.unit_id is None:
            row.note = "Eine Miete braucht die Wohnung"
            return "offen"
        lease = known.lease_for(row.unit_id, row.month)
        if lease is not None and (lease.id, row.month) in rents:
            return "gebucht"
    label, party = _plain(row.label), _plain(row.party)
    for other_label, other_party in existing.get((row.booked_on, house_id, row.signed), ()):
        if (label and label == other_label) or (party and party == other_party) or not (label or party or other_label
                                                                                       or other_party):
            return "vorhanden"
    return "bereit"


async def book(conn: AsyncConnection, row: Row, known: Catalog, user_id: int | None, *, scope: Scope) -> int:
    """Eine Zeile buchen. Was nicht passt, kommt als Invalid."""
    if row.error:
        raise Invalid(row.error)
    if row.category == "miete" and row.flow == "out":
        raise Invalid(RENT_OUT)
    costs = row.category == "betriebskosten"
    if costs and row.cost_type_id is not None and row.cost_type_id not in {type_id for type_id, _ in known.cost_types}:
        raise Invalid("Diese Kostenart gibt es nicht.")
    parts = {}
    if row.category == "miete" and any(part is not None for part in (row.rent_cold, row.rent_nk, row.rent_heat)):
        parts = {"rent_cold": row.rent_cold, "rent_nk": row.rent_nk, "rent_heat": row.rent_heat}
    return await ledger.save(
        conn, None, scope=scope, booked_on=row.booked_on, house_id=row.house_id, unit_id=row.unit_id, category=row.category,
        amount=row.amount, label=row.label[:200], party=row.party[:200], cost_type_id=row.cost_type_id if costs else None,
        user_id=user_id, rent_month=row.rent_month if row.category == "miete" else None, credit=row.booked_credit,
        cost_year=row.cost_year if costs else None, **parts)
