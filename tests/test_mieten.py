"""Mieten werden von selbst gebucht, außer der Monat ist als nicht gezahlt gekennzeichnet."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import estate, fmt, hints, ledger, rents
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio
TODAY = date.today()
THIS = fmt.month_start(TODAY)


async def lease(conn, *, start: date, end: date | None = None, tenant: str = "Erika Beispiel") -> int:
    house = await estate.save_house(conn, None, name="Testhaus", street="Testweg 1", zip_code="04109", city="Leipzig",
                                    year_built=None, purchased_on=None, purchase_price=None, notes="")
    unit = await estate.save_unit(conn, None, house_id=house, label="WE 1", position="EG", area=D(60), rooms=D(2),
                                  features="", extras="", mea=None)
    return await estate.save_lease(conn, None, unit_id=unit, tenant=tenant, email="", phone="", persons=1,
                                   start_on=start, end_on=end, deposit=None, deposit_note="", rent_type="standard",
                                   notice_months=3, notes="", cold=D(500), nk=D(120), heat=D(80))


async def booked(conn, lease_id: int) -> dict:
    rows = await conn.execute(text(
        "SELECT rent_month, amount, rent_cold, booked_on, auto FROM bookings WHERE category = 'miete' AND lease_id = :l"),
        {"l": lease_id})
    return {row.rent_month: row for row in rows}


async def test_vertrag_bucht_seine_mieten_ab_mietbeginn(engine):
    start = fmt.add_months(THIS, -5)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start)
        rows = await booked(conn, lease_id)
        assert sorted(rows) == fmt.months_in(start, THIS)
        assert all(row.amount == D(700) and row.auto and row.booked_on == month for month, row in rows.items())
        assert fmt.add_months(THIS, 1) not in rows  # der kommende Monat erst, wenn er beginnt
        await rents.sync(conn)  # ein zweiter Lauf bucht nichts doppelt
        assert len(await booked(conn, lease_id)) == 6
        totals = await ledger.totals(conn, start, fmt.month_end(THIS))
        assert totals.cold == D(3000) and totals.advances == D(1200)


async def test_anteilig_bei_beginn_und_ende_im_monat(engine):
    start = fmt.add_months(THIS, -3).replace(day=16)
    end = fmt.add_months(THIS, -1).replace(day=10)
    async with engine.begin() as conn:
        rows = await booked(conn, await lease(conn, start=start, end=end))
        first, last = fmt.month_start(start), fmt.month_start(end)
        assert sorted(rows) == [first, fmt.add_months(first, 1), last]
        days = fmt.month_end(first).day
        assert rows[first].rent_cold == fmt.cents(D(500) * (days - 15) / days) and rows[first].booked_on == start
        assert rows[last].rent_cold == fmt.cents(D(500) * 10 / fmt.month_end(last).day)
        assert rows[fmt.add_months(first, 1)].amount == D(700)


async def test_nicht_gezahlt_und_doch_gezahlt(engine):
    month = fmt.add_months(THIS, -1)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=fmt.add_months(THIS, -3))
        assert await rents.mark_unpaid(conn, lease_id, month, None) == "Erika Beispiel"
        assert month not in await booked(conn, lease_id)
        await rents.sync(conn)  # bleibt ungebucht
        assert month not in await booked(conn, lease_id) and await rents.unpaid_count(conn) == 1
        found = [hint.title for hint in await hints.items(conn, TODAY)]
        assert "1 Miete nicht gezahlt" in found
        state = {row.month: row for row in await rents.month(conn, month, TODAY)}[month]
        assert state.unpaid and state.booking_id is None and state.total == D(700)
        # kommende Monate und Monate außerhalb des Vertrags lassen sich nicht kennzeichnen
        assert await rents.mark_unpaid(conn, lease_id, fmt.add_months(THIS, 1), None) is None
        assert await rents.mark_unpaid(conn, lease_id, fmt.add_months(THIS, -9), None) is None
        await rents.mark_paid(conn, lease_id, month)
        assert (await booked(conn, lease_id))[month].amount == D(700) and await rents.unpaid_count(conn) == 0


async def test_buchungen_folgen_dem_vertrag(engine):
    start = fmt.add_months(THIS, -4)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start)
        raised = fmt.add_months(THIS, -1)
        await estate.set_terms(conn, lease_id, valid_from=raised, cold=D(550), nk=D(130), heat=D(80), note="")
        rows = await booked(conn, lease_id)
        assert rows[raised].amount == D(760) and rows[THIS].amount == D(760) and rows[start].amount == D(700)
        # eine von Hand geänderte Buchung (Teilzahlung) bleibt, wie sie ist
        partial = (await conn.execute(text(
            "SELECT id, house_id, unit_id FROM bookings WHERE lease_id = :l AND rent_month = :m"),
            {"l": lease_id, "m": start})).one()
        await ledger.save(conn, partial.id, booked_on=start, house_id=partial.house_id, unit_id=partial.unit_id,
                          category="miete", amount=D(400), label="Teilzahlung", party="Erika Beispiel", user_id=None,
                          rent_month=start)
        await estate.set_terms(conn, lease_id, valid_from=start, cold=D(520), nk=D(120), heat=D(80), note="")
        rows = await booked(conn, lease_id)
        assert rows[start].amount == D(400) and not rows[start].auto
        assert rows[fmt.add_months(start, 1)].amount == D(720)
        # Mietende: was danach gebucht war, entfällt
        values = (await conn.execute(text("SELECT * FROM leases WHERE id = :l"), {"l": lease_id})).one()
        await estate.save_lease(conn, lease_id, unit_id=values.unit_id, tenant="Erika Muster", email="", phone="",
                                persons=1, start_on=values.start_on, end_on=fmt.month_end(fmt.add_months(THIS, -2)),
                                deposit=None, deposit_note="", rent_type="standard", notice_months=3, notes="")
        rows = await booked(conn, lease_id)
        assert max(rows) == fmt.add_months(THIS, -2) and len(rows) == 3
        # ein gelöschter Vertrag nimmt seine automatischen Buchungen mit, die von Hand bleibt
        await estate.delete_lease(conn, lease_id)
        left = (await conn.execute(text("SELECT amount, auto FROM bookings WHERE category = 'miete'"))).all()
        assert [(row.amount, row.auto) for row in left] == [(D(400), False)]


async def test_geloeschte_miete_gilt_als_nicht_gezahlt(engine):
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=fmt.add_months(THIS, -2))
        booking_id = (await conn.execute(text(
            "SELECT id FROM bookings WHERE lease_id = :l AND rent_month = :m"), {"l": lease_id, "m": THIS})).scalar_one()
        await ledger.delete(conn, booking_id)
        await rents.sync(conn)
        assert THIS not in await booked(conn, lease_id) and await rents.unpaid_count(conn) == 1
        # eine Buchung von Hand für den Monat hebt das Kennzeichen auf
        unit = (await conn.execute(text("SELECT unit_id FROM leases WHERE id = :l"), {"l": lease_id})).scalar_one()
        await ledger.save(conn, None, booked_on=TODAY, house_id=None, unit_id=unit, category="miete", amount=D(700),
                          label="Miete nachgezahlt", party="Erika Beispiel", user_id=None, rent_month=THIS)
        assert await rents.unpaid_count(conn) == 0 and (await booked(conn, lease_id))[THIS].amount == D(700)


async def test_seite_mieten(engine, tmp_path):
    await add_user(engine, "verwalterin", "verwalter")
    await add_user(engine, "lesen", "leser")
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=fmt.add_months(THIS, -2))
    last = fmt.add_months(THIS, -1)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwalterin")
        page = await client.get("/buchungen/mieten")
        assert page.status_code == 200 and "1 gebucht" in page.text and "Nicht gezahlt" in page.text
        response = await client.form("/buchungen/mieten/nicht-gezahlt", {"lease": str(lease_id), "month": last.isoformat()})
        assert response.status_code == 303 and response.headers["location"] == f"/buchungen/mieten?monat={last:%Y-%m}"
        page = await client.get(response.headers["location"])
        assert "gilt als nicht gezahlt" in page.text and "Doch gezahlt" in page.text and "0 gebucht" in page.text
        assert "Nicht gezahlt in anderen Monaten" in (await client.get("/buchungen/mieten")).text
        assert "1 nicht gezahlt" in (await client.get("/buchungen")).text
        assert "1 Miete nicht gezahlt" in (await client.get("/")).text
        response = await client.form("/buchungen/mieten/gezahlt", {"lease": str(lease_id), "month": last.isoformat()})
        assert response.status_code == 303
        assert "1 gebucht" in (await client.get(f"/buchungen/mieten?monat={last:%Y-%m}")).text
        coming = await client.get(f"/buchungen/mieten?monat={fmt.add_months(THIS, 1):%Y-%m}")
        assert coming.status_code == 200 and "1 fällig" in coming.text and "Nicht gezahlt" not in coming.text
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        assert "Nicht gezahlt</button>" not in (await client.get("/buchungen/mieten")).text
        denied = await client.form("/buchungen/mieten/nicht-gezahlt", {"lease": str(lease_id), "month": last.isoformat()})
        assert denied.status_code == 403
