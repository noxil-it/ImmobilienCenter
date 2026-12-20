"""Mieten: Die Monatsmiete eines laufenden Vertrags gilt als eingegangen und wird von selbst gebucht.

Ausgenommen sind Monate, die als nicht gezahlt gekennzeichnet sind (Tabelle rent_unpaid). Gebucht wird ab Mietbeginn
bis zum laufenden Monat, jeweils zum Monatsersten; beginnt oder endet der Vertrag im Monat, anteilig nach Tagen.
Hat das Haus ein Datum „Auswertung ab“, beginnen die Mieten mit dessen Monat: Für die Jahre davor sind auch keine
Ausgaben erfasst.
Eine so entstandene Buchung (bookings.auto) folgt dem Vertrag: Ändern sich Miete, Mietbeginn oder Mietende, zieht sie
nach. Wird sie von Hand geändert (etwa bei einer Teilzahlung), bleibt sie, wie sie ist.
"""

from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt

# Was laut Vertrag fällig ist: je Vertrag und Monat bis :until, mit der Miete, die am Monatsersten gilt
EXPECTED = """
    SELECT l.id AS lease_id, l.unit_id, u.house_id, l.tenant, m.month, greatest(l.start_on, m.month) AS first_day,
           round((t.cold + t.extra) * s.share, 2) AS cold, round(t.nk * s.share, 2) AS nk,
           round(t.heat * s.share, 2) AS heat
    FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id
    CROSS JOIN LATERAL (
        SELECT g::date AS month, (g + interval '1 month' - interval '1 day')::date AS last
        FROM generate_series(date_trunc('month', greatest(l.start_on, coalesce(h.stats_from, l.start_on))::timestamp),
                             date_trunc('month', least(coalesce(l.end_on, CAST(:until AS date)),
                                                       CAST(:until AS date))::timestamp), interval '1 month') g) m
    CROSS JOIN LATERAL (
        SELECT t.cold, t.extra, t.nk, t.heat FROM lease_terms t WHERE t.lease_id = l.id
        ORDER BY (t.valid_from <= m.month) DESC, CASE WHEN t.valid_from <= m.month THEN t.valid_from END DESC,
                 t.valid_from LIMIT 1) t
    CROSS JOIN LATERAL (
        SELECT (least(coalesce(l.end_on, m.last), m.last) - greatest(l.start_on, m.month) + 1)::numeric
               / (m.last - m.month + 1) AS share) s
    WHERE t.cold + t.extra + t.nk + t.heat > 0 AND NOT l.start_unknown
"""
LOCK = 20261220  # nur ein Abgleich zur selben Zeit


async def sync(conn: AsyncConnection, today: date | None = None) -> None:
    """Die automatischen Mietbuchungen an Verträge und Kennzeichen angleichen."""
    params = {"until": today or date.today()}
    await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
    # Kennzeichen außerhalb der Laufzeit des Vertrags haben keinen Sinn mehr
    await conn.execute(text(
        "DELETE FROM rent_unpaid n USING leases l WHERE l.id = n.lease_id AND (n.month > coalesce(l.end_on, 'infinity') "
        "OR n.month < date_trunc('month', l.start_on::timestamp)::date)"))
    # weg: Vertrag gelöscht, Monat liegt nicht mehr in der Laufzeit oder ist als nicht gezahlt gekennzeichnet
    await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        DELETE FROM bookings b WHERE b.category = 'miete' AND b.auto AND (
            b.lease_id IS NULL
            OR NOT EXISTS (SELECT 1 FROM e WHERE e.lease_id = b.lease_id AND e.month = b.rent_month)
            OR EXISTS (SELECT 1 FROM rent_unpaid n WHERE n.lease_id = b.lease_id AND n.month = b.rent_month))"""), params)
    # nachziehen: Miete, Mieter oder Mietbeginn haben sich geändert
    await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        UPDATE bookings b SET booked_on = e.first_day, house_id = e.house_id, unit_id = e.unit_id, party = e.tenant,
               amount = e.cold + e.nk + e.heat, rent_cold = e.cold, rent_nk = e.nk, rent_heat = e.heat
        FROM e WHERE b.category = 'miete' AND b.auto AND b.lease_id = e.lease_id AND b.rent_month = e.month
          AND (b.booked_on, b.house_id, b.unit_id, b.party, b.rent_cold, b.rent_nk, b.rent_heat)
              IS DISTINCT FROM (e.first_day, e.house_id, e.unit_id, e.tenant, e.cold, e.nk, e.heat)"""), params)
    # buchen, was fehlt; eine Buchung von Hand für denselben Monat bleibt die einzige
    await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, rent_heat,
                              rent_month, label, party, auto)
        SELECT e.first_day, e.house_id, e.unit_id, e.lease_id, 'miete', e.cold + e.nk + e.heat, e.cold, e.nk, e.heat,
               e.month, 'Miete ' || (CAST(:names AS text[]))[extract(month FROM e.month)::int], e.tenant, true
        FROM e WHERE NOT EXISTS (SELECT 1 FROM rent_unpaid n WHERE n.lease_id = e.lease_id AND n.month = e.month)
        ON CONFLICT (lease_id, rent_month) WHERE category = 'miete' AND rent_month IS NOT NULL DO NOTHING"""),
        {**params, "names": list(fmt.MONTHS)})


async def month(conn: AsyncConnection, month_start: date, today: date) -> list:
    """Die Mieten eines Monats: was laut Vertrag fällig ist, dazu die Buchung oder das Kennzeichen „nicht gezahlt“."""
    return list((await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        SELECT e.lease_id, e.unit_id, e.tenant, e.month, e.cold, e.nk, e.heat, e.cold + e.nk + e.heat AS total,
               h.name AS house_name, u.label AS unit_label, b.id AS booking_id, b.booked_on, b.amount, b.auto,
               b.rent_cold, b.rent_nk, b.rent_heat, (n.lease_id IS NOT NULL) AS unpaid
        FROM e JOIN units u ON u.id = e.unit_id JOIN houses h ON h.id = e.house_id
        LEFT JOIN bookings b ON b.category = 'miete' AND b.lease_id = e.lease_id AND b.rent_month = e.month
        LEFT JOIN rent_unpaid n ON n.lease_id = e.lease_id AND n.month = e.month
        WHERE e.month = :month ORDER BY h.name, u.sort, u.label, e.first_day"""),
        {"until": max(today, fmt.month_end(month_start)), "month": month_start})).all())


