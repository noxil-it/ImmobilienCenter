"""Häuser, Wohnungen und Mietverträge: Lesen und Speichern.

Die Miete eines Vertrags steht in lease_terms (ab einem Datum); es gilt die letzte Zeile bis zum Stichtag. Beginnt
ein Vertrag erst in der Zukunft, gilt seine erste Zeile.
"""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import fmt, rents
from app.access import Scope

RENT_TYPES = {"standard": "Standardmiete", "index": "Indexmiete", "staffel": "Staffelmiete"}

UNIT_KINDS = {"wohnung": "Wohnung", "gewerbe": "Gewerbe", "garage": "Garage", "stellplatz": "Stellplatz",
              "keller": "Keller", "sonstiges": "Sonstiges"}
OWNER_ROLES = {"eigentum": "Eigentümer", "niessbrauch": "Nießbrauch", "verwaltung": "Verwaltung"}
TERMINATED_BY = {"": "–", "mieter": "Mieter", "vermieter": "Vermieter", "einvernehmlich": "einvernehmlich"}
DEPOSIT_KINDS = {"": "–", "bar": "Barkaution", "sparbuch": "Sparbuch", "verpfaendet": "verpfändetes Konto",
                 "kautionskonto": "Kautionskonto", "buergschaft": "Bürgschaft"}
ENERGY_KINDS = {"": "–", "bedarf": "Bedarfsausweis", "verbrauch": "Verbrauchsausweis"}
# weitere Angaben zum Haus und zum Mietverhältnis: Spalte -> Art (für Formular und Speichern)
HOUSE_EXTRA = {"land_register": "text", "plot_area": "decimal", "tax_value": "decimal", "tax_base": "decimal",
               "tax_ref": "text", "energy_kind": "text", "energy_issued": "date", "energy_valid": "date",
               "heating": "text", "purchase_note": "text", "stats_from": "date"}
LEASE_EXTRA = {"iban": "text", "bank": "text", "new_address": "text", "terminated_on": "date", "terminated_by": "text",
               "end_reason": "text", "min_term_until": "date", "legal_ref": "text", "deposit_kind": "text",
               "deposit_account": "text", "deposit_received_on": "date", "deposit_interest": "decimal",
               "deposit_returned_on": "date", "deposit_returned": "decimal"}

# Bedingung für einen Vertrag `l`, der am Stichtag läuft
ACTIVE = "l.start_on <= :today AND (l.end_on IS NULL OR l.end_on >= :today)"
# Miete des Vertrags `l` am Stichtag
# Miete des Vertrags `l` am Stichtag; ein weiterer Bestandteil (Garage, Pauschale) zählt zur Kaltmiete
TERMS = ("LATERAL (SELECT t.cold + t.extra AS cold, t.extra, t.extra_label, t.nk, t.heat, t.valid_from, t.note "
         "FROM lease_terms t WHERE t.lease_id = l.id "
         "ORDER BY (t.valid_from <= :today) DESC, CASE WHEN t.valid_from <= :today THEN t.valid_from END DESC, "
         "t.valid_from LIMIT 1) t")
# Der Vertrag, der am Stichtag für die Wohnung `u` gilt; sonst der nächste, der noch beginnt
CURRENT_LEASE = ("LATERAL (SELECT l.* FROM leases l WHERE l.unit_id = u.id AND (l.end_on IS NULL OR l.end_on >= :today) "
                 "ORDER BY l.start_on, l.id LIMIT 1) l")


NOTES_MAX = 4000  # Notizen an Haus und Mietverhältnis


class Invalid(ValueError):
    """Eingabe passt nicht; die Meldung geht an die Oberfläche."""


async def houses(conn: AsyncConnection, today: date, *, scope: Scope) -> list:
    """Die Häuser des Benutzers mit Zahl und Fläche der Wohnungen, Belegung und Soll-Kaltmiete im Monat."""
    params = {"today": today}
    return (await conn.execute(text(f"""
        SELECT h.*, coalesce(s.units, 0) AS units, coalesce(s.area, 0) AS area, coalesce(s.occupied, 0) AS occupied,
               coalesce(s.cold, 0) AS cold
        FROM houses h
        LEFT JOIN LATERAL (
          SELECT count(*) AS units, sum(u.area) AS area, count(c.id) AS occupied, sum(c.cold) AS cold
          FROM units u
          LEFT JOIN LATERAL (SELECT l.id, t.cold FROM leases l, {TERMS} WHERE l.unit_id = u.id AND {ACTIVE}
                             ORDER BY l.start_on DESC, l.id DESC LIMIT 1) c ON true
          WHERE u.house_id = h.id) s ON true
        WHERE {scope.where("h.id", params)}
        ORDER BY h.name, h.id"""), params)).all()


