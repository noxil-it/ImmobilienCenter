"""Druck: Jede Seite trägt den Berichtskopf; Listen, die sonst blättern, kommen mit ?druck=1 vollständig."""

from datetime import date
from decimal import Decimal as D

import pytest

from app import access, ledger
from app.web.booking_pages import PAGE
from tests.conftest import add_user, make_client
from tests.test_arbeiten import house

pytestmark = pytest.mark.anyio


async def test_druck_laedt_die_ganze_liste(engine, tmp_path):
    async with engine.begin() as conn:
        house_id = await house(conn)
        for number in range(PAGE + 5):
            await ledger.save(conn, None, scope=access.ALL, booked_on=date(2026, 1, 1), house_id=house_id, unit_id=None,
                              category="verwaltung", amount=D(1), label=f"Posten {number:03d}", party="Bank")
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        first = (await client.get("/buchungen")).text
        assert "data-print" in first and 'class="print-head"' in first and "data-pager" in first
        assert first.count("Posten ") == PAGE and "Seite 1 von 2" in first
        printed = (await client.get("/buchungen?druck=1")).text
        assert printed.count("Posten ") == PAGE + 5 and "data-pager" not in printed
        # der Druck einer Folgeseite beginnt trotzdem vorn
        assert (await client.get("/buchungen?druck=1&seite=2")).text.count("Posten ") == PAGE + 5
        for path in ("/instandhaltung?druck=1", "/taetigkeiten?druck=1", "/dokumente?druck=1", "/dokumente?q=x&druck=1"):
            assert (await client.get(path)).status_code == 200, path
    await add_user(engine, "chefin", "admin")
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        assert (await client.get("/einstellungen/protokoll?druck=1")).status_code == 200
