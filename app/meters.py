"""Zähler und Ablesungen: Stände erfassen, Verbrauch eines Zeitraums, Übersicht der Stände je Haus.

Ein Zähler gehört zu einem Haus und, mit unit_id, zu einer Wohnung (ohne: Zähler des Hauses, zum Beispiel der
Hauptwasserzähler). Je Zähler und Tag gibt es eine Ablesung. Der Verbrauch eines Zeitraums ist der Stand am Ende
minus der Stand am Anfang; als Stand zu einem Stichtag gilt die Ablesung, die ihm am nächsten liegt (Jahreslisten
werden selten genau am 31.12. abgelesen). Ein Zählerwechsel sind zwei Zähler: der alte mit Ausbau und Ausbaustand,
der neue mit Einbau und Einbaustand. Nennt der neue seinen Vorgänger (replaces_id, siehe replace), sind beide eine
Reihe: In Übersicht und Verbrauch zählen sie zusammen.

Stände vieler Jahre kommen über den Import einer Tabelle „Zähler × Datum“ (import_read, import_check, import_save).
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import zip_longest

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt, importer
from app.estate import Invalid
from app.importer import Unreadable
from shared import match

# Art -> (Bezeichnung, übliche Einheit); die Reihenfolge ist die der Listen
KINDS = {
    "wasser_kalt": ("Kaltwasser", "m³"),
    "wasser_warm": ("Warmwasser", "m³"),
    "waerme": ("Wärmemenge", "kWh"),
    "heizkosten": ("Heizkostenverteiler", "Einheiten"),
    "gas": ("Gas", "m³"),
    "strom": ("Strom", "kWh"),
    # eigene Arten: ein Zähler für Einspeisung oder Heizöl zählt nicht zum Verbrauch von „Strom“ oder „Gas“
    "einspeisung": ("Einspeisung/Erzeugung", "kWh"),
    "heizoel": ("Heizöl", "l"),
    "sonstiges": ("Sonstiges", ""),
}
TOLERANCE_DAYS = 45  # so weit darf eine Ablesung vom Stichtag entfernt sein
CALIBRATION_DAYS = 180  # so lange vorher erscheint das Ende einer Eichfrist bei den Hinweisen
FUTURE_DAYS = 31  # Ablesungen lassen sich höchstens so weit vordatieren (Jahresliste kurz vor dem 31.12.)
ZERO = Decimal(0)
QUANTUM = Decimal("0.001")
VALUE_MAX = Decimal(10) ** 11  # numeric(14,3)
NOTE_OUT, NOTE_IN = "Ausbaustand", "Einbaustand"  # Notizen der Ablesungen eines Zählerwechsels
IMPORT_NOTE = "Import"  # Notiz importierter Ablesungen; sie nennt die Herkunft und entschuldigt keinen kleineren Stand
IMPORT_MAX_CELLS = 3000  # Stände je Datei; so viele Felder hat das Formular der Übernahme höchstens
IMPORT_MAX_LINES = 2000  # Zeilen und Spalten einer Tabelle
XLSX_MAX_BYTES = 40 << 20  # entpackte Größe einer .xlsx-Datei
# Stand einer Zelle des Imports -> (Beschriftung, Klasse der Marke)
IMPORT_STATES = {"neu": ("neu", "badge-ok"), "geaendert": ("geändert", "badge-warn"),
                 "gleich": ("unverändert", "badge-off"), "abgelehnt": ("abgelehnt", "badge-bad")}

# replaced_by: der Nachfolger nach einem Zählerwechsel (der Zähler, dessen replaces_id auf diesen zeigt)
_SELECT = ("SELECT m.*, h.name AS house_name, u.label AS unit_label, "
           "(SELECT s.id FROM meters s WHERE s.replaces_id = m.id) AS replaced_by FROM meters m "
           "JOIN houses h ON h.id = m.house_id LEFT JOIN units u ON u.id = m.unit_id")
# erst die Zähler des Hauses, dann die der Wohnungen in deren Reihenfolge; darin nach Art
_ORDER = ("ORDER BY h.name, m.house_id, (m.unit_id IS NOT NULL), u.sort, u.label, m.unit_id, "
          "array_position(CAST(:kinds AS text[]), m.kind), m.sort, m.label, m.id")


class Rejected(Invalid):
    """Sammelerfassung abgelehnt, gespeichert ist nichts. by_meter: Zähler -> Meldung zu seinem Stand."""

    def __init__(self, by_meter: dict[int, str], names: dict[int, str]):
        self.by_meter = by_meter
        super().__init__(" ".join(f"{names[meter_id]}: {message}" for meter_id, message in by_meter.items()))


@dataclass
class Usage:
    """Verbrauch eines Zählers in einem Zeitraum; value ist None, wenn er sich nicht ergibt (hint sagt, warum)."""

    value: Decimal | None
    begin: object = None  # die Ablesungen, zwischen denen gerechnet wurde
    end: object = None
    hint: str = ""
    gap: str = ""  # nach einem Zählerwechsel: „Ausbaustand fehlt“ oder „Einbaustand fehlt“


@dataclass
class Line:
    """Zeile der Übersicht: ein Zähler mit seinen Ständen zum Jahresende. Nach einem Zählerwechsel steht die ganze
    Reihe in der Zeile des aktuellen Zählers."""

    meter: object  # Zeile aus meters mit house_name und unit_label
    states: dict  # Jahr -> Ablesung zum Jahresende oder None
    used: dict  # Jahr -> Verbrauch im Jahr oder None
    last: object  # jüngste Ablesung oder None
    before: list = field(default_factory=list)  # Vorgänger, der jüngste zuerst
    gaps: dict = field(default_factory=dict)  # Jahr -> „Ausbaustand fehlt“
    hints: dict = field(default_factory=dict)  # Jahr -> warum sich kein Verbrauch ergibt

    @property
    def note(self) -> str:
        """„seit 14.05.2025, vorher Nr. 1002“; leer ohne Zählerwechsel."""
        if not self.before:
            return ""
        numbers = ", ".join(f"Nr. {meter.number}" for meter in self.before if meter.number)
        parts = [f"seit {fmt.day(self.meter.installed_on)}" if self.meter.installed_on else "",
                 f"vorher {numbers}" if numbers else ""]
        return ", ".join(part for part in parts if part) or "gewechselt"


@dataclass
class Entry:
    """Zeile der Sammelerfassung: ein Zähler mit dem Stand am Stichtag (falls erfasst) und dem davor."""

    meter: object
    current: object
    previous: object


def stand(value) -> str:
    """Zählerstand mit bis zu drei Nachkommastellen, ohne überflüssige Nullen: 1234.500 -> „1.234,5“."""
    return "–" if value is None else fmt.number(value, 3).rstrip("0").rstrip(",")


def plain(value) -> str:
    """Wie stand, ohne Tausenderpunkte: für Eingabefelder und den Export."""
    return "" if value is None else stand(value).replace(".", "")


def title(meter) -> str:
    """„Kaltwasser Küche“; nennt die Bezeichnung die Art schon selbst („Allgemeinstrom“), steht sie allein."""
    kind = KINDS[meter.kind][0]
    label = meter.label.strip()
    return label if kind.lower() in label.lower() else f"{kind} {label}".strip()


def name(meter) -> str:
    """„WE 2 · Kaltwasser Küche“, für Zähler des Hauses „Haus · Allgemeinstrom“."""
    return f"{meter.unit_label or 'Haus'} · {title(meter)}"


# --- Zähler ---------------------------------------------------------------------------------------------------------

async def get(conn: AsyncConnection, meter_id: int):
    return (await conn.execute(text(f"{_SELECT} WHERE m.id = :id"), {"id": meter_id})).one_or_none()


async def listing(conn: AsyncConnection, house_id: int, *, kind: str | None = None, on: date | None = None) -> list:
    """Zähler eines Hauses, erst die des Hauses, dann je Wohnung. kind: nur diese Art; on: nur, was an dem Tag
    in Betrieb war."""
    where, params = ["m.house_id = :house"], {"house": house_id, "kinds": list(KINDS)}
    if kind is not None:
        where.append("m.kind = :kind")
        params["kind"] = kind
    if on is not None:
        where.append("(m.installed_on IS NULL OR m.installed_on <= :on) AND (m.removed_on IS NULL OR m.removed_on >= :on)")
        params["on"] = on
    return (await conn.execute(text(f"{_SELECT} WHERE {' AND '.join(where)} {_ORDER}"), params)).all()


async def summary(conn: AsyncConnection) -> list:
    """Alle Häuser mit der Zahl ihrer Zähler in Betrieb und dem Datum der letzten Ablesung."""
    return (await conn.execute(text("""
        SELECT h.id, h.name,
               (SELECT count(*) FROM meters m WHERE m.house_id = h.id AND m.removed_on IS NULL) AS meters,
               (SELECT max(r.read_on) FROM meter_readings r JOIN meters m ON m.id = r.meter_id
                WHERE m.house_id = h.id) AS last_read
        FROM houses h ORDER BY h.name"""))).all()


async def save(conn: AsyncConnection, meter_id: int | None, *, house_id: int | None, unit_id: int | None = None,
               kind: str, label: str = "", number: str = "", unit: str = "", installed_on: date | None = None,
               removed_on: date | None = None, calibrated_until: date | None = None, note: str = "") -> int:
    """Zähler anlegen oder ändern. Mit unit_id gehört er zur Wohnung; die muss im Haus liegen (ohne house_id gilt
    das Haus der Wohnung). Ohne Einheit gilt die übliche der Art."""
    if kind not in KINDS:
        raise Invalid("Bitte die Art des Zählers wählen.")
    if unit_id is not None:
        owner = (await conn.execute(text("SELECT house_id FROM units WHERE id = :id"), {"id": unit_id})).scalar_one_or_none()
        if owner is None:
            raise Invalid("Diese Wohnung gibt es nicht.")
        if house_id is not None and house_id != owner:
            raise Invalid("Die Wohnung gehört nicht zu diesem Haus.")
        house_id = owner
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :id"), {"id": house_id})).first():
        raise Invalid("Bitte ein Haus oder eine Wohnung wählen.")
    if installed_on and removed_on and removed_on < installed_on:
        raise Invalid("Der Ausbau liegt vor dem Einbau.")
    if meter_id is not None:
        first, last = (await conn.execute(text(
            "SELECT min(read_on), max(read_on) FROM meter_readings WHERE meter_id = :id"), {"id": meter_id})).one()
        if installed_on and first and first < installed_on:
            raise Invalid(f"Es gibt eine Ablesung vor dem Einbau (am {fmt.day(first)}).")
        if removed_on and last and last > removed_on:
            raise Invalid(f"Es gibt eine Ablesung nach dem Ausbau (am {fmt.day(last)}).")
    values = {"house": house_id, "unit_id": unit_id, "kind": kind, "label": label.strip()[:80],
              "number": number.strip()[:60], "unit": unit.strip()[:20] or KINDS[kind][1], "installed": installed_on,
              "removed": removed_on, "calibrated": calibrated_until, "note": note.strip()[:500]}
    if meter_id is None:
        return (await conn.execute(text(
            "INSERT INTO meters (house_id, unit_id, kind, label, number, unit, installed_on, removed_on, "
            "calibrated_until, note, sort) VALUES (:house, :unit_id, :kind, :label, :number, :unit, :installed, "
            ":removed, :calibrated, :note, (SELECT coalesce(max(sort), 0) + 10 FROM meters WHERE house_id = :house)) "
            "RETURNING id"), values)).scalar_one()
    await conn.execute(text(
        "UPDATE meters SET house_id = :house, unit_id = :unit_id, kind = :kind, label = :label, number = :number, "
        "unit = :unit, installed_on = :installed, removed_on = :removed, calibrated_until = :calibrated, "
        "note = :note WHERE id = :id"), {**values, "id": meter_id})
    return meter_id


async def delete(conn: AsyncConnection, meter_id: int) -> None:
    """Zähler mit allen Ablesungen löschen (falsch angelegt). Ein ausgebauter Zähler bekommt stattdessen ein
    Ausbaudatum; seine Stände bleiben."""
    await conn.execute(text("DELETE FROM meters WHERE id = :id"), {"id": meter_id})


async def replace(conn: AsyncConnection, meter_id: int, *, on: date | None, final: Decimal | None = None,
                  number: str = "", initial: Decimal | None = None, calibrated_until: date | None = None,
                  user_id: int | None = None) -> int:
    """Zählerwechsel in einem Schritt, ganz oder gar nicht: Der alte Zähler ist am Tag on ausgebaut und bekommt den
    Ausbaustand final als Ablesung dieses Tages (eine schon erfasste wird ersetzt). Der neue Zähler übernimmt Haus,
    Wohnung, Art, Bezeichnung, Einheit und Platz in der Liste, nennt den alten als Vorgänger und bekommt den
    Einbaustand initial (Vorgabe 0). Gibt den neuen Zähler zurück.

    Der Ausbaustand darf fehlen (er steht manchmal erst im Bescheid des Versorgers): Dann ergibt sich für das Jahr
    kein Verbrauch, bis er beim alten Zähler als Ablesung am Tag des Ausbaus nachgetragen ist."""
    meter = await get(conn, meter_id)
    if meter is None:
        raise Invalid("Diesen Zähler gibt es nicht.")
    if on is None:
        raise Invalid("Bitte das Datum des Wechsels angeben.")
    if meter.replaced_by is not None:
        raise Invalid("Der Zähler ist schon gewechselt.")
    if meter.removed_on is not None:
        raise Invalid(f"Der Zähler ist schon ausgebaut (am {fmt.day(meter.removed_on)}).")
    if meter.installed_on and on < meter.installed_on:
        raise Invalid(f"Der Wechsel liegt vor dem Einbau (am {fmt.day(meter.installed_on)}).")
    last = (await conn.execute(text(
        "SELECT read_on, value FROM meter_readings WHERE meter_id = :m ORDER BY read_on DESC LIMIT 2"),
        {"m": meter_id})).all()
    if last and on < last[0].read_on:
        raise Invalid(f"Der Wechsel liegt vor der letzten Ablesung (am {fmt.day(last[0].read_on)}).")
    before = next((row for row in last if row.read_on < on), None)  # eine Ablesung am Tag selbst wird ersetzt
    if final is not None and before is not None and final < before.value:
        raise Invalid(f"Der Ausbaustand {stand(final)} ist kleiner als der letzte Stand ({stand(before.value)} am "
                      f"{fmt.day(before.read_on)}).")
    number = number.strip()[:60]
    if number and _number_key(number) == _number_key(meter.number):
        raise Invalid("Der neue Zähler braucht eine andere Nummer als der alte.")
    final = _plausible(meter, on, final) if final is not None else None
    _plausible(meter, on, ZERO if initial is None else initial)  # Datum und Einbaustand, bevor etwas geschrieben ist
    async with conn.begin_nested():
        if final is not None:
            await _write(conn, meter_id, on, final, NOTE_OUT, user_id, None)
        await conn.execute(text("UPDATE meters SET removed_on = :on WHERE id = :id"), {"on": on, "id": meter_id})
        new_id = (await conn.execute(text(
            "INSERT INTO meters (house_id, unit_id, kind, label, number, unit, installed_on, calibrated_until, sort, "
            "replaces_id) SELECT house_id, unit_id, kind, label, :number, unit, :on, :calibrated, sort, id "
            "FROM meters WHERE id = :id RETURNING id"),
            {"number": number, "on": on, "calibrated": calibrated_until, "id": meter_id})).scalar_one()
        new = await get(conn, new_id)
        await _write(conn, new_id, on, _plausible(new, on, ZERO if initial is None else initial), NOTE_IN, user_id,
                     None)
    return new_id


async def due(conn: AsyncConnection, today: date, *, days: int = CALIBRATION_DAYS) -> list:
    """Zähler in Betrieb, deren Eichfrist abgelaufen ist oder in den nächsten 180 Tagen endet; die früheste zuerst.
    Zeilen wie aus listing (mit house_name, unit_label, calibrated_until)."""
    return (await conn.execute(text(
        f"{_SELECT} WHERE m.calibrated_until <= :until AND (m.removed_on IS NULL OR m.removed_on > :today) "
        f"ORDER BY m.calibrated_until, {_ORDER.removeprefix('ORDER BY ')}"),
        {"until": today + timedelta(days=days), "today": today, "kinds": list(KINDS)})).all()


# --- Ablesungen -----------------------------------------------------------------------------------------------------

async def readings(conn: AsyncConnection, meter_id: int) -> list:
    """Verlauf eines Zählers, die neueste Ablesung zuerst: mit Verbrauch (used) und Tagen (days) seit der vorigen."""
    return (await conn.execute(text("""
        SELECT r.id, r.meter_id, r.read_on, r.value, r.note, r.document_id, d.name AS document_name,
               r.value - lag(r.value) OVER w AS used, r.read_on - lag(r.read_on) OVER w AS days
        FROM meter_readings r LEFT JOIN documents d ON d.id = r.document_id
        WHERE r.meter_id = :m WINDOW w AS (ORDER BY r.read_on) ORDER BY r.read_on DESC"""), {"m": meter_id})).all()


async def reading(conn: AsyncConnection, reading_id: int):
    return (await conn.execute(text("SELECT * FROM meter_readings WHERE id = :id"), {"id": reading_id})).one_or_none()


async def _by_meter(conn: AsyncConnection, meter_ids: list[int]) -> dict[int, list]:
    """Ablesungen je Zähler, zeitlich geordnet."""
    result: dict[int, list] = {meter_id: [] for meter_id in meter_ids}
    if meter_ids:
        for row in await conn.execute(text(
                "SELECT id, meter_id, read_on, value, note FROM meter_readings WHERE meter_id = ANY(:ids) "
                "ORDER BY meter_id, read_on"), {"ids": meter_ids}):
            result[row.meter_id].append(row)
    return result


def _excuses(note: str | None) -> bool:
    """Erklärt die Notiz einen Stand, der nicht in die Reihe passt (Zählerwechsel, geschätzt)? Die Notiz des
    Imports nennt nur die Herkunft."""
    return bool((note or "").strip()) and (note or "").strip() != IMPORT_NOTE


def _plausible(meter, read_on: date | None, value: Decimal | None) -> Decimal:
    """Prüft Datum und Stand gegen den Zähler selbst (noch nicht gegen die Nachbarn) und gibt den Stand auf drei
    Stellen gerundet zurück."""
    if read_on is None:
        raise Invalid("Bitte das Datum der Ablesung angeben.")
    if value is None:
        raise Invalid("Bitte den Stand angeben.")
    if value < 0:
        raise Invalid("Der Stand darf nicht negativ sein.")
    if value >= VALUE_MAX:
        raise Invalid("Der Stand ist nicht plausibel.")
    if read_on.year < 1950:
        raise Invalid("Das Datum ist nicht plausibel.")
    if read_on > date.today() + timedelta(days=FUTURE_DAYS):
        raise Invalid("Das Datum liegt zu weit in der Zukunft.")
    if meter.installed_on and read_on < meter.installed_on:
        raise Invalid(f"Der Zähler wurde erst am {fmt.day(meter.installed_on)} eingebaut.")
    if meter.removed_on and read_on > meter.removed_on:
        raise Invalid(f"Der Zähler wurde am {fmt.day(meter.removed_on)} ausgebaut.")
    return value.quantize(QUANTUM, rounding=ROUND_HALF_UP)


async def _checked(conn: AsyncConnection, meter, read_on: date | None, value: Decimal | None, note: str,
                   reading_id: int | None = None) -> Decimal:
    """Prüft einen Stand gegen den Zähler und seine Nachbarn und gibt ihn auf drei Stellen gerundet zurück. Ein
    Stand, der nicht in die Reihe passt (kleiner als der vorige, größer als der folgende), braucht eine Notiz."""
    value = _plausible(meter, read_on, value)
    if not _excuses(note):
        params = {"m": meter.id, "d": read_on, "id": reading_id}
        before = (await conn.execute(text(
            "SELECT read_on, value FROM meter_readings WHERE meter_id = :m AND read_on < :d AND id IS DISTINCT FROM :id "
            "ORDER BY read_on DESC LIMIT 1"), params)).one_or_none()
        if before is not None and value < before.value:
            raise Invalid(f"Der Stand {stand(value)} ist kleiner als der vorige ({stand(before.value)} am "
                          f"{fmt.day(before.read_on)}). Ein kleinerer Stand, etwa nach einem Zählerwechsel, lässt sich "
                          "nur beim Zähler selbst mit einer Notiz eintragen.")
        after = (await conn.execute(text(
            "SELECT read_on, value, note FROM meter_readings WHERE meter_id = :m AND read_on > :d "
            "AND id IS DISTINCT FROM :id ORDER BY read_on LIMIT 1"), params)).one_or_none()
        if after is not None and value > after.value and not _excuses(after.note):
            raise Invalid(f"Der Stand {stand(value)} ist größer als der folgende ({stand(after.value)} am "
                          f"{fmt.day(after.read_on)}).")
    return value


async def _write(conn: AsyncConnection, meter_id: int, read_on: date, value: Decimal, note: str, user_id: int | None,
                 document_id: int | None) -> int:
    return (await conn.execute(text(
        "INSERT INTO meter_readings (meter_id, read_on, value, note, document_id, created_by) "
        "VALUES (:m, :d, :value, :note, :doc, :user) ON CONFLICT (meter_id, read_on) DO UPDATE SET "
        "value = excluded.value, note = excluded.note, "
        "document_id = coalesce(excluded.document_id, meter_readings.document_id) RETURNING id"),
        {"m": meter_id, "d": read_on, "value": value, "note": note.strip()[:200], "doc": document_id,
         "user": user_id})).scalar_one()


async def save_reading(conn: AsyncConnection, meter_id: int, read_on: date | None, value: Decimal | None,
                       note: str = "", user_id: int | None = None, document_id: int | None = None, *,
                       reading_id: int | None = None) -> int:
    """Ablesung speichern: je Zähler und Tag eine, erneutes Speichern desselben Tages überschreibt. Mit reading_id
    wird diese Ablesung geändert, auch ihr Datum. Ein kleinerer Stand als der vorige braucht eine Notiz."""
    meter = await get(conn, meter_id)
    if meter is None:
        raise Invalid("Diesen Zähler gibt es nicht.")
    value = await _checked(conn, meter, read_on, value, note, reading_id)
    if reading_id is None:
        return await _write(conn, meter_id, read_on, value, note, user_id, document_id)
    clash = (await conn.execute(text(
        "SELECT 1 FROM meter_readings WHERE meter_id = :m AND read_on = :d AND id <> :id"),
        {"m": meter_id, "d": read_on, "id": reading_id})).first()
    if clash:
        raise Invalid(f"Für den {fmt.day(read_on)} gibt es schon eine Ablesung.")
    changed = (await conn.execute(text(
        "UPDATE meter_readings SET read_on = :d, value = :value, note = :note, "
        "document_id = coalesce(:doc, document_id) WHERE id = :id AND meter_id = :m RETURNING id"),
        {"m": meter_id, "d": read_on, "value": value, "note": note.strip()[:200], "doc": document_id,
         "id": reading_id})).scalar_one_or_none()
    if changed is None:
        raise Invalid("Diese Ablesung gibt es nicht.")
    return changed


async def delete_reading(conn: AsyncConnection, meter_id: int, reading_id: int) -> None:
    await conn.execute(text("DELETE FROM meter_readings WHERE id = :id AND meter_id = :m"),
                       {"id": reading_id, "m": meter_id})


async def sheet(conn: AsyncConnection, house_id: int, read_on: date) -> list[Entry]:
    """Vorlage der Sammelerfassung: die Zähler, die am Stichtag in Betrieb waren, mit dem Stand dieses Tages
    (falls schon erfasst) und dem letzten davor."""
    rows = await listing(conn, house_id, on=read_on)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    entries = []
    for row in rows:
        earlier = [item for item in by_meter[row.id] if item.read_on < read_on]
        entries.append(Entry(row, next((item for item in by_meter[row.id] if item.read_on == read_on), None),
                             earlier[-1] if earlier else None))
    return entries


async def save_readings(conn: AsyncConnection, house_id: int, read_on: date | None, values: dict[int, Decimal],
                        user_id: int | None = None) -> int:
    """Sammelerfassung eines Stichtags: Zähler -> Stand. Gibt die Zahl der gespeicherten Stände zurück; was schon
    genau so erfasst ist, zählt nicht. Passt ein Stand nicht, wird nichts gespeichert (Rejected mit der Meldung
    je Zähler)."""
    if read_on is None:
        raise Invalid("Bitte den Stichtag angeben.")
    known = {row.id: row for row in await listing(conn, house_id)}
    if any(meter_id not in known for meter_id in values):
        raise Invalid("Ein Zähler gehört nicht zu diesem Haus.")
    existing = {row.meter_id: row for row in await conn.execute(text(
        "SELECT meter_id, value, note FROM meter_readings WHERE read_on = :d AND meter_id = ANY(:ids)"),
        {"d": read_on, "ids": list(values)})} if values else {}
    todo, errors = [], {}
    for meter_id, value in values.items():
        old = existing.get(meter_id)
        if value is None or (old is not None and old.value == value):
            continue
        note = old.note if old is not None else ""  # die Notiz einer schon erfassten Ablesung bleibt
        try:
            todo.append((meter_id, await _checked(conn, known[meter_id], read_on, value, note), note))
        except Invalid as exc:
            errors[meter_id] = str(exc)
    if errors:
        raise Rejected(errors, {meter_id: name(known[meter_id]) for meter_id in errors})
    for meter_id, value, note in todo:
        await _write(conn, meter_id, read_on, value, note, user_id, None)
    return len(todo)


# --- Verbrauch ------------------------------------------------------------------------------------------------------

def _nearest(rows: list, day: date, tolerance: int):
    """Der Stand zum Beginn von day: die Ablesung, die am nächsten liegt, höchstens tolerance Tage entfernt. Eine
    vom Vortag (31.12. für den 01.01.) ist so gut wie eine vom Tag selbst, der Abstand zählt ab diesen beiden; bei
    gleichem Abstand gilt die frühere. rows ist zeitlich geordnet."""
    best, best_gap = None, None
    for row in rows:
        days = (row.read_on - day).days
        gap = min(abs(days), abs(days + 1))
        if gap <= tolerance and (best is None or gap < best_gap):
            best, best_gap = row, gap
    return best


def _usage(meter, rows: list, start: date, end: date, tolerance: int) -> Usage | None:
    """Verbrauch eines Zählers von start bis end aus seinen Ablesungen (zeitlich geordnet). None: Der Zähler war
    im Zeitraum nicht in Betrieb."""
    if (meter.installed_on and meter.installed_on > end) or (meter.removed_on and meter.removed_on < start):
        return None
    inside = [row for row in rows if start <= row.read_on <= end]
    new = meter.installed_on is not None and start <= meter.installed_on <= end
    gone = meter.removed_on is not None and start <= meter.removed_on <= end
    # nach einem Zählerwechsel (replace) zählt nur der Stand vom Tag des Wechsels als Einbau- bzw. Ausbaustand
    swapped_in, swapped_out = new and meter.replaces_id is not None, gone and meter.replaced_by is not None
    if not rows and not swapped_out:
        return Usage(None, hint="noch keine Ablesung")
    # sonst im Zeitraum ein- oder ausgebaut: die erste bzw. letzte Ablesung darin
    if swapped_in:
        begin = next((row for row in inside if row.read_on == meter.installed_on), None)
    else:
        begin = (inside[0] if inside else None) if new else _nearest(rows, start, tolerance)
    if swapped_out:
        last = next((row for row in inside if row.read_on == meter.removed_on), None)
    else:
        last = (inside[-1] if inside else None) if gone else _nearest(rows, end + timedelta(days=1), tolerance)
    missing, swaps, gaps = [], [], []
    if begin is None and swapped_in:
        swaps.append(f"Zählerwechsel am {fmt.day(meter.installed_on)}, {NOTE_IN} fehlt")
        gaps.append(f"{NOTE_IN} fehlt")
    elif begin is None:
        missing.append(f"ab dem Einbau am {fmt.day(meter.installed_on)}" if new
                       else f"um den {fmt.day(start - timedelta(days=1))}")
    if last is None and swapped_out:
        swaps.append(f"Zählerwechsel am {fmt.day(meter.removed_on)}, {NOTE_OUT} fehlt")
        gaps.append(f"{NOTE_OUT} fehlt")
    elif last is None:
        missing.append(f"bis zum Ausbau am {fmt.day(meter.removed_on)}" if gone else f"um den {fmt.day(end)}")
    if missing or swaps:
        parts = (["kein Stand " + " und ".join(missing)] if missing else []) + swaps
        return Usage(None, begin, last, "; ".join(parts), ", ".join(gaps))
    if begin.read_on >= last.read_on:
        return Usage(None, begin, last, f"nur ein Stand im Zeitraum (vom {fmt.day(begin.read_on)})")
    if last.value < begin.value:
        return Usage(None, begin, last, f"Stand am {fmt.day(last.read_on)} ({stand(last.value)}) kleiner als am "
                                        f"{fmt.day(begin.read_on)} ({stand(begin.value)}), Zählerwechsel?")
    return Usage(last.value - begin.value, begin, last)


def _chains(rows: list) -> list[list]:
    """Reihen über Zählerwechsel hinweg: je Reihe der aktuelle Zähler zuerst, dann seine Vorgänger. Die Reihenfolge
    ist die von rows, nach dem aktuellen Zähler; ein Zähler ohne Wechsel ist eine Reihe für sich."""
    by_id = {row.id: row for row in rows}
    chains, seen = [], set()
    for row in rows:
        if row.replaced_by in by_id:
            continue
        chain = [row]
        seen.add(row.id)
        while chain[-1].replaces_id in by_id and chain[-1].replaces_id not in seen:
            chain.append(by_id[chain[-1].replaces_id])
            seen.add(chain[-1].id)
        chains.append(chain)
    return chains + [[row] for row in rows if row.id not in seen]  # nur bei einem Kreis in den Daten


async def consumption(conn: AsyncConnection, house_id: int, kind: str, start: date, end: date, *,
                      tolerance_days: int = TOLERANCE_DAYS) -> tuple[dict[int | None, Decimal], list[str]]:
    """Verbrauch je Wohnung von start bis end (beide einschließlich), summiert über alle Zähler dieser Art;
    Schlüssel None: Zähler des Hauses.

    Je Zähler: Stand am Ende minus Stand am Anfang. Anfang ist die Ablesung, die start am nächsten liegt (ideal
    vom Vortag oder von start selbst), Ende die, die dem Tag nach end am nächsten liegt; beide höchstens
    tolerance_days entfernt. Ein Zähler, der im Zeitraum ein- oder ausgebaut wurde, rechnet ab seiner ersten bzw.
    bis zu seiner letzten Ablesung im Zeitraum. Zweiter Wert: Hinweise zu Zählern, die nicht mitzählen, weil ein
    Stand fehlt oder der Verbrauch negativ wäre („WE 2 · Kaltwasser Küche: kein Stand um den 31.12.2025“).

    Nach einem Zählerwechsel (replace) zählen alter und neuer Zähler zusammen: alter bis zum Ausbaustand, neuer ab
    dem Einbaustand, beide vom Tag des Wechsels. Fehlt einer davon, zählt die ganze Reihe nicht, und der Hinweis
    nennt ihn („…: Zählerwechsel am 14.05.2025, Ausbaustand fehlt“)."""
    rows = await listing(conn, house_id, kind=kind)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    result: dict[int | None, Decimal] = {}
    hints: list[str] = []
    for chain in _chains(rows):
        parts, problems = [], []
        for meter in reversed(chain):  # der älteste zuerst
            usage = _usage(meter, by_meter[meter.id], start, end, tolerance_days)
            if usage is None:
                continue
            if usage.value is None:
                problems.append(f"{name(meter)}: {usage.hint}")
            else:
                parts.append((meter.unit_id, usage.value))
        hints.extend(problems)
        if not problems:
            for unit_id, value in parts:
                result[unit_id] = result.get(unit_id, ZERO) + value
    return result, hints


async def overview(conn: AsyncConnection, house_id: int, years: list[int]) -> list[Line]:
    """Je Zähler des Hauses (Reihenfolge wie listing): der Stand zum Ende jedes Jahres, also die Ablesung, die dem
    Jahreswechsel am nächsten liegt (± 45 Tage), der Verbrauch im Jahr (wie consumption, im Regelfall die Differenz
    zum Vorjahr) und die jüngste Ablesung.

    Eine Reihe aus Vorgängern und Nachfolger (Zählerwechsel) ist eine Zeile, die des aktuellen Zählers: Der Stand
    zum Jahresende kommt von dem Zähler, der dann eingebaut war, der Verbrauch ist die Summe über die Reihe."""
    rows = await listing(conn, house_id)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    lines = []
    for chain in _chains(rows):
        line = Line(chain[0], {}, {}, next((by_meter[meter.id][-1] for meter in chain if by_meter[meter.id]), None),
                    chain[1:])
        for year in years:
            closing = date(year, 12, 31)
            current = next((meter for meter in chain if meter.installed_on is None or meter.installed_on <= closing),
                           chain[-1])
            line.states[year] = _nearest(by_meter[current.id], date(year + 1, 1, 1), TOLERANCE_DAYS)
            parts = [usage for meter in reversed(chain)
                     if (usage := _usage(meter, by_meter[meter.id], date(year, 1, 1), closing, TOLERANCE_DAYS))
                     is not None]
            complete = bool(parts) and all(usage.value is not None for usage in parts)
            line.used[year] = sum((usage.value for usage in parts), ZERO) if complete else None
            if any(usage.gap for usage in parts):
                line.gaps[year] = ", ".join(usage.gap for usage in parts if usage.gap)
            if any(usage.hint for usage in parts):
                line.hints[year] = "; ".join(usage.hint for usage in parts if usage.hint)
        lines.append(line)
    return lines


# --- Import einer Tabelle „Zähler × Datum“ --------------------------------------------------------------------------
#
# Eine Zeile je Zähler, eine Spalte je Stichtag; vorn steht, welcher Zähler gemeint ist (Zählernummer, sonst Wohnung
# und Zähler). Die gedrehte Form (Datum in der ersten Spalte, Zähler als Spaltenköpfe) wird ebenso gelesen. Der Inhalt
# der Datei sind fremde Daten: Zellen werden gekürzt, in SQL gehen nur Parameter. import_read kommt ohne Datenbank
# aus; import_check ordnet zu und bewertet, import_save schreibt.

@dataclass
class Cell:
    """Ein Stand der Datei: Zähler × Stichtag."""

    day: date
    raw: object  # wie in der Datei: Text, aus Excel auch Zahl oder Datum
    value: Decimal | None = None
    meter: object = None
    old: Decimal | None = None  # der bisher erfasste Stand dieses Tages
    state: str = ""  # Schlüssel aus IMPORT_STATES
    error: str = ""  # abgelehnt: warum

    @property
    def shown(self) -> str:
        """Der Stand, wie er gelesen wurde; unlesbar: der Text der Datei."""
        return stand(self.value) if self.value is not None else _cell_text(self.raw)

    def reject(self, message: str) -> None:
        self.state, self.error = "abgelehnt", message


@dataclass
class ImportRow:
    """Eine Zeile der Datei (in der gedrehten Form eine Spalte): die Angaben zum Zähler und seine Stände."""

    line: int
    number: str = ""
    unit: str = ""
    label: str = ""
    other: list = field(default_factory=list)  # Angaben aus Spalten ohne bekannten Namen
    cells: dict = field(default_factory=dict)  # Stichtag -> Cell
    meter: object = None  # der erkannte Zähler; reicht die Zeile über einen Zählerwechsel, der aktuelle
    error: str = ""  # nicht erkannt: warum

    @property
    def text(self) -> str:
        """Die Angaben zum Zähler, wie sie in der Datei stehen."""
        return " · ".join(part for part in (self.number, self.unit, self.label, *self.other) if part)


@dataclass
class Sheet:
    days: list  # Stichtage, zeitlich geordnet
    rows: list  # ImportRow
    turned: bool = False  # gedrehte Form: Zähler stehen in Spalten

    def counts(self) -> dict[str, int]:
        """Stand -> Zahl der Zellen, über die erkannten Zeilen."""
        result = dict.fromkeys(IMPORT_STATES, 0)
        for row in self.rows:
            for cell in row.cells.values() if row.meter is not None else ():
                if cell.state:
                    result[cell.state] += 1
        return result


class _NoTable(Unreadable):
    """So gelesen (Trennzeichen, Ausrichtung) ist es keine Tabelle mit Stichtagen; ein anderer Versuch kann passen."""


def _cell_text(value) -> str:
    """Zelle als Text: Zahlen aus Excel ohne „.0“, Daten deutsch."""
    if isinstance(value, Decimal):
        return str(int(value)) if value == value.to_integral_value() else plain(value)
    if isinstance(value, date):
        return fmt.day(value)
    return str(value or "")


def _number_key(value: str | None) -> str:
    """Zählernummer zum Vergleichen: ohne Leerzeichen und Groß- und Kleinschreibung."""
    return re.sub(r"\s+", "", value or "").casefold()


def _as_day(value) -> tuple[date, bool] | None:
    """Stichtag aus einem Spaltenkopf: (Datum, steht es ausgeschrieben da?). Ein bloßes Jahr gilt als sein 31.12."""
    if isinstance(value, date):
        return value, True
    raw = _cell_text(value).strip()
    if re.fullmatch(r"(19[5-9]\d|20\d\d|2100)", raw):
        return date(int(raw), 12, 31), False
    if not re.fullmatch(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}([ T].*)?", raw):
        return None
    try:
        found = importer.parse_day(raw)
    except ValueError:
        return None
    return (found, True) if found else None


def _score(cells) -> tuple[int, int]:
    """Wie sehr eine Zeile nach Kopfzeile aussieht: (ausgeschriebene Stichtage, Stichtage überhaupt); (0, 0), wenn
    vorn keine Spalte für den Zähler bleibt."""
    days = [_as_day(cell) for cell in cells]
    if not days or days[0] is not None:
        return 0, 0
    return sum(1 for day in days if day and day[1]), sum(1 for day in days if day)


def _header(lines: list[tuple[int, list]]) -> int | None:
    """Die Kopfzeile: die erste Zeile mit mindestens zwei Stichtagen, sonst die erste mit einem. Zeilen darunter
    zählen nicht mehr, auch wenn ihre Stände wie Jahreszahlen aussehen."""
    single = None
    for index, (_, cells) in enumerate(lines[:importer.HEAD_LINES]):
        count = _score(cells)[1]
        if count >= 2:
            return index
        if count and single is None:
            single = index
    return single


def _role(head) -> str:
    """Was eine Spalte vor den Stichtagen nennt: number, unit oder label; sonst leer."""
    key = match.fold(_cell_text(head))
    if "nummer" in key or key.endswith("nr") or key == "zaehlerid":
        return "number"
    if key in ("wohnung", "we", "wohneinheit", "mieteinheit", "objekt", "lage"):
        return "unit"
    if key in ("zaehler", "art", "zaehlerart", "bezeichnung", "name", "messstelle"):
        return "label"
    return ""


def _english(raws: list[str]) -> bool:
    """Schreibt die Datei Zahlen englisch (1,234.5)? Nur wenn etwas dafür spricht und nichts für die deutsche
    Schreibweise: „1.234“ und „1,234“ allein lassen beides zu und gelten deutsch."""
    german = english = False
    for raw in raws:
        value = _bare(raw)
        if re.fullmatch(r"-?(\d{1,3}(,\d{3})+\.\d+|\d+\.(\d{1,2}|\d{4,})|\d{4,}\.\d+)", value):
            english = True
        elif re.fullmatch(r"-?(\d{1,3}(\.\d{3})+,\d+|\d+,(\d{1,2}|\d{4,})|\d{4,},\d+)", value):
            german = True
    return english and not german


def _bare(raw: str) -> str:
    """Zahl ohne Leerzeichen und ohne eine Einheit dahinter („1.234,5 m³“)."""
    value = raw.replace("\u00a0", "").replace(" ", "").replace("'", "").replace(fmt.MINUS, "-")
    return re.sub(r"(?<=\d)[A-Za-zÄÖÜäöü³²]+$", "", value)


def _number(raw: str, english: bool) -> Decimal:
    """Stand aus dem Text einer Zelle. Unlesbar: ValueError."""
    value = _bare(raw)
    if not re.fullmatch(r"-?[\d.,]+", value) or not re.search(r"\d", value):
        raise ValueError(raw)
    if not english:
        return fmt.parse_decimal(value)
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        raise ValueError(raw) from None


def _csv_table(content: str, delimiter: str) -> list[tuple[int, list]] | None:
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter)
    table = []
    try:
        for cells in reader:
            table.append((reader.line_num, [importer.clean(cell, 100) for cell in cells]))
    except csv.Error:
        return None
    return table


def _xlsx_table(data: bytes) -> list[tuple[int, list]]:
    """Das erste Tabellenblatt einer .xlsx-Datei: Texte, Zahlen als Decimal, Daten als date."""
    import zipfile

    import openpyxl

    def cell(value):
        if value is None or isinstance(value, bool):
            return ""
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, (int, float)):
            number = Decimal(repr(value))
            return number if number.is_finite() else ""
        return importer.clean(value, 100)

    table = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > XLSX_MAX_BYTES:
                raise Unreadable("Die Excel-Datei ist zu groß. Bitte nur das Blatt mit den Zählerständen speichern.")
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        page = book.worksheets[0]
        for number, row in enumerate(page.iter_rows(values_only=True), start=1):
            cells = [cell(value) for value in row[:IMPORT_MAX_LINES + 1]]
            while cells and cells[-1] == "":
                cells.pop()
            if cells:
                table.append((number, cells))
            if len(table) > IMPORT_MAX_LINES or number > 50 * IMPORT_MAX_LINES:  # der Rest wäre ohnehin zu viel
                break
        book.close()
    except Unreadable:
        raise
    except Exception:  # noqa: BLE001 - eine fremde Datei: was openpyxl nicht liest, ist keine Tabelle
        raise Unreadable("Die Excel-Datei lässt sich nicht lesen. Bitte als .xlsx oder CSV speichern.") from None
    return table


def import_read(data: bytes) -> Sheet:
    """Datei lesen (CSV mit Semikolon, Komma oder Tabulator; .xlsx): Stichtage und Zeilen mit den gelesenen Ständen,
    noch ohne Zuordnung zu den Zählern. Was sich nicht lesen lässt, kommt als Unreadable."""
    if len(data) > importer.MAX_BYTES:
        raise Unreadable(f"Die Datei ist größer als {importer.MAX_BYTES >> 20} MB.")
    if data[:4] == b"PK\x03\x04":
        tables = [_xlsx_table(data)]
    elif data[:4] == b"\xd0\xcf\x11\xe0":
        raise Unreadable("Das alte Excel-Format (.xls) wird nicht gelesen. Bitte als .xlsx oder CSV speichern.")
    else:
        content = importer.decode(data).replace("\x00", "")
        if not content.strip():
            raise Unreadable("Die Datei ist leer.")
        head = "\n".join(content.splitlines()[:importer.HEAD_LINES])
        tables = [table for delimiter in sorted((";", "\t", ","), key=lambda sign: -head.count(sign))
                  if (table := _csv_table(content, delimiter)) is not None]
    for table in tables:
        table = [(line, cells) for line, cells in table if any(cell != "" for cell in cells)]
        if len(table) > IMPORT_MAX_LINES or any(len(cells) > IMPORT_MAX_LINES for _, cells in table):
            raise Unreadable(f"Die Tabelle hat mehr als {fmt.number(IMPORT_MAX_LINES)} Zeilen oder Spalten.")
        # leere Spalten vor der Tabelle zählen nicht
        indent = min((next(index for index, cell in enumerate(cells) if cell != "") for _, cells in table), default=0)
        table = [(line, cells[indent:]) for line, cells in table]
        # Stehen die Stichtage in einer Kopfzeile oder (gedreht) in der ersten Spalte? Ausgeschriebene Daten
        # zählen mehr als Jahreszahlen: So sehen auch Zählernummern aus.
        header = _header(table)
        across = _score(table[header][1]) if header is not None else (0, 0)
        columns = [(index, list(column)) for index, column in
                   enumerate(zip_longest(*(cells for _, cells in table), fillvalue=""), start=1)]
        down = _score(columns[0][1]) if columns else (0, 0)
        for turned in ((False, True) if across >= down else (True, False)):
            try:
                return _grid(columns if turned else table, turned)
            except _NoTable:
                continue
    raise Unreadable(
        "In der Datei ist keine Tabelle mit Stichtagen: eine Zeile je Zähler, eine Spalte je Datum (siehe Muster).")


def _grid(lines: list[tuple[int, list]], turned: bool) -> Sheet:
    """Tabelle mit den Zählern in Zeilen lesen; die gedrehte Form kommt schon gedreht hier an."""
    header = _header(lines[:1] if turned else lines)
    if header is None:
        raise _NoTable("keine Kopfzeile mit Stichtagen")
    heads = lines[header][1]
    dated: dict[date, int] = {}
    for index, cell in enumerate(heads):
        day = _as_day(cell)
        if day is None:
            continue
        if day[0] in dated:
            raise Unreadable(f"Der Stichtag {fmt.day(day[0])} steht zweimal in der Datei.")
        dated[day[0]] = index
    first = min(dated.values())
    roles: dict[str, int] = {}
    for index in range(first):
        roles.setdefault(_role(heads[index]), index)
    named = [role for role in roles if role]
    rows, filled = [], 0
    for line, cells in lines[header + 1:]:
        def at(index: int | None, cells=cells):
            return cells[index] if index is not None and index < len(cells) else ""

        values = {day: Cell(day, at(index)) for day, index in dated.items()
                  if _cell_text(at(index)).strip() not in ("", "-", "–", "—")}
        if not values:
            continue
        row = ImportRow(line, cells=values)
        if named:
            row.number, row.unit, row.label = (_cell_text(at(roles.get(role))).strip()[:100]
                                               for role in ("number", "unit", "label"))
        else:  # keine Spalte mit bekanntem Namen: Was vorn steht, ist Nummer oder Name des Zählers
            row.other = [text_ for index in range(first) if (text_ := _cell_text(at(index)).strip()[:100])]
        rows.append(row)
        filled += len(values)
        if filled > IMPORT_MAX_CELLS:
            raise Unreadable(f"Die Datei hat mehr als {fmt.number(IMPORT_MAX_CELLS)} Stände. Bitte die Datei teilen.")
    if not rows:
        raise Unreadable("Die Datei enthält unter den Stichtagen keine Stände.")
    cells = [cell for row in rows for cell in row.cells.values()]
    english = _english([cell.raw for cell in cells if isinstance(cell.raw, str)])
    for cell in cells:
        if isinstance(cell.raw, Decimal):
            cell.value = cell.raw
            continue
        try:
            cell.value = _number(cell.raw, english) if isinstance(cell.raw, str) else None
        except ValueError:
            cell.value = None
        if cell.value is None:
            cell.reject("nicht lesbar")
    return Sheet(sorted(dated), rows, turned)


def _by_number(number: str, known: list) -> list:
    key = _number_key(number)
    found = [meter for meter in known if meter.number and _number_key(meter.number) == key]
    if not found and key.lstrip("0"):  # Excel streicht führende Nullen
        found = [meter for meter in known if meter.number and _number_key(meter.number).lstrip("0") == key.lstrip("0")]
    return found


def _by_name(unit: str, label: str, known: list) -> list:
    """Zähler nach Wohnung („Haus“ oder der Name des Hauses: Zähler des Hauses) und Bezeichnung oder Art."""
    pool = known
    if unit:
        key = match.fold(unit)
        pool = [meter for meter in known if match.fold(meter.unit_label or "Haus") == key
                or (meter.unit_id is None and key in (match.fold(meter.house_name), "allgemein"))]
    if not label:
        return pool
    key = match.fold(label)
    exact = [meter for meter in pool if key in (
        match.fold(title(meter)), match.fold(meter.label), match.fold(name(meter)),
        match.fold(f"{meter.unit_label or 'Haus'} {meter.label}"))]
    return exact or [meter for meter in pool if key in (match.fold(KINDS[meter.kind][0]), match.fold(meter.kind))]


def _match(row: ImportRow, known: list, chain_of: dict[int, int]) -> tuple[list, str]:
    """Die Zähler, die eine Zeile meint, und sonst der Grund. Die Zählernummer entscheidet; ohne Nummer Wohnung und
    Zähler, wenn das eindeutig ist. Mehrere Zähler sind es nur als Reihe über einen Zählerwechsel (der aktuelle
    zuerst)."""
    if row.number:
        found = _by_number(row.number, known)
        if len(found) > 1 and (row.unit or row.label):
            named = _by_name(row.unit, row.label, known)
            found = [meter for meter in found if meter in named] or found
        if not found:
            return [], f"kein Zähler mit der Nummer {row.number}"
        return (found, "") if len(found) == 1 else ([], f"Nummer {row.number} mehrfach vergeben")
    found = _by_name(row.unit, row.label, known) if row.unit or row.label else []
    # ohne Spalte „Wohnung“: Was als Zähler dasteht, kann auch seine Nummer oder der ganze Name sein
    for text_ in ([] if found or row.unit else [row.label, *row.other]):
        found = (_by_number(text_, known) or _by_name("", text_, known)) if text_ else []
        if found:
            break
    if not found:
        return [], "kein Zähler mit diesen Angaben" if row.text else "ohne Angabe zum Zähler"
    if len({chain_of[meter.id] for meter in found}) > 1:
        return [], f"nicht eindeutig: {len(found)} Zähler passen"
    return sorted(found, key=lambda meter: (meter.installed_on or date.min, meter.id), reverse=True), ""


def _spread(found: list, cells: list[Cell]) -> None:
    """Zeile ohne Zählernummer, die zu einer Reihe über einen Zählerwechsel gehört: Jeder Stand geht an den Zähler,
    der am Stichtag eingebaut war. Am Tag des Wechsels sind es zwei; dann entscheiden die übrigen Stände der Zeile."""
    fits = {cell.day: [meter for meter in found if (meter.installed_on is None or meter.installed_on <= cell.day)
                       and (meter.removed_on is None or cell.day <= meter.removed_on)] for cell in cells}
    sure = {fit[0].id for fit in fits.values() if len(fit) == 1}
    for cell in cells:
        fit = fits[cell.day]
        if len(fit) > 1:
            fit = [meter for meter in fit if meter.id in sure]
        if len(fit) == 1:
            cell.meter = fit[0]
        elif fit or len(fits[cell.day]) > 1:
            cell.meter = found[0]
            cell.reject("Tag des Zählerwechsels: bitte mit Zählernummer")
        else:  # außerhalb aller Zeiten: Der nächstliegende Zähler nennt den Grund
            cell.meter = next((meter for meter in found if meter.installed_on is None
                               or meter.installed_on <= cell.day), found[-1])


@dataclass
class _Entry:
    """Ein Tag in der Reihe eines Zählers."""

    day: date
    value: Decimal
    cell: Cell | None  # Stand aus der Datei; None: erfasste Ablesung
    fixed: bool  # steht fest: erfasst, oder ersetzt eine Ablesung mit Notiz


def _assess(by_meter: dict[int, list[Cell]], existing: dict[int, list]) -> None:
    """Setzt den Stand jeder Zelle: neu, geändert, unverändert oder abgelehnt mit Grund. Geprüft wird wie bei einer
    einzelnen Ablesung (_plausible, dann gegen die Nachbarn), aber über die ganze Reihe des Zählers: die erfassten
    Ablesungen und alle Stände der Datei zusammen. Passen Stände der Datei nicht zueinander, fallen so wenige wie
    möglich weg (ein Ausreißer, nicht alle Stände nach ihm)."""
    for meter_id, cells in by_meter.items():
        old = {row.read_on: row for row in existing.get(meter_id, [])}
        fresh: dict[date, Cell] = {}
        for cell in cells:
            if cell.state:
                continue
            prior = old.get(cell.day)
            cell.old = prior.value if prior is not None else None
            try:
                cell.value = _plausible(cell.meter, cell.day, cell.value)
            except Invalid as exc:
                cell.reject(str(exc).rstrip("."))
                continue
            if prior is not None and prior.value == cell.value:
                cell.state = "gleich"
            else:
                fresh[cell.day] = cell
        # Die Reihe: je Tag der Stand der Datei, sonst der erfasste. Eine Ablesung mit Notiz (Zählerwechsel,
        # geschätzt) steht fest und beginnt einen neuen Abschnitt: Was davor liegt, muss nicht zu ihr passen.
        sections: list[list[_Entry]] = [[]]
        for day in sorted(old.keys() | fresh.keys()):
            prior, cell = old.get(day), fresh.get(day)
            excused = prior is not None and _excuses(prior.note)
            if excused:
                sections.append([])
            sections[-1].append(_Entry(day, cell.value if cell else prior.value, cell, cell is None or excused))
        for section in sections:
            while _judge(section):
                pass


def _judge(section: list[_Entry]) -> bool:
    """Ein Durchgang über einen Abschnitt: setzt den Stand der Zellen. True: Geänderte Stände sind abgelehnt; die
    erfassten Stände dieser Tage bleiben also, stehen jetzt fest in der Reihe, und es braucht noch einen Durchgang."""
    kept = _keep(section)
    again = False
    for index, entry in enumerate(list(section)):
        cell = entry.cell
        if cell is None:
            continue
        if index in kept:
            cell.state, cell.error = ("geaendert" if cell.old is not None else "neu"), ""
            continue
        lower = next((section[i] for i in range(index - 1, -1, -1) if i in kept), None)
        upper = next((section[i] for i in range(index + 1, len(section)) if i in kept), None)
        if lower is not None and entry.value < lower.value:
            cell.reject(f"kleiner als der vorige ({stand(lower.value)} am {fmt.day(lower.day)})")
        elif upper is not None and entry.value > upper.value:
            cell.reject(f"größer als der folgende ({stand(upper.value)} am {fmt.day(upper.day)})")
        else:
            cell.reject("passt nicht in die Reihe")
        if cell.old is not None and not entry.fixed:
            section[index] = _Entry(entry.day, cell.old, None, True)
            again = True
    return again


def _keep(section: list[_Entry]) -> set[int]:
    """Welche Einträge eines Abschnitts bleiben: alle festen und so viele Stände der Datei wie möglich, sodass jeder
    davon nicht kleiner ist als der Eintrag vor ihm und nicht größer als der nach ihm. Bei Gleichstand bleiben die
    früheren (wie beim Erfassen nacheinander)."""
    start = -1  # steht für „kein Eintrag davor“
    best: list[int | None] = []  # je Eintrag: die meisten Stände der Datei in einer Auswahl, die mit ihm endet
    back: list[int] = []
    anchor = start  # der letzte feste Eintrag davor: An ihm führt keine Auswahl vorbei
    for index, entry in enumerate(section):
        found, origin = (0, start) if anchor == start else (None, start)
        for before in range(max(anchor, 0), index):
            if best[before] is None:
                continue
            fits = section[before].value <= entry.value or (entry.fixed and section[before].fixed)
            if fits and (found is None or best[before] > found):
                found, origin = best[before], before
        best.append(None if found is None else found + (0 if entry.fixed else 1))
        back.append(origin)
        if entry.fixed:
            anchor = index
    last, most = start, 0 if anchor == start else -1
    for index in range(max(anchor, 0), len(section)):
        if best[index] is not None and best[index] > most:
            last, most = index, best[index]
    kept = set()
    while last != start:
        kept.add(last)
        last = back[last]
    return kept


async def import_check(conn: AsyncConnection, house_id: int, grid: Sheet) -> None:
    """Vorschau: ordnet die Zeilen den Zählern des Hauses zu und bewertet jeden Stand. Geschrieben wird nichts."""
    known = await listing(conn, house_id)
    chain_of = {meter.id: index for index, chain in enumerate(_chains(known)) for meter in chain}
    where = "Spalte" if grid.turned else "Zeile"
    taken: dict[tuple[int, date], int] = {}
    by_meter: dict[int, list[Cell]] = {}
    for row in grid.rows:
        found, row.error = _match(row, known, chain_of)
        if not found:
            continue
        row.meter = found[0]
        cells = list(row.cells.values())
        if len(found) > 1:
            _spread(found, [cell for cell in cells if not cell.state])
        for cell in cells:
            cell.meter = cell.meter or found[0]
            if cell.state:
                continue
            if (cell.meter.id, cell.day) in taken:
                cell.reject(f"steht schon in {where} {taken[cell.meter.id, cell.day]}")
                continue
            taken[cell.meter.id, cell.day] = row.line
            by_meter.setdefault(cell.meter.id, []).append(cell)
    _assess(by_meter, await _by_meter(conn, list(by_meter)))


async def import_save(conn: AsyncConnection, house_id: int, values: dict[tuple[int, date], Decimal],
                      user_id: int | None = None) -> dict[str, int]:
    """Übernahme: (Zähler, Stichtag) -> Stand. Geprüft wird noch einmal gegen den jetzigen Bestand; geschrieben
    werden die neuen und geänderten Stände, abgelehnte bleiben weg. Gibt je Stand (IMPORT_STATES) die Zahl zurück.
    Eine Ablesung, die schon eine Notiz hat, behält sie; sonst steht dort „Import“."""
    known = {row.id: row for row in await listing(conn, house_id)}
    if any(meter_id not in known for meter_id, _ in values):
        raise Invalid("Ein Zähler gehört nicht zu diesem Haus.")
    if len(values) > IMPORT_MAX_CELLS:
        raise Invalid(f"Mehr als {fmt.number(IMPORT_MAX_CELLS)} Stände auf einmal gehen nicht.")
    by_meter: dict[int, list[Cell]] = {}
    for (meter_id, day), value in values.items():
        by_meter.setdefault(meter_id, []).append(Cell(day, value, value=value, meter=known[meter_id]))
    existing = await _by_meter(conn, list(by_meter))
    _assess(by_meter, existing)
    counts = dict.fromkeys(IMPORT_STATES, 0)
    for meter_id, cells in by_meter.items():
        notes = {row.read_on: row.note for row in existing[meter_id]}
        for cell in cells:
            counts[cell.state] += 1
            if cell.state in ("neu", "geaendert"):
                await _write(conn, meter_id, cell.day, cell.value, notes.get(cell.day) or IMPORT_NOTE, user_id, None)
    return counts


async def import_sample(conn: AsyncConnection, house_id: int) -> tuple[list[str], list[list]]:
    """Muster für den Import: Kopfzeile und je Zähler des Hauses eine Zeile, mit den vorhandenen Stichtagen als
    Spalten und den erfassten Ständen. Unverändert eingelesen ändert es nichts."""
    rows = await listing(conn, house_id)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    days = sorted({item.read_on for own in by_meter.values() for item in own}) or [date(date.today().year - 1, 12, 31)]
    lines = []
    for meter in rows:
        own = {item.read_on: item.value for item in by_meter[meter.id]}
        lines.append([meter.number, meter.unit_label or "Haus", title(meter), *(plain(own.get(day)) for day in days)])
    return ["Zählernummer", "Wohnung", "Zähler", *(fmt.day(day) for day in days)], lines
