"""Buchungen und ihre Auswertung.

Einnahmen stehen positiv, Ausgaben negativ in bookings.amount. Das Ergebnis (Gewinn oder Verlust) rechnet so:

    Kaltmiete + sonstige Einnahmen − Instandhaltung − Modernisierung − Reparaturen − Verwaltung und nicht Umlagefähiges

Umlagefähige Betriebskosten und die Vorauszahlungen der Mieter darauf laufen durch und zählen nicht zum Ergebnis:
Sie gleichen sich über die Nebenkostenabrechnung aus (Nachzahlung und Erstattung ebenso).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import estate, fmt

ZERO = Decimal(0)

# Art -> (Beschriftung, Einnahme?)
CATEGORIES = {
    "miete": ("Miete", True),
    "nk_nachzahlung": ("Nachzahlung Nebenkosten", True),
    "sonstige_einnahme": ("Sonstige Einnahme", True),
    "betriebskosten": ("Betriebskosten (umlagefähig)", False),
    "instandhaltung": ("Instandhaltung", False),
    "modernisierung": ("Modernisierung", False),
    "reparatur": ("Reparatur", False),
    "verwaltung": ("Verwaltung", False),
    "sonstige_ausgabe": ("Sonstige Ausgabe (nicht umlagefähig)", False),
    "nk_erstattung": ("Erstattung Nebenkosten", False),
}
# Kostenblöcke der Auswertung: Schlüssel -> Beschriftung
COST_GROUPS = {"instandhaltung": "Instandhaltung", "verwaltung": "Verwaltung & nicht umlagefähig",
               "modernisierung": "Modernisierung", "reparatur": "Reparaturen"}

SUMS = """
    coalesce(sum(b.rent_cold) FILTER (WHERE b.category = 'miete'), 0) AS cold,
    coalesce(sum(b.amount) FILTER (WHERE b.category = 'sonstige_einnahme'), 0) AS other,
    coalesce(-sum(b.amount) FILTER (WHERE b.category = 'instandhaltung'), 0) AS instandhaltung,
    coalesce(-sum(b.amount) FILTER (WHERE b.category = 'modernisierung'), 0) AS modernisierung,
    coalesce(-sum(b.amount) FILTER (WHERE b.category = 'reparatur'), 0) AS reparatur,
    coalesce(-sum(b.amount) FILTER (WHERE b.category IN ('verwaltung', 'sonstige_ausgabe')), 0) AS verwaltung,
    coalesce(sum(coalesce(b.rent_nk, 0) + coalesce(b.rent_heat, 0)) FILTER (WHERE b.category = 'miete'), 0) AS advances,
    coalesce(-sum(b.amount) FILTER (WHERE b.category = 'betriebskosten'), 0) AS operating"""


@dataclass
class Totals:
    cold: Decimal = ZERO  # Kaltmiete
    other: Decimal = ZERO  # sonstige Einnahmen
    instandhaltung: Decimal = ZERO
    modernisierung: Decimal = ZERO
    reparatur: Decimal = ZERO
    verwaltung: Decimal = ZERO  # Verwaltung und nicht Umlagefähiges
    advances: Decimal = ZERO  # Vorauszahlungen der Mieter (durchlaufend)
    operating: Decimal = ZERO  # umlagefähige Betriebskosten (durchlaufend)

    @classmethod
    def of(cls, row) -> "Totals":
        return cls(*(fmt.dec(getattr(row, name)) for name in
                     ("cold", "other", "instandhaltung", "modernisierung", "reparatur", "verwaltung", "advances",
                      "operating")))

    @property
    def income(self) -> Decimal:
        return self.cold + self.other

    @property
    def expenses(self) -> Decimal:
        return self.instandhaltung + self.modernisierung + self.reparatur + self.verwaltung

    @property
    def result(self) -> Decimal:
        return self.income - self.expenses

    @property
    def margin(self) -> Decimal | None:
        """Ergebnis in Prozent der Einnahmen."""
        return self.result / self.income * 100 if self.income > 0 else None

    @property
    def upkeep_share(self) -> Decimal | None:
        """Instandhaltungsquote: Instandhaltung in Prozent der Kaltmiete."""
        return self.instandhaltung / self.cold * 100 if self.cold > 0 else None

    def group(self, key: str) -> Decimal:
        return getattr(self, key)

    def __add__(self, other: "Totals") -> "Totals":
        return Totals(*(getattr(self, name) + getattr(other, name) for name in self.__dataclass_fields__))


def change(now: Decimal, before: Decimal) -> Decimal | None:
    """Veränderung in Prozent gegenüber dem Vergleichswert; ohne Vergleichswert nichts."""
    return (now - before) / abs(before) * 100 if before else None


def _scope(house_id: int | None, unit_id: int | None, params: dict) -> str:
    where = ""
    if house_id is not None:
        where += " AND b.house_id = :house"
        params["house"] = house_id
    if unit_id is not None:
        where += " AND b.unit_id = :unit"
        params["unit"] = unit_id
    return where


async def totals(conn: AsyncConnection, start: date, end: date, *, house_id: int | None = None,
                 unit_id: int | None = None) -> Totals:
    params = {"start": start, "end": end}
    where = _scope(house_id, unit_id, params)
    row = (await conn.execute(text(
        f"SELECT {SUMS} FROM bookings b WHERE b.booked_on BETWEEN :start AND :end{where}"), params)).one()
    return Totals.of(row)


async def by_month(conn: AsyncConnection, start: date, end: date, *, house_id: int | None = None,
                   unit_id: int | None = None) -> list[tuple[date, Totals]]:
    """Je Monat des Zeitraums eine Zeile, auch für Monate ohne Buchung."""
    params = {"start": start, "end": end}
    where = _scope(house_id, unit_id, params)
    rows = await conn.execute(text(
        f"SELECT date_trunc('month', b.booked_on)::date AS month, {SUMS} FROM bookings b "
        f"WHERE b.booked_on BETWEEN :start AND :end{where} GROUP BY 1"), params)
    found = {row.month: Totals.of(row) for row in rows}
    return [(month, found.get(month, Totals())) for month in fmt.months_in(start, end)]


async def by_year(conn: AsyncConnection, *, house_id: int | None = None, unit_id: int | None = None,
                  first: int | None = None, last: int | None = None) -> list[tuple[int, Totals]]:
    """Je Jahr eine Zeile, lückenlos vom ersten Jahr mit Buchung (oder first) bis last."""
    params: dict = {}
    where = _scope(house_id, unit_id, params)
    rows = await conn.execute(text(
        f"SELECT extract(year FROM b.booked_on)::int AS year, {SUMS} FROM bookings b WHERE true{where} GROUP BY 1"),
        params)
    found = {row.year: Totals.of(row) for row in rows}
    if not found and first is None:
        return []
    begin = first if first is not None else min(found)
    finish = last if last is not None else max(max(found, default=begin), begin)
    return [(year, found.get(year, Totals())) for year in range(begin, finish + 1)]


async def by_house(conn: AsyncConnection, start: date, end: date) -> dict[int, Totals]:
    rows = await conn.execute(text(
        f"SELECT b.house_id, {SUMS} FROM bookings b WHERE b.booked_on BETWEEN :start AND :end GROUP BY 1"),
        {"start": start, "end": end})
    return {row.house_id: Totals.of(row) for row in rows}


async def by_house_year(conn: AsyncConnection, first: int, last: int) -> dict[tuple[int, int], Totals]:
    rows = await conn.execute(text(
        f"SELECT b.house_id, extract(year FROM b.booked_on)::int AS year, {SUMS} FROM bookings b "
        "WHERE b.booked_on BETWEEN :start AND :end GROUP BY 1, 2"),
        {"start": date(first, 1, 1), "end": date(last, 12, 31)})
    return {(row.house_id, row.year): Totals.of(row) for row in rows}


async def by_unit(conn: AsyncConnection, house_id: int, start: date, end: date) -> dict[int | None, Totals]:
    """Je Wohnung des Hauses; unter None steht, was das ganze Haus betrifft."""
    rows = await conn.execute(text(
        f"SELECT b.unit_id, {SUMS} FROM bookings b WHERE b.house_id = :house AND b.booked_on BETWEEN :start AND :end "
        "GROUP BY 1"), {"house": house_id, "start": start, "end": end})
    return {row.unit_id: Totals.of(row) for row in rows}


async def largest_expenses(conn: AsyncConnection, start: date, end: date, *, house_id: int | None = None,
                           limit: int = 3) -> list:
    params = {"start": start, "end": end, "limit": limit}
    where = _scope(house_id, None, params)
    return (await conn.execute(text(
        "SELECT b.id, b.booked_on, b.label, b.amount, b.category, h.name AS house_name, u.label AS unit_label "
        "FROM bookings b JOIN houses h ON h.id = b.house_id LEFT JOIN units u ON u.id = b.unit_id "
        "WHERE b.category IN ('instandhaltung', 'modernisierung', 'reparatur', 'verwaltung', 'sonstige_ausgabe') "
        f"AND b.booked_on BETWEEN :start AND :end{where} ORDER BY b.amount LIMIT :limit"), params)).all()


LIST_COLUMNS = ("b.id, b.booked_on, b.house_id, b.unit_id, b.lease_id, b.category, b.amount, b.rent_cold, b.rent_nk, "
                "b.rent_heat, b.rent_month, b.label, b.party, b.cost_type_id, b.document_id, h.name AS house_name, "
                "u.label AS unit_label, c.name AS cost_type, d.name AS document_name")
LIST_FROM = ("FROM bookings b JOIN houses h ON h.id = b.house_id LEFT JOIN units u ON u.id = b.unit_id "
             "LEFT JOIN cost_types c ON c.id = b.cost_type_id LEFT JOIN documents d ON d.id = b.document_id")


async def listing(conn: AsyncConnection, *, house_id: int | None = None, unit_id: int | None = None,
                  category: str = "", year: int | None = None, query: str = "", limit: int = 100,
                  offset: int = 0) -> tuple[list, int, Decimal]:
    """Buchungen nach Filter, neueste zuerst; dazu ihre Zahl und Summe über alle Seiten."""
    params: dict = {"limit": limit, "offset": offset}
    where = "true" + _scope(house_id, unit_id, params)
    if category in CATEGORIES:
        where += " AND b.category = :category"
        params["category"] = category
    elif category == "einnahmen":
        where += " AND b.amount > 0"
    elif category == "ausgaben":
        where += " AND b.amount < 0"
    if year:
        where += " AND extract(year FROM b.booked_on) = :year"
        params["year"] = year
    if query.strip():
        where += " AND (b.label ILIKE :q OR b.party ILIKE :q)"
        params["q"] = f"%{query.strip()}%"
    rows = (await conn.execute(text(
        f"SELECT {LIST_COLUMNS} {LIST_FROM} WHERE {where} ORDER BY b.booked_on DESC, b.id DESC "
        "LIMIT :limit OFFSET :offset"), params)).all()
    summary = (await conn.execute(text(
        f"SELECT count(*) AS n, coalesce(sum(b.amount), 0) AS total FROM bookings b WHERE {where}"), params)).one()
    return rows, summary.n, fmt.dec(summary.total)


async def booking(conn: AsyncConnection, booking_id: int):
    return (await conn.execute(text(f"SELECT {LIST_COLUMNS} {LIST_FROM} WHERE b.id = :id"),
                               {"id": booking_id})).one_or_none()


async def years(conn: AsyncConnection) -> list[int]:
    """Jahre, in denen es Buchungen gibt, absteigend; mindestens das laufende."""
    found = {row[0] for row in await conn.execute(text("SELECT DISTINCT extract(year FROM booked_on)::int FROM bookings"))}
    return sorted(found | {date.today().year}, reverse=True)


async def save(conn: AsyncConnection, booking_id: int | None, *, booked_on: date | None, house_id: int | None,
               unit_id: int | None, category: str, amount: Decimal | None, label: str, party: str,
               cost_type_id: int | None = None, document_id: int | None = None, user_id: int | None = None,
               rent_cold: Decimal | None = None, rent_nk: Decimal | None = None, rent_heat: Decimal | None = None,
               rent_month: date | None = None) -> int:
    """Buchung anlegen oder ändern. amount ist der Betrag ohne Vorzeichen; das Vorzeichen folgt aus der Art.

    Bei „miete“ teilt sich der Betrag in Kaltmiete und Vorauszahlungen. Fehlt die Aufteilung, wird sie aus dem
    laufenden Vertrag der Wohnung genommen (im Verhältnis seiner Miete)."""
    if category not in CATEGORIES:
        raise estate.Invalid("Bitte eine Art wählen.")
    if booked_on is None:
        raise estate.Invalid("Bitte das Datum angeben.")
    lease_id = None
    if unit_id is not None:
        found = (await conn.execute(text("SELECT house_id FROM units WHERE id = :id"), {"id": unit_id})).scalar_one_or_none()
        if found is None:
            raise estate.Invalid("Diese Wohnung gibt es nicht.")
        house_id = found
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :id"), {"id": house_id})).first():
        raise estate.Invalid("Bitte ein Haus wählen.")
    income = CATEGORIES[category][1]
    if category == "miete":
        if unit_id is None:
            raise estate.Invalid("Eine Miete gehört zu einer Wohnung. Bitte die Wohnung wählen.")
        rent_month = fmt.month_start(rent_month or booked_on)
        lease = (await conn.execute(text(
            "SELECT l.id FROM leases l WHERE l.unit_id = :u AND l.start_on <= :end "
            "AND (l.end_on IS NULL OR l.end_on >= :start) ORDER BY l.start_on DESC LIMIT 1"),
            {"u": unit_id, "start": rent_month, "end": fmt.month_end(rent_month)})).scalar_one_or_none()
        lease_id = lease
        parts = [rent_cold, rent_nk, rent_heat]
        if any(part is not None for part in parts):
            rent_cold, rent_nk, rent_heat = (fmt.cents(part or 0) for part in parts)
            if min(rent_cold, rent_nk, rent_heat) < 0:
                raise estate.Invalid("Die Anteile der Miete dürfen nicht negativ sein.")
            amount = rent_cold + rent_nk + rent_heat
        else:
            if amount is None or amount <= 0:
                raise estate.Invalid("Bitte den Betrag angeben.")
            amount = fmt.cents(amount)
            due = await estate.terms_at(conn, lease, rent_month) if lease else None
            total = (due.cold + due.nk + due.heat) if due else ZERO
            if total > 0:
                rent_nk = fmt.cents(amount * due.nk / total)
                rent_heat = fmt.cents(amount * due.heat / total)
                rent_cold = amount - rent_nk - rent_heat
            else:
                rent_cold, rent_nk, rent_heat = amount, ZERO, ZERO
        clash = lease_id and (await conn.execute(text(
            "SELECT 1 FROM bookings WHERE category = 'miete' AND lease_id = :l AND rent_month = :m "
            "AND id IS DISTINCT FROM :id"), {"l": lease_id, "m": rent_month, "id": booking_id})).first()
        if clash:
            raise estate.Invalid(f"Die Miete für {fmt.month_name(rent_month)} ist für diesen Vertrag schon gebucht.")
    else:
        rent_cold = rent_nk = rent_heat = rent_month = None
    if amount is None or amount <= 0:
        raise estate.Invalid("Bitte einen Betrag größer als 0 angeben.")
    if category != "betriebskosten":
        cost_type_id = None
    values = {"on": booked_on, "house": house_id, "unit": unit_id, "lease": lease_id, "category": category,
              "amount": fmt.cents(amount) if income else -fmt.cents(amount), "cold": rent_cold, "nk": rent_nk,
              "heat": rent_heat, "month": rent_month, "label": label.strip(), "party": party.strip(),
              "cost_type": cost_type_id, "document": document_id}
    if booking_id is None:
        return (await conn.execute(text(
            "INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, "
            "rent_heat, rent_month, label, party, cost_type_id, document_id, created_by) VALUES (:on, :house, :unit, "
            ":lease, :category, :amount, :cold, :nk, :heat, :month, :label, :party, :cost_type, :document, :user) "
            "RETURNING id"), {**values, "user": user_id})).scalar_one()
    await conn.execute(text(
        "UPDATE bookings SET booked_on = :on, house_id = :house, unit_id = :unit, lease_id = :lease, "
        "category = :category, amount = :amount, rent_cold = :cold, rent_nk = :nk, rent_heat = :heat, "
        "rent_month = :month, label = :label, party = :party, cost_type_id = :cost_type, document_id = :document "
        "WHERE id = :id"), {**values, "id": booking_id})
    return booking_id


async def delete(conn: AsyncConnection, booking_id: int) -> None:
    await conn.execute(text("DELETE FROM bookings WHERE id = :id"), {"id": booking_id})


# --- Mieten eines Monats ---------------------------------------------------------------------------------------------

async def rents_due(conn: AsyncConnection, month: date) -> list:
    """Verträge, die im Monat laufen und für die noch keine Miete gebucht ist, mit der Miete, die dann gilt.
    Beginnt oder endet der Vertrag im Monat, gilt die Miete anteilig nach Tagen."""
    start, end = fmt.month_start(month), fmt.month_end(month)
    rows = (await conn.execute(text("""
        SELECT l.id AS lease_id, l.unit_id, l.tenant, l.start_on, l.end_on, u.house_id, u.label AS unit_label,
               h.name AS house_name, t.cold, t.nk, t.heat
        FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id,
        LATERAL (SELECT t.cold, t.nk, t.heat FROM lease_terms t WHERE t.lease_id = l.id
                 ORDER BY (t.valid_from <= :start) DESC, CASE WHEN t.valid_from <= :start THEN t.valid_from END DESC,
                          t.valid_from LIMIT 1) t
        WHERE l.start_on <= :end AND (l.end_on IS NULL OR l.end_on >= :start)
          AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.category = 'miete' AND b.lease_id = l.id AND b.rent_month = :start)
        ORDER BY h.name, u.sort, u.label"""), {"start": start, "end": end})).all()
    due = []
    days = (end - start).days + 1
    for row in rows:
        first, last = max(row.start_on, start), min(row.end_on or end, end)
        share = Decimal((last - first).days + 1) / days
        due.append({"lease_id": row.lease_id, "unit_id": row.unit_id, "house_id": row.house_id, "tenant": row.tenant,
                    "unit_label": row.unit_label, "house_name": row.house_name, "on": first,
                    "cold": fmt.cents(row.cold * share), "nk": fmt.cents(row.nk * share),
                    "heat": fmt.cents(row.heat * share)})
    return [item for item in due if item["cold"] + item["nk"] + item["heat"] > 0]


async def book_rents(conn: AsyncConnection, month: date, user_id: int | None) -> int:
    """Die Mieten des Monats als eingegangen buchen, für jeden Vertrag, bei dem das noch fehlt; liefert ihre Zahl."""
    start = fmt.month_start(month)
    due = await rents_due(conn, start)
    for item in due:
        await conn.execute(text(
            "INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, "
            "rent_heat, rent_month, label, party, created_by) VALUES (:on, :house, :unit, :lease, 'miete', :amount, "
            ":cold, :nk, :heat, :month, :label, :party, :user)"),
            {"on": item["on"], "house": item["house_id"], "unit": item["unit_id"], "lease": item["lease_id"],
             "amount": item["cold"] + item["nk"] + item["heat"], "cold": item["cold"], "nk": item["nk"],
             "heat": item["heat"], "month": start, "label": f"Miete {fmt.MONTHS[start.month - 1]}",
             "party": item["tenant"], "user": user_id})
    return len(due)


async def rent_months(conn: AsyncConnection, lease_id: int, start: date, end: date) -> tuple[int, int]:
    """(gebuchte, fällige) Monatsmieten des Vertrags im Zeitraum."""
    row = (await conn.execute(text(
        "SELECT l.start_on, l.end_on, (SELECT count(*) FROM bookings b WHERE b.category = 'miete' "
        "AND b.lease_id = l.id AND b.rent_month BETWEEN :start AND :end) AS paid FROM leases l WHERE l.id = :id"),
        {"id": lease_id, "start": start, "end": end})).one_or_none()
    if row is None:
        return 0, 0
    first, last = max(row.start_on, start), min(row.end_on or end, end)
    return row.paid, len(fmt.months_in(first, last)) if first <= last else 0


# --- Zeiträume der Übersicht -----------------------------------------------------------------------------------------

@dataclass
class Period:
    key: str
    label: str  # im Umschalter
    title: str  # in Sätzen: „12 Mon.“, „2026“
    start: date
    end: date
    before: tuple[date, date] | None = None  # Vergleichszeitraum davor
    options: list[tuple[str, str]] = field(default_factory=list)


def period(key: str, today: date, earliest: date | None) -> Period:
    """Zeitraum der Übersicht: „12m“ (die letzten zwölf Monate bis Monatsende), ein Jahr oder „gesamt“."""
    options = [("12m", "12 Monate"), (str(today.year), str(today.year)), (str(today.year - 1), str(today.year - 1)),
               ("gesamt", "Gesamt")]
    if key.isdigit() and 1900 <= int(key) <= today.year + 1:
        year = int(key)
        if key not in {option[0] for option in options}:
            options.insert(3, (key, key))
        return Period(key, key, key, date(year, 1, 1), date(year, 12, 31),
                      (date(year - 1, 1, 1), date(year - 1, 12, 31)), options)
    if key == "gesamt":
        start = earliest or date(today.year, 1, 1)
        return Period(key, "Gesamt", "gesamt", start, fmt.month_end(today), None, options)
    end = fmt.month_end(today)
    start = fmt.add_months(today, -11)
    return Period("12m", "12 Monate", "12 Mon.", start, end,
                  (fmt.add_months(start, -12), start - timedelta(days=1)), options)


async def earliest(conn: AsyncConnection) -> date | None:
    """Der früheste Tag, zu dem es etwas gibt: Kauf eines Hauses, Mietbeginn oder Buchung."""
    return (await conn.execute(text(
        "SELECT least((SELECT min(purchased_on) FROM houses), (SELECT min(booked_on) FROM bookings), "
        "(SELECT min(start_on) FROM leases))"))).scalar_one()
