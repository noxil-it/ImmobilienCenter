"""Mieten: Die Monatsmiete eines laufenden Vertrags gilt als eingegangen und wird von selbst gebucht.

Gebucht wird ab Mietbeginn, je Monat an seinem Buchungstag: dem Zahltag des Vertrags (leases.pay_day, Vorgabe der
Monatserste), im ersten Monat frühestens dem Mietbeginn, im letzten spätestens dem Mietende. Vorher erscheint der
Monat als „fällig am …“; eine Buchung mit Datum in der Zukunft entsteht nicht.
Der Zahltag kann „gültig ab“ einem Monat sein (leases.pay_day_from): Für die Monate davor gilt der Monatserste, und was
dort schon gebucht ist, behält sein Datum. So verschiebt ein geänderter Zahltag keine vergangenen Monate.
Beginnt oder endet der Vertrag im Monat, oder gilt eine neue Miete ab einem Tag mitten im Monat, wird der Monat
anteilig nach Tagen gebucht (je Bestandteil gerundet; der Betrag ist die Summe der Bestandteile).
Hat das Haus ein Datum „Auswertung ab“, beginnen die Mieten mit dessen Monat: Für die Jahre davor sind auch keine
Ausgaben erfasst.
Eine so entstandene Buchung (bookings.auto) folgt dem Vertrag: Ändern sich Miete, Zahltag, Mietbeginn oder Mietende,
zieht sie nach. Wird sie von Hand geändert, bleibt sie, wie sie ist.

Offene Mieten stehen in rent_unpaid, je Vertrag und Monat:
- nicht gezahlt: Der Monat ist gekennzeichnet und hat keine Buchung.
- teilweise: Der Monat ist gekennzeichnet, und seine Buchung trägt, was bisher beglichen ist (aufgeteilt auf
  Kaltmiete, Nebenkosten und Heizung im Verhältnis der Miete). Offen ist der Rest bis zur Miete laut Vertrag.
- verrechnet: Was nicht gezahlt, sondern mit einem Guthaben des Mieters oder mit der Kaution verrechnet ist, zählt
  als beglichen und steht im Betrag der Buchung; bookings.rent_credit und bookings.rent_deposit halten fest, wie viel
  davon verrechnet ist. Weder wird eine Gegenbuchung angelegt noch die Kaution im Vertrag gemindert.
"""

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt
from app.access import Scope

# Was laut Vertrag fällig ist: je Vertrag und Monat bis :until. first/last sind die Tage des Monats, an denen der
# Vertrag läuft; jeder Mietstand zählt mit den Tagen, an denen er darin gilt (der erste auch vor seinem Datum).
# before_from: Der Monat liegt vor „gültig ab“ des Zahltags.
EXPECTED = """
    SELECT l.id AS lease_id, l.unit_id, u.house_id, l.tenant, m.month,
           least(greatest(m.month + CASE WHEN s.before_from THEN 0 ELSE l.pay_day - 1 END, s.first), s.last) AS due_on,
           s.first AS first_day, s.last AS last_day, s.before_from,
           t.cold, t.nk, t.heat, t.cold + t.nk + t.heat AS total
    FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id
    CROSS JOIN LATERAL (
        SELECT g::date AS month, (g + interval '1 month' - interval '1 day')::date AS last
        FROM generate_series(date_trunc('month', greatest(l.start_on, coalesce(h.stats_from, l.start_on))::timestamp),
                             date_trunc('month', least(coalesce(l.end_on, CAST(:until AS date)),
                                                       CAST(:until AS date))::timestamp), interval '1 month') g) m
    CROSS JOIN LATERAL (
        SELECT greatest(l.start_on, m.month) AS first, least(coalesce(l.end_on, m.last), m.last) AS last,
               coalesce(m.month < l.pay_day_from, false) AS before_from) s
    CROSS JOIN LATERAL (
        SELECT round(sum((p.cold + p.extra) * p.days) / (m.last - m.month + 1), 2) AS cold,
               round(sum(p.nk * p.days) / (m.last - m.month + 1), 2) AS nk,
               round(sum(p.heat * p.days) / (m.last - m.month + 1), 2) AS heat
        FROM (SELECT x.cold, x.extra, x.nk, x.heat,
                     least(coalesce(lead(x.valid_from) OVER w - 1, s.last), s.last)
                     - greatest(CASE WHEN row_number() OVER w = 1 THEN s.first ELSE x.valid_from END, s.first)
                     + 1 AS days
              FROM lease_terms x WHERE x.lease_id = l.id WINDOW w AS (ORDER BY x.valid_from)) p
        WHERE p.days > 0) t
    WHERE t.cold + t.nk + t.heat > 0 AND NOT l.start_unknown
"""
# dasselbe, nur die Monate, deren Buchungstag erreicht ist
DUE = f"SELECT * FROM ({EXPECTED}) x WHERE x.due_on <= CAST(:until AS date)"
LOCK = 20261220  # nur ein Abgleich zur selben Zeit
BOOKING = "b.category = 'miete' AND b.lease_id = e.lease_id AND b.rent_month = e.month"
MARK = "n.lease_id = e.lease_id AND n.month = e.month"
# Datum einer vorhandenen Buchung: vor „gültig ab“ des Zahltags bleibt es (dort galt ein früherer Zahltag), nur
# innerhalb der Tage, an denen der Vertrag läuft
BOOKED_ON = "CASE WHEN e.before_from THEN least(greatest(b.booked_on, e.first_day), e.last_day) ELSE e.due_on END"

