"""Häuser, Wohnungen und Mietverträge: Lesen und Speichern.

Die Miete eines Vertrags steht in lease_terms (ab einem Datum); es gilt die letzte Zeile bis zum Stichtag. Beginnt
ein Vertrag erst in der Zukunft, gilt seine erste Zeile.
"""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import rents

RENT_TYPES = {"standard": "Standardmiete", "index": "Indexmiete", "staffel": "Staffelmiete"}

# Bedingung für einen Vertrag `l`, der am Stichtag läuft
ACTIVE = "l.start_on <= :today AND (l.end_on IS NULL OR l.end_on >= :today)"
# Miete des Vertrags `l` am Stichtag
TERMS = ("LATERAL (SELECT t.cold, t.nk, t.heat, t.valid_from, t.note FROM lease_terms t WHERE t.lease_id = l.id "
         "ORDER BY (t.valid_from <= :today) DESC, CASE WHEN t.valid_from <= :today THEN t.valid_from END DESC, "
         "t.valid_from LIMIT 1) t")
# Der Vertrag, der am Stichtag für die Wohnung `u` gilt; sonst der nächste, der noch beginnt
CURRENT_LEASE = ("LATERAL (SELECT l.* FROM leases l WHERE l.unit_id = u.id AND (l.end_on IS NULL OR l.end_on >= :today) "
                 "ORDER BY l.start_on LIMIT 1) l")


class Invalid(ValueError):
    """Eingabe passt nicht; die Meldung geht an die Oberfläche."""


async def houses(conn: AsyncConnection, today: date) -> list:
    """Alle Häuser mit Zahl und Fläche der Wohnungen, Belegung und Soll-Kaltmiete im Monat."""
    return (await conn.execute(text(f"""
        SELECT h.*, coalesce(s.units, 0) AS units, coalesce(s.area, 0) AS area, coalesce(s.occupied, 0) AS occupied,
               coalesce(s.cold, 0) AS cold
        FROM houses h
        LEFT JOIN LATERAL (
          SELECT count(*) AS units, sum(u.area) AS area, count(c.id) AS occupied, sum(c.cold) AS cold
          FROM units u
          LEFT JOIN LATERAL (SELECT l.id, t.cold FROM leases l, {TERMS} WHERE l.unit_id = u.id AND {ACTIVE}
                             ORDER BY l.start_on DESC LIMIT 1) c ON true
          WHERE u.house_id = h.id) s ON true
        ORDER BY h.name"""), {"today": today})).all()


async def house(conn: AsyncConnection, house_id: int):
    return (await conn.execute(text("SELECT * FROM houses WHERE id = :id"), {"id": house_id})).one_or_none()


UNIT_COLUMNS = ("u.id, u.house_id, u.label, u.position, u.area, u.rooms, u.features, u.extras, u.mea, u.sort, "
                "h.name AS house_name, h.street, h.zip, h.city, "
                "l.id AS lease_id, l.tenant, l.email, l.phone, l.persons, l.start_on, l.end_on, l.deposit, "
                "l.deposit_note, l.rent_type, l.notice_months, l.notes AS lease_notes, "
                "t.cold, t.nk, t.heat, t.valid_from AS terms_from, t.note AS terms_note, "
                "(l.id IS NOT NULL AND l.start_on <= :today) AS occupied")


async def units(conn: AsyncConnection, today: date, *, house_id: int | None = None, query: str = "") -> list:
    """Wohnungen mit ihrem laufenden (oder nächsten) Vertrag, geordnet nach Haus und Reihenfolge."""
    where, params = ["true"], {"today": today}
    if house_id is not None:
        where.append("u.house_id = :house")
        params["house"] = house_id
    if query.strip():
        where.append("(u.label ILIKE :q OR u.position ILIKE :q OR h.name ILIKE :q OR l.tenant ILIKE :q)")
        params["q"] = f"%{query.strip()}%"
    return (await conn.execute(text(f"""
        SELECT {UNIT_COLUMNS}
        FROM units u JOIN houses h ON h.id = u.house_id
        LEFT JOIN {CURRENT_LEASE} ON true
        LEFT JOIN {TERMS} ON l.id IS NOT NULL
        WHERE {' AND '.join(where)}
        ORDER BY h.name, u.sort, u.label"""), params)).all()


