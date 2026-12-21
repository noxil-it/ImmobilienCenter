"""Diagramme führen in die Buchungen: Ein Klick auf einen Monat, ein Jahr, ein Haus oder eine Wohnung öffnet die
Liste dazu, mit den Belegen."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import access, charts, ledger
from tests.conftest import add_user, make_client
from tests.test_arbeiten import house, share_with_files, unit

pytestmark = pytest.mark.anyio


def test_saeulen_mit_und_ohne_adresse():
    chart = charts.bars([("Jan", "Januar 2026", [D(10), D(4)], "/buchungen?jahr=2026&monat=1"), ("Feb", "Februar", [D(0), D(2)])],
                        ["Einnahmen", "Ausgaben"])
    assert [group["href"] for group in chart["groups"]] == ["/buchungen?jahr=2026&monat=1", ""]
    assert chart["groups"][0]["bars"][0]["text"] and not chart["empty"]


async def test_klick_auf_den_monat_oeffnet_seine_buchungen_mit_belegen(engine, tmp_path):
    today = date.today()
    other = date(today.year - 3, 3, 10)
    _, ids = await share_with_files(engine, house_id=None)
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        unit_id = await unit(conn, house_id)
        await conn.execute(text("UPDATE documents SET house_id = :h"), {"h": house_id})
        await ledger.save(conn, None, scope=access.ALL, booked_on=today.replace(day=1), house_id=house_id, unit_id=None,
                          category="reparatur", amount=D("480.50"), label="Dach abgedichtet", party="Dachdecker Roth",
                          document_id=ids["Dach.pdf"], document_page=2)
        await ledger.save(conn, None, scope=access.ALL, booked_on=today.replace(day=1), house_id=house_id, unit_id=unit_id,
                          category="miete", amount=D(700), label="Miete laufend", party="Mieterin")
        await ledger.save(conn, None, scope=access.ALL, booked_on=other, house_id=house_id, unit_id=None,
                          category="verwaltung", amount=D(15), label="Kontoführung alt", party="Bank")
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        month = f"/buchungen?jahr={today.year}&amp;monat={today.month}"
        # Übersicht und Statistik: jede Säulengruppe des Verlaufs ist ein Verweis auf ihren Monat
        assert f'<a class="chart-group" href="{month}">' in (await client.get("/")).text
        stats = (await client.get("/statistiken")).text
        assert f'<a class="chart-group" href="{month}">' in stats
        assert f'<a class="chart-group" href="/buchungen?haus={house_id}">' in stats  # Vergleich der Häuser
        per_house = (await client.get(f"/statistiken?haus={house_id}")).text
        assert f'href="/buchungen?haus={house_id}&amp;jahr={today.year}&amp;monat={today.month}"' in per_house
        assert f'<a class="chart-group" href="/buchungen?wohnung={unit_id}">' in per_house
        assert f'href="/buchungen?wohnung={unit_id}&amp;jahr={today.year}&amp;monat={today.month}"' in (
            await client.get(f"/statistiken?wohnung={unit_id}")).text
        # über mehr als zwei Jahre stehen Jahre da: der Klick öffnet das Jahr
        assert f'<a class="chart-group" href="/buchungen?jahr={other.year}">' in (await client.get("/?zeitraum=gesamt")).text
        # die Liste des Monats: Einnahmen und Ausgaben dieses Monats, der Beleg öffnet die Datei auf seiner Seite
        listed = (await client.get(f"/buchungen?jahr={today.year}&monat={today.month}")).text
        assert "Dach abgedichtet" in listed and "Miete laufend" in listed and "Kontoführung alt" not in listed
        assert "2 Buchungen" in listed and f'href="/dokumente/{ids["Dach.pdf"]}/datei#page=2"' in listed
        assert "Einnahmen +700,00\xa0€ · Ausgaben −480,50\xa0€ · Summe +219,50\xa0€" in listed
        assert f'<option value="{today.month}" selected>' in listed
        # der Filter bleibt beim Export, beim Blättern und beim Ändern erhalten; ein Monat ohne Jahr meint das laufende
        assert f"/buchungen/export?jahr={today.year}&amp;monat={today.month}" in listed
        csv = (await client.get(f"/buchungen/export?jahr={today.year}&monat={today.month}")).text
        assert "Dach abgedichtet" in csv and "Kontoführung alt" not in csv
        assert "2 Buchungen" in (await client.get(f"/buchungen?monat={today.month}")).text
        assert "Kontoführung alt" in (await client.get(f"/buchungen?jahr={other.year}&monat={other.month}")).text
        assert "3 Buchungen" in (await client.get("/buchungen?monat=13")).text
