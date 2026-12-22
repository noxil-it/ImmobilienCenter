"""Zahlen, Beträge, Daten und Zeiträume in deutscher Schreibweise, und das Einlesen derselben aus Formularen."""

import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MINUS = "−"  # echtes Minuszeichen, so breit wie das Plus
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")
MONTHS_SHORT = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
CENT = Decimal("0.01")


def dec(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value)) if value is not None else Decimal(0)


def cents(value) -> Decimal:
    return dec(value).quantize(CENT, rounding=ROUND_HALF_UP)


def number(value, digits: int = 0) -> str:
    """1234567.891 -> „1.234.567,89“ (digits = 2)."""
    if value is None:
        return "–"
    quantum = Decimal(1).scaleb(-digits)
    rounded = dec(value).quantize(quantum, rounding=ROUND_HALF_UP)
    sign = MINUS if rounded < 0 else ""
    whole, _, frac = f"{abs(rounded):f}".partition(".")
    grouped = f"{int(whole):,}".replace(",", ".")
    return f"{sign}{grouped}{',' + frac if digits else ''}"


def eur(value, digits: int = 0) -> str:
    """Betrag mit Eurozeichen: ohne Nachkommastellen für Übersichten, mit zweien für Buchungen und Abrechnungen."""
    return "–" if value is None else f"{number(value, digits)}\u00a0€"


def eur2(value) -> str:
    return eur(value, 2)


def signed(value, digits: int = 2) -> str:
    """Mit Vorzeichen, auch dem Plus: „+439,04 €“."""
    if value is None:
        return "–"
    text_ = eur(value, digits)
    return text_ if dec(value) < 0 else f"+{text_}"


def percent(value, digits: int = 1) -> str:
    return "–" if value is None else f"{number(value, digits)}\u00a0%"


def area(value) -> str:
    return "–" if value is None else f"{number(value, 1)}\u00a0m²"


def day(value: date | datetime | None) -> str:
    if value is None:
        return "–"
    if isinstance(value, datetime):
        value = value.astimezone()
    return value.strftime("%d.%m.%Y")


def day_long(value: date) -> str:
    return f"{WEEKDAYS[value.weekday()]}, {value.day}. {MONTHS[value.month - 1]} {value.year}"


def month_year(value: date) -> str:
    return f"{value.month:02d}/{value.year}"


def month_name(value: date) -> str:
    return f"{MONTHS[value.month - 1]} {value.year}"


def ago(value: datetime | None, now: datetime | None = None) -> str:
    """„vor 12 Min.“, „vor 3 Std.“, sonst das Datum."""
    if value is None:
        return "noch nie"
    now = now or datetime.now(value.tzinfo)
    seconds = (now - value).total_seconds()
    if seconds < 90:
        return "gerade eben"
    if seconds < 3600:
        return f"vor {round(seconds / 60)} Min."
    if seconds < 86400:
        return f"vor {round(seconds / 3600)} Std."
    return day(value)


def months_between(start: date, end: date) -> int:
    """Volle Monate von start bis end."""
    months = (end.year - start.year) * 12 + end.month - start.month
    return max(0, months - (1 if end.day < start.day else 0))


def duration(start: date | None, end: date | None = None, short: bool = False) -> str:
    """„4 Jahre 7 Monate“ bzw. kurz „4 J 7 M“."""
    if start is None:
        return "–"
    years, months = divmod(months_between(start, end or date.today()), 12)
    if short:
        return f"{years} J {months} M"
    parts = []
    if years:
        parts.append(f"{years} Jahr{'e' if years != 1 else ''}")
    if months or not years:
        parts.append(f"{months} Monat{'e' if months != 1 else ''}")
    return " ".join(parts)


def filesize(size: int | None) -> str:
    if size is None:
        return "–"
    for unit, factor in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if size >= factor:
            return f"{size / factor:.1f}".replace(".", ",") + f" {unit}"
    return f"{size} Bytes"


# --- Einlesen -------------------------------------------------------------------------------------------------------

def parse_decimal(raw: str | None, *, default: Decimal | None = None) -> Decimal | None:
    """„1.842,00 €“, „1842,5“ oder „1842.50“ -> Decimal. Leer: default. Unlesbar: ValueError.

    Ein Punkt gilt als Tausenderpunkt, wenn dahinter genau drei Ziffern stehen oder auch ein Komma vorkommt;
    sonst als Dezimalpunkt (so schreibt es ein Feld mit type="number")."""
    value = (raw or "").replace("€", "").replace("\u00a0", "").replace(" ", "").replace(MINUS, "-").strip()
    if not value:
        return default
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", value):
        value = value.replace(".", "")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"„{raw}“ ist keine Zahl.") from None
    if not result.is_finite():
        raise ValueError(f"„{raw}“ ist keine Zahl.")
    return result


DATE_MIN, DATE_MAX = date(1900, 1, 1), date(2199, 12, 31)


def checked_date(value: date) -> date:
    """Ein Datum aus einer Eingabe: ValueError außerhalb von 1900 bis 2199. Ohne die Grenze legte ein Mietbeginn im
    Jahr 1 zehntausende Mietbuchungen an, und Rechnungen mit Monaten liefen aus dem Kalender."""
    if not DATE_MIN <= value <= DATE_MAX:
        raise ValueError(f"Der {value.day:02d}.{value.month:02d}.{value.year} ist kein plausibles Datum.")
    return value


def parse_date(raw: str | None) -> date | None:
    """JJJJ-MM-TT (so schicken es die Datumsfelder) oder TT.MM.JJJJ. Leer: None. Unlesbar oder außerhalb von 1900
    bis 2199: ValueError."""
    value = (raw or "").strip()
    if not value:
        return None
    for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            found = datetime.strptime(value, pattern).date()
        except ValueError:
            continue
        return checked_date(found)
    raise ValueError(f"„{raw}“ ist kein Datum.")


def digits(raw) -> int | None:
    """Nummer eines Eintrags aus einem Formularfeld oder der Adresse; None für alles andere. str.isdigit() allein
    lässt Zeichen wie „²“ durch, an denen int() dann scheitert, und beliebig lange Zahlen, die keine Spalte fasst."""
    value = raw.strip() if isinstance(raw, str) else ""
    return int(value) if value.isascii() and value.isdigit() and len(value) < 19 else None


def parse_int(raw: str | None, *, default: int | None = None) -> int | None:
    value = (raw or "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"„{raw}“ ist keine ganze Zahl.") from None


# --- Zeiträume ------------------------------------------------------------------------------------------------------

def month_start(value: date) -> date:
    return value.replace(day=1)


def add_months(value: date, months: int) -> date:
    """Monatserster, months Monate nach dem Monat von value."""
    index = value.year * 12 + value.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def month_end(value: date) -> date:
    return add_months(value, 1) - timedelta(days=1)


def months_in(start: date, end: date) -> list[date]:
    """Die Monatsersten aller Monate, die der Zeitraum berührt."""
    months, current = [], month_start(start)
    while current <= end:
        months.append(current)
        current = add_months(current, 1)
    return months