async def unit(conn: AsyncConnection, unit_id: int, today: date):
    return (await conn.execute(text(f"""
        SELECT {UNIT_COLUMNS}
        FROM units u JOIN houses h ON h.id = u.house_id
        LEFT JOIN {CURRENT_LEASE} ON true
        LEFT JOIN {TERMS} ON l.id IS NOT NULL
        WHERE u.id = :id"""), {"id": unit_id, "today": today})).one_or_none()


async def leases(conn: AsyncConnection, unit_id: int) -> list:
    """Alle Verträge einer Wohnung, der neueste zuerst."""
    return (await conn.execute(text("SELECT * FROM leases WHERE unit_id = :u ORDER BY start_on DESC"),
                               {"u": unit_id})).all()


async def lease(conn: AsyncConnection, lease_id: int):
    return (await conn.execute(text(
        "SELECT l.*, u.house_id, u.label AS unit_label, h.name AS house_name FROM leases l "
        "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id WHERE l.id = :id"),
        {"id": lease_id})).one_or_none()


async def terms(conn: AsyncConnection, lease_ids: list[int]) -> dict[int, list]:
    """Mietstände je Vertrag, zeitlich geordnet."""
    result: dict[int, list] = {lease_id: [] for lease_id in lease_ids}
    if lease_ids:
        rows = await conn.execute(text("SELECT * FROM lease_terms WHERE lease_id = ANY(:ids) ORDER BY valid_from"),
                                  {"ids": lease_ids})
        for row in rows:
            result[row.lease_id].append(row)
    return result


async def save_house(conn: AsyncConnection, house_id: int | None, *, name: str, street: str, zip_code: str, city: str,
                     year_built: int | None, purchased_on: date | None, purchase_price: Decimal | None,
                     notes: str) -> int:
    name, street = name.strip(), street.strip()
    if not (name or street):
        raise Invalid("Bitte einen Namen oder die Straße angeben.")
    if year_built is not None and not 1000 <= year_built <= date.today().year + 5:
        raise Invalid("Das Baujahr ist nicht plausibel.")
    values = {"name": name or street, "street": street or name, "zip": zip_code.strip(), "city": city.strip(),
              "year_built": year_built, "purchased_on": purchased_on, "purchase_price": purchase_price,
              "notes": notes.strip()}
    if house_id is None:
        return (await conn.execute(text(
            "INSERT INTO houses (name, street, zip, city, year_built, purchased_on, purchase_price, notes) VALUES "
            "(:name, :street, :zip, :city, :year_built, :purchased_on, :purchase_price, :notes) RETURNING id"),
            values)).scalar_one()
    await conn.execute(text(
        "UPDATE houses SET name = :name, street = :street, zip = :zip, city = :city, year_built = :year_built, "
        "purchased_on = :purchased_on, purchase_price = :purchase_price, notes = :notes WHERE id = :id"),
        {**values, "id": house_id})
    return house_id


async def save_unit(conn: AsyncConnection, unit_id: int | None, *, house_id: int, label: str, position: str,
                    area: Decimal, rooms: Decimal | None, features: str, extras: str, mea: Decimal | None) -> int:
    label = label.strip()
    if not label:
        raise Invalid("Bitte eine Bezeichnung angeben, zum Beispiel „WE 1“.")
    if area < 0 or area > 100000:
        raise Invalid("Die Wohnfläche ist nicht plausibel.")
    clash = (await conn.execute(text(
        "SELECT 1 FROM units WHERE house_id = :h AND lower(label) = lower(:l) AND id IS DISTINCT FROM :id"),
        {"h": house_id, "l": label, "id": unit_id})).first()
    if clash:
        raise Invalid(f"Im Haus gibt es schon eine Wohnung „{label}“.")
    values = {"house": house_id, "label": label, "position": position.strip(), "area": area, "rooms": rooms,
              "features": features.strip(), "extras": extras.strip(), "mea": mea}
    if unit_id is None:
        return (await conn.execute(text(
            "INSERT INTO units (house_id, label, position, area, rooms, features, extras, mea, sort) VALUES "
            "(:house, :label, :position, :area, :rooms, :features, :extras, :mea, "
            "(SELECT coalesce(max(sort), 0) + 10 FROM units WHERE house_id = :house)) RETURNING id"),
            values)).scalar_one()
    await conn.execute(text(
        "UPDATE units SET label = :label, position = :position, area = :area, rooms = :rooms, features = :features, "
        "extras = :extras, mea = :mea WHERE id = :id"), {**values, "id": unit_id})
    return unit_id


