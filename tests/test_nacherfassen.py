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


async def test_nacherfassen_als_funktion_mit_zuschlag_und_leerstand(engine, tmp_path):
    """0.7.0: Das Festhalten steckt in nk.save_manual (auch für Skripte); Zuschläge je Mieter, Leerstand ohne Ergebnis."""
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 2
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01")  # WE 2 steht leer
        await statement(client, year)
        async with engine.begin() as conn:
            with pytest.raises(ValueError, match="nicht nacherfasst"):
                await nk.save_manual(conn, 1, [nk.ManualIn(unit_id=1, lease_id=1, costs=D(500))])
        assert flash(await client.form("/nebenkosten/1/nacherfasst", {}))[0] == "ok"
        sent = date(year + 1, 4, 2)
        async with engine.begin() as conn:
            with pytest.raises(ValueError, match="gehört nicht"):
                await nk.save_manual(conn, 1, [nk.ManualIn(unit_id=99, costs=D(1))])
            with pytest.raises(ValueError, match="gehört nicht"):
                await nk.save_manual(conn, 1, [nk.ManualIn(unit_id=2, lease_id=1, costs=D(1))])
            opened = await nk.save_manual(conn, 1, [
                nk.ManualIn(unit_id=1, lease_id=1, costs=D(500), credits=D(60), surcharges=D(50), advances=D(400),
                            issued_on=sent, open=True),
                nk.ManualIn(unit_id=2, costs=D(70))])
            assert opened == 1
            rows = {row.lease_id: row for row in await conn.execute(text("SELECT * FROM nk_results"))}
            # 500 − 60 + 50 = 490; der Zuschlag steht neben den Kosten des Schreibens
            assert (rows[1].costs, rows[1].credits, rows[1].surcharges, rows[1].balance, rows[1].open) == (
                D("490.00"), D("60.00"), D("50.00"), D("-90.00"), True)
            # Leerstand: Kosten beim Eigentümer, kein Ergebnis, das Summen als Nachzahlung zählen
            assert (rows[None].costs, rows[None].advances, rows[None].balance, rows[None].tenant) == (
                D("70.00"), D(0), D(0), "Leerstand")
            assert rows[None].days == (date(year, 12, 31) - date(year, 1, 1)).days + 1
            assert (await conn.execute(text("SELECT sum(balance) FROM nk_results"))).scalar_one() == D("-90.00")
            assert (await conn.execute(text("SELECT issued_on, status FROM nk_statements"))).one() == (sent, "abgeschlossen")
            assert (await conn.execute(text("SELECT amount FROM claims"))).scalar_one() == D("90.00")
            # ein Abzug mit Minus ist ein Zuschlag
            await nk.save_manual(conn, 1, [nk.ManualIn(unit_id=1, lease_id=1, costs=D(500), credits=D(-50),
                                                       advances=D(400))])
            row = (await conn.execute(text("SELECT costs, credits, surcharges, open FROM nk_results"))).one()
            assert tuple(row) == (D("550.00"), D(0), D("50.00"), False)
            assert (await conn.execute(text("SELECT count(*) FROM claims"))).scalar_one() == 0
        # das Formular: Kosten wie im Schreiben, Zuschlag im eigenen Feld
        assert (await client.form("/nebenkosten/1/oeffnen", {})).status_code == 303
        page = (await client.get("/nebenkosten/1")).text
        assert 'name="costs_1" value="500,00"' in page and 'name="surcharges_1" value="50,00"' in page
        response = await client.form("/nebenkosten/1/nacherfassen", {
            "costs_1": "500", "credits_1": "60", "surcharges_1": "50", "advances_1": "400", "costs_v2n0": "70"})
        assert flash(response)[0] == "ok"
        page = (await client.get("/nebenkosten/1")).text
        assert "Nachzahlung 90,00" in page and "Eigentümer 70,00" in page
        tab = (await client.get("/wohnungen/2?tab=nebenkosten")).text
        assert "Leerstand" in tab and "Eigentümer" in tab and "Nachzahlung" not in tab