# Wie eine Miete beglichen wird -> Spalte der Buchung, die eine Verrechnung festhält
HOW = {"zahlung": None, "guthaben": "rent_credit", "kaution": "rent_deposit"}
OFFSETS = {"rent_credit": "Guthaben", "rent_deposit": "Kaution"}
ZERO = Decimal(0)
NOTE = re.compile(r" · (Teilzahlung|verrechnet mit)\b.*$")


def due_on(month_start: date, pay_day: int, start_on: date, end_on: date | None,
           pay_day_from: date | None = None) -> date:
    """Buchungstag eines Monats (wie in EXPECTED): der Zahltag, innerhalb der Tage, an denen der Vertrag läuft. Vor
    pay_day_from („gültig ab“) ist es der Monatserste."""
    if pay_day_from is not None and month_start < pay_day_from:
        pay_day = 1
    last = min(end_on or date.max, fmt.month_end(month_start))
    return min(max(month_start.replace(day=pay_day), start_on), last)


def _invalid(message: str) -> Exception:
    from app.estate import Invalid  # estate lädt dieses Modul, deshalb erst hier

    return Invalid(message)


async def sync(conn: AsyncConnection, today: date | None = None) -> None:
    """Die automatischen Mietbuchungen an Verträge und Kennzeichen angleichen."""
    params = {"until": today or date.today()}
    await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
    # Kennzeichen außerhalb der Laufzeit des Vertrags haben keinen Sinn mehr
    await conn.execute(text(
        "DELETE FROM rent_unpaid n USING leases l WHERE l.id = n.lease_id AND (n.month > coalesce(l.end_on, 'infinity') "
        "OR n.month < date_trunc('month', l.start_on::timestamp)::date)"))
    # ebenso, wenn die Buchung des Monats die Miete inzwischen deckt (etwa nach einer gesenkten Miete)
    await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        DELETE FROM rent_unpaid n USING e, bookings b WHERE {MARK} AND {BOOKING} AND b.amount >= e.total"""), params)
    # weg: Vertrag gelöscht, Monat liegt nicht mehr in der Laufzeit, sein Buchungstag ist noch nicht erreicht, oder er
    # ist als nicht gezahlt gekennzeichnet
    await conn.execute(text(f"""
        WITH e AS ({DUE})
        DELETE FROM bookings b WHERE b.category = 'miete' AND b.auto AND (
            b.lease_id IS NULL
            OR NOT EXISTS (SELECT 1 FROM e WHERE e.lease_id = b.lease_id AND e.month = b.rent_month)
            OR EXISTS (SELECT 1 FROM rent_unpaid n WHERE n.lease_id = b.lease_id AND n.month = b.rent_month))"""), params)
    # nachziehen: Miete, Mieter, Zahltag oder Mietbeginn haben sich geändert
    await conn.execute(text(f"""
        WITH e AS ({DUE})
        UPDATE bookings b SET booked_on = {BOOKED_ON}, house_id = e.house_id, unit_id = e.unit_id, party = e.tenant,
               amount = e.total, rent_cold = e.cold, rent_nk = e.nk, rent_heat = e.heat
        FROM e WHERE b.auto AND {BOOKING}
          AND (b.booked_on, b.house_id, b.unit_id, b.party, b.rent_cold, b.rent_nk, b.rent_heat)
              IS DISTINCT FROM ({BOOKED_ON}, e.house_id, e.unit_id, e.tenant, e.cold, e.nk, e.heat)"""), params)
    # buchen, was fehlt; eine Buchung von Hand für denselben Monat bleibt die einzige
    await conn.execute(text(f"""
        WITH e AS ({DUE})
        INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, rent_heat,
                              rent_month, label, party, auto)
        SELECT e.due_on, e.house_id, e.unit_id, e.lease_id, 'miete', e.total, e.cold, e.nk, e.heat,
               e.month, 'Miete ' || (CAST(:names AS text[]))[extract(month FROM e.month)::int], e.tenant, true
        FROM e WHERE NOT EXISTS (SELECT 1 FROM rent_unpaid n WHERE {MARK})
        ON CONFLICT (lease_id, rent_month) WHERE category = 'miete' AND rent_month IS NOT NULL DO NOTHING"""),
        {**params, "names": list(fmt.MONTHS)})


async def month(conn: AsyncConnection, month_start: date, today: date, *, scope: Scope, tenants: Scope) -> list:
    """Die Mieten eines Monats: was laut Vertrag fällig ist, dazu die Buchung und der Stand (state): booked – gebucht,
    partial – teilweise beglichen (rest ist offen), unpaid – nicht gezahlt, due – Buchungstag noch nicht erreicht.
    EXPECTED selbst bleibt ungefiltert (rents.sync braucht alle Häuser); der Filter steht außen. tenants: die Häuser,
    an denen der Benutzer das Modul Objekt hat; nur dort kommt der Name des Mieters mit (sonst leer)."""
    params = {"until": max(today, fmt.month_end(month_start)), "month": month_start}
    return list((await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        SELECT e.lease_id, e.unit_id, e.house_id, {tenants.only("e.house_id", "e.tenant", params, "''")} AS tenant,
               e.month, e.due_on, e.cold, e.nk, e.heat, e.total,
               h.name AS house_name, u.label AS unit_label, b.id AS booking_id, b.booked_on, b.amount, b.auto,
               b.rent_cold, b.rent_nk, b.rent_heat, coalesce(b.rent_credit, 0) AS credit,
               coalesce(b.rent_deposit, 0) AS deposit, (n.lease_id IS NOT NULL) AS unpaid,
               CASE WHEN n.lease_id IS NULL THEN 0 ELSE greatest(e.total - coalesce(b.amount, 0), 0) END AS rest,
               CASE WHEN b.id IS NOT NULL AND n.lease_id IS NOT NULL AND b.amount < e.total THEN 'partial'
                    WHEN b.id IS NOT NULL THEN 'booked' WHEN n.lease_id IS NOT NULL THEN 'unpaid' ELSE 'due' END AS state
        FROM e JOIN units u ON u.id = e.unit_id JOIN houses h ON h.id = e.house_id
        LEFT JOIN bookings b ON {BOOKING}
        LEFT JOIN rent_unpaid n ON {MARK}
        WHERE e.month = :month AND {scope.where("e.house_id", params)}
        ORDER BY h.name, u.sort, u.label, e.due_on, e.lease_id"""), params)).all())


