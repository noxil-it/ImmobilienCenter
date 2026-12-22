"""Buchungen und ihre Auswertung.

Einnahmen stehen positiv, Ausgaben negativ in bookings.amount. Das Ergebnis (Gewinn oder Verlust) rechnet so:

    Kaltmiete + sonstige Einnahmen − Instandhaltung − Modernisierung − Reparaturen − Verwaltung und nicht Umlagefähiges

Umlagefähige Betriebskosten und die Vorauszahlungen der Mieter darauf laufen durch und zählen nicht zum Ergebnis:
Sie gleichen sich über die Nebenkostenabrechnung aus (Nachzahlung und Erstattung ebenso).
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, estate, fmt, rents
from app.access import ALL, Scope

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


def _scope(scope: Scope, house_id: int | None, unit_id: int | None, params: dict) -> str:
    where = f" AND {scope.where('b.house_id', params)}"
    if house_id is not None:
        where += " AND b.house_id = :house"
        params["house"] = house_id
    if unit_id is not None:
        where += " AND b.unit_id = :unit"
        params["unit"] = unit_id
    return where


async def totals(conn: AsyncConnection, start: date, end: date, *, scope: Scope, house_id: int | None = None,
                 unit_id: int | None = None) -> Totals:
    params = {"start": start, "end": end}
    where = _scope(scope, house_id, unit_id, params)
    row = (await conn.execute(text(
        f"SELECT {SUMS} FROM bookings b WHERE b.booked_on BETWEEN :start AND :end{where}"), params)).one()
    return Totals.of(row)


async def by_month(conn: AsyncConnection, start: date, end: date, *, scope: Scope, house_id: int | None = None,
                   unit_id: int | None = None) -> list[tuple[date, Totals]]:
    """Je Monat des Zeitraums eine Zeile, auch für Monate ohne Buchung."""
    params = {"start": start, "end": end}
    where = _scope(scope, house_id, unit_id, params)
    rows = await conn.execute(text(
        f"SELECT date_trunc('month', b.booked_on)::date AS month, {SUMS} FROM bookings b "
        f"WHERE b.booked_on BETWEEN :start AND :end{where} GROUP BY 1"), params)
    found = {row.month: Totals.of(row) for row in rows}
    return [(month, found.get(month, Totals())) for month in fmt.months_in(start, end)]


async def by_year(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, unit_id: int | None = None,
                  first: int | None = None, last: int | None = None, since: date | None = None,
                  until: date | None = None) -> list[tuple[int, Totals]]:
    """Je Jahr eine Zeile, lückenlos vom ersten Jahr mit Buchung (oder first) bis last. since und until schneiden
    angebrochene Jahre am Rand ab."""
    params: dict = {}
    where = _scope(scope, house_id, unit_id, params)
    if since is not None:
        where += " AND b.booked_on >= :since"
        params["since"] = since
    if until is not None:
        where += " AND b.booked_on <= :until"
        params["until"] = until
    rows = await conn.execute(text(
        f"SELECT extract(year FROM b.booked_on)::int AS year, {SUMS} FROM bookings b WHERE true{where} GROUP BY 1"),
        params)
    found = {row.year: Totals.of(row) for row in rows}
    if not found and first is None:
        return []
    begin = first if first is not None else min(found)
    finish = last if last is not None else max(max(found, default=begin), begin)
    return [(year, found.get(year, Totals())) for year in range(begin, finish + 1)]


async def by_house(conn: AsyncConnection, start: date, end: date, *, scope: Scope) -> dict[int, Totals]:
    params = {"start": start, "end": end}
    rows = await conn.execute(text(
        f"SELECT b.house_id, {SUMS} FROM bookings b WHERE b.booked_on BETWEEN :start AND :end "
        f"AND {scope.where('b.house_id', params)} GROUP BY 1"), params)
    return {row.house_id: Totals.of(row) for row in rows}


async def by_house_year(conn: AsyncConnection, first: int, last: int, *,
                        scope: Scope) -> dict[tuple[int, int], Totals]:
    params = {"start": date(first, 1, 1), "end": date(last, 12, 31)}
    rows = await conn.execute(text(
        f"SELECT b.house_id, extract(year FROM b.booked_on)::int AS year, {SUMS} FROM bookings b "
        f"WHERE b.booked_on BETWEEN :start AND :end AND {scope.where('b.house_id', params)} GROUP BY 1, 2"), params)
    return {(row.house_id, row.year): Totals.of(row) for row in rows}


async def by_unit(conn: AsyncConnection, house_id: int, start: date, end: date) -> dict[int | None, Totals]:
    """Je Wohnung des Hauses; unter None steht, was das ganze Haus betrifft."""
    rows = await conn.execute(text(
        f"SELECT b.unit_id, {SUMS} FROM bookings b WHERE b.house_id = :house AND b.booked_on BETWEEN :start AND :end "
        "GROUP BY 1"), {"house": house_id, "start": start, "end": end})
    return {row.unit_id: Totals.of(row) for row in rows}


async def largest_expenses(conn: AsyncConnection, start: date, end: date, *, scope: Scope,
                           house_id: int | None = None, limit: int = 3) -> list:
    params = {"start": start, "end": end, "limit": limit}
    where = _scope(scope, house_id, None, params)
    return (await conn.execute(text(
        "SELECT b.id, b.booked_on, b.label, b.amount, b.category, h.name AS house_name, u.label AS unit_label "
        "FROM bookings b JOIN houses h ON h.id = b.house_id LEFT JOIN units u ON u.id = b.unit_id "
        "WHERE b.category IN ('instandhaltung', 'modernisierung', 'reparatur', 'verwaltung', 'sonstige_ausgabe') "
        f"AND b.booked_on BETWEEN :start AND :end{where} ORDER BY b.amount, b.id LIMIT :limit"), params)).all()


LIST_COLUMNS = ("b.id, b.booked_on, b.house_id, b.unit_id, b.lease_id, b.category, b.amount, b.rent_cold, b.rent_nk, "
                "b.rent_heat, b.rent_month, b.label, {party} AS party, b.cost_type_id, b.document_id, b.cost_year, "
                "b.split_of, "
                "b.document_page, (SELECT count(*) FROM booking_documents x WHERE x.booking_id = b.id) AS more_documents, "
                "h.name AS house_name, "
                "u.label AS unit_label, c.name AS cost_type, d.name AS document_name, d.house_id AS document_house_id")


def _party(tenants: Scope, params: dict) -> str:
    """SQL-Ausdruck für „Empfänger / Zahler“. An einer Buchung zu einem Mietverhältnis (Miete, Zahlung auf eine
    Forderung) steht dort der Name des Mieters: Er gehört zum Modul Objekt und erscheint nur an Häusern, an denen der
    Benutzer es hat (tenants). Bei allen anderen Buchungen ist es der Handwerker oder Versorger."""
    if not tenants.limited:
        return "b.party"
    return f"CASE WHEN b.lease_id IS NULL OR {tenants.where('b.house_id', params)} THEN b.party ELSE '' END"


def _list_from(scope: Scope, params: dict) -> str:
    """Der Name des Belegs kommt nur mit, wenn der Benutzer das Dokument sehen darf."""
    return ("FROM bookings b JOIN houses h ON h.id = b.house_id LEFT JOIN units u ON u.id = b.unit_id "
            "LEFT JOIN cost_types c ON c.id = b.cost_type_id "
            f"LEFT JOIN documents d ON d.id = b.document_id AND {scope.where('d.house_id', params)}")


def _filter(scope: Scope, house_id: int | None, unit_id: int | None, category: str, year: int | None, query: str,
            since: date | None, until: date | None, params: dict, tenants: Scope = ALL) -> str:
    """Die Bedingung der Buchungsliste; Liste, Summe und Verlauf fragen damit dieselbe Auswahl ab. Die Suche findet
    den Namen eines Mieters nur dort, wo die Liste ihn auch zeigt (tenants)."""
    where = "true" + _scope(scope, house_id, unit_id, params)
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
    if since and until:
        where += " AND b.booked_on BETWEEN :since AND :until"
        params.update(since=since, until=until)
    if query.strip():
        where += f" AND (b.label ILIKE :q OR {_party(tenants, params)} ILIKE :q)"
        params["q"] = f"%{query.strip()}%"
    return where


TREND_MONTHS = 24  # bis zu so vielen Monaten zeigt der Verlauf Monate, darüber Jahre


async def trend(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, unit_id: int | None = None,
                category: str = "", year: int | None = None, query: str = "", since: date | None = None,
                until: date | None = None, tenants: Scope = ALL) -> tuple[str, list[tuple[date, Decimal, Decimal]]]:
    """Verlauf der Buchungen nach denselben Filtern wie die Liste: (Abschnitt, [(Beginn, Einnahmen, Ausgaben)]).
    Je Tag, wenn ein Monat gewählt ist; je Monat für ein Jahr oder bis zu zwei Jahre; sonst je Jahr. Lückenlos vom
    ersten bis zum letzten Abschnitt. Einnahmen sind hier die positiven, Ausgaben die negativen Beträge – wie sie in
    der Liste stehen."""
    params: dict = {}
    where = _filter(scope, house_id, unit_id, category, year, query, since, until, params, tenants)
    if since and until:
        step, start, end = "day", since, until
    elif year:
        step, start, end = "month", date(year, 1, 1), date(year, 12, 31)
    else:
        start, end = (await conn.execute(text(
            f"SELECT min(b.booked_on), max(b.booked_on) FROM bookings b WHERE {where}"), params)).one()
        if start is None:
            return "month", []
        step = "month" if len(fmt.months_in(start, end)) <= TREND_MONTHS else "year"
    found = {row.part: (fmt.dec(row.income), fmt.dec(row.expenses)) for row in await conn.execute(text(
        f"SELECT date_trunc('{step}', b.booked_on)::date AS part, "
        "coalesce(sum(b.amount) FILTER (WHERE b.amount > 0), 0) AS income, "
        "coalesce(-sum(b.amount) FILTER (WHERE b.amount < 0), 0) AS expenses "
        f"FROM bookings b WHERE {where} GROUP BY 1"), params)}
    if step == "day":
        parts = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    elif step == "month":
        parts = fmt.months_in(start, end)
    else:
        parts = [date(number, 1, 1) for number in range(start.year, end.year + 1)]
    return step, [(part, *found.get(part, (ZERO, ZERO))) for part in parts]


async def listing(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, unit_id: int | None = None,
                  category: str = "", year: int | None = None, query: str = "", limit: int = 100,
                  offset: int = 0, since: date | None = None, until: date | None = None,
                  tenants: Scope = ALL) -> tuple[list, int, Decimal]:
    """Buchungen nach Filter, neueste zuerst; dazu ihre Zahl und Summe über alle Seiten. tenants: die Häuser mit dem
    Modul Objekt, nur dort steht der Name des Mieters an einer Buchung seines Mietverhältnisses (_party)."""
    params: dict = {"limit": limit, "offset": offset}
    where = _filter(scope, house_id, unit_id, category, year, query, since, until, params, tenants)
    rows = (await conn.execute(text(
        f"SELECT {LIST_COLUMNS.format(party=_party(tenants, params))} {_list_from(scope, params)} WHERE {where} "
        "ORDER BY b.booked_on DESC, b.id DESC "
        "LIMIT :limit OFFSET :offset"), params)).all()
    summary = (await conn.execute(text(
        f"SELECT count(*) AS n, coalesce(sum(b.amount), 0) AS total FROM bookings b WHERE {where}"), params)).one()
    return rows, summary.n, fmt.dec(summary.total)


async def booking(conn: AsyncConnection, booking_id: int, *, scope: Scope, tenants: Scope = ALL):
    """Eine Buchung; None auch, wenn sie zu einem Haus gehört, das der Benutzer nicht hat. tenants: wie bei listing."""
    params = {"id": booking_id}
    return (await conn.execute(text(
        f"SELECT {LIST_COLUMNS.format(party=_party(tenants, params))} {_list_from(scope, params)} "
        f"WHERE b.id = :id AND {scope.where('b.house_id', params)}"), params)).one_or_none()


async def years(conn: AsyncConnection, *, scope: Scope) -> list[int]:
    """Jahre, in denen es Buchungen gibt, absteigend; mindestens das laufende."""
    params: dict = {}
    found = {row[0] for row in await conn.execute(text(
        "SELECT DISTINCT extract(year FROM b.booked_on)::int FROM bookings b "
        f"WHERE {scope.where('b.house_id', params)}"), params)}
    return sorted(found | {date.today().year}, reverse=True)


async def save(conn: AsyncConnection, booking_id: int | None, *, scope: Scope, booked_on: date | None,
               house_id: int | None, unit_id: int | None, category: str, amount: Decimal | None, label: str, party: str,
               cost_type_id: int | None = None, document_id: int | None = None, user_id: int | None = None,
               rent_cold: Decimal | None = None, rent_nk: Decimal | None = None, rent_heat: Decimal | None = None,
               rent_month: date | None = None, credit: bool = False, cost_year: int | None = None,
               document_page: int | None = None, split_of: int | None = None, document_linked: bool = False,
               tenants: Scope = ALL) -> int:
    """Buchung anlegen oder ändern. amount ist der Betrag ohne Vorzeichen; das Vorzeichen folgt aus der Art.

    tenants: die Häuser mit dem Modul Objekt. Wer es am Haus der Buchung nicht hat, bekommt den Namen des Mieters
    nicht ins Formular (_party) und schickt ihn deshalb nicht mit: Beim Ändern bleibt er dann, wie er war.

    credit kehrt es um: die Gutschrift eines Versorgers bei einer Ausgabe, die Rückzahlung bei einer Einnahme (nicht
    bei der Miete). cost_year ist das Abrechnungsjahr von Betriebskosten, wenn es nicht das Jahr des Datums ist.

    Bei „miete“ teilt sich der Betrag in Kaltmiete und Vorauszahlungen. Fehlt die Aufteilung, wird sie aus dem
    laufenden Vertrag der Wohnung genommen (im Verhältnis seiner Miete).

    document_linked: Der Beleg kommt von dem Eintrag, aus dem die Buchung entsteht (Forderung, Arbeit), nicht aus der
    Auswahl vorhandener Dokumente (access.kept_document)."""
    if category not in CATEGORIES:
        raise estate.Invalid("Bitte eine Art wählen.")
    if booked_on is None:
        raise estate.Invalid("Bitte das Datum angeben.")
    lease_id = None
    if unit_id is not None:
        found = (await conn.execute(text("SELECT house_id FROM units WHERE id = :id"), {"id": unit_id})).scalar_one_or_none()
        if found is None:
            raise scope.unknown(estate.Invalid("Diese Wohnung gibt es nicht."))
        house_id = found
    if house_id is not None:
        scope.check(house_id)
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :id"), {"id": house_id})).first():
        raise estate.Invalid("Bitte ein Haus wählen.")
    if scope.limited:  # das Haus steht fest und ist seins; die Buchung (beim Ändern) und der Beleg gehören dazu
        current = None
        if booking_id is not None:
            await access.require(conn, scope, "booking", booking_id)
            current = (await conn.execute(text("SELECT document_id FROM bookings WHERE id = :id"),
                                          {"id": booking_id})).scalar_one_or_none()
        kept = await access.kept_document(conn, scope, document_id, current, linked=document_linked)
        if kept != document_id:
            document_id, document_page = kept, None
    income = CATEGORIES[category][1]
    if category == "miete":
        if unit_id is None:
            raise estate.Invalid("Eine Miete gehört zu einer Wohnung. Bitte die Wohnung wählen.")
        rent_month = fmt.month_start(rent_month or booked_on)
        lease = (await conn.execute(text(
            "SELECT l.id FROM leases l WHERE l.unit_id = :u AND l.start_on <= :end AND NOT l.start_unknown "
            "AND (l.end_on IS NULL OR l.end_on >= :start) ORDER BY l.start_on DESC, l.id DESC LIMIT 1"),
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
            total = (due.cold + due.extra + due.nk + due.heat) if due else ZERO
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
        cost_type_id = cost_year = None
    if cost_year is not None and not 1950 <= cost_year <= 2200:
        raise estate.Invalid("Bitte das Abrechnungsjahr vierstellig angeben.")
    if cost_year == booked_on.year:
        cost_year = None
    signed = fmt.cents(amount) if income else -fmt.cents(amount)
    if credit and category != "miete":
        signed = -signed
    values = {"on": booked_on, "house": house_id, "unit": unit_id, "lease": lease_id, "category": category,
              "amount": signed, "cold": rent_cold, "nk": rent_nk,
              "heat": rent_heat, "month": rent_month, "label": label.strip(), "party": party.strip(),
              "cost_type": cost_type_id, "document": document_id, "cost_year": cost_year,
              "page": document_page if document_id and document_page and document_page > 0 else None}
    if category == "miete" and lease_id is not None and booking_id is None:
        # eine Miete von Hand: Der Monat ist damit bezahlt. Eine vorhandene Buchung zu ändern (Beleg anhängen)
        # lässt das Kennzeichen stehen: Bei einer Teilzahlung bleibt der Rest offen
        await conn.execute(text("DELETE FROM rent_unpaid WHERE lease_id = :l AND month = :m"),
                           {"l": lease_id, "m": rent_month})
    if booking_id is not None and not tenants.allows(house_id):
        hidden = (await conn.execute(text("SELECT party FROM bookings WHERE id = :id AND lease_id IS NOT NULL"),
                                     {"id": booking_id})).scalar_one_or_none()
        if hidden is not None:
            values["party"] = hidden
    if booking_id is None:
        return (await conn.execute(text(
            "INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, "
            "rent_heat, rent_month, label, party, cost_type_id, document_id, cost_year, document_page, split_of, "
            "created_by) VALUES (:on, :house, :unit, :lease, :category, :amount, :cold, :nk, :heat, :month, :label, "
            ":party, :cost_type, :document, :cost_year, :page, :split, :user) "
            "RETURNING id"), {**values, "user": user_id, "split": split_of})).scalar_one()
    await conn.execute(text(
        "UPDATE bookings SET booked_on = :on, house_id = :house, unit_id = :unit, lease_id = :lease, "
        "category = :category, amount = :amount, rent_cold = :cold, rent_nk = :nk, rent_heat = :heat, "
        "rent_month = :month, label = :label, party = :party, cost_type_id = :cost_type, document_id = :document, "
        "cost_year = :cost_year, document_page = :page, auto = false WHERE id = :id"), {**values, "id": booking_id})  # von Hand geändert: folgt nicht mehr dem Vertrag
    return booking_id


async def parts(conn: AsyncConnection, row, *, scope: Scope) -> list:
    """Die anderen Buchungen, die aus demselben Beleg aufgeteilt wurden, soweit sie zu den Häusern des Benutzers
    gehören (ein Teil kann nachträglich in ein anderes Haus gewandert sein)."""
    params: dict = {"head": row.split_of or row.id, "id": row.id}
    return (await conn.execute(text(
        "SELECT b.id, b.category, b.amount, b.label, b.document_page, c.name AS cost_type FROM bookings b "
        "LEFT JOIN cost_types c ON c.id = b.cost_type_id WHERE (b.split_of = :head OR b.id = :head) AND b.id <> :id "
        f"AND {scope.where('b.house_id', params)} ORDER BY b.id"), params)).all()


async def documents(conn: AsyncConnection, booking_id: int, *, scope: Scope) -> list:
    """Weitere Belege einer Buchung (Korrekturrechnung, Änderungsbescheid)."""
    params = {"b": booking_id}
    return (await conn.execute(text(
        "SELECT d.id, d.name, d.ext, d.house_id, x.page FROM booking_documents x JOIN documents d ON d.id = x.document_id "
        f"WHERE x.booking_id = :b AND {scope.where('d.house_id', params)} ORDER BY d.name, d.id"), params)).all()


async def add_document(conn: AsyncConnection, booking_id: int, document_id: int, page: int | None) -> None:
    """Einen Beleg anhängen; der erste steht an der Buchung selbst."""
    page = page if page and page > 0 else None
    main = (await conn.execute(text("SELECT document_id FROM bookings WHERE id = :b"), {"b": booking_id})).one_or_none()
    if main is None or not (await conn.execute(text("SELECT 1 FROM documents WHERE id = :d"), {"d": document_id})).first():
        raise estate.Invalid("Diesen Beleg gibt es nicht.")
    if main.document_id is None:
        await conn.execute(text("UPDATE bookings SET document_id = :d, document_page = :p WHERE id = :b"),
                           {"b": booking_id, "d": document_id, "p": page})
    elif main.document_id != document_id:
        await conn.execute(text(
            "INSERT INTO booking_documents (booking_id, document_id, page) VALUES (:b, :d, :p) "
            "ON CONFLICT (booking_id, document_id) DO UPDATE SET page = excluded.page"),
            {"b": booking_id, "d": document_id, "p": page})


async def remove_document(conn: AsyncConnection, booking_id: int, document_id: int) -> None:
    await conn.execute(text("DELETE FROM booking_documents WHERE booking_id = :b AND document_id = :d"),
                       {"b": booking_id, "d": document_id})


async def delete(conn: AsyncConnection, booking_id: int, user_id: int | None = None) -> None:
    """Buchung löschen. Eine gelöschte Miete gilt als nicht gezahlt, sonst würde sie gleich wieder gebucht."""
    row = (await conn.execute(text(
        "DELETE FROM bookings WHERE id = :id RETURNING category, lease_id, rent_month"), {"id": booking_id})).one_or_none()
    if row is not None and row.category == "miete" and row.lease_id is not None and row.rent_month is not None:
        await rents.mark_unpaid(conn, row.lease_id, row.rent_month, user_id)


# --- Mieten eines Monats ---------------------------------------------------------------------------------------------

async def rent_months(conn: AsyncConnection, lease_id: int, start: date, end: date) -> tuple[int, int]:
    """(gebuchte, fällige) Monatsmieten des Vertrags im Zeitraum. Fällig ist ein Monat ab seinem Buchungstag
    (rents.due_on: Zahltag des Vertrags, im ersten Monat frühestens der Mietbeginn)."""
    row = (await conn.execute(text(
        "SELECT l.start_on, l.end_on, l.pay_day, l.pay_day_from, (SELECT count(*) FROM bookings b "
        "WHERE b.category = 'miete' AND b.lease_id = l.id AND b.rent_month BETWEEN :start AND :end) AS paid "
        "FROM leases l WHERE l.id = :id"),
        {"id": lease_id, "start": fmt.month_start(start), "end": end})).one_or_none()
    if row is None:
        return 0, 0
    first, last = max(row.start_on, start), min(row.end_on or end, end)
    today = date.today()
    due = [month for month in (fmt.months_in(first, last) if first <= last else [])
           if rents.due_on(month, row.pay_day, row.start_on, row.end_on, row.pay_day_from) <= today]
    return row.paid, len(due)


# --- Zeiträume der Übersicht -----------------------------------------------------------------------------------------


def _is_year(key: str) -> bool:
    """Vier ASCII-Ziffern. str.isdigit() allein lässt Zeichen wie „²“ durch, an denen int() scheitert."""
    return len(key) == 4 and key.isascii() and key.isdigit()

@dataclass
class Period:
    key: str
    label: str  # im Umschalter
    title: str  # in Sätzen: „12 Mon.“, „2026“
    start: date
    end: date
    before: tuple[date, date] | None = None  # Vergleichszeitraum davor
    options: list[tuple[str, str]] = field(default_factory=list)
    years: list[int] = field(default_factory=list)  # alle wählbaren Jahre, das laufende zuerst

    @property
    def link(self) -> str:
        """Anhang für Verweise auf andere Seiten, damit der gewählte Zeitraum mitgeht („?zeitraum=2019“)."""
        return "" if self.key == "12m" else f"?zeitraum={self.key}"

    @property
    def year(self) -> int | None:
        """Das gewählte Jahr, wenn es nicht schon als eigener Knopf dasteht."""
        return int(self.key) if _is_year(self.key) and self.key not in {key for key, _ in self.options} else None

    @property
    def custom(self) -> bool:
        """Eine frei gewählte Zeitspanne (Von – Bis), kein Knopf und kein einzelnes Jahr."""
        return self.key not in ("12m", "gesamt") and not _is_year(self.key)

    @property
    def bounded(self) -> bool:
        """Ein bestimmtes Jahr oder eine Zeitspanne: grenzt auch Listen ein."""
        return self.key not in ("12m", "gesamt")


def _span(key: str, today: date, earliest: date | None) -> tuple[date, date] | None:
    """Beginn und Ende einer Zeitspanne: „2025-2026“ (ganze Jahre) oder „2025-03-01_2026-06-30“ (Tage). Fehlt bei
    Tagen eine Seite, reicht sie bis zum Beginn der Daten bzw. zum laufenden Monat. Vertauschtes wird gedreht."""
    if match := re.fullmatch(r"([0-9]{4})-([0-9]{4})", key):
        low, high = sorted(map(int, match.groups()))
        if low < 1900 or low > today.year + 1:
            return None
        return date(low, 1, 1), date(min(high, today.year + 1), 12, 31)
    since, mark, until = key.partition("_")
    if not mark or not (since or until):
        return None
    try:
        start = date.fromisoformat(since) if since else earliest or date(today.year, 1, 1)
        end = date.fromisoformat(until) if until else fmt.month_end(today)
    except ValueError:
        return None
    start, end = sorted((start, end))
    if end.year < 1900 or start.year > today.year + 1:
        return None
    return max(start, date(1900, 1, 1)), min(end, date(today.year + 1, 12, 31))


def _span_before(start: date, end: date) -> tuple[date, date]:
    """Der gleich lange Zeitraum davor: bei ganzen Monaten ebenso viele Monate, sonst ebenso viele Tage."""
    last = start - timedelta(days=1)
    if start.day == 1 and end == fmt.month_end(end):
        return fmt.add_months(start, -len(fmt.months_in(start, end))), last
    return last - (end - start), last


def period(key: str, today: date, earliest: date | None) -> Period:
    """Zeitraum der Auswertungen: „12m“ (die letzten zwölf Monate bis Monatsende), ein Jahr oder „gesamt“.

    Als Knöpfe stehen das laufende und das vorige Jahr da; jedes Jahr seit dem ersten mit Daten (earliest) lässt
    sich aus der Liste wählen. Mit dem Jahreswechsel rückt das neue Jahr von selbst nach. Dazu kommt die freie
    Zeitspanne (_span); ihr Schlüssel wird vereinheitlicht: ein ganzes Jahr „2025“, ganze Jahre „2025-2026“, sonst
    beide Tage."""
    options = [("12m", "12 Monate"), (str(today.year), str(today.year)), (str(today.year - 1), str(today.year - 1)),
               ("gesamt", "Gesamt")]
    first = min(earliest.year, today.year - 1) if earliest else today.year - 1
    years = list(range(today.year, max(first, 1900) - 1, -1))
    if span := _span(key, today, earliest):
        start, end = span
        if (start.month, start.day, end.month, end.day) != (1, 1, 12, 31):
            whole = start.day == 1 and end == fmt.month_end(end)  # ganze Monate: „03.2025–06.2026“
            title = f"{start:%m.%Y}–{end:%m.%Y}" if whole else f"{fmt.day(start)} – {fmt.day(end)}"
            return Period(f"{start}_{end}", title, title, start, end, _span_before(start, end), options, years)
        if start.year != end.year:
            title = f"{start.year}–{end.year}"
            return Period(f"{start.year}-{end.year}", title, title, start, end, _span_before(start, end), options, years)
        key = str(start.year)  # genau ein Jahr
    if _is_year(key) and 1900 <= int(key) <= today.year + 1:
        year = int(key)
        if year not in years:  # ein Jahr außerhalb der Daten, von Hand aufgerufen
            years = sorted({*years, year}, reverse=True)
        return Period(key, key, key, date(year, 1, 1), date(year, 12, 31),
                      (date(year - 1, 1, 1), date(year - 1, 12, 31)), options, years)
    if key == "gesamt":
        start = earliest or date(today.year, 1, 1)
        return Period(key, "Gesamt", "gesamt", start, fmt.month_end(today), None, options, years)
    end = fmt.month_end(today)
    start = fmt.add_months(today, -11)
    return Period("12m", "12 Monate", "12 Mon.", start, end,
                  (fmt.add_months(start, -12), start - timedelta(days=1)), options, years)


async def earliest(conn: AsyncConnection, house_id: int | None = None, *, scope: Scope) -> date | None:
    """Beginn des Zeitraums „Gesamt“: je Haus „Auswertung ab“, sonst der früheste Tag, zu dem es etwas gibt (Kauf,
    Mietbeginn oder Buchung); über alle Häuser des Benutzers der früheste davon."""
    params = {"h": house_id}
    return (await conn.execute(text(
        "SELECT min(coalesce(h.stats_from, least(h.purchased_on, "
        "(SELECT min(b.booked_on) FROM bookings b WHERE b.house_id = h.id), "
        "(SELECT min(l.start_on) FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = h.id "
        "AND NOT l.start_unknown)))) FROM houses h WHERE (CAST(:h AS bigint) IS NULL OR h.id = :h) "
        f"AND {scope.where('h.id', params)}"), params)).scalar_one()