async def _overlap(conn: AsyncConnection, unit_id: int, start_on: date, end_on: date | None, lease_id: int | None) -> bool:
    return bool((await conn.execute(text(
        "SELECT 1 FROM leases WHERE unit_id = :u AND id IS DISTINCT FROM :id "
        "AND start_on <= coalesce(:end, 'infinity'::date) AND coalesce(end_on, 'infinity'::date) >= :start"),
        {"u": unit_id, "id": lease_id, "start": start_on, "end": end_on})).first())


async def save_lease(conn: AsyncConnection, lease_id: int | None, *, unit_id: int, tenant: str, email: str, phone: str,
                     persons: int, start_on: date | None, end_on: date | None, deposit: Decimal | None,
                     deposit_note: str, rent_type: str, notice_months: int, notes: str,
                     cold: Decimal | None = None, nk: Decimal | None = None, heat: Decimal | None = None) -> int:
    """Vertrag anlegen oder ändern. Beim Anlegen gehört die Miete ab Mietbeginn dazu (cold, nk, heat)."""
    tenant = tenant.strip()
    if not tenant:
        raise Invalid("Bitte den Namen des Mieters angeben.")
    if start_on is None:
        raise Invalid("Bitte den Mietbeginn angeben.")
    if end_on is not None and end_on < start_on:
        raise Invalid("Das Mietende liegt vor dem Mietbeginn.")
    if rent_type not in RENT_TYPES:
        raise Invalid("Unbekannte Mietart.")
    if persons < 0 or persons > 99:
        raise Invalid("Die Zahl der Personen ist nicht plausibel.")
    if await _overlap(conn, unit_id, start_on, end_on, lease_id):
        raise Invalid("In diesem Zeitraum ist die Wohnung schon vermietet. Bitte zuerst den anderen Vertrag beenden.")
    values = {"tenant": tenant, "email": email.strip(), "phone": phone.strip(), "persons": persons,
              "start": start_on, "end": end_on, "deposit": deposit, "deposit_note": deposit_note.strip(),
              "rent_type": rent_type, "notice": max(0, notice_months), "notes": notes.strip()}
    if lease_id is None:
        for label, amount in (("Kaltmiete", cold), ("Nebenkosten-Vorauszahlung", nk), ("Heizkosten-Vorauszahlung", heat)):
            if amount is not None and amount < 0:
                raise Invalid(f"{label} darf nicht negativ sein.")
        lease_id = (await conn.execute(text(
            "INSERT INTO leases (unit_id, tenant, email, phone, persons, start_on, end_on, deposit, deposit_note, "
            "rent_type, notice_months, notes) VALUES (:unit, :tenant, :email, :phone, :persons, :start, :end, "
            ":deposit, :deposit_note, :rent_type, :notice, :notes) RETURNING id"),
            {**values, "unit": unit_id})).scalar_one()
        await conn.execute(text(
            "INSERT INTO lease_terms (lease_id, valid_from, cold, nk, heat, note) VALUES (:l, :from, :cold, :nk, :heat, 'Mietbeginn')"),
            {"l": lease_id, "from": start_on, "cold": cold or 0, "nk": nk or 0, "heat": heat or 0})
        await rents.sync(conn)
        return lease_id
    await conn.execute(text(
        "UPDATE leases SET tenant = :tenant, email = :email, phone = :phone, persons = :persons, start_on = :start, "
        "end_on = :end, deposit = :deposit, deposit_note = :deposit_note, rent_type = :rent_type, "
        "notice_months = :notice, notes = :notes WHERE id = :id"), {**values, "id": lease_id})
    # der erste Mietstand gilt ab Mietbeginn, auch wenn der sich ändert
    await conn.execute(text(
        "UPDATE lease_terms SET valid_from = :start WHERE id = (SELECT id FROM lease_terms WHERE lease_id = :id "
        "ORDER BY valid_from LIMIT 1) AND NOT EXISTS (SELECT 1 FROM lease_terms o WHERE o.lease_id = :id "
        "AND o.valid_from = :start)"), {"id": lease_id, "start": start_on})
    await rents.sync(conn)
    return lease_id


