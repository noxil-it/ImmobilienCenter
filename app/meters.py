"""Zähler und Ablesungen: Stände erfassen, Verbrauch eines Zeitraums, Übersicht der Stände je Haus.

Ein Zähler gehört zu einem Haus und, mit unit_id, zu einer Wohnung (ohne: Zähler des Hauses, zum Beispiel der
Hauptwasserzähler). Je Zähler und Tag gibt es eine Ablesung. Der Verbrauch eines Zeitraums ist der Stand am Ende
minus der Stand am Anfang; als Stand zu einem Stichtag gilt die Ablesung, die ihm am nächsten liegt (Jahreslisten
werden selten genau am 31.12. abgelesen). Ein Zählerwechsel sind zwei Zähler: der alte mit Ausbau und Ausbaustand,
der neue mit Einbau und Einbaustand.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt
from app.estate import Invalid

# Art -> (Bezeichnung, übliche Einheit); die Reihenfolge ist die der Listen
KINDS = {
    "wasser_kalt": ("Kaltwasser", "m³"),
    "wasser_warm": ("Warmwasser", "m³"),
    "waerme": ("Wärmemenge", "kWh"),
    "heizkosten": ("Heizkostenverteiler", "Einheiten"),
    "gas": ("Gas", "m³"),
    "strom": ("Strom", "kWh"),
    "sonstiges": ("Sonstiges", ""),
}
TOLERANCE_DAYS = 45  # so weit darf eine Ablesung vom Stichtag entfernt sein
CALIBRATION_DAYS = 180  # so lange vorher erscheint das Ende einer Eichfrist bei den Hinweisen
FUTURE_DAYS = 31  # Ablesungen lassen sich höchstens so weit vordatieren (Jahresliste kurz vor dem 31.12.)
ZERO = Decimal(0)
QUANTUM = Decimal("0.001")
VALUE_MAX = Decimal(10) ** 11  # numeric(14,3)

_SELECT = ("SELECT m.*, h.name AS house_name, u.label AS unit_label FROM meters m "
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


@dataclass
class Line:
    """Zeile der Übersicht: ein Zähler mit seinen Ständen zum Jahresende."""

    meter: object  # Zeile aus meters mit house_name und unit_label
    states: dict  # Jahr -> Ablesung zum Jahresende oder None
    used: dict  # Jahr -> Verbrauch im Jahr oder None
    last: object  # jüngste Ablesung oder None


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


async def _checked(conn: AsyncConnection, meter, read_on: date | None, value: Decimal | None, note: str,
                   reading_id: int | None = None) -> Decimal:
    """Prüft einen Stand gegen den Zähler und seine Nachbarn und gibt ihn auf drei Stellen gerundet zurück. Ein
    Stand, der nicht in die Reihe passt (kleiner als der vorige, größer als der folgende), braucht eine Notiz."""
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
    value = value.quantize(QUANTUM, rounding=ROUND_HALF_UP)
    if not note.strip():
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
        if after is not None and value > after.value and not after.note:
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
    if not rows:
        return Usage(None, hint="noch keine Ablesung")
    inside = [row for row in rows if start <= row.read_on <= end]
    new = meter.installed_on is not None and start <= meter.installed_on <= end
    gone = meter.removed_on is not None and start <= meter.removed_on <= end
    # im Zeitraum ein- oder ausgebaut: der Einbau- bzw. Ausbaustand, also die erste bzw. letzte Ablesung darin
    begin = (inside[0] if inside else None) if new else _nearest(rows, start, tolerance)
    last = (inside[-1] if inside else None) if gone else _nearest(rows, end + timedelta(days=1), tolerance)
    missing = []
    if begin is None:
        missing.append(f"ab dem Einbau am {fmt.day(meter.installed_on)}" if new
                       else f"um den {fmt.day(start - timedelta(days=1))}")
    if last is None:
        missing.append(f"bis zum Ausbau am {fmt.day(meter.removed_on)}" if gone else f"um den {fmt.day(end)}")
    if missing:
        return Usage(None, begin, last, "kein Stand " + " und ".join(missing))
    if begin.read_on >= last.read_on:
        return Usage(None, begin, last, f"nur ein Stand im Zeitraum (vom {fmt.day(begin.read_on)})")
    if last.value < begin.value:
        return Usage(None, begin, last, f"Stand am {fmt.day(last.read_on)} ({stand(last.value)}) kleiner als am "
                                        f"{fmt.day(begin.read_on)} ({stand(begin.value)}), Zählerwechsel?")
    return Usage(last.value - begin.value, begin, last)


async def consumption(conn: AsyncConnection, house_id: int, kind: str, start: date, end: date, *,
                      tolerance_days: int = TOLERANCE_DAYS) -> tuple[dict[int | None, Decimal], list[str]]:
    """Verbrauch je Wohnung von start bis end (beide einschließlich), summiert über alle Zähler dieser Art;
    Schlüssel None: Zähler des Hauses.

    Je Zähler: Stand am Ende minus Stand am Anfang. Anfang ist die Ablesung, die start am nächsten liegt (ideal
    vom Vortag oder von start selbst), Ende die, die dem Tag nach end am nächsten liegt; beide höchstens
    tolerance_days entfernt. Ein Zähler, der im Zeitraum ein- oder ausgebaut wurde, rechnet ab seiner ersten bzw.
    bis zu seiner letzten Ablesung im Zeitraum. Zweiter Wert: Hinweise zu Zählern, die nicht mitzählen, weil ein
    Stand fehlt oder der Verbrauch negativ wäre („WE 2 · Kaltwasser Küche: kein Stand um den 31.12.2025“)."""
    rows = await listing(conn, house_id, kind=kind)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    result: dict[int | None, Decimal] = {}
    hints: list[str] = []
    for meter in rows:
        usage = _usage(meter, by_meter[meter.id], start, end, tolerance_days)
        if usage is None:
            continue
        if usage.value is None:
            hints.append(f"{name(meter)}: {usage.hint}")
            continue
        result[meter.unit_id] = result.get(meter.unit_id, ZERO) + usage.value
    return result, hints


async def overview(conn: AsyncConnection, house_id: int, years: list[int]) -> list[Line]:
    """Je Zähler des Hauses (Reihenfolge wie listing): der Stand zum Ende jedes Jahres, also die Ablesung, die dem
    Jahreswechsel am nächsten liegt (± 45 Tage), der Verbrauch im Jahr (wie consumption, im Regelfall die Differenz
    zum Vorjahr) und die jüngste Ablesung."""
    rows = await listing(conn, house_id)
    by_meter = await _by_meter(conn, [row.id for row in rows])
    lines = []
    for meter in rows:
        own = by_meter[meter.id]
        states, used = {}, {}
        for year in years:
            states[year] = _nearest(own, date(year + 1, 1, 1), TOLERANCE_DAYS)
            usage = _usage(meter, own, date(year, 1, 1), date(year, 12, 31), TOLERANCE_DAYS)
            used[year] = usage.value if usage is not None else None
        lines.append(Line(meter, states, used, own[-1] if own else None))
    return lines
