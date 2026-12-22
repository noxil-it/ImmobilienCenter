"""Offene Posten: nicht gezahlte Mieten mit Mahnstufe und Forderungen gegen Mieter und frühere Mieter.

Eine Forderung (Tabelle claims) steht außerhalb der laufenden Miete: Nachzahlung aus einer Nebenkostenabrechnung,
Mietrückstand eines ausgezogenen Mieters, Kosten eines Verfahrens, Schadensersatz. Sie bleibt offen, bis sie bezahlt
oder ausgebucht ist. Die Nachzahlungen einer abgeschlossenen Abrechnung entstehen von selbst.
"""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, fmt, ledger
from app.access import ALL, Scope
from app.estate import Invalid

KINDS = {"miete": "Mietrückstand", "nebenkosten": "Nebenkosten-Nachzahlung", "verfahren": "Verfahrenskosten",
         "schaden": "Schadensersatz", "sonstiges": "Sonstiges"}
LEVELS = {0: "offen", 1: "Zahlungserinnerung", 2: "1. Mahnung", 3: "2. Mahnung", 4: "gerichtlich"}
ZERO = Decimal(0)
# Art der Forderung -> Art der Buchung, wenn eine Zahlung als Einnahme gebucht wird
BOOK_AS = {"nebenkosten": "nk_nachzahlung", "miete": "sonstige_einnahme", "verfahren": "sonstige_einnahme",
           "schaden": "sonstige_einnahme", "sonstiges": "sonstige_einnahme"}

COLUMNS = ("c.*, c.amount - c.paid AS rest, h.name AS house_name, u.label AS unit_label, d.name AS document_name, "
           "d.house_id AS document_house_id")


def _from(scope: Scope, params: dict) -> str:
    """Nur Forderungen der Häuser des Benutzers; der Name des Dokuments nur, wenn er es sehen darf."""
    return ("FROM claims c JOIN houses h ON h.id = c.house_id LEFT JOIN units u ON u.id = c.unit_id "
            f"LEFT JOIN documents d ON d.id = c.document_id AND {scope.where('d.house_id', params)} "
            f"WHERE {scope.where('c.house_id', params)}")


def _shown(rows: list, tenants: Scope) -> list:
    """Der Schuldner einer Forderung an einem Mietverhältnis ist der Mieter: Sein Name gehört zum Modul Objekt und
    steht nur an Häusern da, an denen der Benutzer es hat (tenants). Sonst bleibt das Feld leer; Haus und Wohnung
    nennen die Forderung weiter."""
    if not tenants.limited:
        return rows
    return [row if row.lease_id is None or tenants.allows(row.house_id)
            else SimpleNamespace(**{**row._asdict(), "debtor": ""}) for row in rows]


async def listing(conn: AsyncConnection, *, scope: Scope, closed: bool = False, house_id: int | None = None,
                  limit: int = 300, tenants: Scope = ALL) -> list:
    """Offene Forderungen, die älteste Fälligkeit zuerst; closed: die erledigten, die jüngste zuerst. tenants: die
    Häuser mit dem Modul Objekt (_shown)."""
    where = "c.closed_on IS NOT NULL" if closed else "c.closed_on IS NULL"
    order = "c.closed_on DESC, c.id DESC" if closed else "c.due_on NULLS LAST, c.id"
    params = {"h": house_id, "limit": limit}
    return _shown((await conn.execute(text(
        f"SELECT {COLUMNS} {_from(scope, params)} AND {where} AND (CAST(:h AS bigint) IS NULL OR c.house_id = :h) "
        f"ORDER BY {order} LIMIT :limit"), params)).all(), tenants)


async def get(conn: AsyncConnection, claim_id: int, *, scope: Scope, tenants: Scope = ALL):
    params = {"id": claim_id}
    row = (await conn.execute(text(f"SELECT {COLUMNS} {_from(scope, params)} AND c.id = :id"), params)).one_or_none()
    return None if row is None else _shown([row], tenants)[0]


async def summary(conn: AsyncConnection, today: date, *, scope: Scope):
    """Zahl und Summe der offenen Forderungen, dazu die überfälligen."""
    params = {"today": today}
    return (await conn.execute(text(
        "SELECT count(*) AS n, coalesce(sum(amount - paid), 0) AS rest, "
        "count(*) FILTER (WHERE due_on < :today) AS overdue FROM claims WHERE closed_on IS NULL "
        f"AND {scope.where('house_id', params)}"), params)).one()