async def set_terms(conn: AsyncConnection, lease_id: int, *, valid_from: date | None, cold: Decimal | None,
                    nk: Decimal | None, heat: Decimal | None, note: str) -> None:
    """Miete ab einem Datum festlegen (Anpassung); zum selben Datum ersetzt sie den vorhandenen Stand."""
    if valid_from is None:
        raise Invalid("Bitte angeben, ab wann die Miete gilt.")
    for label, amount in (("Kaltmiete", cold), ("Nebenkosten-Vorauszahlung", nk), ("Heizkosten-Vorauszahlung", heat)):
        if amount is None:
            raise Invalid(f"Bitte {label} angeben (0, wenn es keine gibt).")
        if amount < 0:
            raise Invalid(f"{label} darf nicht negativ sein.")
    start = (await conn.execute(text("SELECT start_on FROM leases WHERE id = :id"), {"id": lease_id})).scalar_one()
    if valid_from < start:
        raise Invalid("Das Datum liegt vor dem Mietbeginn.")
    await conn.execute(text(
        "INSERT INTO lease_terms (lease_id, valid_from, cold, nk, heat, note) VALUES (:l, :from, :cold, :nk, :heat, :note) "
        "ON CONFLICT (lease_id, valid_from) DO UPDATE SET cold = excluded.cold, nk = excluded.nk, "
        "heat = excluded.heat, note = excluded.note"),
        {"l": lease_id, "from": valid_from, "cold": cold, "nk": nk, "heat": heat, "note": note.strip()})
    await rents.sync(conn)


async def delete_terms(conn: AsyncConnection, lease_id: int, terms_id: int) -> None:
    """Eine Anpassung zurücknehmen; der Stand ab Mietbeginn bleibt."""
    await conn.execute(text(
        "DELETE FROM lease_terms WHERE id = :id AND lease_id = :l AND valid_from > "
        "(SELECT min(valid_from) FROM lease_terms WHERE lease_id = :l)"), {"id": terms_id, "l": lease_id})
    await rents.sync(conn)


async def delete_lease(conn: AsyncConnection, lease_id: int) -> None:
    """Einen falsch angelegten Vertrag löschen; seine automatisch gebuchten Mieten gehen mit."""
    await conn.execute(text("DELETE FROM leases WHERE id = :id"), {"id": lease_id})
    await rents.sync(conn)


async def terms_at(conn: AsyncConnection, lease_id: int, when: date):
    return (await conn.execute(text(
        "SELECT t.cold, t.nk, t.heat FROM lease_terms t WHERE t.lease_id = :l ORDER BY (t.valid_from <= :d) DESC, "
        "CASE WHEN t.valid_from <= :d THEN t.valid_from END DESC, t.valid_from LIMIT 1"),
        {"l": lease_id, "d": when})).one_or_none()


async def counts(conn: AsyncConnection, today: date):
    """Zahlen für Seitenleiste und Kopf der Übersicht."""
    return (await conn.execute(text(f"""
        SELECT (SELECT count(*) FROM houses) AS houses, (SELECT count(*) FROM units) AS units,
               (SELECT count(DISTINCT l.unit_id) FROM leases l WHERE {ACTIVE}) AS occupied"""),
        {"today": today})).one()


async def vacancies(conn: AsyncConnection, today: date) -> list:
    """Wohnungen ohne laufenden Vertrag, mit dem Tag, seit dem sie leer stehen."""
    return (await conn.execute(text(f"""
        SELECT u.id, u.label, h.name AS house_name,
               (SELECT max(p.end_on) FROM leases p WHERE p.unit_id = u.id AND p.end_on < :today) AS last_end,
               (SELECT min(n.start_on) FROM leases n WHERE n.unit_id = u.id AND n.start_on > :today) AS next_start
        FROM units u JOIN houses h ON h.id = u.house_id
        WHERE NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id = u.id AND {ACTIVE})
        ORDER BY h.name, u.sort, u.label"""), {"today": today})).all()


def vacant_since(row) -> date | None:
    return row.last_end + timedelta(days=1) if row.last_end else None
