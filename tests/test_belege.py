"""Buchungen mit Abrechnungsjahr und Gutschrift; Belege, die bewusst nicht gebucht werden."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import access, docs, estate, ledger, nk
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio


async def house(conn) -> tuple[int, int]:
    house_id = await estate.save_house(conn, None, name="Testhaus", street="Testweg 1", zip_code="04109", city="Leipzig",
                                       year_built=None, purchased_on=None, purchase_price=None, notes="")
    cost_type = (await conn.execute(text("SELECT id FROM cost_types ORDER BY sort, id LIMIT 1"))).scalar_one()
    return house_id, cost_type


async def cost(conn, house_id: int, cost_type: int, on: date, amount: str, **more) -> int:
    return await ledger.save(conn, None, scope=access.ALL, booked_on=on, house_id=house_id, unit_id=None, category="betriebskosten",
                             amount=D(amount), label="Bescheid", party="", cost_type_id=cost_type, **more)


async def test_abrechnungsjahr_geht_vor_dem_datum(engine):
    async with engine.begin() as conn:
        house_id, cost_type = await house(conn)
        await cost(conn, house_id, cost_type, date(2025, 3, 1), "100")
        late = await cost(conn, house_id, cost_type, date(2026, 1, 20), "250", cost_year=2025)  # Bescheid für 2025
        await cost(conn, house_id, cost_type, date(2025, 2, 10), "70", cost_year=2024)  # Schlussrechnung für 2024
        same = await cost(conn, house_id, cost_type, date(2026, 5, 2), "40", cost_year=2026)
        assert (await ledger.booking(conn, late, scope=access.ALL)).cost_year == 2025
        assert (await ledger.booking(conn, same, scope=access.ALL)).cost_year is None  # das Jahr des Datums braucht keinen Eintrag
        year = await nk.booked(conn, house_id, date(2025, 1, 1), date(2025, 12, 31))
        assert year[cost_type]["total"] == D("350.00") and year[cost_type]["count"] == 2
        after = await nk.booked(conn, house_id, date(2026, 1, 1), date(2026, 12, 31))
        assert after[cost_type]["total"] == D("40.00")
        with pytest.raises(estate.Invalid):
            await cost(conn, house_id, cost_type, date(2026, 1, 20), "1", cost_year=26)


async def test_gutschrift_mindert_die_kosten(engine):
    async with engine.begin() as conn:
        house_id, cost_type = await house(conn)
        await cost(conn, house_id, cost_type, date(2025, 3, 1), "600")
        credit = await cost(conn, house_id, cost_type, date(2025, 11, 4), "45,50".replace(",", "."), credit=True)
        assert (await ledger.booking(conn, credit, scope=access.ALL)).amount == D("45.50")  # Ausgabe mit umgekehrtem Vorzeichen
        year = await nk.booked(conn, house_id, date(2025, 1, 1), date(2025, 12, 31))
        assert year[cost_type]["total"] == D("554.50")
        refund = await ledger.save(conn, None, scope=access.ALL, booked_on=date(2025, 6, 1), house_id=house_id, unit_id=None,
                                   category="sonstige_einnahme", amount=D(30), label="Rückzahlung", party="", credit=True)
        assert (await ledger.booking(conn, refund, scope=access.ALL)).amount == D("-30.00")


async def test_buchung_mit_jahr_und_gutschrift_ueber_das_formular(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, cost_type = await house(conn)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        form = {"category": "betriebskosten", "booked_on": "2026-01-20", "target": f"h:{house_id}", "amount": "88,00",
                "label": "Gutschrift Wasser", "cost_type_id": str(cost_type), "cost_year": "2025", "credit": "1"}
        assert (await client.form("/buchungen/neu", form)).status_code == 303
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT id, amount, cost_year FROM bookings"))).one()
        assert (row.amount, row.cost_year) == (D("88.00"), 2025)
        assert "für 2025" in (await client.get("/buchungen")).text
        edit = (await client.get(f"/buchungen/{row.id}/bearbeiten")).text
        assert 'name="cost_year" value="2025"' in edit and 'name="credit" value="1" checked' in edit
        assert (await client.form("/buchungen/neu", {**form, "cost_year": "25"})).status_code == 422


async def test_beleg_bewusst_nicht_buchen(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, cost_type = await house(conn)
        ids = [(await conn.execute(text(
            "INSERT INTO documents (path, name, ext, size_bytes, house_id, category, state) "
            "VALUES (:n, :n, 'pdf', 10, :h, :c, 'ok') RETURNING id"), {"n": name, "h": house_id, "c": category}
        )).scalar_one() for name, category in (("Rechnung Dach.pdf", "rechnung"), ("Mahnung Strom.pdf", "rechnung"),
                                               ("Bescheid Abfall.pdf", "bescheid"), ("Mietvertrag.pdf", "vertrag"))]
        await cost(conn, house_id, cost_type, date(2025, 3, 1), "100", document_id=ids[2])
        assert (await docs.counts(conn, scope=access.ALL)).unbooked == 2
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = (await client.get("/dokumente")).text
        assert "2 Belege ohne Buchung" in page
        listed = (await client.get("/dokumente?offen=1")).text
        assert "Rechnung Dach.pdf" in listed and "Mahnung Strom.pdf" in listed and "Bescheid Abfall.pdf" not in listed
        done = await client.form(f"/dokumente/{ids[1]}/nicht-buchen", {"reason": "nur eine Mahnung"})
        assert done.status_code == 303
        page = (await client.get(f"/dokumente?offen=1&d={ids[1]}")).text
        assert "1 Beleg ohne Buchung" in page and "nur eine Mahnung" in page and "Doch buchen" in page
        async with engine.connect() as conn:
            found = await docs.search(conn, "", scope=access.ALL, unbooked=True)
        assert [row.name for row in found["rows"]] == ["Rechnung Dach.pdf"]
        assert (await client.form(f"/dokumente/{ids[1]}/nicht-buchen", {"zuruecknehmen": "1"})).status_code == 303
        async with engine.connect() as conn:
            assert (await docs.counts(conn, scope=access.ALL)).unbooked == 2
