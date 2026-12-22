"""Zähler und Ablesungen: Stände erfassen, Verbrauch eines Zeitraums, Übersicht der Stände je Haus.

Ein Zähler gehört zu einem Haus und, mit unit_id, zu einer Wohnung (ohne: Zähler des Hauses, zum Beispiel der
Hauptwasserzähler). Je Zähler und Tag gibt es eine Ablesung. Der Verbrauch eines Zeitraums ist der Stand am Ende
minus der Stand am Anfang; als Stand zu einem Stichtag gilt die Ablesung, die ihm am nächsten liegt (Jahreslisten
werden selten genau am 31.12. abgelesen). Ein Zählerwechsel sind zwei Zähler: der alte mit Ausbau und Ausbaustand,
der neue mit Einbau und Einbaustand. Nennt der neue seinen Vorgänger (replaces_id, siehe replace und link), sind
beide eine Reihe: In Übersicht und Verbrauch zählen sie zusammen.

Ausbau und Einbau haben je ihr Datum (removed_on des alten, installed_on des neuen Zählers); ist nur eines bekannt,
gilt es für beide. Ein Wechsel geht auch ohne Datum: Dann fällt er zwischen die letzte Ablesung des alten und die
erste des neuen Zählers, und Ausbau- und Einbaustand stehen ohne Datum beim neuen Zähler (swap_final, swap_initial).
Was als Ausbau- und Einbaustand gilt, sagen _Swap.final und _Swap.initial.

Stände vieler Jahre kommen über den Import einer Tabelle „Zähler × Datum“ (import_read, import_check, import_save).
"""

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import zip_longest

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, fmt, importer
from app.access import Scope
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
SWAP_DAYS = 14  # so nah am Wechsel gilt die letzte Ablesung des alten Zählers als Ausbaustand (die erste des neuen
#                 als Einbaustand), wenn es keinen Stand vom Tag selbst gibt
FORECAST_YEARS = 3  # aus so vielen Jahren mit Verbrauch ergibt sich das Mittel, mit dem ein Stand fortgeschrieben wird
FORECAST_DAYS = 2 * 366 + TOLERANCE_DAYS  # so weit über die letzte Ablesung hinaus wird fortgeschrieben
YEAR_DAYS = Decimal("365.25")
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
_SELECT = ("SELECT m.*, h.name AS house_name, u.label AS unit_label, u.position AS unit_position, "
           "(SELECT s.id FROM meters s WHERE s.replaces_id = m.id) AS replaced_by FROM meters m "
           "JOIN houses h ON h.id = m.house_id LEFT JOIN units u ON u.id = m.unit_id")
_LAST_READ = "(SELECT max(r.read_on) FROM meter_readings r WHERE r.meter_id = {})"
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
class Guess:
    """Schätzung für ein Jahr der Übersicht, in dem die Ablesung fehlt: Stand zum Jahresende und Verbrauch im Jahr.
    state oder used ist None, wenn der gemessene Wert in der Zeile steht oder sich nichts schätzen lässt."""

    state: Decimal | None = None
    used: Decimal | None = None
    hint: str = ""  # woraus geschätzt ist: „zwischen den Ablesungen vom … und …“, „Ø 2023–2025: 156 m³ im Jahr“
    ahead: bool = False  # über die letzte Ablesung hinaus fortgeschrieben (Prognose), nicht zwischen zwei Ablesungen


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
    guess: dict = field(default_factory=dict)  # Jahr -> Guess, wo ein Stand fehlt; reicht ein Jahr über years hinaus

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
        # Nach einem Wechsel ohne eigenes Datum gilt das des anderen Zählers der Reihe, sonst die letzte Ablesung
        # des alten: bis dahin läuft der alte, danach der neue.
        where.append(
            "(m.installed_on IS NULL OR m.installed_on <= :on) AND (m.removed_on IS NULL OR m.removed_on >= :on) "
            "AND NOT (m.removed_on IS NULL AND EXISTS (SELECT 1 FROM meters s WHERE s.replaces_id = m.id AND "
            f"coalesce(s.installed_on, {_LAST_READ.format('m.id')}, DATE '0001-01-01') < :on)) "
            "AND NOT (m.installed_on IS NULL AND EXISTS (SELECT 1 FROM meters p WHERE p.id = m.replaces_id AND "
            f"(p.removed_on > :on OR (p.removed_on IS NULL AND {_LAST_READ.format('p.id')} >= :on))))")
        params["on"] = on
    return (await conn.execute(text(f"{_SELECT} WHERE {' AND '.join(where)} {_ORDER}"), params)).all()


async def summary(conn: AsyncConnection, *, scope: Scope) -> list:
    """Die Häuser des Benutzers mit der Zahl ihrer Zähler in Betrieb und dem Datum der letzten Ablesung."""
    params: dict = {}
    return (await conn.execute(text(f"""
        SELECT h.id, h.name,
               (SELECT count(*) FROM meters m WHERE m.house_id = h.id AND m.removed_on IS NULL
                AND NOT EXISTS (SELECT 1 FROM meters s WHERE s.replaces_id = m.id)) AS meters,
               (SELECT max(r.read_on) FROM meter_readings r JOIN meters m ON m.id = r.meter_id
                WHERE m.house_id = h.id) AS last_read
        FROM houses h WHERE {scope.where("h.id", params)} ORDER BY h.name"""), params)).all()


async def save(conn: AsyncConnection, meter_id: int | None, *, scope: Scope, house_id: int | None,
               unit_id: int | None = None, kind: str, label: str = "", number: str = "", unit: str = "", installed_on: date | None = None,
               removed_on: date | None = None, calibrated_until: date | None = None, note: str = "") -> int:
    """Zähler anlegen oder ändern. Mit unit_id gehört er zur Wohnung; die muss im Haus liegen (ohne house_id gilt
    das Haus der Wohnung). Ohne Einheit gilt die übliche der Art."""
    if kind not in KINDS:
        raise Invalid("Bitte die Art des Zählers wählen.")
    if unit_id is not None:
        owner = (await conn.execute(text("SELECT house_id FROM units WHERE id = :id"), {"id": unit_id})).scalar_one_or_none()
        if owner is None:
            raise scope.unknown(Invalid("Diese Wohnung gibt es nicht."))
        if house_id is not None and house_id != owner:
            raise Invalid("Die Wohnung gehört nicht zu diesem Haus.")
        house_id = owner
    if house_id is not None:
        scope.check(house_id)
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :id"), {"id": house_id})).first():
        raise Invalid("Bitte ein Haus oder eine Wohnung wählen.")
    if meter_id is not None:
        await access.require(conn, scope, "meter", meter_id)
    if installed_on and removed_on and removed_on < installed_on:
        raise Invalid("Der Ausbau liegt vor dem Einbau.")
    if meter_id is not None:
        await _fits_chain(conn, meter_id, house_id, unit_id, kind, installed_on, removed_on)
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


async def _fits_chain(conn: AsyncConnection, meter_id: int, house_id: int, unit_id: int | None, kind: str,
                      installed_on: date | None, removed_on: date | None) -> None:
    """Ein Zähler in einer Reihe (Zählerwechsel) bleibt bei Haus, Wohnung und Art der Reihe, und seine Daten passen
    zu Vorgänger und Nachfolger."""
    meter = await get(conn, meter_id)
    if meter is None or (meter.replaces_id is None and meter.replaced_by is None):
        return
    if (house_id, unit_id, kind) != (meter.house_id, meter.unit_id, meter.kind):
        raise Invalid("Nach einem Zählerwechsel bleiben Haus, Wohnung und Art der Reihe. Zum Ändern erst die Verbindung "
                      "zum Vorgänger lösen.")
    previous = await get(conn, meter.replaces_id) if meter.replaces_id else None
    if previous is not None and installed_on and previous.removed_on and installed_on < previous.removed_on:
        raise Invalid(f"Der Einbau liegt vor dem Ausbau des Vorgängers (am {fmt.day(previous.removed_on)}).")
    successor = await get(conn, meter.replaced_by) if meter.replaced_by else None
    if successor is not None and removed_on and successor.installed_on and removed_on > successor.installed_on:
        raise Invalid(f"Der Ausbau liegt nach dem Einbau des Nachfolgers (am {fmt.day(successor.installed_on)}).")


async def delete(conn: AsyncConnection, meter_id: int) -> None:
    """Zähler mit allen Ablesungen löschen (falsch angelegt). Ein ausgebauter Zähler bekommt stattdessen ein
    Ausbaudatum; seine Stände bleiben."""
    await conn.execute(text("DELETE FROM meters WHERE id = :id"), {"id": meter_id})


async def _own_document(conn: AsyncConnection, house_id: int, document_id: int | None) -> int | None:
    """Beleg eines Wechsels: ein Dokument des Hauses oder eines ohne Zuordnung."""
    if document_id is None:
        return None
    if not (await conn.execute(text("SELECT 1 FROM documents WHERE id = :id AND (house_id = :h OR house_id IS NULL)"),
                               {"id": document_id, "h": house_id})).first():
        raise Invalid("Dieses Dokument gehört nicht zum Haus.")
    return document_id