async def save(conn: AsyncConnection, claim_id: int | None, *, scope: Scope, house_id: int | None, unit_id: int | None,
               lease_id: int | None, debtor: str, kind: str, label: str, amount: Decimal | None, due_on: date | None,
               level: int, reference: str, note: str, user_id: int | None = None) -> int:
    """Forderung anlegen oder ändern. Ein Mietverhältnis bestimmt Wohnung, Haus und – wenn leer – den Schuldner."""
    if kind not in KINDS:
        raise Invalid("Bitte eine Art wählen.")
    if level not in LEVELS:
        raise Invalid("Unbekannte Mahnstufe.")
    if amount is None or amount <= 0:
        raise Invalid("Bitte einen Betrag größer als 0 angeben.")
    if lease_id is not None:
        lease = (await conn.execute(text(
            "SELECT l.unit_id, l.tenant, u.house_id FROM leases l JOIN units u ON u.id = l.unit_id WHERE l.id = :l"),
            {"l": lease_id})).one_or_none()
        if lease is None:
            raise scope.unknown(Invalid("Dieses Mietverhältnis gibt es nicht."))
        unit_id, house_id, debtor = lease.unit_id, lease.house_id, debtor.strip() or lease.tenant
    elif unit_id is not None:
        house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"), {"u": unit_id})).scalar_one_or_none()
        if house_id is None and scope.limited:
            raise access.Denied
    if house_id is not None:
        scope.check(house_id)
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :h"), {"h": house_id})).first():
        raise Invalid("Bitte ein Haus, eine Wohnung oder ein Mietverhältnis wählen.")
    if claim_id is not None:
        await access.require(conn, scope, "claim", claim_id)
    if not debtor.strip():
        raise Invalid("Bitte den Schuldner angeben.")
    values = {"h": house_id, "u": unit_id, "l": lease_id, "debtor": debtor.strip()[:160], "kind": kind,
              "label": label.strip()[:200], "amount": fmt.cents(amount), "due": due_on, "level": level,
              "ref": reference.strip()[:200], "note": note.strip()[:1000]}
    if claim_id is None:
        return (await conn.execute(text(
            "INSERT INTO claims (house_id, unit_id, lease_id, debtor, kind, label, amount, due_on, level, reference, "
            "note, created_by) VALUES (:h, :u, :l, :debtor, :kind, :label, :amount, :due, :level, :ref, :note, :user) "
            "RETURNING id"), {**values, "user": user_id})).scalar_one()
    await conn.execute(text(
        "UPDATE claims SET house_id = :h, unit_id = :u, lease_id = :l, debtor = :debtor, kind = :kind, label = :label, "
        "amount = :amount, due_on = :due, level = :level, reference = :ref, note = :note WHERE id = :id"),
        {**values, "id": claim_id})
    await _settle(conn, claim_id)
    return claim_id


async def _settle(conn: AsyncConnection, claim_id: int, when: date | None = None) -> None:
    """Erledigt, sobald alles bezahlt ist; wieder offen, wenn nicht (außer ausgebucht)."""
    await conn.execute(text(
        "UPDATE claims SET closed_on = CASE WHEN paid >= amount THEN coalesce(closed_on, :d) "
        "WHEN written_off THEN closed_on ELSE NULL END WHERE id = :id"), {"id": claim_id, "d": when or date.today()})


async def pay(conn: AsyncConnection, claim_id: int, amount: Decimal | None, paid_on: date | None, *, scope: Scope,
              book: bool, user_id: int | None = None) -> Decimal:
    """Eine Zahlung auf die Forderung; book: zugleich als Einnahme buchen. Liefert den Rest."""
    row = await get(conn, claim_id, scope=scope)
    if row is None:
        raise Invalid("Diese Forderung gibt es nicht.")
    if amount is None or amount <= 0:
        raise Invalid("Bitte den gezahlten Betrag angeben.")
    amount = fmt.cents(amount)
    if amount > row.rest:
        raise Invalid(f"Offen sind nur noch {fmt.eur2(row.rest)}.")
    paid_on = paid_on or date.today()
    await conn.execute(text("UPDATE claims SET paid = paid + :a, written_off = false WHERE id = :id"),
                       {"a": amount, "id": claim_id})
    await _settle(conn, claim_id, paid_on)
    if book:
        visible = await access.document_visible(conn, scope, row.document_id)
        await ledger.save(conn, None, scope=scope, booked_on=paid_on, house_id=row.house_id, unit_id=row.unit_id,
                          category=BOOK_AS[row.kind], amount=amount, label=row.label or KINDS[row.kind],
                          party=row.debtor, document_id=row.document_id if visible else None, user_id=user_id,
                          document_linked=True)
    return row.rest - amount


