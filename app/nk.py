"""Nebenkostenabrechnung: Kostenpositionen eines Hauses auf die Mietverhältnisse des Zeitraums verteilen.

Jede Position hat einen Umlageschlüssel. Der Anteil einer Wohnung folgt aus dem Schlüssel, der Anteil eines
Mietverhältnisses daran aus seinen Tagen im Zeitraum (Mieterwechsel, Leerstand). Was auf Leerstand entfällt,
trägt der Eigentümer; es steht in der Verteilung, aber in keiner Abrechnung.

    Wohnfläche   Fläche der Wohnung / Fläche aller Wohnungen
    Einheiten    jede Wohnung gleich
    Anteile      Miteigentumsanteile der Wohnung / Summe aller
    Personen     Personen × Tage des Mietverhältnisses / Summe über alle Mietverhältnisse
    Verbrauch    eingetragener Verbrauch der Wohnung / Summe aller
    Direkt       der je Wohnung eingetragene Betrag (z. B. aus der Abrechnung des Messdienstes)

Vorauszahlungen: „Soll“ rechnet nach den vereinbarten Vorauszahlungen (tagesgenau), „Ist“ nach den gebuchten Mieten.
Die Rechnung selbst (distribute) kennt keine Datenbank und ist für sich geprüft (tests/test_nk.py).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import estate, fmt

ZERO = Decimal(0)
KEYS = {"flaeche": "Wohnfläche", "personen": "Personen", "einheiten": "Einheiten", "verbrauch": "Verbrauch",
        "mea": "Anteile", "direkt": "Direkt je Wohnung"}
# Einheit der Bezugsgröße in der Abrechnung
KEY_UNITS = {"flaeche": "m²", "personen": "Personentage", "einheiten": "Einheiten", "verbrauch": "Einheiten",
             "mea": "Anteile", "direkt": "€"}
PER_UNIT_KEYS = ("verbrauch", "direkt")  # brauchen einen Wert je Wohnung


@dataclass(frozen=True)
class UnitIn:
    id: int
    label: str
    area: Decimal
    mea: Decimal | None = None


@dataclass(frozen=True)
class LeaseIn:
    id: int
    unit_id: int
    tenant: str
    persons: int
    start_on: date
    end_on: date | None


@dataclass(frozen=True)
class PositionIn:
    id: int
    name: str
    key: str
    amount: Decimal
    allocable: bool = True
    values: dict = field(default_factory=dict)  # Nummer der Wohnung -> Verbrauch oder Betrag


@dataclass
class Line:
    """Anteil eines Mietverhältnisses an einer Position."""
    position_id: int
    name: str
    key: str
    total: Decimal  # Gesamtkosten der Position
    base_total: Decimal  # Bezugsgröße aller
    base: Decimal  # Bezugsgröße dieses Mietverhältnisses
    amount: Decimal


@dataclass
class Share:
    """Ein Mietverhältnis im Zeitraum (oder der Leerstand einer Wohnung: lease_id None)."""
    unit_id: int
    unit_label: str
    lease_id: int | None
    tenant: str
    persons: int
    start: date
    end: date
    days: int
    lines: list[Line] = field(default_factory=list)
    advances: Decimal = ZERO

    @property
    def costs(self) -> Decimal:
        return sum((line.amount for line in self.lines), ZERO)

    @property
    def balance(self) -> Decimal:
        """Positiv: Guthaben des Mieters; negativ: Nachzahlung."""
        return self.advances - self.costs


@dataclass
class Result:
    shares: list[Share]
    warnings: list[str]
    days: int

    @property
    def tenants(self) -> list[Share]:
        return [share for share in self.shares if share.lease_id is not None]

    @property
    def vacancy(self) -> Decimal:
        """Kosten, die auf Leerstand entfallen und beim Eigentümer bleiben."""
        return sum((share.costs for share in self.shares if share.lease_id is None), ZERO)

    def unit_rows(self) -> list[dict]:
        """Je Wohnung eine Zeile für die Vorschau: Kosten, Vorauszahlungen und Saldo ihrer Mieter."""
        rows: dict[int, dict] = {}
        for share in self.shares:
            row = rows.setdefault(share.unit_id, {"unit_id": share.unit_id, "label": share.unit_label,
                                                  "costs": ZERO, "advances": ZERO, "tenants": []})
            if share.lease_id is not None:
                row["costs"] += share.costs
                row["advances"] += share.advances
                row["tenants"].append(share.tenant)
        for row in rows.values():
            row["balance"] = row["advances"] - row["costs"]
        return list(rows.values())


def occupancy(units: list[UnitIn], leases: list[LeaseIn], start: date, end: date) -> list[Share]:
    """Je Wohnung die Mietverhältnisse im Zeitraum, auf ihn beschnitten, und der Leerstand dazwischen."""
    shares: list[Share] = []
    for unit in units:
        cursor = start
        own = sorted((lease for lease in leases if lease.unit_id == unit.id), key=lambda lease: lease.start_on)
        for lease in own:
            first, last = max(lease.start_on, start), min(lease.end_on or end, end)
            if first > last:
                continue
            if first > cursor:
                shares.append(Share(unit.id, unit.label, None, "Leerstand", 0, cursor, first - timedelta(days=1),
                                    (first - cursor).days))
            shares.append(Share(unit.id, unit.label, lease.id, lease.tenant, lease.persons, first, last,
                                (last - first).days + 1))
            cursor = max(cursor, last + timedelta(days=1))
        if cursor <= end:
            shares.append(Share(unit.id, unit.label, None, "Leerstand", 0, cursor, end, (end - cursor).days + 1))
    return shares


def distribute(units: list[UnitIn], leases: list[LeaseIn], positions: list[PositionIn], start: date,
               end: date) -> Result:
    """Die umlagefähigen Positionen auf die Mietverhältnisse verteilen. Vorauszahlungen setzt der Aufrufer."""
    days = (end - start).days + 1
    shares = occupancy(units, leases, start, end)
    warnings: list[str] = []
    by_unit = {unit.id: unit for unit in units}
    for position in positions:
        if not position.allocable or position.amount == 0:
            continue
        key = position.key
        if key == "personen":
            bases = {id(share): Decimal(share.persons * share.days) for share in shares}
            total = sum(bases.values(), ZERO)
            if total == 0:
                warnings.append(f"„{position.name}“: Keine Personen im Zeitraum, verteilt wird nach Wohnfläche.")
                key = "flaeche"
        if key in ("flaeche", "einheiten", "mea", "verbrauch", "direkt"):
            if key == "flaeche":
                per_unit = {unit.id: unit.area for unit in units}
            elif key == "einheiten":
                per_unit = {unit.id: Decimal(1) for unit in units}
            elif key == "mea":
                per_unit = {unit.id: unit.mea or ZERO for unit in units}
                if any(unit.mea is None for unit in units):
                    warnings.append(f"„{position.name}“: Nicht bei jeder Wohnung sind Anteile eingetragen.")
            else:
                per_unit = {unit.id: fmt.dec(position.values.get(unit.id, 0)) for unit in units}
            unit_total = sum(per_unit.values(), ZERO)
            if key == "direkt":
                if unit_total != position.amount:
                    warnings.append(f"„{position.name}“: Die Beträge je Wohnung ergeben {fmt.eur2(unit_total)}, "
                                    f"die Position nennt {fmt.eur2(position.amount)}.")
            elif unit_total == 0:
                what = {"flaeche": "Wohnflächen", "mea": "Anteile", "verbrauch": "Verbrauchswerte"}.get(key, "Werte")
                warnings.append(f"„{position.name}“: Es fehlen die {what}; die Position ist nicht verteilt.")
                continue
            # Anteil der Wohnung nach Schlüssel, darin der Anteil des Mietverhältnisses nach Tagen
            bases = {id(share): per_unit[share.unit_id] * share.days / days for share in shares}
            total = unit_total
        for share in shares:
            base = bases[id(share)]
            if key == "direkt":
                amount = fmt.cents(base)
            else:
                amount = fmt.cents(position.amount * base / total) if total else ZERO
            if base == 0 and amount == 0 and share.lease_id is None:
                continue
            share.lines.append(Line(position.id, position.name, key, position.amount,
                                    position.amount if key == "direkt" else total, base, amount))
    if not by_unit:
        warnings.append("Das Haus hat noch keine Wohnungen.")
    return Result(shares, warnings, days)


def advances_due(terms: list, start: date, end: date) -> Decimal:
    """Vereinbarte Vorauszahlungen (Nebenkosten und Heizung) eines Mietverhältnisses im Zeitraum, tagesgenau:
    terms sind seine Mietstände (valid_from, nk, heat), zeitlich geordnet."""
    if not terms or start > end:
        return ZERO
    total = ZERO
    for month in fmt.months_in(start, end):
        month_last = fmt.month_end(month)
        first, last = max(month, start), min(month_last, end)
        valid = [term for term in terms if term.valid_from <= first] or terms[:1]
        monthly = valid[-1].nk + valid[-1].heat
        total += monthly * ((last - first).days + 1) / ((month_last - month).days + 1)
    return fmt.cents(total)


# --- Datenbank -------------------------------------------------------------------------------------------------------

async def statements(conn: AsyncConnection) -> list:
    return (await conn.execute(text("""
        SELECT s.*, h.name AS house_name,
               (SELECT count(*) FROM units u WHERE u.house_id = s.house_id) AS units,
               (SELECT coalesce(sum(p.amount), 0) FROM nk_positions p WHERE p.statement_id = s.id AND p.allocable) AS total,
               (SELECT count(*) FROM nk_positions p WHERE p.statement_id = s.id) AS positions,
               (SELECT count(*) FROM nk_positions p WHERE p.statement_id = s.id AND p.amount <> 0
                AND p.document_id IS NULL) AS missing
        FROM nk_statements s JOIN houses h ON h.id = s.house_id
        ORDER BY s.status DESC, s.period_end DESC, h.name"""))).all()


async def statement(conn: AsyncConnection, statement_id: int):
    return (await conn.execute(text(
        "SELECT s.*, h.name AS house_name, h.street, h.zip, h.city FROM nk_statements s "
        "JOIN houses h ON h.id = s.house_id WHERE s.id = :id"), {"id": statement_id})).one_or_none()


def deadline(period_end: date) -> date:
    """Bis dahin muss die Abrechnung beim Mieter sein: zwölf Monate nach Ende des Zeitraums (§ 556 Abs. 3 BGB)."""
    return fmt.add_months(period_end + timedelta(days=1), 12) - timedelta(days=1)


async def positions(conn: AsyncConnection, statement_id: int) -> list:
    return (await conn.execute(text(
        "SELECT p.*, d.name AS document_name, c.builtin FROM nk_positions p LEFT JOIN documents d ON d.id = p.document_id "
        "LEFT JOIN cost_types c ON c.id = p.cost_type_id WHERE p.statement_id = :s ORDER BY p.sort, p.id"),
        {"s": statement_id})).all()


async def create(conn: AsyncConnection, *, house_id: int, start: date | None, end: date | None,
                 user_id: int | None) -> int:
    """Neuen Entwurf anlegen. Die Positionen kommen aus der letzten Abrechnung des Hauses (ohne Beträge), sonst aus
    dem Katalog der Kostenarten."""
    if start is None or end is None or end < start:
        raise estate.Invalid("Bitte einen gültigen Zeitraum angeben.")
    if (end - start).days > 366:
        raise estate.Invalid("Der Abrechnungszeitraum darf höchstens zwölf Monate lang sein.")
    if (await conn.execute(text(
            "SELECT 1 FROM nk_statements WHERE house_id = :h AND period_start <= :end AND period_end >= :start"),
            {"h": house_id, "start": start, "end": end})).first():
        raise estate.Invalid("Für diesen Zeitraum gibt es bei diesem Haus schon eine Abrechnung.")
    statement_id = (await conn.execute(text(
        "INSERT INTO nk_statements (house_id, period_start, period_end, created_by) VALUES (:h, :start, :end, :u) "
        "RETURNING id"), {"h": house_id, "start": start, "end": end, "u": user_id})).scalar_one()
    previous = (await conn.execute(text(
        "SELECT id FROM nk_statements WHERE house_id = :h AND id <> :id ORDER BY period_end DESC LIMIT 1"),
        {"h": house_id, "id": statement_id})).scalar_one_or_none()
    if previous is not None:
        await conn.execute(text(
            "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, allocable, sort) "
            "SELECT :id, cost_type_id, name, dist_key, allocable, sort FROM nk_positions WHERE statement_id = :prev"),
            {"id": statement_id, "prev": previous})
    else:
        await conn.execute(text(
            "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, allocable, sort) "
            "SELECT :id, id, name, dist_key, allocable, sort FROM cost_types WHERE active"), {"id": statement_id})
    return statement_id


async def booked(conn: AsyncConnection, house_id: int, start: date, end: date) -> dict[int, dict]:
    """Je Kostenart, was im Zeitraum als Betriebskosten gebucht ist: Summe und ein Beleg, wenn genau einer dranhängt."""
    rows = await conn.execute(text(
        "SELECT b.cost_type_id, -sum(b.amount) AS total, count(*) AS n, "
        "count(DISTINCT b.document_id) AS docs, max(b.document_id) AS document_id FROM bookings b "
        "WHERE b.house_id = :h AND b.category = 'betriebskosten' AND b.cost_type_id IS NOT NULL "
        "AND b.booked_on BETWEEN :start AND :end GROUP BY 1"), {"h": house_id, "start": start, "end": end})
    return {row.cost_type_id: {"total": fmt.dec(row.total), "count": row.n,
                               "document_id": row.document_id if row.docs == 1 else None} for row in rows}


async def save_positions(conn: AsyncConnection, statement_id: int, items: list[dict]) -> None:
    """Die Positionen des Entwurfs durch die übergebene Liste ersetzen (vorhandene bleiben mit ihrer Nummer, damit
    die Werte je Wohnung erhalten bleiben)."""
    known = {row.id for row in await positions(conn, statement_id)}
    kept: set[int] = set()
    for index, item in enumerate(items):
        name = str(item.get("name") or "").strip()[:120]
        key = item.get("key") if item.get("key") in KEYS else "flaeche"
        if not name:
            continue
        try:
            amount = fmt.cents(fmt.parse_decimal(str(item.get("amount") or ""), default=ZERO))
        except ValueError:
            amount = ZERO
        if abs(amount) >= Decimal("10000000000"):
            amount = ZERO
        values = {"s": statement_id, "name": name, "key": key, "amount": amount,
                  "allocable": bool(item.get("allocable")), "sort": (index + 1) * 10,
                  "document": item.get("document_id") if isinstance(item.get("document_id"), int) else None}
        position_id = item.get("id") if item.get("id") in known else None
        if position_id is None:
            cost_type = item.get("cost_type_id") if isinstance(item.get("cost_type_id"), int) else None
            position_id = (await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, amount, allocable, document_id, sort) "
                "VALUES (:s, (SELECT id FROM cost_types WHERE id = :cost_type), :name, :key, :amount, :allocable, "
                "(SELECT id FROM documents WHERE id = :document), :sort) RETURNING id"),
                {**values, "cost_type": cost_type})).scalar_one()
            item["id"] = position_id
        else:
            await conn.execute(text(
                "UPDATE nk_positions SET name = :name, dist_key = :key, amount = :amount, allocable = :allocable, "
                "document_id = (SELECT id FROM documents WHERE id = :document), sort = :sort "
                "WHERE id = :id AND statement_id = :s"), {**values, "id": position_id})
        kept.add(position_id)
    gone = list(known - kept)
    if gone:
        await conn.execute(text("DELETE FROM nk_positions WHERE id = ANY(:ids)"), {"ids": gone})
    # Werte je Wohnung gibt es nur bei Verbrauch und Direkt
    await conn.execute(text(
        "DELETE FROM nk_values v USING nk_positions p WHERE p.id = v.position_id AND p.statement_id = :s "
        "AND p.dist_key NOT IN ('verbrauch', 'direkt')"), {"s": statement_id})


async def save_values(conn: AsyncConnection, statement_id: int, values: dict[tuple[int, int], Decimal]) -> None:
    """Verbrauch oder Betrag je (Position, Wohnung) speichern."""
    for (position_id, unit_id), value in values.items():
        await conn.execute(text(
            "INSERT INTO nk_values (position_id, unit_id, value) SELECT p.id, u.id, :v FROM nk_positions p, units u, "
            "nk_statements s WHERE p.id = :p AND u.id = :u AND s.id = :s AND p.statement_id = s.id "
            "AND u.house_id = s.house_id ON CONFLICT (position_id, unit_id) DO UPDATE SET value = excluded.value"),
            {"p": position_id, "u": unit_id, "v": value, "s": statement_id})
    # Bei „Direkt“ ist der Betrag der Position die Summe der Wohnungen
    await conn.execute(text(
        "UPDATE nk_positions p SET amount = coalesce((SELECT sum(v.value) FROM nk_values v WHERE v.position_id = p.id), 0) "
        "WHERE p.statement_id = :s AND p.dist_key = 'direkt' AND EXISTS (SELECT 1 FROM nk_values v WHERE v.position_id = p.id)"),
        {"s": statement_id})


async def compute(conn: AsyncConnection, row) -> Result:
    """Die Abrechnung `row` (aus statement) mit dem Stand der Datenbank rechnen."""
    unit_rows = (await conn.execute(text(
        "SELECT id, label, area, mea FROM units WHERE house_id = :h ORDER BY sort, label"), {"h": row.house_id})).all()
    units = [UnitIn(u.id, u.label, fmt.dec(u.area), u.mea) for u in unit_rows]
    lease_rows = (await conn.execute(text(
        "SELECT l.id, l.unit_id, l.tenant, l.persons, l.start_on, l.end_on FROM leases l JOIN units u ON u.id = l.unit_id "
        "WHERE u.house_id = :h AND l.start_on <= :end AND (l.end_on IS NULL OR l.end_on >= :start)"),
        {"h": row.house_id, "start": row.period_start, "end": row.period_end})).all()
    leases = [LeaseIn(r.id, r.unit_id, r.tenant, r.persons, r.start_on, r.end_on) for r in lease_rows]
    value_rows = (await conn.execute(text(
        "SELECT v.position_id, v.unit_id, v.value FROM nk_values v JOIN nk_positions p ON p.id = v.position_id "
        "WHERE p.statement_id = :s"), {"s": row.id})).all()
    values: dict[int, dict] = {}
    for value in value_rows:
        values.setdefault(value.position_id, {})[value.unit_id] = value.value
    items = [PositionIn(p.id, p.name, p.dist_key, fmt.dec(p.amount), p.allocable, values.get(p.id, {}))
             for p in await positions(conn, row.id)]
    result = distribute(units, leases, items, row.period_start, row.period_end)
    lease_terms = await estate.terms(conn, [lease.id for lease in leases])
    paid = {}
    if row.advance_mode == "ist":
        paid_rows = await conn.execute(text(
            "SELECT b.lease_id, sum(coalesce(b.rent_nk, 0) + coalesce(b.rent_heat, 0)) AS total FROM bookings b "
            "WHERE b.category = 'miete' AND b.lease_id = ANY(:ids) AND b.rent_month BETWEEN :start AND :end GROUP BY 1"),
            {"ids": [lease.id for lease in leases], "start": fmt.month_start(row.period_start), "end": row.period_end})
        paid = {item.lease_id: fmt.dec(item.total) for item in paid_rows}
    for share in result.tenants:
        if row.advance_mode == "ist":
            share.advances = paid.get(share.lease_id, ZERO)
        else:
            share.advances = advances_due(lease_terms.get(share.lease_id, []), share.start, share.end)
    return result