async def replace(conn: AsyncConnection, meter_id: int, *, on: date | None = None, installed_on: date | None = None,
                  final: Decimal | None = None, number: str = "", initial: Decimal | None = None,
                  calibrated_until: date | None = None, user_id: int | None = None,
                  document_id: int | None = None) -> int:
    """Zählerwechsel in einem Schritt, ganz oder gar nicht: Der alte Zähler ist am Tag on ausgebaut und bekommt den
    Ausbaustand final als Ablesung dieses Tages (eine schon erfasste wird ersetzt). Der neue Zähler übernimmt Haus,
    Wohnung, Art, Bezeichnung, Einheit und Platz in der Liste, nennt den alten als Vorgänger, ist am Tag
    installed_on eingebaut (ohne Angabe am Tag des Ausbaus) und bekommt den Einbaustand initial (Vorgabe 0). Gibt
    den neuen Zähler zurück. document_id: der Beleg des Wechsels, er steht beim neuen Zähler und an beiden Ständen.

    Ohne on und installed_on ist es ein Wechsel ohne Datum: Der alte Zähler bleibt ohne Ausbau, der neue ohne
    Einbau, und die beiden Stände stehen ohne Datum beim neuen Zähler.

    Der Ausbaustand darf fehlen (er steht manchmal erst im Bescheid des Versorgers): Dann ergibt sich für das Jahr
    des Wechsels kein Verbrauch, bis er nachgetragen ist (als Ablesung am Tag des Ausbaus, ohne Datum mit
    swap_save)."""
    meter = await get(conn, meter_id)
    if meter is None:
        raise Invalid("Diesen Zähler gibt es nicht.")
    if meter.replaced_by is not None:
        raise Invalid("Der Zähler ist schon gewechselt.")
    if meter.removed_on is not None:
        raise Invalid(f"Der Zähler ist schon ausgebaut (am {fmt.day(meter.removed_on)}).")
    removed, installed = on or installed_on, installed_on or on
    if removed is not None and installed < removed:
        raise Invalid("Der Einbau liegt vor dem Ausbau.")
    if removed is not None and meter.installed_on and removed < meter.installed_on:
        raise Invalid(f"Der Wechsel liegt vor dem Einbau (am {fmt.day(meter.installed_on)}).")
    last = (await conn.execute(text(
        "SELECT read_on, value FROM meter_readings WHERE meter_id = :m ORDER BY read_on DESC LIMIT 2"),
        {"m": meter_id})).all()
    if removed is not None and last and removed < last[0].read_on:
        raise Invalid(f"Der Wechsel liegt vor der letzten Ablesung (am {fmt.day(last[0].read_on)}).")
    # eine Ablesung am Tag des Ausbaus wird ersetzt
    before = next((row for row in last if removed is None or row.read_on < removed), None)
    if final is not None and before is not None and final < before.value:
        raise Invalid(f"Der Ausbaustand {stand(final)} ist kleiner als der letzte Stand ({stand(before.value)} am "
                      f"{fmt.day(before.read_on)}).")
    number = number.strip()[:60]
    if number and _number_key(number) == _number_key(meter.number):
        raise Invalid("Der neue Zähler braucht eine andere Nummer als der alte.")
    initial = ZERO if initial is None else initial
    if removed is None:  # ohne Datum: beide Stände stehen beim neuen Zähler
        final, initial = (_value(final) if final is not None else None), _value(initial)
    else:  # Datum und Stände prüfen, bevor etwas geschrieben ist
        final = _plausible(meter, removed, final) if final is not None else None
        _plausible(meter, installed, initial)
    document_id = await _own_document(conn, meter.house_id, document_id)
    async with conn.begin_nested():
        if removed is not None:
            if final is not None:
                await _write(conn, meter_id, removed, final, NOTE_OUT, user_id, document_id)
            await conn.execute(text("UPDATE meters SET removed_on = :on WHERE id = :id"), {"on": removed, "id": meter_id})
        new_id = (await conn.execute(text(
            "INSERT INTO meters (house_id, unit_id, kind, label, number, unit, installed_on, calibrated_until, sort, "
            "replaces_id, swap_final, swap_initial, swap_document_id) SELECT house_id, unit_id, kind, label, :number, "
            "unit, :on, :calibrated, sort, id, :final, :initial, :doc FROM meters WHERE id = :id RETURNING id"),
            {"number": number, "on": installed, "calibrated": calibrated_until, "id": meter_id, "doc": document_id,
             "final": final if removed is None else None, "initial": initial if removed is None else None})).scalar_one()
        if installed is not None:
            new = await get(conn, new_id)
            await _write(conn, new_id, installed, _plausible(new, installed, initial), NOTE_IN, user_id, document_id)
    return new_id


async def predecessors(conn: AsyncConnection, meter) -> list:
    """Zähler, die Vorgänger von meter sein können: selbes Haus, selbe Wohnung, selbe Art, noch ohne Nachfolger;
    nicht der Zähler selbst und keiner, der in der Reihe nach ihm kommt."""
    rows = await listing(conn, meter.house_id, kind=meter.kind)
    by_id = {row.id: row for row in rows}
    later, follower = set(), by_id.get(meter.id)
    while follower is not None and follower.id not in later:
        later.add(follower.id)
        follower = by_id.get(follower.replaced_by)
    return [row for row in rows if row.unit_id == meter.unit_id and row.replaced_by is None
            and row.id not in later and row.id != meter.id]


async def link(conn: AsyncConnection, meter_id: int, previous_id: int | None, *,
               document_id: int | None = None) -> None:
    """Vorgänger nachträglich zuweisen: Zwei von Hand angelegte Zähler werden eine Reihe, wie nach replace. Daten
    und Ablesungen beider Zähler bleiben, wie sie sind; sie müssen in der Reihenfolge zueinander passen."""
    meter = await get(conn, meter_id)
    if meter is None:
        raise Invalid("Diesen Zähler gibt es nicht.")
    if meter.replaces_id is not None:
        raise Invalid("Der Zähler hat schon einen Vorgänger.")
    previous = await get(conn, previous_id) if previous_id is not None else None
    if previous is None:
        raise Invalid("Bitte den Vorgänger wählen.")
    if previous.id == meter.id:
        raise Invalid("Ein Zähler kann nicht sein eigener Vorgänger sein.")
    if (previous.house_id, previous.unit_id, previous.kind) != (meter.house_id, meter.unit_id, meter.kind):
        raise Invalid("Der Vorgänger muss zum selben Haus, zur selben Wohnung und zur selben Art gehören.")
    if previous.replaced_by is not None:
        raise Invalid("Dieser Zähler hat schon einen Nachfolger.")
    if (await conn.execute(text(
            "WITH RECURSIVE later(id) AS (SELECT CAST(:start AS bigint) UNION SELECT m.id FROM meters m "
            "JOIN later ON m.replaces_id = later.id) SELECT 1 FROM later WHERE id = :previous"),
            {"start": meter.id, "previous": previous.id})).first():
        raise Invalid("Dieser Zähler kommt in der Reihe nach dem Zähler selbst: Das ergäbe einen Kreis.")
    out, since = previous.removed_on, meter.installed_on
    if out and since and out > since:
        raise Invalid(f"Der Vorgänger wurde erst am {fmt.day(out)} ausgebaut, nach dem Einbau dieses Zählers "
                      f"(am {fmt.day(since)}).")
    if previous.installed_on and since and previous.installed_on > since:
        raise Invalid(f"Der Vorgänger wurde erst am {fmt.day(previous.installed_on)} eingebaut, nach diesem Zähler "
                      f"(am {fmt.day(since)}).")
    last = (await conn.execute(text(_LAST_READ.format(":m")[1:-1]), {"m": previous.id})).scalar_one()
    first = (await conn.execute(text("SELECT min(read_on) FROM meter_readings WHERE meter_id = :m"),
                                {"m": meter.id})).scalar_one()
    if last and (since or first) and last > (since or first):
        raise Invalid(f"Der Vorgänger hat noch eine Ablesung vom {fmt.day(last)}, nach "
                      f"{'dem Einbau' if since else 'der ersten Ablesung'} dieses Zählers (am {fmt.day(since or first)}).")
    if out and first and first < out:
        raise Invalid(f"Dieser Zähler hat schon eine Ablesung vom {fmt.day(first)}, vor dem Ausbau des Vorgängers "
                      f"(am {fmt.day(out)}).")
    document_id = await _own_document(conn, meter.house_id, document_id)
    await conn.execute(text(
        "UPDATE meters SET replaces_id = :previous, swap_final = NULL, swap_initial = NULL, swap_document_id = :doc "
        "WHERE id = :id"), {"previous": previous.id, "doc": document_id, "id": meter.id})


async def unlink(conn: AsyncConnection, meter_id: int) -> int:
    """Verbindung zum Vorgänger lösen: Beide Zähler stehen wieder für sich, mit ihren Daten und Ablesungen. Die
    Angaben zum Wechsel (Stände ohne Datum, Beleg) entfallen. Gibt den bisherigen Vorgänger zurück."""
    previous = (await conn.execute(text(
        "UPDATE meters m SET replaces_id = NULL, swap_final = NULL, swap_initial = NULL, swap_document_id = NULL "
        "FROM meters o WHERE m.id = :id AND o.id = m.id AND o.replaces_id IS NOT NULL RETURNING o.replaces_id"),
        {"id": meter_id})).scalar_one_or_none()
    if previous is None:
        raise Invalid("Der Zähler hat keinen Vorgänger.")
    return previous


async def swap_save(conn: AsyncConnection, meter_id: int, *, final: Decimal | None, initial: Decimal | None,
                    document_id: int | None) -> None:
    """Angaben zum Wechsel beim Nachfolger meter_id: Ausbaustand des Vorgängers und Einbaustand ohne Datum (None:
    nicht bekannt) und der Beleg. Die Stände ohne Datum gelten, solange es keine Ablesung vom Tag des Ausbaus bzw.
    Einbaus gibt."""
    meter = await get(conn, meter_id)
    if meter is None or meter.replaces_id is None:
        raise Invalid("Der Zähler hat keinen Vorgänger.")
    if final is not None:
        final = _value(final)
        last = (await conn.execute(text(
            "SELECT read_on, value FROM meter_readings WHERE meter_id = :m ORDER BY read_on DESC LIMIT 1"),
            {"m": meter.replaces_id})).one_or_none()
        if last is not None and final < last.value:
            raise Invalid(f"Der Ausbaustand {stand(final)} ist kleiner als der letzte Stand des Vorgängers "
                          f"({stand(last.value)} am {fmt.day(last.read_on)}).")
    if initial is not None:
        initial = _value(initial)
        first = (await conn.execute(text(
            "SELECT read_on, value, note FROM meter_readings WHERE meter_id = :m ORDER BY read_on LIMIT 1"),
            {"m": meter.id})).one_or_none()
        if first is not None and initial > first.value and not _excuses(first.note):
            raise Invalid(f"Der Einbaustand {stand(initial)} ist größer als der erste Stand ({stand(first.value)} am "
                          f"{fmt.day(first.read_on)}).")
    document_id = await _own_document(conn, meter.house_id, document_id)
    await conn.execute(text(
        "UPDATE meters SET swap_final = :final, swap_initial = :initial, swap_document_id = :doc WHERE id = :id"),
        {"final": final, "initial": initial, "doc": document_id, "id": meter.id})