async def choices(conn: AsyncConnection, today: date, *, scope: Scope, tenants: Scope) -> tuple[list, list]:
    """(Häuser, Wohnungen) zur Auswahl in Filtern und Formularen der Module: nur Nummer und Bezeichnung, nichts sonst
    vom Objekt. tenants: die Häuser, an denen der Benutzer das Modul Objekt hat; nur dort steht der Mieter an der
    Wohnung (sonst leer)."""
    params = {"today": today}
    houses = (await conn.execute(text(
        f"SELECT h.id, h.name FROM houses h WHERE {scope.where('h.id', params)} ORDER BY h.name, h.id"), params)).all()
    units = (await conn.execute(text(f"""
        SELECT u.id, u.house_id, u.label, h.name AS house_name,
               {tenants.only("u.house_id", "l.tenant", params)} AS tenant
        FROM units u JOIN houses h ON h.id = u.house_id
        LEFT JOIN {CURRENT_LEASE} ON true
        WHERE {scope.where("u.house_id", params)}
        ORDER BY h.name, u.sort, u.label, u.id"""), params)).all()
    return houses, units


def by_house(houses: list, units: list) -> dict[int, list]:
    """Wohnungen je Haus für das Auswahlfeld „Objekt“."""
    return {house.id: [unit for unit in units if unit.house_id == house.id] for house in houses}


async def house(conn: AsyncConnection, house_id: int):
    return (await conn.execute(text("SELECT * FROM houses WHERE id = :id"), {"id": house_id})).one_or_none()


UNIT_COLUMNS = ("u.id, u.house_id, u.label, u.position, u.area, u.rooms, u.features, u.extras, u.mea, u.sort, "
                "u.kind, u.parent_id, u.area_alloc, (SELECT p.label FROM units p WHERE p.id = u.parent_id) AS parent_label, "
                "l.start_unknown, l.terminated_on, l.min_term_until, l.legal_ref, t.extra, t.extra_label, "
                "h.name AS house_name, h.street, h.zip, h.city, "
                "l.id AS lease_id, l.tenant, l.email, l.phone, l.persons, l.start_on, l.end_on, l.deposit, "
                "l.deposit_note, l.rent_type, l.notice_months, l.notes AS lease_notes, "
                "t.cold, t.nk, t.heat, t.valid_from AS terms_from, t.note AS terms_note, "
                "(l.id IS NOT NULL AND l.start_on <= :today) AS occupied")


