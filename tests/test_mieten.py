"""Mieten werden von selbst gebucht, außer der Monat ist als nicht gezahlt gekennzeichnet; dazu Zeitraum,
Teilzahlung, Verrechnung, Zahltag und Mietanpassung mitten im Monat."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import access, claims, estate, fmt, hints, ledger, rents
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio
TODAY = date.today()
THIS = fmt.month_start(TODAY)


async def lease(conn, *, start: date, end: date | None = None, tenant: str = "Erika Beispiel", **more) -> int:
    house = await estate.save_house(conn, None, name="Testhaus", street="Testweg 1", zip_code="04109", city="Leipzig",
                                    year_built=None, purchased_on=None, purchase_price=None, notes="")
    unit = await estate.save_unit(conn, None, house_id=house, label="WE 1", position="EG", area=D(60), rooms=D(2),
                                  features="", extras="", mea=None)
    return await estate.save_lease(conn, None, unit_id=unit, tenant=tenant, email="", phone="", persons=1,
                                   start_on=start, end_on=end, deposit=None, deposit_note="", rent_type="standard",
                                   notice_months=3, notes="", cold=D(500), nk=D(120), heat=D(80), **more)


async def booked(conn, lease_id: int) -> dict:
    rows = await conn.execute(text(
        "SELECT id, rent_month, amount, rent_cold, rent_nk, rent_heat, rent_credit, rent_deposit, booked_on, auto, label "
        "FROM bookings WHERE category = 'miete' AND lease_id = :l"), {"l": lease_id})
    return {row.rent_month: row for row in rows}


async def pay_day(conn, lease_id: int) -> tuple:
    """(Zahltag, gültig ab)"""
    return tuple((await conn.execute(text("SELECT pay_day, pay_day_from FROM leases WHERE id = :l"), {"l": lease_id})).one())


async def marks(conn, lease_id: int) -> list[date]:
    return [row.month for row in await conn.execute(text(
        "SELECT month FROM rent_unpaid WHERE lease_id = :l ORDER BY month"), {"l": lease_id})]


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
        totals = await ledger.totals(conn, start, fmt.month_end(THIS), scope=access.ALL)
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
        assert month not in await booked(conn, lease_id) and await rents.unpaid_count(conn, scope=access.ALL) == 1
        found = [hint.title for hint in await hints.items(conn, TODAY, scope=access.ALL)]
        assert "1 Miete nicht gezahlt" in found
        state = {row.month: row for row in await rents.month(conn, month, TODAY, scope=access.ALL, tenants=access.ALL)}[month]
        assert state.unpaid and state.booking_id is None and state.total == D(700)
        # kommende Monate und Monate außerhalb des Vertrags lassen sich nicht kennzeichnen
        assert await rents.mark_unpaid(conn, lease_id, fmt.add_months(THIS, 1), None) is None
        assert await rents.mark_unpaid(conn, lease_id, fmt.add_months(THIS, -9), None) is None
        await rents.mark_paid(conn, lease_id, month)
        assert (await booked(conn, lease_id))[month].amount == D(700) and await rents.unpaid_count(conn, scope=access.ALL) == 0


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
        await ledger.save(conn, partial.id, scope=access.ALL, booked_on=start, house_id=partial.house_id, unit_id=partial.unit_id,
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
        assert THIS not in await booked(conn, lease_id) and await rents.unpaid_count(conn, scope=access.ALL) == 1
        # eine Buchung von Hand für den Monat hebt das Kennzeichen auf
        unit = (await conn.execute(text("SELECT unit_id FROM leases WHERE id = :l"), {"l": lease_id})).scalar_one()
        await ledger.save(conn, None, scope=access.ALL, booked_on=TODAY, house_id=None, unit_id=unit, category="miete", amount=D(700),
                          label="Miete nachgezahlt", party="Erika Beispiel", user_id=None, rent_month=THIS)
        assert await rents.unpaid_count(conn, scope=access.ALL) == 0 and (await booked(conn, lease_id))[THIS].amount == D(700)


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
        assert "1 offen" in (await client.get("/buchungen")).text
        assert "1 Miete nicht gezahlt" in (await client.get("/")).text
        response = await client.form("/buchungen/mieten/gezahlt", {"lease": str(lease_id), "month": last.isoformat()})
        assert response.status_code == 303
        assert "1 gebucht" in (await client.get(f"/buchungen/mieten?monat={last:%Y-%m}")).text
        coming = await client.get(f"/buchungen/mieten?monat={fmt.add_months(THIS, 1):%Y-%m}")
        assert coming.status_code == 200 and "1 fällig" in coming.text
        assert f"fällig am {fmt.day(fmt.add_months(THIS, 1))}" in coming.text
        assert 'action="/buchungen/mieten/nicht-gezahlt"' not in coming.text  # noch nichts zu kennzeichnen
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        assert "Nicht gezahlt</button>" not in (await client.get("/buchungen/mieten")).text
        denied = await client.form("/buchungen/mieten/nicht-gezahlt", {"lease": str(lease_id), "month": last.isoformat()})
        assert denied.status_code == 403


async def test_zeitraum_nicht_gezahlt_und_zurueck(engine):
    start = fmt.add_months(THIS, -6)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start)
        # ein Monat ist von Hand gebucht: Er bleibt, wie er ist
        manual = fmt.add_months(THIS, -4)
        row = (await conn.execute(text(
            "SELECT id, unit_id FROM bookings WHERE lease_id = :l AND rent_month = :m"), {"l": lease_id, "m": manual})).one()
        await ledger.save(conn, row.id, scope=access.ALL, booked_on=manual, house_id=None, unit_id=row.unit_id, category="miete",
                          amount=D(650), label="Miete bar", party="Erika Beispiel", user_id=None, rent_month=manual)
        # von vor dem Mietbeginn bis in die Zukunft: nur die fälligen Monate des Vertrags zählen
        assert await rents.mark_unpaid_range(conn, lease_id, fmt.add_months(THIS, -9), fmt.add_months(THIS, 3), None) == (6, 1)
        assert await marks(conn, lease_id) == [month for month in fmt.months_in(start, THIS) if month != manual]
        assert list(await booked(conn, lease_id)) == [manual]
        await rents.sync(conn)
        assert list(await booked(conn, lease_id)) == [manual] and await rents.unpaid_count(conn, scope=access.ALL) == 6
        assert await rents.mark_unpaid_range(conn, lease_id, start, THIS, None) == (0, 1)  # nichts mehr zu kennzeichnen
        # einen Teil zurücknehmen, dann den Rest
        assert await rents.mark_paid_range(conn, lease_id, start, fmt.add_months(THIS, -3)) == 3
        assert await marks(conn, lease_id) == fmt.months_in(fmt.add_months(THIS, -2), THIS)
        assert await rents.mark_paid_range(conn, lease_id, fmt.add_months(THIS, -12), fmt.add_months(THIS, 12)) == 3
        rows = await booked(conn, lease_id)
        assert sorted(rows) == fmt.months_in(start, THIS) and await marks(conn, lease_id) == []
        assert all(row.auto == (month != manual) for month, row in rows.items())
        with pytest.raises(estate.Invalid):
            await rents.mark_unpaid_range(conn, lease_id, THIS, fmt.add_months(THIS, -1), None)
        with pytest.raises(estate.Invalid):
            await rents.mark_paid_range(conn, lease_id, None, THIS)


async def test_teilzahlung_laesst_den_rest_offen(engine):
    month = fmt.add_months(THIS, -1)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=fmt.add_months(THIS, -3))
        # gebuchte Miete: gezahlt wurden nur 400 €
        assert await rents.pay(conn, lease_id, month, D(400)) == (D(400), D(300))
        row = (await booked(conn, lease_id))[month]
        # verhältnisgleich auf Kaltmiete, Nebenkosten und Heizung; die Summe ist der Betrag
        assert (row.amount, row.rent_cold, row.rent_nk, row.rent_heat) == (D(400), D("285.72"), D("68.57"), D("45.71"))
        assert not row.auto and row.label.endswith("· Teilzahlung") and await marks(conn, lease_id) == [month]
        await rents.sync(conn)  # bleibt, wie sie ist
        assert (await booked(conn, lease_id))[month].amount == D(400)
        state = (await rents.month(conn, month, TODAY, scope=access.ALL, tenants=access.ALL))[0]
        assert state.state == "partial" and state.rest == D(300) and state.total == D(700)
        open_rent = (await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL))[0]
        assert (open_rent.total, open_rent.paid, open_rent.rest) == (D(700), D(400), D(300))
        assert await rents.unpaid_count(conn, scope=access.ALL) == 1
        # bei den offenen Posten mit Mahnstufe, und bei den Hinweisen mit dem Rest
        await claims.set_rent_level(conn, lease_id, month, 2, "gemahnt")
        arrears = await claims.rent_arrears(conn, TODAY, scope=access.ALL, tenants=access.ALL)
        assert [(item["row"].rest, item["level"], item["note"]) for item in arrears] == [(D(300), 2, "gemahnt")]
        found = {hint.title: hint.text for hint in await hints.items(conn, TODAY, scope=access.ALL)}
        assert "Rest 300,00" in found["1 Miete teilweise offen"] and "1 Miete nicht gezahlt" not in found
        # die Nebenkostenabrechnung sieht als gezahlt, was gebucht ist
        totals = await ledger.totals(conn, month, fmt.month_end(month), scope=access.ALL)
        assert totals.cold == D("285.72") and totals.advances == D("114.28")
        # die Buchung von Hand ändern (etwa einen Beleg anhängen) lässt den Rest offen
        row = (await booked(conn, lease_id))[month]
        unit = (await conn.execute(text("SELECT l.unit_id, u.house_id FROM leases l JOIN units u ON u.id = l.unit_id "
                                        "WHERE l.id = :l"), {"l": lease_id})).one()
        await ledger.save(conn, row.id, scope=access.ALL, booked_on=row.booked_on, house_id=unit.house_id, unit_id=unit.unit_id,
                          category="miete", amount=D(400), label=row.label, party="", rent_month=month,
                          rent_cold=row.rent_cold, rent_nk=row.rent_nk, rent_heat=row.rent_heat)
        assert await marks(conn, lease_id) == [month] and (await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL))[0].rest == D(300)
        # mehr als offen geht nicht; eine weitere Zahlung senkt den Rest und behält Mahnstufe und Notiz
        with pytest.raises(estate.Invalid, match="Offen sind nur noch 300,00"):
            await rents.pay(conn, lease_id, month, D("300.01"))
        with pytest.raises(estate.Invalid):
            await rents.pay(conn, lease_id, month, D(-5))
        assert await rents.pay(conn, lease_id, month, D(100)) == (D(100), D(200))
        assert (await claims.rent_arrears(conn, TODAY, scope=access.ALL, tenants=access.ALL))[0]["level"] == 2
        row = (await booked(conn, lease_id))[month]
        assert row.amount == D(500) == row.rent_cold + row.rent_nk + row.rent_heat
        # eine Mieterhöhung ändert die Teilzahlung nicht, nur den Rest
        await estate.set_terms(conn, lease_id, valid_from=month, cold=D(550), nk=D(120), heat=D(80), note="")
        assert (await booked(conn, lease_id))[month].amount == D(500)
        assert (await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL))[0].rest == D(250)
        # ohne Betrag: der ganze Rest; die Buchung folgt danach wieder dem Vertrag
        assert await rents.pay(conn, lease_id, month, None) == (D(250), D(0))
        row = (await booked(conn, lease_id))[month]
        assert (row.amount, row.rent_cold, row.rent_nk, row.auto, row.label) == (D(750), D(550), D(120), True,
                                                                              f"Miete {fmt.MONTHS[month.month - 1]}")
        assert await marks(conn, lease_id) == [] and await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL) == []
        with pytest.raises(estate.Invalid, match="nichts offen"):
            await rents.pay(conn, lease_id, month, D(750))  # das wäre die ganze Miete
        with pytest.raises(estate.Invalid, match="keine Miete fällig"):
            await rents.pay(conn, lease_id, fmt.add_months(THIS, 2), D(100))
        # nicht gezahlt, dann in zwei Teilen gezahlt; „vollständig gezahlt“ gleicht den Rest aus
        assert await rents.mark_unpaid(conn, lease_id, month, None) == "Erika Beispiel"
        assert await rents.pay(conn, lease_id, month, D(150)) == (D(150), D(600))
        row = (await booked(conn, lease_id))[month]
        assert row.amount == D(150) and row.booked_on == month and not row.auto
        await rents.mark_paid(conn, lease_id, month)
        row = (await booked(conn, lease_id))[month]
        assert row.amount == D(750) and row.auto and await marks(conn, lease_id) == []
        # eine von Hand geänderte Buchung unter der Miete: Der Rest lässt sich nachträglich als offen führen
        other = fmt.add_months(THIS, -2)
        booking = (await conn.execute(text(
            "SELECT id, unit_id FROM bookings WHERE lease_id = :l AND rent_month = :m"), {"l": lease_id, "m": other})).one()
        await ledger.save(conn, booking.id, scope=access.ALL, booked_on=other, house_id=None, unit_id=booking.unit_id, category="miete",
                          amount=D(600), label="Miete gekürzt", party="Erika Beispiel", user_id=None, rent_month=other)
        assert await marks(conn, lease_id) == []
        assert await rents.pay(conn, lease_id, other, D(600)) == (D(600), D(100))
        assert await marks(conn, lease_id) == [other]
        assert (await booked(conn, lease_id))[other].label == "Miete gekürzt · Teilzahlung"
        # „nicht gezahlt“ verwirft die Teilzahlung
        await rents.mark_unpaid(conn, lease_id, other, None)
        assert other not in await booked(conn, lease_id) and (await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL))[0].rest == D(700)


async def test_verrechnung_mit_guthaben_und_kaution(engine):
    first, second, third = (fmt.add_months(THIS, offset) for offset in (-3, -2, -1))
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=first, end=fmt.month_end(third))
        await conn.execute(text("UPDATE leases SET deposit = 1500 WHERE id = :l"), {"l": lease_id})
        # nicht gezahlt und ganz mit der Kaution verrechnet: beglichen, in voller Höhe gebucht, mit Vermerk
        await rents.mark_unpaid(conn, lease_id, first, None)
        assert await rents.pay(conn, lease_id, first, None, "kaution") == (D(700), D(0))
        row = (await booked(conn, lease_id))[first]
        assert (row.amount, row.rent_cold, row.rent_nk, row.rent_heat) == (D(700), D(500), D(120), D(80))
        assert (row.rent_deposit, row.rent_credit, row.auto) == (D(700), D(0), False)
        assert row.label.endswith(f"· verrechnet mit Kaution {fmt.eur2(700)}") and await marks(conn, lease_id) == []
        # Teilzahlung, der Rest mit einem Guthaben verrechnet
        await rents.pay(conn, lease_id, second, D(400))
        assert await rents.pay(conn, lease_id, second, D(100), "guthaben") == (D(100), D(200))
        assert await rents.pay(conn, lease_id, second, None, "guthaben") == (D(200), D(0))
        row = (await booked(conn, lease_id))[second]
        assert (row.amount, row.rent_cold, row.rent_credit, row.auto) == (D(700), D(500), D(300), False)
        assert "Teilzahlung" not in row.label and row.label.endswith(f"· verrechnet mit Guthaben {fmt.eur2(300)}")
        assert await marks(conn, lease_id) == [] and await rents.unpaid(conn, TODAY, scope=access.ALL, tenants=access.ALL) == []
        # gebuchte Miete: Der Betrag bleibt, vermerkt wird, wie viel davon verrechnet ist
        assert await rents.pay(conn, lease_id, third, D(200), "guthaben") == (D(200), D(0))
        assert await rents.pay(conn, lease_id, third, D(100), "kaution") == (D(100), D(0))
        row = (await booked(conn, lease_id))[third]
        assert (row.amount, row.rent_credit, row.rent_deposit, row.auto) == (D(700), D(200), D(100), False)
        assert row.label.endswith(f"· verrechnet mit Guthaben {fmt.eur2(200)} · verrechnet mit Kaution {fmt.eur2(100)}")
        with pytest.raises(estate.Invalid, match="höchstens 400,00"):
            await rents.pay(conn, lease_id, third, D(500), "kaution")
        # gezahlt wurden davon nur 250 €: Der Rest ist offen, das Verrechnete bleibt
        assert await rents.pay(conn, lease_id, third, D(250)) == (D(250), D(150))
        row = (await booked(conn, lease_id))[third]
        assert (row.amount, row.rent_credit, row.rent_deposit) == (D(550), D(200), D(100))
        with pytest.raises(estate.Invalid):
            await rents.pay(conn, lease_id, third, D(100), "tausch")
        state = {row.month: row for month in (first, third) for row in await rents.month(conn, month, TODAY, scope=access.ALL, tenants=access.ALL)}
        assert (state[first].state, state[first].deposit) == ("booked", D(700))
        assert (state[third].state, state[third].rest, state[third].credit) == ("partial", D(150), D(200))
        # die Kaution im Vertrag bleibt; der Hinweis nach dem Auszug nennt, was verrechnet ist
        assert (await conn.execute(text("SELECT deposit FROM leases WHERE id = :l"), {"l": lease_id})).scalar_one() == 1500
        hint = next(hint for hint in await hints.items(conn, TODAY, scope=access.ALL) if hint.title.startswith("Kaution noch nicht"))
        assert "1.500,00" in hint.text and f"davon {fmt.eur2(800)} mit Miete verrechnet" in hint.text
        # „nicht gezahlt“ nimmt die Verrechnung mit
        await rents.mark_unpaid(conn, lease_id, first, None)
        await rents.mark_paid(conn, lease_id, first)
        row = (await booked(conn, lease_id))[first]
        assert (row.amount, row.rent_deposit, row.auto) == (D(700), D(0), True)


async def test_zahltag_bestimmt_den_buchungstag(engine):
    start = fmt.add_months(THIS, -2).replace(day=20)
    async with engine.begin() as conn:
        with pytest.raises(estate.Invalid, match="Zahltag"):
            await lease(conn, start=start, pay_day=29)
        lease_id = await lease(conn, start=start, pay_day=15)
        middle = fmt.add_months(THIS, -1)
        # vor dem Zahltag des laufenden Monats: noch nicht gebucht, sondern fällig
        await rents.sync(conn, THIS.replace(day=14))
        rows = await booked(conn, lease_id)
        assert sorted(rows) == [fmt.month_start(start), middle]
        assert rows[fmt.month_start(start)].booked_on == start  # im ersten Monat frühestens der Mietbeginn
        assert rows[middle].booked_on == middle.replace(day=15)
        state = (await rents.month(conn, THIS, THIS.replace(day=14), scope=access.ALL, tenants=access.ALL))[0]
        assert (state.state, state.due_on, state.booking_id, state.total) == ("due", THIS.replace(day=15), None, D(700))
        assert await rents.mark_unpaid(conn, lease_id, THIS, None, THIS.replace(day=14)) is None
        assert await rents.mark_unpaid_range(conn, lease_id, middle, THIS, None, THIS.replace(day=14)) == (1, 0)
        await rents.mark_paid(conn, lease_id, middle, THIS.replace(day=14))
        # am Zahltag
        await rents.sync(conn, THIS.replace(day=15))
        assert (await booked(conn, lease_id))[THIS].booked_on == THIS.replace(day=15)
        # der Zahltag lässt sich ändern: ohne „gültig ab“ ab dem laufenden Monat, vergangene Monate behalten ihr
        # Datum; ohne Angabe bleibt er
        values = (await conn.execute(text("SELECT * FROM leases WHERE id = :l"), {"l": lease_id})).one()
        common = {"unit_id": values.unit_id, "tenant": values.tenant, "email": "", "phone": "", "persons": 1,
                  "start_on": start, "deposit": None, "deposit_note": "", "rent_type": "standard", "notice_months": 3,
                  "notes": ""}
        await estate.save_lease(conn, lease_id, **common, end_on=None, pay_day=3)
        await estate.save_lease(conn, lease_id, **common, end_on=None)
        assert await pay_day(conn, lease_id) == (3, THIS)
        await rents.sync(conn, THIS.replace(day=15))
        rows = await booked(conn, lease_id)
        assert rows[middle].booked_on == middle.replace(day=15) and rows[fmt.month_start(start)].booked_on == start
        assert rows[THIS].booked_on == THIS.replace(day=3)
        # rückwirkend nur mit einem früheren Monat; bis zum Mietbeginn zurück heißt: für alle Monate
        await estate.save_lease(conn, lease_id, **common, end_on=None, pay_day_from=middle.replace(day=9))
        assert await pay_day(conn, lease_id) == (3, middle)
        rows = await booked(conn, lease_id)
        assert rows[middle].booked_on == middle.replace(day=3) and rows[fmt.month_start(start)].booked_on == start
        await estate.save_lease(conn, lease_id, **common, end_on=None, pay_day_from=start)
        assert await pay_day(conn, lease_id) == (3, None)
        assert (await booked(conn, lease_id))[fmt.month_start(start)].booked_on == start  # weiter frühestens der Beginn
        # endet der Vertrag vor dem Zahltag, ist der letzte Tag der Buchungstag
        await estate.save_lease(conn, lease_id, **common, end_on=THIS.replace(day=2))
        await rents.sync(conn, THIS.replace(day=15))
        last = (await booked(conn, lease_id))[THIS]
        assert last.booked_on == THIS.replace(day=2) and last.rent_cold == fmt.cents(D(500) * 2 / fmt.month_end(THIS).day)
    assert rents.due_on(date(2026, 3, 1), 15, date(2026, 3, 20), None) == date(2026, 3, 20)
    assert rents.due_on(date(2026, 4, 1), 15, date(2026, 3, 20), date(2026, 4, 10)) == date(2026, 4, 10)
    assert rents.due_on(date(2026, 2, 1), 28, date(2020, 1, 1), None) == date(2026, 2, 28)
    # vor „gültig ab“ der Monatserste, im ersten Monat frühestens der Mietbeginn
    assert rents.due_on(date(2026, 5, 1), 15, date(2026, 3, 20), None, date(2026, 6, 1)) == date(2026, 5, 1)
    assert rents.due_on(date(2026, 6, 1), 15, date(2026, 3, 20), None, date(2026, 6, 1)) == date(2026, 6, 15)
    assert rents.due_on(date(2026, 3, 1), 15, date(2026, 3, 20), None, date(2026, 6, 1)) == date(2026, 3, 20)


async def test_zahltag_gilt_ab_einem_monat(engine):
    start = fmt.add_months(THIS, -4)
    second, third, late = (fmt.add_months(THIS, offset) for offset in (-3, -2, -1))
    end = fmt.month_end(THIS)  # als „heute“: Der laufende Monat ist mit jedem Zahltag fällig
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start, pay_day=10)
        await rents.sync(conn, end)
        assert await pay_day(conn, lease_id) == (10, None)
        assert all(row.booked_on == month.replace(day=10) for month, row in (await booked(conn, lease_id)).items())
        values = (await conn.execute(text("SELECT * FROM leases WHERE id = :l"), {"l": lease_id})).one()
        common = {"unit_id": values.unit_id, "tenant": values.tenant, "email": "", "phone": "", "persons": 1,
                  "end_on": None, "deposit": None, "deposit_note": "", "rent_type": "standard", "notice_months": 3,
                  "notes": ""}
        # geändert ohne „gültig ab“: ab dem laufenden Monat, was davor gebucht ist, behält sein Datum
        await estate.save_lease(conn, lease_id, **common, start_on=start, pay_day=20)
        assert await pay_day(conn, lease_id) == (20, THIS)
        await rents.sync(conn, THIS.replace(day=19))
        rows = await booked(conn, lease_id)
        assert sorted(rows) == [start, second, third, late]
        assert all(row.booked_on == month.replace(day=10) and row.auto for month, row in rows.items())
        state = (await rents.month(conn, THIS, THIS.replace(day=19), scope=access.ALL, tenants=access.ALL))[0]
        assert (state.state, state.due_on) == ("due", THIS.replace(day=20))
        assert (await rents.month(conn, fmt.add_months(THIS, 1), end, scope=access.ALL, tenants=access.ALL))[0].due_on == fmt.add_months(THIS, 1).replace(day=20)
        assert await ledger.rent_months(conn, lease_id, start, end) == (4, 4 + (TODAY.day >= 20))
        await rents.sync(conn, end)
        assert (await booked(conn, lease_id))[THIS].booked_on == THIS.replace(day=20)
        # die Miete zieht in den Monaten davor weiter nach, nur das Datum nicht
        await estate.set_terms(conn, lease_id, valid_from=third, cold=D(550), nk=D(120), heat=D(80), note="")
        row = (await booked(conn, lease_id))[third]
        assert (row.amount, row.booked_on, row.auto) == (D(750), third.replace(day=10), True)
        # ein Monat davor, nicht gezahlt und wieder gebucht: am Monatsersten; eine Buchung von Hand bleibt
        await rents.mark_unpaid(conn, lease_id, second, None)
        await rents.mark_paid(conn, lease_id, second)
        manual = (await booked(conn, lease_id))[late]
        await ledger.save(conn, manual.id, scope=access.ALL, booked_on=late.replace(day=25), house_id=None, unit_id=values.unit_id,
                          category="miete", amount=D(750), label="Miete bar", party="Erika Beispiel", user_id=None,
                          rent_month=late)
        await rents.sync(conn, end)
        rows = await booked(conn, lease_id)
        assert [rows[month].booked_on.day for month in (start, second, third, late, THIS)] == [10, 1, 10, 25, 20]
        # der Mietbeginn hält auch ein altes Datum in der Laufzeit des Vertrags
        await estate.save_lease(conn, lease_id, **common, start_on=start.replace(day=12))
        assert (await booked(conn, lease_id))[start].booked_on == start.replace(day=12)
        await estate.save_lease(conn, lease_id, **common, start_on=start)
        # mit einem früheren Monat verschiebt der Zahltag auch Vergangenes, aber nur ab diesem Monat
        await estate.save_lease(conn, lease_id, **common, start_on=start, pay_day_from=third)
        await rents.sync(conn, end)
        rows = await booked(conn, lease_id)
        assert [rows[month].booked_on.day for month in (start, second, third, late, THIS)] == [12, 1, 20, 25, 20]
        # ein weiterer Wechsel ohne „gültig ab“ gilt wieder erst ab dem laufenden Monat
        await estate.save_lease(conn, lease_id, **common, start_on=start, pay_day=5)
        assert await pay_day(conn, lease_id) == (5, THIS)
        await rents.sync(conn, end)
        rows = await booked(conn, lease_id)
        assert [rows[month].booked_on.day for month in (start, second, third, late, THIS)] == [12, 1, 20, 25, 5]
        # ein neuer Vertrag: ohne „gültig ab“ für alle Monate, mit ihm davor am Monatsersten
        other = await lease(conn, start=start, pay_day=15, pay_day_from=late)
        await rents.sync(conn, end)
        assert await pay_day(conn, other) == (15, late)
        rows = await booked(conn, other)
        assert [rows[month].booked_on.day for month in (start, second, third, late, THIS)] == [1, 1, 1, 15, 15]


async def test_hinweise_trennen_teilweise_offen_von_nicht_gezahlt(engine):
    first, second, third = (fmt.add_months(THIS, offset) for offset in (-3, -2, -1))
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=fmt.add_months(THIS, -4))
        await rents.mark_unpaid(conn, lease_id, first, None)
        await rents.pay(conn, lease_id, second, D(400))
        found = {hint.title: hint for hint in await hints.items(conn, TODAY, scope=access.ALL)}
        assert found["1 Miete nicht gezahlt"].text == f"Erika Beispiel ({fmt.month_name(first)})"
        partial = found["1 Miete teilweise offen"]
        assert partial.text == f"Erika Beispiel ({fmt.month_name(second)}, Rest {fmt.eur2(300)})"
        assert (partial.level, partial.href) == ("warning", "/buchungen/offen")
        # mehrere: je Monat der Rest, dazu die Summe
        await rents.pay(conn, lease_id, third, D(500))
        await rents.mark_unpaid(conn, lease_id, THIS, None)
        found = {hint.title: hint.text for hint in await hints.items(conn, TODAY, scope=access.ALL)}
        assert found["2 Mieten nicht gezahlt"] == (f"Erika Beispiel ({fmt.month_name(first)}), "
                                                  f"Erika Beispiel ({fmt.month_name(THIS)})")
        assert found["2 Mieten teilweise offen"] == (
            f"Erika Beispiel ({fmt.month_name(second)}, Rest {fmt.eur2(300)}), "
            f"Erika Beispiel ({fmt.month_name(third)}, Rest {fmt.eur2(200)}), zusammen {fmt.eur2(500)}")
        # beglichen: Der Hinweis entfällt
        await rents.pay(conn, lease_id, second, None)
        await rents.mark_paid_range(conn, lease_id, first, THIS)
        titles = [hint.title for hint in await hints.items(conn, TODAY, scope=access.ALL)]
        assert not any("nicht gezahlt" in title or "teilweise offen" in title for title in titles)


async def test_keine_buchung_mit_datum_in_der_zukunft(engine):
    async with engine.begin() as conn:
        # Mietbeginn mitten im laufenden Monat: gebucht wird erst an dem Tag
        lease_id = await lease(conn, start=THIS.replace(day=20))
        await rents.sync(conn, THIS.replace(day=19))
        assert await booked(conn, lease_id) == {}
        state = (await rents.month(conn, THIS, THIS.replace(day=19), scope=access.ALL, tenants=access.ALL))[0]
        assert state.state == "due" and state.due_on == THIS.replace(day=20)
        await rents.sync(conn, THIS.replace(day=20))
        row = (await booked(conn, lease_id))[THIS]
        days = fmt.month_end(THIS).day
        assert row.booked_on == THIS.replace(day=20) and row.rent_cold == fmt.cents(D(500) * (days - 19) / days)
        # wie auch immer der Tag heute ist: nichts liegt in der Zukunft
        await rents.sync(conn)
        assert all(row.booked_on <= TODAY for row in (await booked(conn, lease_id)).values())


async def test_mietanpassung_mitten_im_monat_anteilig(engine):
    start = fmt.add_months(THIS, -3).replace(day=11)
    first, changed = fmt.month_start(start), fmt.add_months(THIS, -1)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start)
        await estate.set_terms(conn, lease_id, valid_from=changed.replace(day=16), cold=D(560), nk=D(150), heat=D(80),
                               note="", extra=D(31))
        rows = await booked(conn, lease_id)
        days = fmt.month_end(changed).day
        # 15 Tage alte Miete, der Rest des Monats neue; der weitere Bestandteil zählt zur Kaltmiete
        cold = fmt.cents((D(500) * 15 + D(591) * (days - 15)) / days)
        nk = fmt.cents((D(120) * 15 + D(150) * (days - 15)) / days)
        row = rows[changed]
        assert (row.rent_cold, row.rent_nk, row.rent_heat) == (cold, nk, D(80)) and row.amount == cold + nk + D(80)
        assert row.booked_on == changed
        assert rows[fmt.add_months(changed, -1)].amount == D(700) and rows[THIS].amount == D(821)
        # im ersten Monat zusammen mit dem Mietbeginn: 10 Tage alte Miete ab dem 11., danach die neue
        await estate.set_terms(conn, lease_id, valid_from=first.replace(day=21), cold=D(530), nk=D(120), heat=D(95), note="")
        row = (await booked(conn, lease_id))[first]
        days = fmt.month_end(first).day
        parts = [fmt.cents((old * 10 + new * (days - 20)) / days) for old, new in ((500, 530), (120, 120), (80, 95))]
        assert [row.rent_cold, row.rent_nk, row.rent_heat] == parts and row.amount == sum(parts)
        assert (await booked(conn, lease_id))[fmt.add_months(first, 1)].amount == D(745)
        # und im letzten Monat zusammen mit dem Mietende
        values = (await conn.execute(text("SELECT * FROM leases WHERE id = :l"), {"l": lease_id})).one()
        await estate.save_lease(conn, lease_id, unit_id=values.unit_id, tenant=values.tenant, email="", phone="",
                                persons=1, start_on=start, end_on=changed.replace(day=20), deposit=None, deposit_note="",
                                rent_type="standard", notice_months=3, notes="")
        row = (await booked(conn, lease_id))[changed]
        days = fmt.month_end(changed).day
        assert row.rent_cold == fmt.cents((D(530) * 15 + D(591) * 5) / days)
        assert row.amount == row.rent_cold + row.rent_nk + row.rent_heat and THIS not in await booked(conn, lease_id)


async def test_seite_teilzahlung_zeitraum_und_zahltag(engine, tmp_path):
    await add_user(engine, "verwalterin", "verwalter")
    await add_user(engine, "lesen", "leser")
    start = fmt.add_months(THIS, -4)
    async with engine.begin() as conn:
        lease_id = await lease(conn, start=start)
        unit_id = (await conn.execute(text("SELECT unit_id FROM leases WHERE id = :l"), {"l": lease_id})).scalar_one()
    last, earlier = fmt.add_months(THIS, -1), fmt.add_months(THIS, -2)
    target = {"lease": str(lease_id), "month": last.isoformat()}
    async with make_client(engine, tmp_path) as client:
        await client.login("verwalterin")
        page = (await client.get(f"/buchungen/mieten?monat={last:%Y-%m}")).text
        assert "Rest offen" in page and "verrechnen mit" in page and "Zeitraum nicht gezahlt" in page
        # Teilzahlung
        response = await client.form("/buchungen/mieten/zahlung", {**target, "amount": "400,00", "how": "zahlung"})
        assert response.status_code == 303 and response.headers["location"] == f"/buchungen/mieten?monat={last:%Y-%m}"
        page = (await client.get(response.headers["location"])).text
        assert f"{fmt.eur2(400)} gezahlt, offen bleiben {fmt.eur2(300)}" in page and "teilweise" in page and "Vollständig" in page
        assert "0 gebucht" in page and "1 teilweise" in page
        home = (await client.get("/")).text
        assert "1 Miete teilweise offen" in home and "Rest 300,00" in home and "nicht gezahlt" not in home
        offen = (await client.get("/buchungen/offen")).text
        assert "Rest von 700,00" in offen and "Rest gezahlt" in offen and "1 Miete offen" in offen
        export = (await client.get("/buchungen/offen/export")).text
        assert "700,00;400,00;300,00" in export
        unit = (await client.get(f"/wohnungen/{unit_id}?tab=zahlungen")).text
        assert "teilweise gezahlt" in unit and f"/buchungen/mieten?vertrag={lease_id}#zeitraum" in unit
        failed = await client.form("/buchungen/mieten/zahlung", {**target, "amount": "500", "how": "zahlung"})
        assert "Offen sind nur noch 300,00" in (await client.get(failed.headers["location"])).text
        failed = await client.form("/buchungen/mieten/zahlung", {**target, "amount": "viel", "how": "zahlung"})
        assert "nicht lesbar" in (await client.get(failed.headers["location"])).text
        # der Rest mit der Kaution verrechnet
        response = await client.form("/buchungen/mieten/zahlung", {**target, "amount": "", "how": "kaution"})
        page = (await client.get(response.headers["location"])).text
        assert f"{fmt.eur2(300)} mit Kaution verrechnet, die Miete ist beglichen" in page
        assert "verrechnet mit Kaution 300,00" in page and "1 gebucht" in page
        assert "verrechnet" in (await client.get(f"/wohnungen/{unit_id}?tab=zahlungen")).text
        # Zeitraum von–bis, als MM.JJJJ oder JJJJ-MM
        response = await client.form("/buchungen/mieten/zeitraum", {
            "lease": str(lease_id), "from": f"{fmt.add_months(THIS, -8):%m.%Y}", "to": f"{fmt.add_months(THIS, -2):%Y-%m}"})
        assert response.status_code == 303 and response.headers["location"] == f"/buchungen/mieten?vertrag={lease_id}#zeitraum"
        page = (await client.get("/buchungen/mieten")).text
        assert "3 Monate gelten als nicht gezahlt." in page and "Nicht gezahlt in anderen Monaten" in page
        response = await client.form("/buchungen/mieten/zeitraum", {
            "lease": str(lease_id), "from": f"{start:%m.%Y}", "to": f"{THIS:%m.%Y}", "paid": "1"})
        assert "3 Monate sind wieder gebucht." in (await client.get("/buchungen/mieten")).text
        for wrong in ({"lease": "", "from": "01.2026", "to": "02.2026"}, {"lease": str(lease_id), "from": "x", "to": "y"},
                      {"lease": str(lease_id), "from": f"{THIS:%m.%Y}", "to": f"{start:%m.%Y}"},
                      {"lease": str(lease_id), "from": "01.2010", "to": "12.2010"}):
            response = await client.form("/buchungen/mieten/zeitraum", wrong)
            assert response.status_code == 303 and 'role="alert"' in (await client.get("/buchungen/mieten")).text
        # Zahltag am Vertrag
        form = (await client.get(f"/vertraege/{lease_id}/bearbeiten")).text
        assert 'name="pay_day" value="1"' in form
        values = {"tenant": "Erika Beispiel", "persons": "1", "start_on": start.isoformat(), "rent_type": "standard"}
        response = await client.form(f"/vertraege/{lease_id}/bearbeiten", {**values, "pay_day": "31"})
        assert response.status_code == 422 and "Zahltag" in response.text
        # geändert ohne „gültig ab“: gilt ab dem laufenden Monat, vergangene Monate behalten ihr Datum
        response = await client.form(f"/vertraege/{lease_id}/bearbeiten", {**values, "pay_day": "3"})
        assert response.status_code == 303
        form = (await client.get(f"/vertraege/{lease_id}/bearbeiten")).text
        assert 'name="pay_day" value="3"' in form and 'name="pay_day_from" value=""' in form
        assert f"Bisher ab {fmt.month_year(THIS)}." in form
        assert f"am 3. des Monats, ab {fmt.month_year(THIS)}<" in (await client.get(f"/wohnungen/{unit_id}?tab=vertrag")).text
        async with engine.connect() as conn:
            assert (await booked(conn, lease_id))[earlier].booked_on == earlier
        # mit einem früheren Monat auch rückwirkend
        for wrong in ("06.26", "13.2026", "bald"):
            response = await client.form(f"/vertraege/{lease_id}/bearbeiten", {**values, "pay_day": "3", "pay_day_from": wrong})
            assert response.status_code == 422 and f'name="pay_day_from" value="{wrong}"' in response.text
        response = await client.form(f"/vertraege/{lease_id}/bearbeiten",
                                     {**values, "pay_day": "3", "pay_day_from": f"{earlier:%m.%Y}"})
        assert response.status_code == 303
        assert f"am 3. des Monats, ab {fmt.month_year(earlier)}<" in (await client.get(f"/wohnungen/{unit_id}?tab=vertrag")).text
        assert "Leer: für alle Monate." in (await client.get(f"/wohnungen/{unit_id}/vertrag/neu")).text
    async with engine.connect() as conn:
        rows = await booked(conn, lease_id)
        assert rows[earlier].booked_on == earlier.replace(day=3)
        assert rows[fmt.add_months(THIS, -3)].booked_on == fmt.add_months(THIS, -3)  # vor „gültig ab“
        assert rows[last].rent_deposit == D(300) and rows[last].booked_on == last  # von Hand: folgt nicht mehr
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        page = (await client.get(f"/buchungen/mieten?monat={last:%Y-%m}")).text
        assert "verrechnet mit Kaution" in page and "Zeitraum nicht gezahlt" not in page and "Rest offen" not in page
        for path, data in (("/buchungen/mieten/zahlung", {**target, "amount": "1"}),
                           ("/buchungen/mieten/zeitraum", {"lease": str(lease_id), "from": "01.2026", "to": "02.2026"})):
            assert (await client.form(path, data)).status_code == 403