async def test_abzug_nach_der_hochrechnung_und_gesamtmenge_von_hand(engine, tmp_path):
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
            await meter(conn, 2, "wasser_kalt", "50", "100", year)  # 50 m³, zusammen 160
        base = {f"mk_{waste}": "wasser_kalt", f"ms_{waste}": "genau", f"mx_{waste}": "1",
                f"ud_{waste}_1": "10", f"ud_{waste}_2": "10 %", "zaehler": "1"}
        # ohne Hauptzähler und ohne Gesamtmenge wird nicht hochgerechnet
        kind, message = flash(await client.form("/nebenkosten/1/werte", base))
        assert kind == "ok" and "kein Hauptzähler dieser Art am Haus" in message
        # Gesamtmenge von Hand (laut Bescheid): 240 m³; Abzug wie bisher vor der Hochrechnung, 100 : 45
        kind, message = flash(await client.form("/nebenkosten/1/werte", {**base, f"mt_{waste}": "240"}))
        assert "Gesamtmenge 240 m³, Wohnungen 145 m³" in message and "WE 1: 110 − 10 = 100" in message
        async with engine.connect() as conn:
            values = dict((await conn.execute(text("SELECT unit_id, value FROM nk_values"))).all())
        assert values == {1: D("165.517"), 2: D("74.483")}
        # Abzug nach der Hochrechnung: erst 110 : 50 auf 240, dann je Wohnung ab
        kind, message = flash(await client.form("/nebenkosten/1/werte", {**base, f"mt_{waste}": "240",
                                                                         f"ma_{waste}": "1"}))
        assert "Gesamtmenge 240 m³, Wohnungen 160 m³, Differenz 80 m³" in message
        assert "WE 1: 165 − 10 = 155" in message and "WE 2: 75 − 10 % = 67,5" in message
        async with engine.connect() as conn:
            values = dict((await conn.execute(text("SELECT unit_id, value FROM nk_values"))).all())
        assert values == {1: D(155), 2: D("67.5")}
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert f'name="v_{waste}_1" value="155"' in page and f'name="v_{waste}_2" value="67,50"' in page
        assert f'name="mt_{waste}" value="240"' in page and f'name="ma_{waste}" value="1" checked' in page
        printed = " ".join(pdf_text((await client.get("/nebenkosten/1/pdf/1")).content).split())
        assert "Abwasser: Verbrauch hochgerechnet 165 m³, abzüglich 10 m³ = 155 m³." in printed
        assert "Gesamtverbrauch 240 m³; die Wohnungszähler zeigen zusammen 160 m³." in printed
        assert "nach den Abzügen je Wohnung sind 222,5 m³ verteilt." in printed
        # ganze Einheiten: auch der Abzug in Prozent rundet auf ganze
        kind, message = flash(await client.form("/nebenkosten/1/werte", {
            **base, f"ms_{waste}": "ganz", f"mt_{waste}": "240", f"ma_{waste}": "1"}))
        assert "WE 2: 75 − 10 % = 68" in message
        # das Folgejahr übernimmt die Wahl, nicht die Menge
        if year + 1 < date.today().year:
            await statement(client, year + 1)
            async with engine.connect() as conn:
                row = (await conn.execute(text(
                    "SELECT deduct_after, meter_total FROM nk_positions WHERE statement_id = 2"))).one()
            assert tuple(row) == (True, None)


async def test_letzte_mieterhoehung_in_den_listen(engine, tmp_path):
    """0.7.0: Haus und Wohnungsliste zeigen, wann die Kaltmiete zuletzt gestiegen ist."""
    from app import estate

    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", "2019-01-01")
        await lease(client, 2, "Bernd Bleibt", "2020-01-01")
        async with engine.begin() as conn:
            cold = (await conn.execute(text("SELECT cold FROM lease_terms WHERE lease_id = 1"))).scalar_one()
            # erhöht, gesenkt, erhöht, und eine Erhöhung, die erst kommt; nur Nebenkosten zählen nicht
            await conn.execute(text(
                "INSERT INTO lease_terms (lease_id, valid_from, cold, nk, heat) VALUES (1, '2021-03-01', :a, 0, 0), "
                "(1, '2022-03-01', :b, 0, 0), (1, '2023-06-01', :c, 0, 0), (1, '2024-01-01', :c, 50, 0), "
                "(1, :soon, :d, 0, 0)"),
                {"a": cold + 20, "b": cold + 10, "c": cold + 30, "d": cold + 60, "soon": today + timedelta(days=40)})
            raises = await estate.last_raises(conn, [1, 2], today)
        assert set(raises) == {1} and raises[1].valid_from == date(2023, 6, 1)
        assert (raises[1].previous, raises[1].cold) == (cold + 10, cold + 30)
        for url in ("/haeuser/1", "/wohnungen"):
            page = (await client.get(url)).text
            assert "Letzte Erhöhung" in page and page.count("01.06.2023") == 1, url
