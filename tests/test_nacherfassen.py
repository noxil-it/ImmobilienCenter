"""Nacherfassen (0.6.0): Entwurf umwandeln, Vorlage fürs Folgejahr, Abzüge, Leerstand, offene Nachzahlung, ein Ergebnis
für zwei Verträge, Datum je Schreiben; dazu der Abzug vom Verbrauch je Wohnung."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app import nk
from tests.conftest import add_user, make_client
from tests.test_ausbau import flash, house_with_units, lease, statement
from tests.test_nachpflege import meter
from tests.test_seiten import pdf_text

pytestmark = pytest.mark.anyio
D = Decimal


def test_abzug_je_wohnung_lesen_und_rechnen():
    assert nk.parse_deduct("") is None and nk.parse_deduct("0") is None
    assert nk.parse_deduct("12,5") == (D("12.5"), False) and nk.parse_deduct("10 %") == (D(10), True)
    assert nk.parse_deduct("7%") == (D(7), True)
    for wrong in ("-3", "120 %", "viel"):
        with pytest.raises(ValueError):
            nk.parse_deduct(wrong)
    assert nk.deducted(D(110), D(12), False) == D("98.000") and nk.deducted(D(110), D(10), True) == D("99.000")
    assert nk.deducted(D(5), D(12), False) == D(0)  # nie unter null


async def test_entwurf_nacherfassen_mit_abzuegen_leerstand_und_offenem_posten(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 2
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01", end_on=f"{year}-06-30")
        await lease(client, 1, "Clara Neu", f"{year}-08-01")  # Juli: Leerstand
        await lease(client, 2, "Bernd Bleibt", f"{year - 1}-01-01")
        await statement(client, year)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM nk_positions"))
            await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, name, dist_key, amount, allocable, sort) VALUES "
                "(1, 'Sonderposten', 'flaeche', 1200, true, 1), (1, 'Gutschrift', 'direkt', 0, true, 2)"))
            credit = (await conn.execute(text("SELECT id FROM nk_positions WHERE sort = 2"))).scalar_one()
            await conn.execute(text("INSERT INTO nk_values (position_id, unit_id, value) VALUES (:p, 2, -60)"),
                               {"p": credit})
            await conn.execute(text("UPDATE nk_positions SET amount = -60 WHERE id = :p"), {"p": credit})
        assert "/nebenkosten/1/nacherfasst" in (await client.get("/nebenkosten/1?schritt=1")).text
        response = await client.form("/nebenkosten/1/nacherfasst", {})
        assert flash(response)[0] == "ok"
        page = (await client.get("/nebenkosten/1")).text
        # die Rechnung des Entwurfs als Vorschlag: WE 2 trägt die Hälfte von 1.200 €, abzüglich 60 €
        assert "Ergebnis wie verschickt" in page and 'name="costs_3" value="600,00"' in page
        assert 'name="credits_3" value="60,00"' in page and 'name="advances_3" value="1.800,00"' in page
        assert 'name="costs_v1n0"' in page and "ein Ergebnis mit Anna Alt" in page and 'name="advances_v1n0"' not in page
        sent = date(year + 1, 3, 15)
        response = await client.form("/nebenkosten/1/nacherfassen", {
            "costs_1": "111", "advances_1": "111",  # entfällt: ein Ergebnis mit dem Nachmieter
            "costs_2": "900", "advances_2": "1.000", "join_2": "1",
            "costs_v1n0": "50", "date_v1n0": sent.isoformat(),
            "costs_3": "500", "credits_3": "60", "advances_3": "400", "open_3": "1", "new_3": "55",
            "date_3": sent.isoformat(), "date_2": (sent - timedelta(days=10)).isoformat()})
        kind, message = flash(response)
        assert kind == "ok" and "1 Nachzahlung steht bei den offenen Posten" in message
        async with engine.connect() as conn:
            rows = {row.lease_id: row for row in await conn.execute(text("SELECT * FROM nk_results"))}
            assert set(rows) == {None, 2, 3}
            assert (rows[3].costs, rows[3].credits, rows[3].balance, rows[3].open, rows[3].issued_on,
                    rows[3].advance_new) == (D("440.00"), D("60.00"), D("-40.00"), True, sent, D("55.00"))
            assert (rows[2].tenant, rows[2].also_lease_id, rows[2].balance, rows[2].open) == (
                "Anna Alt / Clara Neu", 1, D("100.00"), False)
            # Januar bis Juni und August bis Dezember
            assert rows[2].days == (date(year, 6, 30) - date(year, 1, 1)).days + 1 + 153
            assert (rows[None].unit_id, rows[None].costs, rows[None].tenant) == (1, D("50.00"), "Leerstand")
            claim = (await conn.execute(text("SELECT lease_id, amount, due_on, kind FROM claims"))).one()
            assert tuple(claim) == (3, D("40.00"), sent + timedelta(days=30), "nebenkosten")
            assert (await conn.execute(text("SELECT issued_on, status FROM nk_statements"))).one() == (sent, "abgeschlossen")
        page = (await client.get("/nebenkosten/1")).text
        assert "Nachzahlung 40,00" in page and "Eigentümer 50,00" in page and "Anna Alt / Clara Neu" in page
        tab = (await client.get("/wohnungen/1?tab=nebenkosten")).text
        assert "Leerstand" in tab and "Anna Alt / Clara Neu" in tab
        # wieder öffnen behält den offenen Posten; ohne den Haken entfällt er
        assert (await client.form("/nebenkosten/1/oeffnen", {})).status_code == 303
        page = (await client.get("/nebenkosten/1")).text
        assert 'name="open_3" value="1" checked' in page and 'name="credits_3" value="60,00"' in page
        assert 'name="costs_3" value="500,00"' in page
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM claims"))).scalar_one() == 1
        assert (await client.form("/nebenkosten/1/nacherfassen", {
            "costs_3": "500", "credits_3": "60", "advances_3": "400"})).status_code == 303
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM claims"))).scalar_one() == 0
            assert (await conn.execute(text("SELECT count(*) FROM nk_results"))).scalar_one() == 1
        # die nacherfasste Abrechnung ist Vorlage fürs Folgejahr
        await statement(client, year + 1)
        async with engine.connect() as conn:
            names = [row.name for row in await conn.execute(text(
                "SELECT name FROM nk_positions WHERE statement_id = 2 ORDER BY sort"))]
        assert names == ["Sonderposten", "Gutschrift"]


async def test_abzug_je_wohnung_bei_verbrauch_aus_zaehlern(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 1
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01")
        await lease(client, 2, "Bernd Bleibt", f"{year - 1}-01-01")
        await statement(client, year)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM nk_positions"))
            await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, name, dist_key, amount, allocable, sort, unit, meter_kind) "
                "VALUES (1, 'Abwasser', 'verbrauch', 400, true, 1, 'm³', 'wasser_kalt')"))
            waste = (await conn.execute(text("SELECT id FROM nk_positions"))).scalar_one()
            await meter(conn, 1, "wasser_kalt", "100", "210", year)  # 110 m³
            await meter(conn, 2, "wasser_kalt", "50", "100", year)  # 50 m³
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert f'name="ud_{waste}_1"' in page
        wrong = await client.form("/nebenkosten/1/werte", {f"mk_{waste}": "wasser_kalt", f"ud_{waste}_1": "viel"})
        assert flash(wrong)[0] == "error"
        fields = {f"mk_{waste}": "wasser_kalt", f"ud_{waste}_1": "10", f"ud_{waste}_2": "10 %"}
        kind, message = flash(await client.form("/nebenkosten/1/werte", {**fields, "zaehler": "1"}))
        assert kind == "ok" and "Abwasser, WE 1: 110 − 10 = 100" in message and "WE 2: 50 − 10 % = 45" in message
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert f'name="v_{waste}_1" value="100"' in page and f'name="v_{waste}_2" value="45"' in page
        assert f'name="ud_{waste}_1" value="10"' in page and f'name="ud_{waste}_2" value="10 %"' in page
        # 400 € im Verhältnis 100 : 45; die Erläuterung steht im Ausdruck der Wohnung
        printed = " ".join(pdf_text((await client.get("/nebenkosten/1/pdf/1")).content).split())
        assert "275,86" in printed and "Abwasser: Verbrauch laut Zähler 110 m³, abzüglich 10 m³ = 100 m³." in printed
        other = " ".join(pdf_text((await client.get("/nebenkosten/1/pdf/2")).content).split())
        assert "abzüglich 10 % = 45 m³" in other and "abzüglich 10 m³" not in other
        # der Abzug entfällt mit leerem Feld; das Folgejahr übernimmt ihn
        await statement(client, year + 1) if year + 1 < date.today().year else None
        assert (await client.form("/nebenkosten/1/werte", {f"mk_{waste}": "wasser_kalt", f"ud_{waste}_1": "",
                                                            f"ud_{waste}_2": "10 %"})).status_code == 303
        async with engine.connect() as conn:
            kept = (await conn.execute(text(
                "SELECT unit_id, amount, percent FROM nk_unit_deducts WHERE position_id = :p"), {"p": waste})).all()
        assert [tuple(row) for row in kept] == [(2, D("10.000"), True)]


def test_vorauszahlungen_bei_mietanpassung_mitten_im_monat():
    from types import SimpleNamespace as Term
    terms = [Term(valid_from=date(2025, 1, 1), nk=D(100), heat=D(50)), Term(valid_from=date(2025, 6, 16), nk=D(120), heat=D(60))]
    # Juni: 15 Tage zu 150 €, 15 Tage zu 180 €; davor fünf, danach sechs volle Monate
    assert nk.advances_due(terms, date(2025, 1, 1), date(2025, 12, 31)) == D("1995.00")
    assert nk.advances_due(terms, date(2025, 6, 10), date(2025, 6, 20)) == D("60.00")  # 6 × 5 € + 5 × 6 €