async def swap_document(conn: AsyncConnection, meter, successor=None, *, scope: Scope):
    """Der Beleg des Wechsels, mit dem der Zähler kam, sonst der des Wechsels, mit dem er ging: Zeile mit id und
    name, oder None (auch, wenn der Benutzer das Dokument nicht sehen darf)."""
    for row in (meter, successor):
        if row is not None and row.replaces_id is not None and row.swap_document_id is not None:
            params = {"id": row.swap_document_id}
            return (await conn.execute(text(
                f"SELECT d.id, d.name, d.house_id FROM documents d WHERE d.id = :id "
                f"AND {scope.where('d.house_id', params)}"),
                params)).one_or_none()
    return None


async def swap_open(conn: AsyncConnection, meter) -> tuple[bool, bool, bool]:
    """Was nach einem Zählerwechsel fehlt: der Ausbaustand dieses Zählers, sein Einbaustand, der Ausbaustand seines
    Vorgängers."""
    previous, successor = [await get(conn, other) if other else None for other in (meter.replaces_id, meter.replaced_by)]
    by_meter = await _by_meter(conn, [row.id for row in (meter, previous, successor) if row is not None])
    came = _Swap(previous, meter, by_meter[previous.id], by_meter[meter.id]) if previous is not None else None
    went = _Swap(meter, successor, by_meter[meter.id], by_meter[successor.id]) if successor is not None else None
    return (went is not None and went.final() is None, came is not None and came.initial() is None,
            came is not None and came.final() is None)


async def due(conn: AsyncConnection, today: date, *, scope: Scope, days: int = CALIBRATION_DAYS) -> list:
    """Zähler in Betrieb, deren Eichfrist abgelaufen ist oder in den nächsten 180 Tagen endet; die früheste zuerst.
    Zeilen wie aus listing (mit house_name, unit_label, calibrated_until)."""
    params = {"until": today + timedelta(days=days), "today": today, "kinds": list(KINDS)}
    return (await conn.execute(text(
        f"{_SELECT} WHERE m.calibrated_until <= :until AND (m.removed_on IS NULL OR m.removed_on > :today) "
        "AND NOT (m.removed_on IS NULL AND EXISTS (SELECT 1 FROM meters s WHERE s.replaces_id = m.id)) "
        f"AND {scope.where('m.house_id', params)} "
        f"ORDER BY m.calibrated_until, {_ORDER.removeprefix('ORDER BY ')}"), params)).all()


# --- Ablesungen -----------------------------------------------------------------------------------------------------

async def readings(conn: AsyncConnection, meter_id: int, *, scope: Scope) -> list:
    """Verlauf eines Zählers, die neueste Ablesung zuerst: mit Verbrauch (used) und Tagen (days) seit der vorigen.
    Der Beleg einer Ablesung (document_id, document_name) kommt nur mit, wenn der Benutzer ihn sehen darf.
    by_tenant: Den Stand hat ein Mieter im Mieter-Bereich gemeldet."""
    params = {"m": meter_id}
    return (await conn.execute(text(f"""
        SELECT r.id, r.meter_id, r.read_on, r.value, r.note, r.by_tenant, d.id AS document_id, d.name AS document_name,
               d.house_id AS document_house_id, r.value - lag(r.value) OVER w AS used, r.read_on - lag(r.read_on) OVER w AS days
        FROM meter_readings r LEFT JOIN documents d ON d.id = r.document_id AND {scope.where("d.house_id", params)}
        WHERE r.meter_id = :m WINDOW w AS (ORDER BY r.read_on, r.id) ORDER BY r.read_on DESC, r.id DESC"""),
        params)).all()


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


def _value(value: Decimal | None) -> Decimal:
    """Prüft einen Stand für sich und gibt ihn auf drei Stellen gerundet zurück."""
    if value is None:
        raise Invalid("Bitte den Stand angeben.")
    if value < 0:
        raise Invalid("Der Stand darf nicht negativ sein.")
    if value >= VALUE_MAX:
        raise Invalid("Der Stand ist nicht plausibel.")
    return value.quantize(QUANTUM, rounding=ROUND_HALF_UP)


def _plausible(meter, read_on: date | None, value: Decimal | None) -> Decimal:
    """Prüft Datum und Stand gegen den Zähler selbst (noch nicht gegen die Nachbarn) und gibt den Stand auf drei
    Stellen gerundet zurück."""
    if read_on is None:
        raise Invalid("Bitte das Datum der Ablesung angeben.")
    value = _value(value)
    if read_on.year < 1950:
        raise Invalid("Das Datum ist nicht plausibel.")
    if read_on > date.today() + timedelta(days=FUTURE_DAYS):
        raise Invalid("Das Datum liegt zu weit in der Zukunft.")
    if meter.installed_on and read_on < meter.installed_on:
        raise Invalid(f"Der Zähler wurde erst am {fmt.day(meter.installed_on)} eingebaut.")
    if meter.removed_on and read_on > meter.removed_on:
        raise Invalid(f"Der Zähler wurde am {fmt.day(meter.removed_on)} ausgebaut.")
    return value


async def _in_order(conn: AsyncConnection, meter, read_on: date) -> None:
    """Ein Zähler einer Reihe ohne eigenes Datum für Ausbau oder Einbau: Eine Ablesung fällt nicht in die Zeit des
    anderen Zählers (dessen Datum, sonst dessen Ablesungen)."""
    if meter.replaced_by is not None and meter.removed_on is None:
        other = (await conn.execute(text(
            "SELECT installed_on, (SELECT min(read_on) FROM meter_readings WHERE meter_id = :id) AS first "
            "FROM meters WHERE id = :id"), {"id": meter.replaced_by})).one()
        if (other.installed_on or other.first) and read_on > (other.installed_on or other.first):
            raise Invalid(f"Der Nachfolger ist seit dem {fmt.day(other.installed_on)} eingebaut." if other.installed_on
                          else f"Der Nachfolger hat schon eine Ablesung vom {fmt.day(other.first)}.")
    if meter.replaces_id is not None and meter.installed_on is None:
        other = (await conn.execute(text(
            "SELECT removed_on, (SELECT max(read_on) FROM meter_readings WHERE meter_id = :id) AS last "
            "FROM meters WHERE id = :id"), {"id": meter.replaces_id})).one()
        if (other.removed_on or other.last) and read_on < (other.removed_on or other.last):
            raise Invalid(f"Der Vorgänger wurde erst am {fmt.day(other.removed_on)} ausgebaut." if other.removed_on
                          else f"Der Vorgänger hat noch eine Ablesung vom {fmt.day(other.last)}.")


async def _checked(conn: AsyncConnection, meter, read_on: date | None, value: Decimal | None, note: str,
                   reading_id: int | None = None) -> Decimal:
    """Prüft einen Stand gegen den Zähler und seine Nachbarn und gibt ihn auf drei Stellen gerundet zurück. Ein
    Stand, der nicht in die Reihe passt (kleiner als der vorige, größer als der folgende), braucht eine Notiz."""
    value = _plausible(meter, read_on, value)
    await _in_order(conn, meter, read_on)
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
        # überschreibt die Verwaltung die Meldung eines Mieters, gilt der Stand als ihrer (by_tenant fällt weg)
        "value = excluded.value, note = excluded.note, by_tenant = false, "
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
        "UPDATE meter_readings SET read_on = :d, value = :value, note = :note, by_tenant = false, "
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


def _gap(row, day: date) -> int:
    """Abstand einer Ablesung zum Beginn von day in Tagen; der Vortag ist so gut wie der Tag selbst."""
    days = (row.read_on - day).days
    return min(abs(days), abs(days + 1))


@dataclass
class _Stand:
    """Ein Stand ohne Datum: Ausbau- oder Einbaustand eines Wechsels, dessen Tag nicht bekannt ist."""

    value: Decimal
    read_on: date | None = None


@dataclass
class _Swap:
    """Ein Zählerwechsel in einer Reihe: alter und neuer Zähler mit ihren Ablesungen (zeitlich geordnet)."""

    old: object
    new: object
    old_rows: list
    new_rows: list

    @property
    def out(self) -> date | None:
        """Tag des Ausbaus; ist nur der Einbau bekannt, gilt der. None: Wechsel ohne Datum."""
        return self.old.removed_on or self.new.installed_on

    @property
    def since(self) -> date | None:
        """Tag des Einbaus; ist nur der Ausbau bekannt, gilt der."""
        return self.new.installed_on or self.old.removed_on

    @property
    def text(self) -> str:
        return "Zählerwechsel ohne Datum" if self.out is None else ""

    def side(self, day: date, tolerance: int) -> str | None:
        """Welcher Zähler zu Beginn von day lief: "old", "new" oder "" (keiner, zwischen Ausbau und Einbau).

        Ohne Datum fällt der Wechsel zwischen die letzte Ablesung des alten und die erste des neuen Zählers. Für
        einen Tag dazwischen gilt der Zähler, dessen Ablesung ihm am nächsten liegt (höchstens tolerance Tage, bei
        gleichem Abstand der alte); liegt keine so nah, ist es ungewiss (None)."""
        if self.out is not None:
            return "old" if self.out >= day else "new" if self.since < day else ""
        if self.new_rows and self.new_rows[0].read_on <= day:
            return "new"
        if self.old_rows and self.old_rows[-1].read_on >= day - timedelta(days=1):
            return "old"
        old, new = _nearest(self.old_rows, day, tolerance), _nearest(self.new_rows, day, tolerance)
        if old is None or new is None:
            return "old" if old is not None else "new" if new is not None else None
        return "new" if _gap(new, day) < _gap(old, day) else "old"

    def final(self):
        """Der Ausbaustand: die Ablesung des alten Zählers vom Tag des Ausbaus; sonst der Stand ohne Datum
        (swap_final); sonst seine letzte Ablesung, wenn sie höchstens SWAP_DAYS vor dem Wechsel liegt (ohne Datum:
        vor der ersten Ablesung des neuen Zählers). Eine ältere Ablesung ist kein Ausbaustand: Was der Zähler
        danach noch gezählt hat, fehlte im Verbrauch. None: Der Ausbaustand fehlt."""
        if self.old.removed_on is not None:
            exact = next((row for row in reversed(self.old_rows) if row.read_on == self.old.removed_on), None)
            if exact is not None:
                return exact
        if self.new.swap_final is not None:
            return _Stand(self.new.swap_final)
        day = self.out or (self.new_rows[0].read_on if self.new_rows else None)
        last = self.old_rows[-1] if self.old_rows else None
        return last if last and day and 0 <= (day - last.read_on).days <= SWAP_DAYS else None

    def initial(self):
        """Der Einbaustand, entsprechend: die Ablesung des neuen Zählers vom Tag des Einbaus; sonst der Stand ohne
        Datum (swap_initial); sonst seine erste Ablesung, wenn sie höchstens SWAP_DAYS nach dem Wechsel liegt."""
        if self.new.installed_on is not None:
            exact = next((row for row in self.new_rows if row.read_on == self.new.installed_on), None)
            if exact is not None:
                return exact
        if self.new.swap_initial is not None:
            return _Stand(self.new.swap_initial)
        day = self.since or (self.old_rows[-1].read_on if self.old_rows else None)
        first = self.new_rows[0] if self.new_rows else None
        return first if first and day and 0 <= (first.read_on - day).days <= SWAP_DAYS else None


