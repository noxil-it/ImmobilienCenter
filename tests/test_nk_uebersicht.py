"""Nebenkosten je Haus und Jahr: auf der Übersicht und auf der Seite des Hauses (nk.by_house, by_year, by_cost_type)."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import access, estate, ledger, nk
from tests.conftest import add_user, make_client
from tests.test_haeuser_rechte import limit

pytestmark = pytest.mark.anyio
ALL = {"scope": access.ALL, "money": access.ALL}


async def house(conn, name: str = "Testhaus") -> tuple[int, int, int]:
    """Haus mit einer Wohnung und einem Mietverhältnis; gebucht ist noch nichts."""
    house_id = await estate.save_house(conn, None, name=name, street="Testweg 1", zip_code="04109", city="Leipzig",
                                       year_built=None, purchased_on=None, purchase_price=None, notes="")
    unit = await estate.save_unit(conn, None, house_id=house_id, label="WE 1", position="EG", area=D(60), rooms=D(2),
                                  features="", extras="", mea=None)
    lease = await estate.save_lease(conn, None, unit_id=unit, tenant="Erika Beispiel", email="", phone="", persons=1,
                                    start_on=date(2020, 1, 1), end_on=None, deposit=None, deposit_note="",
                                    rent_type="standard", notice_months=3, notes="", cold=D(500), nk=D(120), heat=D(80))
    await conn.execute(text("DELETE FROM bookings WHERE house_id = :h"), {"h": house_id})
    return house_id, unit, lease


async def cost(conn, house_id: int, day: date, amount: int, *, name: str = "Grundsteuer", year: int | None = None) -> None:
    await conn.execute(text(
        "INSERT INTO bookings (booked_on, house_id, category, amount, label, cost_type_id, cost_year) VALUES (:d, :h, "
        "'betriebskosten', :a, :n, (SELECT id FROM cost_types WHERE name = :n), :y)"),
        {"d": day, "h": house_id, "a": -amount, "n": name, "y": year})


async def rent(conn, ids: tuple[int, int, int], day: date, month: date) -> None:
    await conn.execute(text(
        "INSERT INTO bookings (booked_on, house_id, unit_id, lease_id, category, amount, rent_cold, rent_nk, rent_heat, "
        "rent_month, label) VALUES (:d, :h, :u, :l, 'miete', 700, 500, 120, 80, :m, 'Miete')"),
        {"d": day, "h": ids[0], "u": ids[1], "l": ids[2], "m": month})


async def closed(conn, ids: tuple[int, int, int], year: int, *, costs: int, advances: int) -> int:
    """Nacherfasste Abrechnung ohne Positionen: nur das Ergebnis."""
    statement = await nk.create(conn, scope=access.ALL, house_id=ids[0], start=date(year, 1, 1), end=date(year, 12, 31),
                                user_id=None, manual=True)
    await nk.save_manual(conn, statement, [nk.ManualIn(ids[1], ids[2], costs=D(costs), advances=D(advances))])
    return statement


async def test_gebuchtes_zaehlt_im_abrechnungsjahr_und_im_monat_der_miete(engine):
    async with engine.begin() as conn:
        ids = await house(conn)
        await rent(conn, ids, date(2023, 12, 30), date(2024, 1, 1))  # im Dezember gezahlt, Miete für Januar
        await cost(conn, ids[0], date(2024, 5, 2), 300)
        await cost(conn, ids[0], date(2025, 2, 3), 50, year=2024)  # Rechnung für das Vorjahr
        await cost(conn, ids[0], date(2025, 5, 2), 310)
        years = dict(await nk.by_year(conn, ids[0], **ALL))
        assert set(years) == {2024, 2025}
        assert (years[2024].advances, years[2024].costs, years[2024].result) == (200, 350, -150)
        assert (years[2025].advances, years[2025].costs, years[2025].result) == (None, 310, None)
        whole = await nk.by_house(conn, date(2024, 1, 1), date(2024, 12, 31), **ALL)
        assert whole[ids[0]].costs == 350 and not whole[ids[0]].from_statement
        part = await nk.by_house(conn, date(2024, 6, 1), date(2025, 1, 31), **ALL)
        assert part[ids[0]].costs == 50 and part[ids[0]].advances is None


async def test_jahr_ohne_buchungen_kommt_aus_der_abrechnung(engine):
    async with engine.begin() as conn:
        ids = await house(conn)
        await closed(conn, ids, 2022, costs=1500, advances=1200)
        await closed(conn, ids, 2023, costs=1600, advances=1900)
        await cost(conn, ids[0], date(2023, 5, 2), 1700)  # gebucht geht vor
        years = dict(await nk.by_year(conn, ids[0], **ALL))
        assert (years[2022].costs, years[2022].advances, years[2022].from_statement) == (1500, 1200, True)
        assert (years[2022].statement.owed, years[2022].statement.credit) == (300, 0)
        assert (years[2023].costs, years[2023].advances, years[2023].from_statement) == (1700, 1900, False)
        assert (years[2023].statement.owed, years[2023].statement.credit) == (0, 300)
        both = (await nk.by_house(conn, date(2022, 1, 1), date(2023, 12, 31), **ALL))[ids[0]]
        assert (both.costs, both.advances, both.from_statement) == (3200, 3100, True)
        assert both.statement.period_end.year == 2023


def test_gesamt_ohne_saldo_wenn_einem_haus_eine_seite_fehlt():
    full, half = nk.Balance(D(100), D(80)), nk.Balance(D(50), None)
    assert nk.overall([full, full]).result == 40
    assert (nk.overall([full, half]).advances, nk.overall([full, half]).costs) == (150, 80)
    assert nk.overall([full, half]).result is None and nk.overall([]).result is None


async def test_kostenarten_der_letzten_drei_jahre(engine):
    async with engine.begin() as conn:
        ids = await house(conn)
        for year in (2021, 2023, 2024):
            await cost(conn, ids[0], date(year, 5, 2), year - 2000)
        await conn.execute(text("INSERT INTO bookings (booked_on, house_id, category, amount, label) VALUES "
                                "('2024-06-01', :h, 'betriebskosten', -9, 'Sonstiges')"), {"h": ids[0]})
        statement = await nk.create(conn, scope=access.ALL, house_id=ids[0], start=date(2022, 1, 1),
                                    end=date(2022, 12, 31), user_id=None)
        await conn.execute(text("UPDATE nk_positions SET amount = 22 WHERE statement_id = :s AND name = 'Grundsteuer'"),
                           {"s": statement})
        years, rows = await nk.by_cost_type(conn, ids[0], **ALL)
        assert years == [2022, 2023, 2024]
        assert rows == [("Grundsteuer", [22, 23, 24]), ("Ohne Kostenart", [None, None, 9])]


async def test_seiten_zeigen_nur_die_teile_der_eigenen_module(engine, tmp_path):
    year = date.today().year
    async with engine.begin() as conn:
        ids = await house(conn)
        other = await house(conn, "Fremdhaus")
        await cost(conn, ids[0], date(year, 1, 1), 4321)
        await cost(conn, other[0], date(year, 1, 1), 8765)
        statement = await closed(conn, ids, year - 1, costs=1500, advances=1200)
    await add_user(engine, "gast")
    pages = {f"/?zeitraum={year - 1}-{year}": 'id="nebenkosten"', f"/haeuser/{ids[0]}": "Nebenkosten je Jahr"}
    for rights, booked, stated in (({"objekt": False, "buchungen": False}, True, False),
                                   ({"objekt": False, "nebenkosten": False}, False, True),
                                   ({"objekt": False, "buchungen": False, "nebenkosten": False}, True, True),
                                   ({"objekt": False}, False, False)):
        await limit(engine, "gast", (ids[0],), rights)
        async with make_client(engine, tmp_path) as client:
            await client.login("gast")
            for page, mark in pages.items():
                answer = (await client.get(page)).text
                assert (mark in answer) == (booked or stated), (page, rights)
                assert (f"/nebenkosten/{statement}" in answer) == stated, (page, rights)
                assert ("300\u00a0€ Nachzahlung" in answer) == stated, (page, rights)
                if "haeuser" in page:
                    assert ("4.321\u00a0€" in answer) == booked, (page, rights)
                assert "Fremdhaus" not in answer and "8.765" not in answer


async def test_ohne_daten_keine_tabelle(engine, tmp_path):
    async with engine.begin() as conn:
        ids = await house(conn)
    await add_user(engine, "gast")
    async with make_client(engine, tmp_path) as client:
        await client.login("gast")
        async with engine.begin() as conn:  # die Anmeldung kann die Mieten des laufenden Vertrags nachgebucht haben
            await conn.execute(text("DELETE FROM bookings"))
            assert await nk.by_year(conn, ids[0], **ALL) == []
            assert await nk.by_house(conn, date(2000, 1, 1), date(2100, 1, 1), **ALL) == {}
            assert await ledger.by_house(conn, date(2000, 1, 1), date(2100, 1, 1), scope=access.ALL) == {}