async def units(conn: AsyncConnection, today: date, *, scope: Scope, house_id: int | None = None,
                query: str = "") -> list:
    """Wohnungen mit ihrem laufenden (oder nächsten) Vertrag, geordnet nach Haus und Reihenfolge."""
    params = {"today": today}
    where = [scope.where("u.house_id", params)]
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
        ORDER BY h.name, u.sort, u.label, u.id"""), params)).all()


async def unit(conn: AsyncConnection, unit_id: int, today: date):
    return (await conn.execute(text(f"""
        SELECT {UNIT_COLUMNS}
        FROM units u JOIN houses h ON h.id = u.house_id
        LEFT JOIN {CURRENT_LEASE} ON true
        LEFT JOIN {TERMS} ON l.id IS NOT NULL
        WHERE u.id = :id"""), {"id": unit_id, "today": today})).one_or_none()


async def leases(conn: AsyncConnection, unit_id: int) -> list:
    """Alle Verträge einer Wohnung, der neueste zuerst."""
    return (await conn.execute(text("SELECT * FROM leases WHERE unit_id = :u ORDER BY start_on DESC, id DESC"),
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
        rows = await conn.execute(text("SELECT * FROM lease_terms WHERE lease_id = ANY(:ids) ORDER BY valid_from, id"),
                                  {"ids": lease_ids})
        for row in rows:
            result[row.lease_id].append(row)
    return result


async def save_house(conn: AsyncConnection, house_id: int | None, *, name: str, street: str, zip_code: str, city: str,
                     year_built: int | None, purchased_on: date | None, purchase_price: Decimal | None,
                     notes: str, extra: dict | None = None) -> int:
    name, street = name.strip(), street.strip()
    if not (name or street):
        raise Invalid("Bitte einen Namen oder die Straße angeben.")
    if year_built is not None and not 1000 <= year_built <= date.today().year + 5:
        raise Invalid("Das Baujahr ist nicht plausibel.")
    values = {"name": name or street, "street": street or name, "zip": zip_code.strip(), "city": city.strip(),
              "year_built": year_built, "purchased_on": purchased_on, "purchase_price": purchase_price,
              "notes": notes.strip()[:NOTES_MAX]}
    if house_id is None:
        house_id = (await conn.execute(text(
            "INSERT INTO houses (name, street, zip, city, year_built, purchased_on, purchase_price, notes) VALUES "
            "(:name, :street, :zip, :city, :year_built, :purchased_on, :purchase_price, :notes) RETURNING id"),
            values)).scalar_one()
    else:
        await conn.execute(text(
            "UPDATE houses SET name = :name, street = :street, zip = :zip, city = :city, year_built = :year_built, "
            "purchased_on = :purchased_on, purchase_price = :purchase_price, notes = :notes WHERE id = :id"),
            {**values, "id": house_id})
    if extra is not None:
        await _set_extra(conn, "houses", HOUSE_EXTRA, house_id, extra)
        await rents.sync(conn)  # „Auswertung ab“ bestimmt, ab wann Mieten gebucht werden
    return house_id


def _clean_extra(columns: dict, extra: dict) -> dict:
    """Nur bekannte Spalten; Texte gekürzt, leere Zahlen und Daten als NULL."""
    values = {}
    for column, kind in columns.items():
        value = extra.get(column)
        values[column] = str(value or "").strip()[:300] if kind == "text" else (value if value != "" else None)
    return values


async def _set_extra(conn: AsyncConnection, table: str, columns: dict, row_id: int, extra: dict) -> None:
    values = _clean_extra(columns, extra)
    await conn.execute(text(
        f"UPDATE {table} SET {', '.join(f'{column} = :{column}' for column in values)} WHERE id = :id"),
        {**values, "id": row_id})


async def owners(conn: AsyncConnection, house_id: int) -> list:
    """Eigentümer und Vermieter eines Hauses im Zeitverlauf, der jüngste zuerst."""
    return (await conn.execute(text(
        "SELECT * FROM house_owners WHERE house_id = :h ORDER BY valid_from DESC NULLS LAST, id DESC"),
        {"h": house_id})).all()


async def owner_at(conn: AsyncConnection, house_id: int, when: date):
    """Wer am Stichtag Absender der Schreiben dieses Hauses ist: Verwaltung vor Nießbrauch vor Eigentum."""
    return (await conn.execute(text(
        "SELECT * FROM house_owners WHERE house_id = :h AND sender AND (valid_from IS NULL OR valid_from <= :d) "
        "AND (valid_to IS NULL OR valid_to >= :d) ORDER BY CASE role WHEN 'verwaltung' THEN 0 WHEN 'niessbrauch' "
        "THEN 1 ELSE 2 END, valid_from DESC NULLS LAST, id DESC LIMIT 1"), {"h": house_id, "d": when})).one_or_none()


OWNER_TEXT = ("name", "street", "zip", "city", "phone", "email", "iban", "bank", "note")


async def save_owner(conn: AsyncConnection, house_id: int, owner_id: int | None, *, role: str, valid_from: date | None,
                     valid_to: date | None, sender: bool, **fields: str) -> None:
    name = str(fields.get("name") or "").strip()
    if not name:
        raise Invalid("Bitte den Namen angeben.")
    if role not in OWNER_ROLES:
        raise Invalid("Unbekannte Rolle.")
    if valid_from and valid_to and valid_to < valid_from:
        raise Invalid("Das Ende liegt vor dem Beginn.")
    values = {key: str(fields.get(key) or "").strip()[:300] for key in OWNER_TEXT}
    values |= {"h": house_id, "role": role, "valid_from": valid_from, "valid_to": valid_to, "sender": sender}
    if owner_id is None:
        await conn.execute(text(
            f"INSERT INTO house_owners (house_id, role, valid_from, valid_to, sender, {', '.join(OWNER_TEXT)}) VALUES "
            f"(:h, :role, :valid_from, :valid_to, :sender, {', '.join(':' + key for key in OWNER_TEXT)})"), values)
    else:
        await conn.execute(text(
            "UPDATE house_owners SET role = :role, valid_from = :valid_from, valid_to = :valid_to, sender = :sender, "
            f"{', '.join(f'{key} = :{key}' for key in OWNER_TEXT)} WHERE id = :id AND house_id = :h"),
            {**values, "id": owner_id})


async def delete_owner(conn: AsyncConnection, house_id: int, owner_id: int) -> None:
    await conn.execute(text("DELETE FROM house_owners WHERE id = :id AND house_id = :h"), {"id": owner_id, "h": house_id})


async def save_unit(conn: AsyncConnection, unit_id: int | None, *, house_id: int, label: str, position: str,
                    area: Decimal, rooms: Decimal | None, features: str, extras: str, mea: Decimal | None,
                    kind: str = "wohnung", parent_id: int | None = None, area_alloc: Decimal | None = None) -> int:
    label = label.strip()
    if kind not in UNIT_KINDS:
        raise Invalid("Unbekannte Art.")
    if area_alloc is not None and not 0 <= area_alloc <= 100000:
        raise Invalid("Die Umlagefläche ist nicht plausibel.")
    if parent_id is not None:
        belongs = (await conn.execute(text("SELECT house_id FROM units WHERE id = :p"), {"p": parent_id})).scalar_one_or_none()
        if belongs != house_id or parent_id == unit_id:
            raise Invalid("Das Hauptobjekt gehört nicht zu diesem Haus.")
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
              "features": features.strip(), "extras": extras.strip(), "mea": mea, "kind": kind, "parent": parent_id,
              "alloc": area_alloc}
    if unit_id is None:
        return (await conn.execute(text(
            "INSERT INTO units (house_id, label, position, area, rooms, features, extras, mea, kind, parent_id, "
            "area_alloc, sort) VALUES (:house, :label, :position, :area, :rooms, :features, :extras, :mea, :kind, "
            ":parent, :alloc, (SELECT coalesce(max(sort), 0) + 10 FROM units WHERE house_id = :house)) RETURNING id"),
            values)).scalar_one()
    await conn.execute(text(
        "UPDATE units SET label = :label, position = :position, area = :area, rooms = :rooms, features = :features, "
        "extras = :extras, mea = :mea, kind = :kind, parent_id = :parent, area_alloc = :alloc WHERE id = :id"),
        {**values, "id": unit_id})
    return unit_id


async def _overlap(conn: AsyncConnection, unit_id: int, start_on: date, end_on: date | None, lease_id: int | None) -> bool:
    return bool((await conn.execute(text(
        "SELECT 1 FROM leases WHERE unit_id = :u AND id IS DISTINCT FROM :id "
        "AND start_on <= coalesce(:end, 'infinity'::date) AND coalesce(end_on, 'infinity'::date) >= :start"),
        {"u": unit_id, "id": lease_id, "start": start_on, "end": end_on})).first())


async def save_lease(conn: AsyncConnection, lease_id: int | None, *, unit_id: int, tenant: str, email: str, phone: str,
                     persons: int, start_on: date | None, end_on: date | None, deposit: Decimal | None,
                     deposit_note: str, rent_type: str, notice_months: int, notes: str,
                     cold: Decimal | None = None, nk: Decimal | None = None, heat: Decimal | None = None,
                     start_unknown: bool = False, extra: dict | None = None, pay_day: int | None = None,
                     pay_day_from: date | None = None) -> int:
    """Vertrag anlegen oder ändern. Beim Anlegen gehört die Miete ab Mietbeginn dazu (cold, nk, heat).

    pay_day: Zahltag, der Tag im Monat, an dem die Miete gebucht wird (1–28); ohne Angabe bleibt er (neu: der Erste).
    pay_day_from: Monat, ab dem der Zahltag gilt („gültig ab“); davor gilt der Monatserste, und gebuchte Monate
    behalten ihr Datum. Ohne Angabe: beim Anlegen für alle Monate; beim Ändern bleibt der Monat, außer der Zahltag
    ändert sich, dann gilt er ab dem laufenden Monat. Ein Monat bis zum Mietbeginn heißt: für alle Monate.

    start_unknown: Vorgänger, von dem nur das Ende bekannt ist. Er steht in der Liste der Mietverhältnisse und löst
    keine Mietbuchungen aus. Mit einem Beginn „spätestens ab“ (start_on vor dem Ende) nimmt er an den Abrechnungen
    ab diesem Tag teil; ohne zählt er für keine.
    """
    tenant = tenant.strip()
    if not tenant:
        raise Invalid("Bitte den Namen des Mieters angeben.")
    if start_unknown:
        if end_on is None:
            raise Invalid("Ohne Mietbeginn bitte das Mietende angeben.")
        start_on = start_on or end_on
    if start_on is None:
        raise Invalid("Bitte den Mietbeginn angeben.")
    if extra is not None:
        extra = _clean_extra(LEASE_EXTRA, extra)
        if extra["terminated_by"] not in TERMINATED_BY or extra["deposit_kind"] not in DEPOSIT_KINDS:
            raise Invalid("Unbekannte Auswahl.")
    if end_on is not None and end_on < start_on:
        raise Invalid("Das Mietende liegt vor dem Mietbeginn.")
    if rent_type not in RENT_TYPES:
        raise Invalid("Unbekannte Mietart.")
    if persons < 0 or persons > 99:
        raise Invalid("Die Zahl der Personen ist nicht plausibel.")
    if pay_day is not None and not 1 <= pay_day <= 28:
        raise Invalid("Der Zahltag ist ein Tag von 1 bis 28.")
    if (not start_unknown or start_on < end_on) and await _overlap(conn, unit_id, start_on, end_on, lease_id):
        raise Invalid("In diesem Zeitraum ist die Wohnung schon vermietet. Bitte zuerst den anderen Vertrag beenden.")
    values = {"unknown": start_unknown, "tenant": tenant, "email": email.strip(), "phone": phone.strip(), "persons": persons,
              "start": start_on, "end": end_on, "deposit": deposit, "deposit_note": deposit_note.strip()[:500],
              "rent_type": rent_type, "notice": max(0, notice_months), "notes": notes.strip()[:NOTES_MAX],
              "pay_day": pay_day}
    if lease_id is not None and pay_day_from is None:
        old = (await conn.execute(text("SELECT pay_day, pay_day_from FROM leases WHERE id = :id"),
                                  {"id": lease_id})).one_or_none()
        if old is not None:
            # ein geänderter Zahltag verschiebt vergangene Monate nur, wenn ein früherer Monat ausdrücklich genannt ist
            changed = pay_day is not None and pay_day != old.pay_day
            pay_day_from = date.today() if changed else old.pay_day_from
    if pay_day_from is not None:
        pay_day_from = fmt.month_start(pay_day_from)
    values["pay_day_from"] = pay_day_from if pay_day_from and pay_day_from > fmt.month_start(start_on) else None
    if lease_id is None:
        if cold is None and not start_unknown:
            raise Invalid("Bitte die Kaltmiete angeben (0, wenn es keine gibt).")
        for label, amount in (("Kaltmiete", cold), ("Nebenkosten-Vorauszahlung", nk), ("Heizkosten-Vorauszahlung", heat)):
            if amount is not None and amount < 0:
                raise Invalid(f"{label} darf nicht negativ sein.")
        lease_id = (await conn.execute(text(
            "INSERT INTO leases (unit_id, tenant, email, phone, persons, start_on, end_on, deposit, deposit_note, "
            "rent_type, notice_months, notes, start_unknown, pay_day, pay_day_from) VALUES (:unit, :tenant, :email, "
            ":phone, :persons, :start, :end, :deposit, :deposit_note, :rent_type, :notice, :notes, :unknown, "
            "coalesce(CAST(:pay_day AS integer), 1), :pay_day_from) RETURNING id"),
            {**values, "unit": unit_id})).scalar_one()
        if extra is not None:
            await _set_extra(conn, "leases", LEASE_EXTRA, lease_id, extra)
        await conn.execute(text(
            "INSERT INTO lease_terms (lease_id, valid_from, cold, nk, heat, note) VALUES (:l, :from, :cold, :nk, :heat, 'Mietbeginn')"),
            {"l": lease_id, "from": start_on, "cold": cold or 0, "nk": nk or 0, "heat": heat or 0})
        await conn.execute(text("INSERT INTO lease_occupancy (lease_id, valid_from, persons) VALUES (:l, :d, :p)"),
                           {"l": lease_id, "d": start_on, "p": persons})
        await rents.sync(conn)
        return lease_id
    await conn.execute(text(
        "UPDATE leases SET tenant = :tenant, email = :email, phone = :phone, persons = :persons, start_on = :start, "
        "end_on = :end, deposit = :deposit, deposit_note = :deposit_note, rent_type = :rent_type, "
        "notice_months = :notice, notes = :notes, start_unknown = :unknown, "
        "pay_day = coalesce(CAST(:pay_day AS integer), pay_day), pay_day_from = :pay_day_from WHERE id = :id"),
        {**values, "id": lease_id})
    if extra is not None:
        await _set_extra(conn, "leases", LEASE_EXTRA, lease_id, extra)
    # der erste Mietstand gilt ab Mietbeginn, auch wenn der sich ändert
    await conn.execute(text(
        "UPDATE lease_terms SET valid_from = :start WHERE id = (SELECT id FROM lease_terms WHERE lease_id = :id "
        "ORDER BY valid_from LIMIT 1) AND NOT EXISTS (SELECT 1 FROM lease_terms o WHERE o.lease_id = :id "
        "AND o.valid_from = :start)"), {"id": lease_id, "start": start_on})
    await conn.execute(text(
        "UPDATE lease_occupancy SET valid_from = :start WHERE lease_id = :id AND valid_from = (SELECT min(valid_from) "
        "FROM lease_occupancy WHERE lease_id = :id) AND NOT EXISTS (SELECT 1 FROM lease_occupancy o "
        "WHERE o.lease_id = :id AND o.valid_from = :start)"), {"id": lease_id, "start": start_on})
    # die Personenzahl des Formulars ist der Stand von heute
    await conn.execute(text(
        "INSERT INTO lease_occupancy (lease_id, valid_from, persons) VALUES (:id, :start, :p) "
        "ON CONFLICT (lease_id, valid_from) DO NOTHING"), {"id": lease_id, "start": start_on, "p": persons})
    await conn.execute(text(
        "UPDATE lease_occupancy SET persons = :p WHERE lease_id = :id AND valid_from = (SELECT valid_from "
        "FROM lease_occupancy WHERE lease_id = :id ORDER BY (valid_from <= current_date) DESC, "
        "CASE WHEN valid_from <= current_date THEN valid_from END DESC, valid_from LIMIT 1)"),
        {"id": lease_id, "p": persons})
    await rents.sync(conn)
    return lease_id


async def set_terms(conn: AsyncConnection, lease_id: int, *, valid_from: date | None, cold: Decimal | None,
                    nk: Decimal | None, heat: Decimal | None, note: str, extra: Decimal | None = None,
                    extra_label: str = "", document_id: int | None = None) -> None:
    """Miete ab einem Datum festlegen (Anpassung); zum selben Datum ersetzt sie den vorhandenen Stand.

    extra: weiterer Bestandteil der Miete (Garage, Stellplatz, Gewerbeanteil, Pauschale); document_id: das Schreiben,
    das die Anpassung auslöst.
    """
    if valid_from is None:
        raise Invalid("Bitte angeben, ab wann die Miete gilt.")
    extra = extra or Decimal(0)
    for label, amount in (("Kaltmiete", cold), ("Nebenkosten-Vorauszahlung", nk), ("Heizkosten-Vorauszahlung", heat),
                          ("Der weitere Bestandteil", extra)):
        if amount is None:
            raise Invalid(f"Bitte {label} angeben (0, wenn es keine gibt).")
        if amount < 0:
            raise Invalid(f"{label} darf nicht negativ sein.")
    start = (await conn.execute(text("SELECT start_on FROM leases WHERE id = :id"), {"id": lease_id})).scalar_one()
    if valid_from < start:
        raise Invalid("Das Datum liegt vor dem Mietbeginn.")
    await conn.execute(text(
        "INSERT INTO lease_terms (lease_id, valid_from, cold, nk, heat, note, extra, extra_label, document_id) "
        "VALUES (:l, :from, :cold, :nk, :heat, :note, :extra, :extra_label, (SELECT d.id FROM documents d WHERE d.id = :doc)) "
        "ON CONFLICT (lease_id, valid_from) DO UPDATE SET cold = excluded.cold, nk = excluded.nk, "
        "heat = excluded.heat, note = excluded.note, extra = excluded.extra, extra_label = excluded.extra_label, "
        "document_id = excluded.document_id"),
        {"l": lease_id, "from": valid_from, "cold": cold, "nk": nk, "heat": heat, "note": note.strip()[:120],
         "extra": extra, "extra_label": extra_label.strip()[:60] if extra else "", "doc": document_id})
    await rents.sync(conn)


async def delete_terms(conn: AsyncConnection, lease_id: int, terms_id: int) -> None:
    """Eine Anpassung zurücknehmen; der Stand ab Mietbeginn bleibt."""
    await conn.execute(text(
        "DELETE FROM lease_terms WHERE id = :id AND lease_id = :l AND valid_from > "
        "(SELECT min(valid_from) FROM lease_terms WHERE lease_id = :l)"), {"id": terms_id, "l": lease_id})
    await rents.sync(conn)


async def occupancy(conn: AsyncConnection, lease_id: int) -> list:
    """Personen im Haushalt im Verlauf des Vertrags."""
    return (await conn.execute(text(
        "SELECT valid_from, persons FROM lease_occupancy WHERE lease_id = :l ORDER BY valid_from"), {"l": lease_id})).all()


async def _sync_persons(conn: AsyncConnection, lease_id: int) -> None:
    """leases.persons ist der Stand von heute (vor dem ersten Eintrag: der erste)."""
    await conn.execute(text(
        "UPDATE leases l SET persons = o.persons FROM (SELECT persons FROM lease_occupancy WHERE lease_id = :l "
        "ORDER BY (valid_from <= current_date) DESC, CASE WHEN valid_from <= current_date THEN valid_from END DESC, "
        "valid_from LIMIT 1) o WHERE l.id = :l"), {"l": lease_id})


async def set_occupancy(conn: AsyncConnection, lease_id: int, valid_from: date | None, persons: int | None) -> None:
    """Personenzahl ab einem Datum festlegen; zum selben Datum ersetzt sie den vorhandenen Eintrag."""
    if valid_from is None:
        raise Invalid("Bitte angeben, ab wann die Personenzahl gilt.")
    if persons is None or persons < 0 or persons > 99:
        raise Invalid("Die Zahl der Personen ist nicht plausibel.")
    start = (await conn.execute(text("SELECT start_on FROM leases WHERE id = :id"), {"id": lease_id})).scalar_one()
    if valid_from < start:
        raise Invalid("Das Datum liegt vor dem Mietbeginn.")
    await conn.execute(text(
        "INSERT INTO lease_occupancy (lease_id, valid_from, persons) VALUES (:l, :d, :p) "
        "ON CONFLICT (lease_id, valid_from) DO UPDATE SET persons = excluded.persons"),
        {"l": lease_id, "d": valid_from, "p": persons})
    await _sync_persons(conn, lease_id)


async def delete_occupancy(conn: AsyncConnection, lease_id: int, valid_from: date) -> None:
    """Einen Eintrag zurücknehmen; der erste (ab Mietbeginn) bleibt."""
    await conn.execute(text(
        "DELETE FROM lease_occupancy WHERE lease_id = :l AND valid_from = :d AND valid_from > "
        "(SELECT min(valid_from) FROM lease_occupancy WHERE lease_id = :l)"), {"l": lease_id, "d": valid_from})
    await _sync_persons(conn, lease_id)


async def tenants(conn: AsyncConnection, lease_ids: list[int]) -> dict[int, list]:
    """Personen je Mietverhältnis: Vertragspartner zuerst."""
    result: dict[int, list] = {lease_id: [] for lease_id in lease_ids}
    if lease_ids:
        for row in await conn.execute(text(
                "SELECT * FROM tenants WHERE lease_id = ANY(:ids) ORDER BY party DESC, sort, id"), {"ids": lease_ids}):
            result[row.lease_id].append(row)
    return result


async def save_tenant(conn: AsyncConnection, lease_id: int, tenant_id: int | None, *, name: str, born_on: date | None,
                      phone: str, email: str, party: bool, note: str) -> None:
    name = name.strip()
    if not name:
        raise Invalid("Bitte den Namen angeben.")
    values = {"l": lease_id, "name": name[:160], "born": born_on, "phone": phone.strip()[:60],
              "email": email.strip()[:160], "party": party, "note": note.strip()[:300]}
    if tenant_id is None:
        await conn.execute(text(
            "INSERT INTO tenants (lease_id, name, born_on, phone, email, party, note, sort) VALUES (:l, :name, :born, "
            ":phone, :email, :party, :note, (SELECT coalesce(max(sort), 0) + 10 FROM tenants WHERE lease_id = :l))"),
            values)
    else:
        await conn.execute(text(
            "UPDATE tenants SET name = :name, born_on = :born, phone = :phone, email = :email, party = :party, "
            "note = :note WHERE id = :id AND lease_id = :l"), {**values, "id": tenant_id})


async def delete_tenant(conn: AsyncConnection, lease_id: int, tenant_id: int) -> None:
    await conn.execute(text("DELETE FROM tenants WHERE id = :id AND lease_id = :l"), {"id": tenant_id, "l": lease_id})


def increase_from(terms: list) -> date | None:
    """Tag, ab dem eine Mieterhöhung bis zur ortsüblichen Vergleichsmiete frühestens verlangt werden kann: ein Jahr
    nach der letzten Änderung der Kaltmiete (§ 558 BGB); wirksam wird sie frühestens drei Monate später."""
    if not terms:
        return None
    changed = terms[0].valid_from
    for before, after in zip(terms, terms[1:], strict=False):
        if after.cold != before.cold:
            changed = after.valid_from
    return date(changed.year + 1, changed.month, min(changed.day, 28))


async def delete_lease(conn: AsyncConnection, lease_id: int) -> None:
    """Einen falsch angelegten Vertrag löschen; seine automatisch gebuchten Mieten gehen mit."""
    await conn.execute(text("DELETE FROM leases WHERE id = :id"), {"id": lease_id})
    await rents.sync(conn)


async def last_raises(conn: AsyncConnection, lease_ids: list[int], today: date) -> dict[int, object]:
    """Je Vertrag die letzte Erhöhung der Kaltmiete bis heute: valid_from, cold und previous (die Kaltmiete davor).
    Verträge, deren Miete nie gestiegen ist, fehlen."""
    if not lease_ids:
        return {}
    return {row.lease_id: row for row in await conn.execute(text(
        "SELECT DISTINCT ON (lease_id) lease_id, valid_from, cold, previous FROM ("
        "SELECT lease_id, valid_from, cold, lag(cold) OVER (PARTITION BY lease_id ORDER BY valid_from) AS previous "
        "FROM lease_terms WHERE lease_id = ANY(:ids)) t "
        "WHERE previous IS NOT NULL AND cold > previous AND valid_from <= :today "
        "ORDER BY lease_id, valid_from DESC"), {"ids": lease_ids, "today": today})}


async def terms_at(conn: AsyncConnection, lease_id: int, when: date):
    return (await conn.execute(text(
        "SELECT t.cold, t.nk, t.heat, t.extra, t.extra_label FROM lease_terms t WHERE t.lease_id = :l "
        "ORDER BY (t.valid_from <= :d) DESC, "
        "CASE WHEN t.valid_from <= :d THEN t.valid_from END DESC, t.valid_from LIMIT 1"),
        {"l": lease_id, "d": when})).one_or_none()


async def counts(conn: AsyncConnection, today: date, *, scope: Scope):
    """Zahlen für den Kopf der Übersicht."""
    params = {"today": today}
    return (await conn.execute(text(f"""
        SELECT (SELECT count(*) FROM houses h WHERE {scope.where("h.id", params)}) AS houses,
               (SELECT count(*) FROM units u WHERE {scope.where("u.house_id", params)}) AS units,
               (SELECT count(DISTINCT l.unit_id) FROM leases l JOIN units u ON u.id = l.unit_id
                WHERE {ACTIVE} AND {scope.where("u.house_id", params)}) AS occupied"""), params)).one()


async def vacancies(conn: AsyncConnection, today: date, *, scope: Scope) -> list:
    """Wohnungen ohne laufenden Vertrag, mit dem Tag, seit dem sie leer stehen."""
    params = {"today": today}
    return (await conn.execute(text(f"""
        SELECT u.id, u.label, h.name AS house_name,
               (SELECT max(p.end_on) FROM leases p WHERE p.unit_id = u.id AND p.end_on < :today) AS last_end,
               (SELECT min(n.start_on) FROM leases n WHERE n.unit_id = u.id AND n.start_on > :today) AS next_start
        FROM units u JOIN houses h ON h.id = u.house_id
        WHERE NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id = u.id AND {ACTIVE})
          AND {scope.where("u.house_id", params)}
        ORDER BY h.name, u.sort, u.label, u.id"""), params)).all()


def vacant_since(row) -> date | None:
    return row.last_end + timedelta(days=1) if row.last_end else None