async def write_off(conn: AsyncConnection, claim_id: int, undo: bool = False) -> None:
    """Ausbuchen: nicht mehr einbringlich. undo nimmt es zurück."""
    if undo:
        await conn.execute(text("UPDATE claims SET written_off = false, closed_on = NULL WHERE id = :id AND written_off"),
                           {"id": claim_id})
        return
    await conn.execute(text(
        "UPDATE claims SET written_off = true, closed_on = coalesce(closed_on, current_date) WHERE id = :id "
        "AND closed_on IS NULL"), {"id": claim_id})


async def delete(conn: AsyncConnection, claim_id: int) -> None:
    await conn.execute(text("DELETE FROM claims WHERE id = :id"), {"id": claim_id})


async def sync_statement(conn: AsyncConnection, statement_id: int) -> int:
    """Die Nachzahlungen einer abgeschlossenen Abrechnung als Forderungen führen. Vorhandene ziehen im Betrag nach;
    entfällt eine Nachzahlung, geht die Forderung, soweit darauf noch nichts gezahlt ist. Liefert ihre Zahl."""
    row = (await conn.execute(text(
        "SELECT s.house_id, s.period_end, s.issued_on, s.status, s.manual FROM nk_statements s WHERE s.id = :s"),
        {"s": statement_id})).one()
    # nacherfasst: nur, was dort als noch offen gekennzeichnet ist (alte Nachzahlungen sind in aller Regel beglichen)
    wanted = {} if row.status != "abgeschlossen" else {r.lease_id: r for r in await conn.execute(text(
        "SELECT lease_id, unit_id, tenant, -balance AS amount, document_id, issued_on FROM nk_results "
        "WHERE statement_id = :s AND balance < 0 AND lease_id IS NOT NULL AND (open OR NOT :manual)"),
        {"s": statement_id, "manual": row.manual})}
    existing = {r.lease_id: r for r in await conn.execute(text(
        "SELECT id, lease_id, paid FROM claims WHERE statement_id = :s"), {"s": statement_id})}
    for lease_id, claim in existing.items():
        if lease_id not in wanted and claim.paid == 0:
            await conn.execute(text("DELETE FROM claims WHERE id = :id"), {"id": claim.id})
    label = f"Nebenkostenabrechnung {row.period_end.year}"
    for lease_id, result in wanted.items():
        if lease_id in existing:
            await conn.execute(text(
                "UPDATE claims SET amount = greatest(:a, paid, 0.01), document_id = :d WHERE id = :id"),
                {"a": result.amount, "d": result.document_id, "id": existing[lease_id].id})
            await _settle(conn, existing[lease_id].id)
        else:
            await conn.execute(text(
                "INSERT INTO claims (house_id, unit_id, lease_id, debtor, kind, label, amount, due_on, statement_id, "
                "document_id) VALUES (:h, :u, :l, :debtor, 'nebenkosten', :label, :a, :due, :s, :d)"),
                {"h": row.house_id, "u": result.unit_id, "l": lease_id, "debtor": result.tenant, "label": label,
                 "a": result.amount, "due": (result.issued_on or row.issued_on or date.today()) + timedelta(days=30),
                 "s": statement_id, "d": result.document_id})
    return len(wanted)


async def rent_arrears(conn: AsyncConnection, today: date, *, scope: Scope, tenants: Scope) -> list:
    """Offene Mieten (nicht gezahlt oder nur teilweise: row.rest ist offen von row.total) mit Mahnstufe und Notiz,
    je Mieter zusammen, die älteste zuerst. tenants: die Häuser mit dem Modul Objekt, nur dort steht der Name des
    Mieters an der Zeile."""
    from app import rents

    marks = {(row.lease_id, row.month): row for row in await conn.execute(text(
        "SELECT lease_id, month, level, note FROM rent_unpaid"))}
    rows = []
    for row in await rents.unpaid(conn, today, scope=scope, tenants=tenants):
        mark = marks.get((row.lease_id, row.month))
        rows.append({"row": row, "level": mark.level if mark else 0, "note": mark.note if mark else ""})
    rows.sort(key=lambda item: (item["row"].house_name, item["row"].unit_label, item["row"].lease_id, item["row"].month))
    return rows


async def set_rent_level(conn: AsyncConnection, lease_id: int, month: date, level: int, note: str) -> None:
    if level not in LEVELS:
        raise Invalid("Unbekannte Mahnstufe.")
    await conn.execute(text("UPDATE rent_unpaid SET level = :level, note = :note WHERE lease_id = :l AND month = :m"),
                       {"level": level, "note": note.strip()[:300], "l": lease_id, "m": fmt.month_start(month)})