def _swaps(chain: list, by_meter: dict[int, list]) -> dict[int, tuple[_Swap | None, _Swap | None]]:
    """Je Zähler einer Reihe (der aktuelle zuerst, wie aus _chains): der Wechsel, mit dem er kam, und der, mit dem
    er ging."""
    swaps = [_Swap(old, new, by_meter[old.id], by_meter[new.id]) for new, old in zip(chain, chain[1:], strict=False)]
    return {meter.id: (swaps[index] if index < len(swaps) else None, swaps[index - 1] if index else None)
            for index, meter in enumerate(chain)}


def _usage(meter, rows: list, start: date, end: date, tolerance: int, came: _Swap | None = None,
           went: _Swap | None = None) -> Usage | None:
    """Verbrauch eines Zählers von start bis end aus seinen Ablesungen (zeitlich geordnet). came, went: der
    Zählerwechsel, mit dem er kam bzw. ging (siehe _swaps). None: Der Zähler war im Zeitraum nicht in Betrieb.

    Lief der Zähler schon vor start, ist der Anfang die Ablesung um start; kam er im Zeitraum durch einen Wechsel,
    der Einbaustand; wurde er sonst im Zeitraum eingebaut, seine erste Ablesung darin. Für das Ende gilt dasselbe
    mit end, Ausbaustand und letzter Ablesung. Bei einem Wechsel ohne Datum kann ungewiss sein, welcher Zähler an
    einem der beiden Tage lief: Dann meldet der alte den fehlenden Stand am Ende, der neue den am Anfang."""
    after = end + timedelta(days=1)  # Stände gelten zum Beginn eines Tages: das Ende ist der Beginn des Folgetags
    if came is not None:
        at_start, at_end = came.side(start, tolerance), came.side(after, tolerance)
        if at_end != "new" and (at_end is not None or at_start is not None):
            return None
        head = "stand" if at_start == "new" else "open" if at_start is None else "swap"
    elif meter.installed_on and meter.installed_on > end:
        return None
    else:
        head = "first" if meter.installed_on is not None and meter.installed_on >= start else "stand"
    if went is not None:
        at_start, at_end = went.side(start, tolerance), went.side(after, tolerance)
        if at_start != "old":
            return None
        tail = "stand" if at_end == "old" else "open" if at_end is None else "swap"
    elif meter.removed_on and meter.removed_on < start:
        return None
    else:
        tail = "last" if meter.removed_on is not None and meter.removed_on <= end else "stand"
    if not rows and "swap" not in (head, tail):
        return Usage(None, hint="noch keine Ablesung")
    inside = [row for row in rows if start <= row.read_on <= end]
    missing, swaps, gaps = [], [], []
    if head == "swap":
        begin = came.initial()
    elif head == "open":
        begin = None
    else:
        begin = (inside[0] if inside else None) if head == "first" else _nearest(rows, start, tolerance)
    if tail == "swap":
        last = went.final()
    elif tail == "open":
        last = None
    else:
        last = (inside[-1] if inside else None) if tail == "last" else _nearest(rows, after, tolerance)
    before = start - timedelta(days=1)
    if begin is None and head == "swap":
        swaps.append(f"{came.text or f'Zählerwechsel am {fmt.day(came.since)}'}, {NOTE_IN} fehlt")
        gaps.append(f"{NOTE_IN} fehlt")
    elif begin is None and head == "open":
        swaps.append(f"{came.text}, kein Stand um den {fmt.day(before)}")
        gaps.append("Wechsel ohne Datum")
    elif begin is None:
        missing.append(f"ab dem Einbau am {fmt.day(meter.installed_on)}" if head == "first"
                       else f"um den {fmt.day(before)}")
    if last is None and tail == "swap":
        swaps.append(f"{went.text or f'Zählerwechsel am {fmt.day(went.out)}'}, {NOTE_OUT} fehlt")
        gaps.append(f"{NOTE_OUT} fehlt")
    elif last is None and tail == "open":
        swaps.append(f"{went.text}, kein Stand um den {fmt.day(end)}")
        gaps.append("Wechsel ohne Datum")
    elif last is None:
        missing.append(f"bis zum Ausbau am {fmt.day(meter.removed_on)}" if tail == "last" else f"um den {fmt.day(end)}")
    if missing or swaps:
        parts = (["kein Stand " + " und ".join(missing)] if missing else []) + swaps
        return Usage(None, begin, last, "; ".join(parts), ", ".join(gaps))
    if begin.read_on is not None and last.read_on is not None and begin.read_on >= last.read_on:
        # der Stand des Wechsels ist zugleich der zum Anfang oder Ende des Zeitraums: nichts verbraucht
        if begin.read_on == last.read_on and {head, tail} == {"swap", "stand"}:
            return Usage(ZERO, begin, last)
        return Usage(None, begin, last, f"nur ein Stand im Zeitraum (vom {fmt.day(begin.read_on)})")
    if last.value < begin.value:
        at_end = f"am {fmt.day(last.read_on)}" if last.read_on else "beim Ausbau"
        at_start = f"am {fmt.day(begin.read_on)}" if begin.read_on else "beim Einbau"
        return Usage(None, begin, last, f"Stand {at_end} ({stand(last.value)}) kleiner als {at_start} "
                                        f"({stand(begin.value)}), Zählerwechsel?")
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

    Nach einem Zählerwechsel (replace, link) zählen alter und neuer Zähler zusammen: alter bis zum Ausbaustand,
    neuer ab dem Einbaustand (siehe _Swap.final und _Swap.initial). Fehlt einer davon, zählt die ganze Reihe nicht,
    und der Hinweis nennt ihn („…: Zählerwechsel am 14.05.2025, Ausbaustand fehlt“). Ein Wechsel ohne Datum fällt
    zwischen die letzte Ablesung des alten und die erste des neuen Zählers; nur ein Zeitraum, in den er fällt,
    braucht die beiden Stände („…: Zählerwechsel ohne Datum, Ausbaustand fehlt“) oder, wenn er mitten darin
    beginnt oder endet, einen Stand um diesen Tag („…: Zählerwechsel ohne Datum, kein Stand um den 30.06.2025“)."""
    rows = await listing(conn, house_id, kind=kind)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    result: dict[int | None, Decimal] = {}
    hints: list[str] = []
    for chain in _chains(rows):
        parts, problems = [], []
        swaps = _swaps(chain, by_meter)
        for meter in reversed(chain):  # der älteste zuerst
            usage = _usage(meter, by_meter[meter.id], start, end, tolerance_days, *swaps[meter.id])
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


def _rounded(value: Decimal, per_year: Decimal) -> Decimal:
    """Eine Schätzung ist nicht genauer als ihr Maß: ganze Einheiten ab zehn im Jahr, darunter eine oder zwei
    Stellen."""
    size = abs(per_year)
    return value.quantize(Decimal(1) if size >= 10 else Decimal("0.1") if size >= 1 else Decimal("0.01"), ROUND_HALF_UP)


def _years_between(start: date, end: date) -> Decimal:
    """Zeit in Jahren; von Jahrestag zu Jahrestag eine ganze Zahl."""
    if (start.month, start.day) == (end.month, end.day):
        return Decimal(end.year - start.year)
    return Decimal((end - start).days) / YEAR_DAYS


def _guesses(line: Line, running: dict, by_meter: dict[int, list], years: list[int]) -> dict[int, Guess]:
    """Schätzungen für die Jahre der Zeile ohne Stand zum Jahresende, dazu für das Jahr nach years.
    running: Jahr -> der Zähler der Reihe, der zum Jahresende lief.

    Zwischen zwei Ablesungen desselben Zählers steigt der Stand gleichmäßig: Der Stand zum Jahreswechsel liegt auf
    der Geraden zwischen der Ablesung davor und der danach. Nach der jüngsten Ablesung wird er fortgeschrieben, mit
    dem mittleren Verbrauch der letzten FORECAST_YEARS Jahre, für die sich einer ergibt, und höchstens FORECAST_DAYS
    weit; steht die jüngste Ablesung als Stand eines Jahresendes in der Zeile, zählt sie ab dem Jahreswechsel (Stand
    plus Mittel). Ein ausgebauter Zähler wird nicht fortgeschrieben.

    Der Verbrauch eines Jahres ist der Unterschied der Stände an seinen Enden, sobald einer davon geschätzt ist und
    beide vom selben Zähler stammen. Beim Fortschreiben über einen Zählerwechsel hinweg ist er das Mittel selbst.
    Ein Jahr, in dem ein Stand des Wechsels fehlt (gaps), bleibt ohne Verbrauch: Dort hilft keine Schätzung, der
    Stand ist nachzutragen."""
    meter = line.meter
    basis = [year for year in years if line.used[year] is not None][-FORECAST_YEARS:]
    rate = sum((line.used[year] for year in basis), ZERO) / len(basis) if basis else None
    forward = ""
    if rate is not None:
        span = f"{basis[0]}–{basis[-1]}" if basis[-1] - basis[0] == len(basis) - 1 else ", ".join(map(str, basis))
        amount = f"{stand(_rounded(rate, rate))} {meter.unit}".strip()
        forward = f"Ø {span}: {amount} im Jahr" if len(basis) > 1 else f"wie {span}: {amount}"
    last = line.last
    anchor = last if last is not None and last.meter_id == meter.id else None
    since = anchor.read_on if anchor else None
    for year in years:
        if anchor is not None and line.states[year] is not None and line.states[year].id == anchor.id:
            since = date(year + 1, 1, 1)
    # gerechnet wird mit ungerundeten Werten (raw), gerundet erst für die Anzeige: nach dem Maß des Jahres (scale)
    guesses: dict[int, Guess] = {}
    raw: dict[int, Decimal] = {}
    scale: dict[int, Decimal] = {}
    every = [*years, years[-1] + 1]
    for year in every:
        if line.states.get(year) is not None:
            continue
        day = date(year + 1, 1, 1)
        current = running.get(year, meter)
        rows = by_meter[current.id]
        before = next((row for row in reversed(rows) if row.read_on < day), None)
        behind = next((row for row in rows if row.read_on >= day), None)
        if before is not None and behind is not None:
            if behind.value >= before.value:
                slope = (behind.value - before.value) / (behind.read_on - before.read_on).days
                raw[year], scale[year] = before.value + slope * (day - before.read_on).days, slope * YEAR_DAYS
                guesses[year] = Guess(hint=f"zwischen den Ablesungen vom {fmt.day(before.read_on)} "
                                           f"und {fmt.day(behind.read_on)}")
            continue
        # fortschreiben: Nach dem Jahresende gibt es in der ganzen Reihe keine Ablesung mehr
        if (rate is None or last is None or last.read_on >= day or (day - last.read_on).days > FORECAST_DAYS
                or (meter.removed_on is not None and meter.removed_on < day)):
            continue
        guesses[year], scale[year] = Guess(hint=forward, ahead=True), rate
        if anchor is not None and current.id == meter.id:
            raw[year] = anchor.value + rate * _years_between(since, day)
    for year, value in raw.items():
        guesses[year].state = _rounded(value, scale[year])
    for year in every:
        if line.used.get(year) is not None or year in line.gaps:
            continue
        guess, ends = guesses.get(year), []
        for at in (year - 1, year):
            state = line.states.get(at)
            ends.append(state.value if state is not None else raw.get(at))
        same = running.get(year, meter).id == running.get(year - 1, meter).id
        if (year in raw or year - 1 in raw) and same and None not in ends and ends[1] >= ends[0]:
            if guess is None:  # der Stand des Jahres ist gemessen, der des Vorjahrs geschätzt
                guess = guesses[year] = Guess(hint=guesses[year - 1].hint, ahead=guesses[year - 1].ahead)
            guess.used = _rounded(ends[1] - ends[0], scale.get(year, scale.get(year - 1)))
        elif guess is not None and guess.ahead:
            guess.used = _rounded(rate, rate)
    return {year: guess for year, guess in guesses.items() if guess.state is not None or guess.used is not None}


async def overview(conn: AsyncConnection, house_id: int, years: list[int]) -> list[Line]:
    """Je Zähler des Hauses (Reihenfolge wie listing): der Stand zum Ende jedes Jahres, also die Ablesung, die dem
    Jahreswechsel am nächsten liegt (± 45 Tage), der Verbrauch im Jahr (wie consumption, im Regelfall die Differenz
    zum Vorjahr) und die jüngste Ablesung.

    Eine Reihe aus Vorgängern und Nachfolger (Zählerwechsel) ist eine Zeile, die des aktuellen Zählers: Der Stand
    zum Jahresende kommt von dem Zähler, der dann eingebaut war, der Verbrauch ist die Summe über die Reihe.

    Wo ein Stand fehlt, steht in guess eine Schätzung (siehe _guesses), auch für das Jahr nach years. Sie gilt nur
    der Übersicht: consumption und damit die Nebenkosten rechnen allein mit Ablesungen."""
    rows = await listing(conn, house_id)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    lines = []
    for chain in _chains(rows):
        line = Line(chain[0], {}, {}, next((by_meter[meter.id][-1] for meter in chain if by_meter[meter.id]), None),
                    chain[1:])
        swaps = _swaps(chain, by_meter)
        running = {}
        for year in years:
            closing, after = date(year, 12, 31), date(year + 1, 1, 1)
            # der jüngste Zähler, der zum Jahresende schon lief (der älteste hat keinen Wechsel, mit dem er kam)
            current = running[year] = next((meter for meter in chain if swaps[meter.id][0] is None
                                            or swaps[meter.id][0].side(after, TOLERANCE_DAYS) == "new"), chain[-1])
            line.states[year] = _nearest(by_meter[current.id], after, TOLERANCE_DAYS)
            parts = [usage for meter in reversed(chain)
                     if (usage := _usage(meter, by_meter[meter.id], date(year, 1, 1), closing, TOLERANCE_DAYS,
                                         *swaps[meter.id])) is not None]
            complete = bool(parts) and all(usage.value is not None for usage in parts)
            line.used[year] = sum((usage.value for usage in parts), ZERO) if complete else None
            if any(usage.gap for usage in parts):
                line.gaps[year] = ", ".join(usage.gap for usage in parts if usage.gap)
            if any(usage.hint for usage in parts):
                line.hints[year] = "; ".join(usage.hint for usage in parts if usage.hint)
        if years:
            line.guess = _guesses(line, running, by_meter, years)
        lines.append(line)
    return lines


# --- Import einer Tabelle „Zähler × Datum“ --------------------------------------------------------------------------
#
# Eine Zeile je Zähler, eine Spalte je Stichtag; vorn steht, welcher Zähler gemeint ist (Zählernummer, sonst Wohnung
# und Zähler). Die gedrehte Form (Datum in der ersten Spalte, Zähler als Spaltenköpfe) wird ebenso gelesen. Der Inhalt
# der Datei sind fremde Daten: Zellen werden gekürzt, in SQL gehen nur Parameter. import_read kommt ohne Datenbank
# aus; import_check ordnet zu und bewertet, import_save schreibt.
#
# Gelesen wird die erste Tabelle des Blatts: Eine Leerzeile nach der ersten Zeile mit Ständen oder eine neue Kopfzeile
# beendet sie, ebenso eine leere Spalte in der Kopfzeile nach den Stichtagen (Sheet.notes sagt, ab wo nicht gelesen
# wurde). Zeilen, die sich keinem Zähler zuordnen lassen, kann der Anwender in der Vorschau von Hand zuordnen; dazu
# steht die gelesene Tabelle als Text in der Vorschau (Sheet.dump) und kommt mit der Zuordnung zurück (import_load).
# Sie ist dann so fremd wie die Datei und wird genauso geprüft.
#
# Eine Zelle mit zwei Ständen („1002/neu 38“) gehört zu einem Zählerwechsel: Ausbaustand des alten Zählers und Stand
# des neuen am Stichtag (Cell.final, _Pair). Der Wechsel muss angelegt sein; übernommen wird beides oder nichts.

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
    # Zelle mit zwei Ständen („1002/neu 38“): der Ausbaustand des alten Zählers; value ist der Stand des neuen
    final: Decimal | None = None

    @property
    def shown(self) -> str:
        """Der Stand, wie er gelesen wurde, zwei Stände als „1.002 · neu 38“; unlesbar: der Text der Datei."""
        if self.value is None:
            return _cell_text(self.raw)
        return f"{stand(self.final)} · neu {stand(self.value)}" if self.final is not None else stand(self.value)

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
    manual: bool = False  # in der Vorschau von Hand zugeordnet

    @property
    def text(self) -> str:
        """Die Angaben zum Zähler, wie sie in der Datei stehen."""
        return " · ".join(part for part in (self.number, self.unit, self.label, *self.other) if part)


@dataclass
class Sheet:
    days: list  # Stichtage, zeitlich geordnet
    rows: list  # ImportRow
    turned: bool = False  # gedrehte Form: Zähler stehen in Spalten
    rest: int | None = None  # ab dieser Zeile (gedreht: Spalte) nicht gelesen: Dort beginnt eine weitere Tabelle
    rest_across: int | None = None  # dasselbe quer dazu: ab dieser Spalte (gedreht: Zeile)

    @property
    def notes(self) -> list[str]:
        """Vermerke für die Vorschau: ab wo nicht gelesen wurde."""
        down, across = ("Spalte", "Zeile") if self.turned else ("Zeile", "Spalte")
        return [f"Ab {word} {number} nicht gelesen (nur die erste Tabelle)."
                for word, number in ((down, self.rest), (across, self.rest_across)) if number]

    def dump(self) -> str:
        """Die gelesene Tabelle als Text (JSON) für ein verstecktes Feld der Vorschau; import_load liest sie wieder.
        Je Zeile die Angaben zum Zähler und ihre Stände als [Platz des Stichtags, Stand]: ein lesbarer Stand als
        Zahl in einem Text, ein unlesbarer als Liste mit seinem Text, zwei Stände als Liste aus beiden."""
        place = {day: index for index, day in enumerate(self.days)}

        def kept(cell: Cell):
            if cell.value is None:
                return [_cell_text(cell.raw)[:100]]
            return f"{cell.value:f}" if cell.final is None else [f"{cell.final:f}", f"{cell.value:f}"]

        rows = [[row.line, row.number, row.unit, row.label, row.other,
                 [[place[day], kept(cell)] for day, cell in row.cells.items()]] for row in self.rows]
        return json.dumps({"d": [day.isoformat() for day in self.days], "t": self.turned,
                           "x": [self.rest, self.rest_across], "r": rows}, ensure_ascii=False, separators=(",", ":"))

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


# Zwei Stände in einer Zelle, erst der alte Zähler: „1002/neu 38“, „1002 / 38“, „alt 1002 neu 38“, „1002 → 38“
_SIDE = r"(?:er)?(?:\s+(?:z(?:ä|ae)hler|stand))?\s*[:=]?"
_TWO = re.compile(rf"(?:alt{_SIDE}\s*)?(.+?)\s*(?:(?:/|→|[-=]>)\s*(?:neu{_SIDE})?|[,;]?\s*\bneu{_SIDE})\s*(.+)",
                  re.IGNORECASE)


def _halves(raw: str) -> list[str]:
    """Die beiden Teile einer Zelle mit zwei Ständen, sonst die Zelle selbst."""
    found = _TWO.fullmatch(raw.strip())
    return [found[1], found[2]] if found else [raw]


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
        filled = 0
        for number, row in enumerate(page.iter_rows(values_only=True), start=1):
            cells = [cell(value) for value in row[:IMPORT_MAX_LINES + 1]]
            while cells and cells[-1] == "":
                cells.pop()
            if cells or (table and table[-1][1]):  # je Lücke bleibt eine Leerzeile: Nach ihr endet die Tabelle
                table.append((number, cells))
            filled += bool(cells)
            if filled > IMPORT_MAX_LINES or number > 50 * IMPORT_MAX_LINES:  # der Rest wäre ohnehin zu viel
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
        table = _squeeze(table)
        filled = [cells for _, cells in table if cells]
        if len(filled) > IMPORT_MAX_LINES or any(len(cells) > IMPORT_MAX_LINES for cells in filled):
            raise Unreadable(f"Die Tabelle hat mehr als {fmt.number(IMPORT_MAX_LINES)} Zeilen oder Spalten.")
        # leere Spalten vor der Tabelle zählen nicht
        indent = min((next(index for index, cell in enumerate(cells) if cell != "") for cells in filled), default=0)
        table = [(line, cells[indent:]) for line, cells in table]
        # Stehen die Stichtage in einer Kopfzeile oder (gedreht) in der ersten Spalte? Ausgeschriebene Daten
        # zählen mehr als Jahreszahlen: So sehen auch Zählernummern aus.
        header = _header(table)
        across = _score(table[header][1]) if header is not None else (0, 0)
        columns = [(index, list(column)) for index, column in
                   enumerate(zip_longest(*(cells for _, cells in table), fillvalue=""), start=indent + 1)]
        down = _score(columns[0][1]) if columns else (0, 0)
        for turned in ((False, True) if across >= down else (True, False)):
            try:  # numbers: die Nummer in der Datei zu jeder Zelle einer Zeile (gedreht: die Zeile, sonst die Spalte)
                if turned:
                    return _grid(columns, True, [line for line, _ in table])
                return _grid(table, False, range(indent + 1, indent + IMPORT_MAX_LINES + 2))
            except _NoTable:
                continue
    raise Unreadable(
        "In der Datei ist keine Tabelle mit Stichtagen: eine Zeile je Zähler, eine Spalte je Datum (siehe Muster).")


def _squeeze(table: list[tuple[int, list]]) -> list[tuple[int, list]]:
    """Leerzeilen: vor der ersten und nach der letzten gefüllten Zeile keine, dazwischen je Lücke eine."""
    result: list[tuple[int, list]] = []
    for line, cells in table:
        if any(cell != "" for cell in cells):
            result.append((line, cells))
        elif result and result[-1][1]:
            result.append((line, []))
    if result and not result[-1][1]:
        result.pop()
    return result


def _again(cells: list, dated: dict[date, int]) -> bool:
    """Beginnt mit dieser Zeile eine weitere Tabelle? Sie wiederholt die Stichtage der Kopfzeile oder nennt selbst
    mindestens zwei ausgeschriebene Daten."""
    same = sum(1 for day, index in dated.items()
               if index < len(cells) and (found := _as_day(cells[index])) is not None and found[0] == day)
    return (len(dated) >= 2 and same == len(dated)) or _score(cells)[0] >= 2


def _grid(lines: list[tuple[int, list]], turned: bool, numbers) -> Sheet:
    """Tabelle mit den Zählern in Zeilen lesen; die gedrehte Form kommt schon gedreht hier an. Gelesen wird die
    erste Tabelle: bis zu einer Leerzeile nach der ersten Zeile mit Ständen oder einer neuen Kopfzeile, und in der
    Kopfzeile bis zu einer leeren Zelle nach den Stichtagen. numbers: siehe import_read."""
    header = _header(lines[:1] if turned else lines)
    if header is None:
        raise _NoTable("keine Kopfzeile mit Stichtagen")
    heads = lines[header][1]
    dated: dict[date, int] = {}
    rest = rest_across = None
    for index, cell in enumerate(heads):
        if dated and cell == "":
            later = next((other for other in range(index + 1, len(heads)) if heads[other] != ""), None)
            rest_across = numbers[later] if later is not None else None
            break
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
    rows, filled, gap = [], 0, False
    for line, cells in lines[header + 1:]:
        if not any(cell != "" for cell in cells):
            gap = bool(rows)
            continue
        if rows and (gap or _again(cells, dated)):
            rest = line
            break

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
    english = _english([part for cell in cells if isinstance(cell.raw, str) for part in _halves(cell.raw)])
    for cell in cells:
        if isinstance(cell.raw, Decimal):
            cell.value = cell.raw
            continue
        try:
            parts = [_number(part, english) for part in _halves(cell.raw)] if isinstance(cell.raw, str) else []
        except ValueError:
            parts = []
        if not parts:
            cell.reject("nicht lesbar")
        elif len(parts) == 2:
            cell.final, cell.value = parts
        else:
            cell.value = parts[0]
    return Sheet(sorted(dated), rows, turned, rest, rest_across)


def import_load(raw: str) -> Sheet:
    """Die Tabelle einer Vorschau (Sheet.dump) wieder lesen. Der Text kam über den Browser zurück und ist so fremd
    wie eine Datei: Alles wird geprüft und gekürzt, die Grenzen sind dieselben."""
    stale = Unreadable("Die Vorschau lässt sich nicht mehr lesen. Bitte die Datei noch einmal wählen.")
    if len(raw) > importer.MAX_BYTES:
        raise stale
    try:
        data = json.loads(raw)
        days = [date.fromisoformat(day) for day in data["d"]]
        rest, rest_across = (number if isinstance(number, int) and not isinstance(number, bool) else None
                             for number in data["x"])
        if not days or len(days) > IMPORT_MAX_LINES or len(set(days)) != len(days) or len(data["r"]) > IMPORT_MAX_LINES:
            raise stale
        rows, filled = [], 0
        for line, number, unit, label, other, values in data["r"]:
            if len(values) > len(days) or len(other) > 20 or not isinstance(line, int):
                raise stale
            row = ImportRow(line, importer.clean(number, 100), importer.clean(unit, 100),
                            importer.clean(label, 100), [importer.clean(part, 100) for part in other])
            for place, value in values:
                day = days[place] if isinstance(place, int) and place >= 0 else None
                if day is None or day in row.cells:
                    raise stale
                both = value if isinstance(value, list) and len(value) == 2 else [value]
                if all(isinstance(part, str) and re.fullmatch(r"-?\d{1,20}(\.\d{1,20})?", part) for part in both):
                    row.cells[day] = Cell(day, Decimal(both[-1]), Decimal(both[-1]),
                                          final=Decimal(both[0]) if len(both) == 2 else None)
                else:
                    row.cells[day] = Cell(day, importer.clean(value[0], 100))
                    row.cells[day].reject("nicht lesbar")
            if row.cells:
                rows.append(row)
                filled += len(row.cells)
        if not rows or filled > IMPORT_MAX_CELLS:
            raise stale
        return Sheet(sorted(days), rows, data["t"] is True, rest, rest_across)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, InvalidOperation):
        raise stale from None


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


# Wörter, an denen eine Zeile ohne Zählernummer die Art nennt („Kaltwasser OG“, „WW Küche“); kurze gelten nur als
# ganzes Wort, die anderen auch am Anfang oder Ende eines Worts („Kaltwasserzähler“, „Allgemeinstrom“)
_KIND_WORDS = {
    "wasser_kalt": ("kaltwasser", "kw"), "wasser_warm": ("warmwasser", "ww"),
    "waerme": ("waermemenge", "waerme", "wmz"), "heizkosten": ("heizkostenverteiler", "hkv"), "gas": ("gas",),
    "strom": ("strom",), "einspeisung": ("einspeisung", "erzeugung", "pv"), "heizoel": ("heizoel", "oel"),
}
_FILL = frozenset({"zaehler", "zaehlerstand", "wohnung", "whg", "lage", "nr"})  # sagen nichts über die Lage
# als Lage meinen sie den Zähler des Hauses („Kaltwasser Gesamt“)
# „Summe“ gehört nicht dazu: Eine Summenzeile unter den Wohnungszählern ist kein Stand des Hauptzählers
_HOUSE_WORDS = frozenset({"gesamt", "gesamtzaehler", "haupt", "hauptzaehler", "hz", "hauptwasserzaehler",
                          "hauptwasseruhr"})


def _words(value: str) -> tuple[set[str], list[str]]:
    """Die Arten, die ein Text nennt, und seine übrigen Wörter: klein, ohne Umlaute, Buchstaben und Ziffern
    getrennt, Zahlen ohne führende Nullen („Kaltwasser WE03 links“ -> wasser_kalt und we, 3, links)."""
    tokens = [token.lstrip("0") or "0" if token.isdigit() else token
              for token in re.findall(r"[a-z]+|\d+", match.words(value))]
    kinds, rest = set(), []
    for token in tokens:
        named = False
        for kind, words in _KIND_WORDS.items():
            for word in words:
                if token == word or (len(word) >= 5 and token in (f"{word}zaehler", f"{word}uhr")):
                    kinds.add(kind)
                    named = True
                elif len(word) >= 5 and (token.startswith(word) or token.endswith(word)):
                    kinds.add(kind)  # „Allgemeinstrom“: nennt die Art und bleibt als Name stehen
        if not named and token not in _FILL:
            rest.append(token)
    if "wasser" in rest and ("kalt" in rest or "warm" in rest):  # „Wasser kalt“
        kinds |= {kind for kind, word in (("wasser_kalt", "kalt"), ("wasser_warm", "warm")) if word in rest}
        rest = [token for token in rest if token not in ("wasser", "kalt", "warm")]
    return kinds, rest


def _by_place(value: str, known: list) -> list:
    """Zähler nach Art und Lage, für Bezeichnungen wie „Kaltwasser OG“ oder „Strom EG links“: Die Art steht im Text
    (Bezeichnung der Art, übliche Abkürzung oder im Namen des Zählers), die Lage ist die Wohnung, deren Lage
    („OG“, „EG links“) oder der Name des Zählers; bei Zählern des Hauses „Haus“ oder dessen Name. Passt die Lage
    bei einem Zähler genau, zählen nur solche; sonst alle, zu denen jedes Wort passt; sonst die Zähler des Hauses,
    wenn die Lage sie meint („Gesamt“, siehe _of_house)."""
    kinds, rest = _words(value)
    pool = [meter for meter in known if not kinds or meter.kind in kinds]
    if not rest:
        return pool if kinds else []
    exact, loose = [], []
    for meter in pool:
        label = _words(meter.label)[1]
        if meter.unit_id is None:
            places = [["haus"], _words(meter.house_name)[1], ["allgemein"]]
        else:
            places = [_words(meter.unit_label or "")[1], _words(meter.unit_position or "")[1]]
        names = [place + label for place in places] + [label + place for place in places] + [*places, label]
        if meter.unit_id is not None:
            names.append(places[0] + places[1])
        if any(name == rest for name in names if name):
            exact.append(meter)
        elif set(rest) <= {token for place in (*places, label) for token in place}:
            loose.append(meter)
    return exact or loose or _of_house(rest, pool)


def _of_house(rest: list[str], pool: list) -> list:
    """Die Zähler des Hauses (ohne Wohnung) aus pool, wenn die Lage sie meint: „Gesamt“, „Hauptzähler“, „HZ“
    (_HOUSE_WORDS); daneben darf nur das Haus stehen („Gesamt Haus“) und „Wasser“. Trägt ein Zähler selbst
    so ein Wort im Namen („Hauptzähler“ neben „Gartenwasser“), zählen nur solche."""
    if not any(token in _HOUSE_WORDS for token in rest):
        return []
    other = [token for token in rest if token not in _HOUSE_WORDS and token != "wasser"]
    found = [meter for meter in pool if meter.unit_id is None
             and (not other or other in (["haus"], _words(meter.house_name)[1], ["allgemein"]))]
    if any(token.startswith("hauptwasser") for token in rest):
        found = [meter for meter in found if meter.kind == "wasser_kalt"]
    elif "wasser" in rest:
        found = [meter for meter in found if meter.kind in ("wasser_kalt", "wasser_warm")]
    return [meter for meter in found if _HOUSE_WORDS & set(_words(meter.label)[1])] or found


def _match(row: ImportRow, known: list, chain_of: dict[int, int]) -> tuple[list, str]:
    """Die Zähler, die eine Zeile meint, und sonst der Grund. Die Zählernummer entscheidet; ohne Nummer Wohnung und
    Zähler, sonst Art und Lage (_by_place), wenn das eindeutig ist. Mehrere Zähler sind es nur als Reihe über einen
    Zählerwechsel (der aktuelle zuerst)."""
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
        found = _by_place(" ".join(part for part in (row.unit, row.label, *row.other) if part), known)
    if not found:
        return [], "kein Zähler mit diesen Angaben" if row.text else "ohne Angabe zum Zähler"
    if len({chain_of[meter.id] for meter in found}) > 1:
        return [], f"nicht eindeutig: {len(found)} Zähler passen"
    return sorted(found, key=lambda meter: (meter.installed_on or date.min, meter.id), reverse=True), ""


def _spans(chains: list[list], by_meter: dict[int, list]) -> tuple[dict[int, tuple], set[int]]:
    """Je Zähler, von wann bis wann er lief (None: offen). Nach einem Wechsel ohne eigenes Datum gilt das des
    anderen Zählers der Reihe; ohne jedes Datum läuft der alte bis zu seiner letzten Ablesung und der neue ab seiner
    ersten (ohne eine: ab der letzten des alten). Zweiter Wert: die Zähler mit einem Wechsel ohne Datum."""
    spans, undated = {}, set()
    for chain in chains:
        swaps = _swaps(chain, by_meter)
        for meter in chain:
            came, went = swaps[meter.id]
            since, until = meter.installed_on, meter.removed_on
            if came is not None and since is None:
                since = came.since or next((rows[edge].read_on for rows, edge in ((came.new_rows, 0), (came.old_rows, -1))
                                            if rows), None)
            if went is not None and until is None:
                until = went.out or (went.old_rows[-1].read_on if went.old_rows else None)
            spans[meter.id] = (since, until)
            undated.update(meter.id for swap in (came, went) if swap is not None and swap.out is None)
    return spans, undated


def _spread(found: list, cells: list[Cell], spans: dict[int, tuple], undated: set[int]) -> None:
    """Zeile ohne Zählernummer, die zu einer Reihe über einen Zählerwechsel gehört: Jeder Stand geht an den Zähler,
    der am Stichtag eingebaut war (spans, siehe _spans). Am Tag des Wechsels sind es zwei; dann entscheiden die
    übrigen Stände der Zeile. Bei einem Wechsel ohne Datum bleibt offen, wem ein Stand zwischen der letzten Ablesung
    des alten und der ersten des neuen Zählers gehört."""
    fits = {cell.day: [meter for meter in found if (spans[meter.id][0] is None or spans[meter.id][0] <= cell.day)
                       and (spans[meter.id][1] is None or cell.day <= spans[meter.id][1])] for cell in cells}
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
            cell.meter = next((meter for meter in found if spans[meter.id][0] is None
                               or spans[meter.id][0] <= cell.day), found[-1])
            if cell.meter.id in undated:
                cell.reject("Zählerwechsel ohne Datum: bitte mit Zählernummer")


@dataclass
class _Entry:
    """Ein Tag in der Reihe eines Zählers."""

    day: date
    value: Decimal
    cell: Cell | None  # Stand aus der Datei; None: erfasste Ablesung
    fixed: bool  # steht fest: erfasst, oder ersetzt eine Ablesung mit Notiz


_NO_SWAP = "zwei Stände: erst den Zählerwechsel anlegen"


@dataclass
class _Pair:
    """Zelle mit zwei Ständen: der Ausbaustand des alten Zählers (cell.final) und der Stand des neuen am Stichtag
    (cell.value, Zähler cell.meter). Beide zählen nur zusammen."""

    cell: Cell
    swap: _Swap  # der Wechsel, mit dem der neue Zähler kam
    out: Cell | None = None  # Wechsel mit Datum: der Ausbaustand als Stand des alten Zählers am Tag des Ausbaus
    known: bool = False  # der Ausbaustand ist schon genau so erfasst
    own: str = ""  # Stand der Zelle für sich, ohne den Ausbaustand
    done: bool = False  # abgelehnt


def _assess(by_meter: dict[int, list[Cell]], existing: dict[int, list],
            came: dict[int, _Swap] | None = None) -> list[_Pair]:
    """Setzt den Stand jeder Zelle: neu, geändert, unverändert oder abgelehnt mit Grund. Geprüft wird wie bei einer
    einzelnen Ablesung (_plausible, dann gegen die Nachbarn), aber über die ganze Reihe des Zählers: die erfassten
    Ablesungen und alle Stände der Datei zusammen. Passen Stände der Datei nicht zueinander, fallen so wenige wie
    möglich weg (ein Ausreißer, nicht alle Stände nach ihm).

    Zellen mit zwei Ständen (Cell.final) stehen beim neuen Zähler; came nennt je Zähler den Wechsel, mit dem er kam.
    Ihr Ausbaustand wird mitgeprüft, bei einem Wechsel mit Datum als Stand des alten Zählers am Tag des Ausbaus. Passt
    einer der beiden Stände nicht, ist die Zelle abgelehnt. Gibt diese Zellen zurück, soweit ein Wechsel zu ihnen
    passt (by_meter enthält danach nur noch, was in die Reihen einging)."""
    pairs = _pairs(by_meter, existing, came or {})
    todo = set(by_meter)
    while todo:
        for meter_id in todo:
            _series(by_meter[meter_id], existing.get(meter_id, []))
        todo = _settle(pairs, by_meter, existing)
    for pair in pairs:
        if not pair.done:
            pair.own = pair.cell.state
            if pair.own == "gleich" and not pair.known:
                pair.cell.state = "neu"  # der Stand ist erfasst, der Ausbaustand kommt dazu
    return pairs


def _stated(swap: _Swap) -> Decimal | None:
    """Der erfasste Ausbaustand eines Wechsels, an dem der Import nichts ändert: die Ablesung des alten Zählers vom
    Tag des Ausbaus, sonst der Stand ohne Datum."""
    exact = next((row for row in swap.old_rows if row.read_on == swap.out), None)
    return exact.value if exact is not None else swap.new.swap_final


def _pairs(by_meter: dict[int, list[Cell]], existing: dict[int, list], came: dict[int, _Swap]) -> list[_Pair]:
    """Die Zellen mit zwei Ständen. Zu jeder gehört der Wechsel, mit dem ihr Zähler kam, und er liegt zwischen dem
    vorigen Stand und ihrem Stichtag: Der neue Zähler hat davor (mit Datum: nach dem Einbau) noch keinen Stand,
    weder erfasst noch in der Datei. Ein schon erfasster Ausbaustand bleibt. Was nicht passt, ist abgelehnt und
    fällt aus by_meter; bei einem Wechsel mit Datum kommt der Ausbaustand als Stand des alten Zählers dazu."""
    pairs = []
    days = {meter_id: [cell.day for cell in cells] for meter_id, cells in by_meter.items()}
    for cell in [cell for cells in by_meter.values() for cell in cells if cell.final is not None]:
        swap, error = came.get(cell.meter.id), ""
        if swap is None or (swap.out is not None and cell.day < swap.since):
            error = _NO_SWAP
        else:
            earlier = [day for day in (*(row.read_on for row in swap.new_rows), *days[cell.meter.id])
                       if day < cell.day and (swap.out is None or day > swap.since)]
            stated = _stated(swap)
            try:
                cell.final = _value(cell.final)
            except Invalid as exc:
                error = f"{NOTE_OUT}: {str(exc).rstrip('.')}"
            if error:
                pass
            elif earlier:
                error = f"zwei Stände: kein Zählerwechsel seit dem Stand vom {fmt.day(max(earlier))}"
            elif stated is not None and stated != cell.final:
                error = f"anderer {NOTE_OUT} erfasst ({stand(stated)})"
            elif stated is None and swap.out is not None and any(
                    other.day == swap.out for other in by_meter.get(swap.old.id, [])):
                error = f"{NOTE_OUT}: Der {fmt.day(swap.out)} steht schon in der Datei"
        if error:
            cell.reject(error)
            _drop(by_meter, cell)
            continue
        pair = _Pair(cell, swap, known=stated is not None)
        if stated is None and swap.out is not None:
            pair.out = Cell(swap.out, cell.raw, value=cell.final, meter=swap.old)
            by_meter.setdefault(swap.old.id, []).append(pair.out)
        pairs.append(pair)
    return pairs


def _drop(by_meter: dict[int, list[Cell]], cell: Cell) -> None:
    by_meter[cell.meter.id] = [other for other in by_meter[cell.meter.id] if other is not cell]


def _settle(pairs: list[_Pair], by_meter: dict[int, list[Cell]], existing: dict[int, list]) -> set[int]:
    """Nach dem Bewerten der Reihen: Bei einer Zelle mit zwei Ständen zählt keiner ohne den anderen. Gibt die Zähler
    zurück, deren Reihe damit einen Stand verliert, auf den sich andere gestützt haben können: Sie werden noch
    einmal bewertet."""
    todo = set()
    for pair in pairs:
        cell, old = pair.cell, pair.swap.old
        if pair.done:
            continue
        error = ""
        if cell.state == "abgelehnt":  # bleibt es, auch wenn seine Reihe noch einmal bewertet wird
            pair.done = True
            _drop(by_meter, cell)
            if pair.out is not None and pair.out.state != "abgelehnt":
                todo.add(old.id)
        elif pair.out is not None:
            error = f"{NOTE_OUT}: {pair.out.error}" if pair.out.state == "abgelehnt" else ""
        elif not pair.known:  # ohne Datum: nicht kleiner als der letzte Stand des alten Zählers
            stands = {row.read_on: row.value for row in existing.get(old.id, [])}
            stands.update({other.day: other.value for other in by_meter.get(old.id, []) if other.state != "abgelehnt"})
            last = max(stands, default=None)
            if last is not None and cell.final < stands[last]:
                error = (f"{NOTE_OUT} kleiner als der letzte Stand des Vorgängers ({stand(stands[last])} am "
                         f"{fmt.day(last)})")
        if error:
            pair.done = True
            cell.reject(error)
            _drop(by_meter, cell)
            todo.add(cell.meter.id)
        if pair.done and pair.out is not None:
            _drop(by_meter, pair.out)
    return todo


def _series(cells: list[Cell], rows: list) -> None:
    """Bewertet die Stände der Datei für einen Zähler; rows: seine erfassten Ablesungen."""
    old = {row.read_on: row for row in rows}
    fresh: dict[date, Cell] = {}
    for cell in cells:
        cell.state = cell.error = ""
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


def _came(known: list, by_meter: dict[int, list]) -> dict[int, _Swap]:
    """Je Zähler mit Vorgänger der Wechsel, mit dem er kam."""
    by_id = {meter.id: meter for meter in known}
    return {meter.id: _Swap(by_id[meter.replaces_id], meter, by_meter[meter.replaces_id], by_meter[meter.id])
            for meter in known if meter.replaces_id in by_id and meter.replaces_id in by_meter and meter.id in by_meter}


def _pinned(found: list, cells: list[Cell], spans: dict[int, tuple], came: dict[int, _Swap]) -> dict[int, tuple]:
    """Zeile mit Zellen aus zwei Ständen: Jede geht an den neuen Zähler des jüngsten Wechsels der Reihe (found, der
    aktuelle zuerst), der an ihrem Stichtag schon gewesen sein kann; ohne einen solchen ist sie abgelehnt. Bei einem
    Wechsel ohne Datum sagt die Zelle, wann er war: zwischen dem vorigen Stand und ihrem Stichtag. Gibt spans mit
    diesen Zeiten zurück (für _spread)."""
    spans = dict(spans)
    for cell in cells:
        if cell.final is None or cell.state:
            continue
        swap = next((swap for meter in found if (swap := came.get(meter.id)) is not None and (
            swap.since <= cell.day if swap.out is not None
            else not swap.old_rows or swap.old_rows[-1].read_on < cell.day)), None)
        if swap is None:
            cell.meter = found[0]
            cell.reject(_NO_SWAP)
            continue
        cell.meter = swap.new
        if swap.out is None and not any(row.read_on < cell.day for row in swap.new_rows):
            spans[swap.old.id] = (spans[swap.old.id][0], cell.day - timedelta(days=1))
            spans[swap.new.id] = (cell.day, spans[swap.new.id][1])
    return spans


async def import_choices(conn: AsyncConnection, house_id: int) -> list[tuple[int, str]]:
    """Auswahl für die Zuordnung von Hand: je Zähler des Hauses (nach einem Wechsel je Reihe) die Nummer des
    aktuellen Zählers und ein Text wie „WE 1 · Kaltwasser Küche · Nr. 2001, vorher Nr. 1002“."""
    choices = []
    for chain in _chains(await listing(conn, house_id)):
        numbers = [f"Nr. {meter.number}" for meter in chain if meter.number]
        choices.append((chain[0].id, " · ".join(part for part in (name(chain[0]), ", vorher ".join(numbers)) if part)))
    return choices


async def import_check(conn: AsyncConnection, house_id: int, grid: Sheet, chosen: dict[int, int] | None = None) -> None:
    """Vorschau: ordnet die Zeilen den Zählern des Hauses zu und bewertet jeden Stand. Geschrieben wird nichts.
    chosen: Zeile der Datei -> Zähler, von Hand zugeordnet (siehe import_choices); das geht vor. Gemeint ist die
    Reihe des Zählers: Über einen Zählerwechsel hinweg geht jeder Stand an den Zähler, der am Stichtag lief.

    Eine Zelle mit zwei Ständen („1002/neu 38“) braucht einen angelegten Wechsel in der Reihe, der zwischen dem
    vorigen Stand und ihrem Stichtag liegt (siehe _pinned, _pairs); sonst ist sie abgelehnt."""
    known = await listing(conn, house_id)
    chains = _chains(known)
    chain_of = {meter.id: index for index, chain in enumerate(chains) for meter in chain}
    existing = await _by_meter(conn, [meter.id for meter in known])
    spans, undated = _spans(chains, existing)
    came = _came(known, existing)
    where = "Spalte" if grid.turned else "Zeile"
    taken: dict[tuple[int, date], int] = {}
    by_meter: dict[int, list[Cell]] = {}
    for row in grid.rows:
        picked = chain_of.get((chosen or {}).get(row.line))
        if picked is not None:
            found, row.error, row.manual = chains[picked], "", True
        else:
            found, row.error = _match(row, known, chain_of)
        if not found:
            continue
        row.meter = found[0]
        cells = list(row.cells.values())
        own = spans
        if any(cell.final is not None and not cell.state for cell in cells):
            # zwei Stände in einer Zelle: Die Zeile reicht über einen Zählerwechsel, auch wenn sie nur eine Nummer nennt
            found = chains[chain_of[found[0].id]]
            row.meter, own = found[0], _pinned(found, cells, spans, came)
        if len(found) > 1:
            _spread(found, [cell for cell in cells if not cell.state and cell.final is None], own, undated)
        for cell in cells:
            cell.meter = cell.meter or found[0]
            if cell.state:
                continue
            if (cell.meter.id, cell.day) in taken:
                cell.reject(f"steht schon in {where} {taken[cell.meter.id, cell.day]}")
                continue
            taken[cell.meter.id, cell.day] = row.line
            by_meter.setdefault(cell.meter.id, []).append(cell)
    _assess(by_meter, existing, came)


async def import_save(conn: AsyncConnection, house_id: int, values: dict[tuple[int, date], Decimal],
                      user_id: int | None = None, finals: dict[tuple[int, date], Decimal] | None = None) -> dict[str, int]:
    """Übernahme: (Zähler, Stichtag) -> Stand. Geprüft wird noch einmal gegen den jetzigen Bestand; geschrieben
    werden die neuen und geänderten Stände, abgelehnte bleiben weg. Gibt je Stand (IMPORT_STATES) die Zahl zurück.
    Eine Ablesung, die schon eine Notiz hat, behält sie; sonst steht dort „Import“.

    finals: zu Zellen mit zwei Ständen der Ausbaustand des Vorgängers, unter dem Schlüssel des Stands des neuen
    Zählers. Er wird mit diesem zusammen übernommen (eine Zelle, ein Stand in der Zählung) oder gar nicht: bei einem
    Wechsel mit Datum als Ablesung des alten Zählers am Tag des Ausbaus (Notiz „Ausbaustand“, wie replace), ohne
    Datum als swap_final des neuen Zählers. Ein schon erfasster Ausbaustand wird nicht geändert."""
    known = {row.id: row for row in await listing(conn, house_id)}
    finals = finals or {}
    if any(meter_id not in known for meter_id, _ in values):
        raise Invalid("Ein Zähler gehört nicht zu diesem Haus.")
    if any(key not in values for key in finals):
        raise Invalid("Zu einem Ausbaustand fehlt der Stand des neuen Zählers.")
    if len(values) > IMPORT_MAX_CELLS:
        raise Invalid(f"Mehr als {fmt.number(IMPORT_MAX_CELLS)} Stände auf einmal gehen nicht.")
    cells = [Cell(day, value, value=value, meter=known[meter_id], final=finals.get((meter_id, day)))
             for (meter_id, day), value in values.items()]
    by_meter: dict[int, list[Cell]] = {}
    for cell in cells:
        by_meter.setdefault(cell.meter.id, []).append(cell)
    before = {known[meter_id].replaces_id for meter_id, _ in finals} & known.keys()
    existing = await _by_meter(conn, [*by_meter, *(before - by_meter.keys())])
    pairs = _assess(by_meter, existing, _came(list(known.values()), existing))
    notes = {meter_id: {row.read_on: row.note for row in rows} for meter_id, rows in existing.items()}
    own = {id(pair.cell): pair.own for pair in pairs if not pair.done}
    counts = dict.fromkeys(IMPORT_STATES, 0)
    for cell in cells:
        counts[cell.state] += 1
        if own.get(id(cell), cell.state) in ("neu", "geaendert"):
            await _write(conn, cell.meter.id, cell.day, cell.value, notes[cell.meter.id].get(cell.day) or IMPORT_NOTE,
                         user_id, None)
    for pair in pairs:
        if pair.done or pair.known:
            continue
        if pair.out is not None:
            await _write(conn, pair.swap.old.id, pair.out.day, pair.out.value, NOTE_OUT, user_id, None)
        else:
            await conn.execute(text("UPDATE meters SET swap_final = :final WHERE id = :id"),
                               {"final": pair.cell.final, "id": pair.cell.meter.id})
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