async def unpaid(conn: AsyncConnection, today: date) -> list:
    """Alle als nicht gezahlt gekennzeichneten Mieten, die älteste zuerst."""
    return list((await conn.execute(text(f"""
        WITH e AS ({EXPECTED})
        SELECT e.lease_id, e.unit_id, e.tenant, e.month, e.cold + e.nk + e.heat AS total, h.name AS house_name,
               u.label AS unit_label
        FROM rent_unpaid n JOIN e ON e.lease_id = n.lease_id AND e.month = n.month
        JOIN units u ON u.id = e.unit_id JOIN houses h ON h.id = e.house_id
        ORDER BY e.month, h.name, u.sort, u.label"""), {"until": today})).all())


async def unpaid_count(conn: AsyncConnection) -> int:
    """Zahl der als nicht gezahlt gekennzeichneten Monate (ohne die vor „Auswertung ab“ des Hauses)."""
    return (await conn.execute(text(
        "SELECT count(*) FROM rent_unpaid n JOIN leases l ON l.id = n.lease_id JOIN units u ON u.id = l.unit_id "
        "JOIN houses h ON h.id = u.house_id "
        "WHERE h.stats_from IS NULL OR n.month >= date_trunc('month', h.stats_from::timestamp)::date"))).scalar_one()


async def mark_unpaid(conn: AsyncConnection, lease_id: int, month_start: date, user_id: int | None,
                      today: date | None = None) -> str | None:
    """Eine Monatsmiete als nicht gezahlt kennzeichnen; ihre Buchung entfällt. Liefert den Namen des Mieters, oder
    None, wenn der Vertrag in dem Monat nicht läuft oder der Monat noch nicht begonnen hat."""
    today = today or date.today()
    month_start = fmt.month_start(month_start)
    tenant = (await conn.execute(text(
        "SELECT tenant FROM leases WHERE id = :l AND date_trunc('month', start_on::timestamp)::date <= :m "
        "AND coalesce(end_on, 'infinity') >= :m"), {"l": lease_id, "m": month_start})).scalar_one_or_none()
    if tenant is None or month_start > today:
        return None
    await conn.execute(text(
        "INSERT INTO rent_unpaid (lease_id, month, marked_by) VALUES (:l, :m, :u) ON CONFLICT DO NOTHING"),
        {"l": lease_id, "m": month_start, "u": user_id})
    await conn.execute(text(
        "DELETE FROM bookings WHERE category = 'miete' AND lease_id = :l AND rent_month = :m"),
        {"l": lease_id, "m": month_start})
    return tenant


async def mark_paid(conn: AsyncConnection, lease_id: int, month_start: date, today: date | None = None) -> None:
    """Das Kennzeichen zurücknehmen: Die Miete wird wieder gebucht."""
    await conn.execute(text("DELETE FROM rent_unpaid WHERE lease_id = :l AND month = :m"),
                       {"l": lease_id, "m": fmt.month_start(month_start)})
    await sync(conn, today)