async def unpaid(conn: AsyncConnection, today: date, *, scope: Scope, tenants: Scope) -> list:
    """Alle offenen Mieten, die älteste zuerst: total ist die Miete laut Vertrag, paid das bisher Beglichene (bei
    einer Teilzahlung), rest das Offene. tenants: wie bei month."""
    params = {"until": today}
    return list((await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        SELECT e.lease_id, e.unit_id, e.house_id, {tenants.only("e.house_id", "e.tenant", params, "''")} AS tenant,
               e.month, e.total, coalesce(b.amount, 0) AS paid,
               e.total - coalesce(b.amount, 0) AS rest, h.name AS house_name, u.label AS unit_label
        FROM rent_unpaid n JOIN e ON {MARK}
        JOIN units u ON u.id = e.unit_id JOIN houses h ON h.id = e.house_id
        LEFT JOIN bookings b ON {BOOKING}
        WHERE e.total > coalesce(b.amount, 0) AND {scope.where("e.house_id", params)}
        ORDER BY e.month, h.name, u.sort, u.label, e.lease_id"""), params)).all())


async def unpaid_count(conn: AsyncConnection, *, scope: Scope) -> int:
    """Zahl der offenen Monate, ganz oder zum Teil (ohne die vor „Auswertung ab“ des Hauses)."""
    params: dict = {}
    return (await conn.execute(text(
        "SELECT count(*) FROM rent_unpaid n JOIN leases l ON l.id = n.lease_id JOIN units u ON u.id = l.unit_id "
        "JOIN houses h ON h.id = u.house_id "
        "WHERE (h.stats_from IS NULL OR n.month >= date_trunc('month', h.stats_from::timestamp)::date) "
        f"AND {scope.where('u.house_id', params)}"), params)).scalar_one()


async def _due(conn: AsyncConnection, lease_id: int, first: date, last: date, today: date) -> list:
    """Die fälligen Monate eines Vertrags im Zeitraum (Buchungstag erreicht), mit Buchung und Kennzeichen."""
    return list((await conn.execute(text(f"""
        WITH e AS ({DUE})
        SELECT e.*, b.id AS booking_id, b.amount, b.auto, b.label, b.rent_credit, b.rent_deposit,
               (n.lease_id IS NOT NULL) AS unpaid
        FROM e LEFT JOIN bookings b ON {BOOKING} LEFT JOIN rent_unpaid n ON {MARK}
        WHERE e.lease_id = :l AND e.month BETWEEN :first AND :last ORDER BY e.month"""),
        {"until": today, "l": lease_id, "first": fmt.month_start(first), "last": last})).all())


async def mark_unpaid(conn: AsyncConnection, lease_id: int, month_start: date, user_id: int | None,
                      today: date | None = None) -> str | None:
    """Eine Monatsmiete als nicht gezahlt kennzeichnen; ihre Buchung entfällt, auch eine Teilzahlung oder
    Verrechnung. Liefert den Namen des Mieters, oder None, wenn für den Vertrag in dem Monat keine Miete fällig oder
    ihr Buchungstag noch nicht erreicht ist."""
    month_start = fmt.month_start(month_start)
    rows = await _due(conn, lease_id, month_start, month_start, today or date.today())
    if not rows:
        return None
    await conn.execute(text(
        "INSERT INTO rent_unpaid (lease_id, month, marked_by) VALUES (:l, :m, :u) ON CONFLICT DO NOTHING"),
        {"l": lease_id, "m": month_start, "u": user_id})
    await conn.execute(text(
        "DELETE FROM bookings WHERE category = 'miete' AND lease_id = :l AND rent_month = :m"),
        {"l": lease_id, "m": month_start})
    return rows[0].tenant


async def mark_unpaid_range(conn: AsyncConnection, lease_id: int, first: date | None, last: date | None,
                            user_id: int | None, today: date | None = None) -> tuple[int, int]:
    """Alle Monate von first bis last als nicht gezahlt kennzeichnen. Monate außerhalb der Laufzeit und solche, deren
    Buchungstag noch nicht erreicht ist, bleiben aus; von Hand gebuchte Monate (auch Teilzahlungen und Verrechnungen)
    bleiben, wie sie sind. Liefert (gekennzeichnete, von Hand gebuchte) Monate."""
    first, last = _range(first, last)
    rows = [row for row in await _due(conn, lease_id, first, last, today or date.today()) if not row.unpaid]
    months = [row.month for row in rows if row.booking_id is None or row.auto]
    if months:
        await conn.execute(text(
            "INSERT INTO rent_unpaid (lease_id, month, marked_by) SELECT :l, unnest(CAST(:months AS date[])), :u "
            "ON CONFLICT DO NOTHING"), {"l": lease_id, "months": months, "u": user_id})
        await conn.execute(text(
            "DELETE FROM bookings WHERE category = 'miete' AND auto AND lease_id = :l AND rent_month = ANY(:months)"),
            {"l": lease_id, "months": months})
    return len(months), len(rows) - len(months)


async def mark_paid(conn: AsyncConnection, lease_id: int, month_start: date, today: date | None = None) -> None:
    """Das Kennzeichen zurücknehmen: Die Miete wird wieder gebucht, eine Teilzahlung gilt als vollständig."""
    await mark_paid_range(conn, lease_id, month_start, month_start, today)


async def mark_paid_range(conn: AsyncConnection, lease_id: int, first: date | None, last: date | None,
                          today: date | None = None) -> int:
    """Die Kennzeichen von first bis last zurücknehmen. Liefert die Zahl der Monate, die offen waren."""
    first, last = _range(first, last)
    today = today or date.today()
    count = 0
    for row in await _due(conn, lease_id, first, last, today):
        if row.unpaid and row.booking_id is not None and row.amount < row.total:
            await _settle(conn, row, row.total - row.amount, None, None)
            count += 1
    count += len((await conn.execute(text(
        "DELETE FROM rent_unpaid WHERE lease_id = :l AND month BETWEEN :first AND :last RETURNING month"),
        {"l": lease_id, "first": first, "last": last})).all())
    await sync(conn, today)
    return count


def _range(first: date | None, last: date | None) -> tuple[date, date]:
    if first is None or last is None:
        raise _invalid("Bitte den Zeitraum angeben (von Monat, bis Monat).")
    first, last = fmt.month_start(first), fmt.month_start(last)
    if last < first:
        raise _invalid("Das Ende des Zeitraums liegt vor seinem Beginn.")
    return first, last


async def pay(conn: AsyncConnection, lease_id: int, month_start: date, amount: Decimal | None, how: str = "zahlung",
              user_id: int | None = None, today: date | None = None) -> tuple[Decimal, Decimal]:
    """Eine Miete ganz oder zum Teil begleichen: gezahlt, oder verrechnet mit Guthaben oder Kaution (how).

    Ist der Monat offen (nicht gezahlt oder teilweise), kommt der Betrag zum bisher Beglichenen dazu; ohne Betrag der
    ganze Rest. Ist er gebucht, heißt „zahlung“: Gezahlt wurde nur dieser Betrag, der Rest ist offen. Eine
    Verrechnung an einer gebuchten Miete ändert deren Betrag nicht, sie hält nur fest, wie viel davon verrechnet ist
    (ohne Betrag: alles, was nicht schon verrechnet ist). Liefert (Betrag, offener Rest)."""
    if how not in HOW:
        raise _invalid("Unbekannte Art der Zahlung.")
    month_start = fmt.month_start(month_start)
    rows = await _due(conn, lease_id, month_start, month_start, today or date.today())
    if not rows:
        raise _invalid("Für diesen Monat ist bei dem Vertrag keine Miete fällig.")
    row = rows[0]
    if amount is not None:
        amount = fmt.cents(amount)
        if amount <= 0:
            raise _invalid("Bitte einen Betrag größer als 0 angeben.")
    settled = row.amount or ZERO
    offsets = (row.rent_credit or ZERO) + (row.rent_deposit or ZERO)
    if row.unpaid or row.booking_id is None:
        rest = row.total - settled
        if rest <= 0:
            raise _invalid("Die Miete ist schon beglichen.")
        amount = amount or rest
        if amount > rest:
            raise _invalid(f"Offen sind nur noch {fmt.eur2(rest)}.")
        return amount, await _settle(conn, row, amount, HOW[how], user_id)
    if how == "zahlung":
        if amount is None:
            raise _invalid("Bitte den gezahlten Betrag angeben.")
        if amount + offsets >= row.total:
            raise _invalid(f"Die Miete beträgt {fmt.eur2(row.total)}; mit diesem Betrag bleibt nichts offen.")
        return amount, await _settle(conn, row, amount + offsets - settled, None, user_id)
    free = settled - offsets
    amount = amount or free
    if free <= 0 or amount > free:
        raise _invalid("Die Miete ist schon ganz verrechnet." if free <= 0 else
                       f"Verrechnen lassen sich höchstens {fmt.eur2(free)}.")
    values = {"rent_credit": row.rent_credit, "rent_deposit": row.rent_deposit}
    values[HOW[how]] += amount
    await conn.execute(text(
        f"UPDATE bookings SET {HOW[how]} = :value, label = :label, auto = false WHERE id = :id"),
        {"value": values[HOW[how]], "label": _label(row.label, False, values), "id": row.booking_id})
    return amount, ZERO


async def _settle(conn: AsyncConnection, row, change: Decimal, column: str | None, user_id: int | None) -> Decimal:
    """Das Beglichene eines Monats um change ändern (column: als Verrechnung in dieser Spalte) und Buchung und
    Kennzeichen danach richten. row ist eine Zeile aus _due. Liefert den offenen Rest."""
    settled = (row.amount or ZERO) + change
    values = {name: getattr(row, name) or ZERO for name in OFFSETS}
    if column:
        values[column] += change
    rest = max(row.total - settled, ZERO)
    if rest:
        # verhältnisgleich auf die Bestandteile; die Kaltmiete trägt die Rundung
        nk, heat = fmt.cents(settled * row.nk / row.total), fmt.cents(settled * row.heat / row.total)
        cold = settled - nk - heat
    else:
        cold, nk, heat = row.cold, row.nk, row.heat
    # vollständig und nichts verrechnet: wieder eine Buchung, die dem Vertrag folgt
    params = {"amount": settled, "cold": cold, "nk": nk, "heat": heat, "credit": values["rent_credit"],
              "deposit": values["rent_deposit"], "auto": not rest and not any(values.values()),
              "label": _label(row.label or f"Miete {fmt.MONTHS[row.month.month - 1]}", bool(rest), values)}
    if row.booking_id is not None:
        await conn.execute(text(
            "UPDATE bookings SET amount = :amount, rent_cold = :cold, rent_nk = :nk, rent_heat = :heat, "
            "rent_credit = :credit, rent_deposit = :deposit, label = :label, auto = :auto WHERE id = :id"),
            {**params, "id": row.booking_id})
    else:
        await conn.execute(text(
            "INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, "
            "rent_heat, rent_credit, rent_deposit, rent_month, label, party, auto, created_by) VALUES (:on, :house, "
            ":unit, :lease, 'miete', :amount, :cold, :nk, :heat, :credit, :deposit, :month, :label, :party, :auto, "
            ":user)"),
            {**params, "on": row.due_on, "house": row.house_id, "unit": row.unit_id, "lease": row.lease_id,
             "month": row.month, "party": row.tenant, "user": user_id})
    if rest:
        await conn.execute(text(
            "INSERT INTO rent_unpaid (lease_id, month, marked_by) VALUES (:l, :m, :u) ON CONFLICT DO NOTHING"),
            {"l": row.lease_id, "m": row.month, "u": user_id})
    else:
        await conn.execute(text("DELETE FROM rent_unpaid WHERE lease_id = :l AND month = :m"),
                           {"l": row.lease_id, "m": row.month})
    return rest


def _label(label: str, partial: bool, offsets: dict) -> str:
    """Bezeichnung der Buchung mit dem Vermerk dahinter: „Miete März · Teilzahlung · verrechnet mit Kaution 200,00 €“."""
    notes = ["Teilzahlung"] if partial else []
    notes += [f"verrechnet mit {name} {fmt.eur2(offsets[column])}" for column, name in OFFSETS.items()
              if offsets.get(column)]
    return " · ".join([NOTE.sub("", label), *notes])[:200]
