"""Nachpflege (0.5.0): Hochrechnung auf den Hauptzähler, Leerstand je Wohnung, Abzüge im Ausdruck, Termine ändern,
Mieten ab „Auswertung ab“, Vormieter mit „spätestens ab“, Protokoll für Läufe ohne Oberfläche."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app import access, audit, fmt, ledger, nk
from app.web import overview_pages
from tests.conftest import add_user, make_client
from tests.test_ausbau import flash, house_with_units, lease, statement
from tests.test_seiten import pdf_text

pytestmark = pytest.mark.anyio
D = Decimal


def test_hochrechnen_auf_den_hauptzaehler():
    # Beispiel aus den Unterlagen: Hauptzähler 215 m³, Wohnungen 110 und 44 m³, abgerechnet 154 und 61 m³
    assert nk.scale_to_main({1: D(110), 2: D(44)}, nk.scale_target(D("215.4"), D(0), "ganz"), "ganz") == {1: D(154), 2: D(61)}
    exact = nk.scale_to_main({1: D(110), 2: D(44)}, nk.scale_target(D(215), D(0), "genau"), "genau")
    assert exact == {1: D("153.571"), 2: D("61.429")} and sum(exact.values()) == D(215)
    # Abwasser: Frischwasser abzüglich Gartenwasser
    assert nk.scale_target(D(215), D(15), "ganz") == D(200)
    assert sum(nk.scale_to_main({1: D(1), 2: D(1), 3: D(1)}, D(200), "ganz").values()) == D(200)
    assert nk.scale_to_main({1: D(0)}, D(200), "ganz") == {1: D(0)}  # nichts gemessen: nichts zu verteilen


def test_leerstand_mit_eigener_personenzahl_und_eigenem_verbrauch():
    start, end = date(2025, 1, 1), date(2025, 12, 31)
    units = [nk.UnitIn(1, "WE 1", D(50)), nk.UnitIn(2, "WE 2", D(50))]
    leases = [nk.LeaseIn(1, 1, "Anna", 2, start, date(2025, 6, 30)), nk.LeaseIn(2, 2, "Bernd", 2, start, None)]
    positions = [nk.PositionIn(1, "Müll", "personen", D(420)),
                 nk.PositionIn(2, "Wasser", "verbrauch", D(300), values={1: D(40), 2: D(60)}, vacancy_values={1: D(0)})]
    result = nk.distribute(units, leases, positions, start, end, mode="monate", vacancy_persons=0,
                           vacancy_by_unit={1: 3})
    lines = {share.tenant: {line.name: line for line in share.lines} for share in result.shares}
    # Personenmonate: Anna 12, Leerstand WE 1 mit 3 Personen 18, Bernd 24
    assert [lines[name]["Müll"].amount for name in ("Anna", "Leerstand", "Bernd")] == [D("93.33"), D("140.00"), D("186.67")]
    # der Leerstand trägt 0 m³, Anna den ganzen Verbrauch der Wohnung
    assert lines["Anna"]["Wasser"].amount == D("120.00") and "Wasser" not in lines["Leerstand"]
    plain = nk.distribute(units, leases, [positions[1].__class__(2, "Wasser", "verbrauch", D(300),
                                                                values={1: D(40), 2: D(60)})], start, end, mode="monate")
    assert {s.tenant: s.lines[0].amount for s in plain.shares}["Anna"] == D("60.00")  # ohne Angabe: nach Zeit


async def meter(conn, unit_id, kind: str, first: str, last: str, year: int) -> None:
    meter_id = (await conn.execute(text(
        "INSERT INTO meters (house_id, unit_id, kind, label, number, unit) VALUES (1, :u, :k, '', :n, 'm³') "
        "RETURNING id"), {"u": unit_id, "k": kind, "n": f"{kind}-{unit_id}"})).scalar_one()
    await conn.execute(text("INSERT INTO meter_readings (meter_id, read_on, value) VALUES (:m, :a, :x), (:m, :b, :y)"),
                       {"m": meter_id, "a": date(year - 1, 12, 31), "x": D(first), "b": date(year, 12, 31), "y": D(last)})


async def test_abrechnung_hochrechnung_leerstand_und_abzuege_im_ausdruck(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 1
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01", end_on=f"{year}-06-30")
        await lease(client, 2, "Bernd Bleibt", f"{year - 1}-01-01")
        await statement(client, year)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM nk_positions"))
            await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, name, dist_key, amount, allocable, sort, unit) VALUES "
                "(1, 'Wasser', 'verbrauch', 430, true, 1, 'm³'), (1, 'Abwasser', 'verbrauch', 400, true, 2, 'm³'), "
                "(1, 'Müll', 'personen', 420, true, 3, ''), (1, 'Hausmeister-Gutschrift', 'direkt', 0, true, 4, '')"))
            water, waste, _, credit = [row.id for row in await conn.execute(text(
                "SELECT id FROM nk_positions ORDER BY sort"))]
            await meter(conn, None, "wasser_kalt", "1000", "1215", year)  # Hauptzähler: 215 m³
            await meter(conn, 1, "wasser_kalt", "100", "210", year)  # 110 m³
            await meter(conn, 2, "wasser_kalt", "50", "94", year)  # 44 m³
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert "auf Hauptzähler, ganze Einheiten" in page and "davon Leerstand" in page and 'name="vp_1"' in page
        fields = {f"mk_{water}": "wasser_kalt", f"ms_{water}": "ganz", f"mk_{waste}": "wasser_kalt", f"ms_{waste}": "genau",
                  f"md_{waste}": "15", "time_mode": "monate", "vacancy_persons": "0", "vp_1": "3",
                  f"v_{credit}_2": "-60"}
        response = await client.form("/nebenkosten/1/werte", {**fields, "zaehler": "1"})
        kind, message = flash(response)
        assert kind == "ok" and "Wasser: Hauptzähler 215 m³, Wohnungen 154 m³, Differenz 61 m³" in message
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert "Hauptzähler 215 · Wohnungen 154" in page and 'value="142,857"' in page
        # der Leerstand von WE 1 trägt kein Wasser; gespeichert wird ohne erneute Übernahme
        response = await client.form("/nebenkosten/1/werte", {
            **fields, f"v_{water}_1": "154", f"v_{water}_2": "61", f"v_{waste}_1": "142,857", f"v_{waste}_2": "57,143",
            f"vv_{water}_1": "0", "weiter": "1"})
        assert response.status_code == 303
        pdf = await client.get("/nebenkosten/1/pdf/2")
        assert pdf.status_code == 200
        printed = " ".join(pdf_text(pdf.content).split())
        assert "Wasser: Verbrauch laut Hauptzähler 215 m³; die Wohnungszähler zeigen zusammen 154 m³" in printed
        assert "Abwasser: Verbrauch laut Hauptzähler 215 m³, abzüglich 15 m³" in printed
        assert "Verteilt sind 200 m³" in printed
        # Abzüge stehen unter den Kosten: Wasser 122,00 + Abwasser 114,29 + Müll 186,67 = 422,96
        letter = printed.split("Anlage: Belegübersicht")[0]
        assert "Ihre Betriebskosten 422,96 €" in letter and "abzüglich Gutschriften und Abzüge 60,00 €" in letter
        assert letter.index("Müll") < letter.index("Betriebskosten 422,96 €") < letter.index("Hausmeister-Gutschrift")
        assert "Summe Ihrer Kosten 362,96 €" in letter
        other = " ".join(pdf_text((await client.get("/nebenkosten/1/pdf/1")).content).split())
        other = other.split("Anlage: Belegübersicht")[0]
        assert "Gutschriften und Abzüge" not in other and "Hausmeister" not in other
    async with engine.connect() as conn:
        rows = {(r.position_id, r.unit_id): r.value for r in await conn.execute(text("SELECT * FROM nk_values"))}
        assert (rows[water, 1], rows[water, 2]) == (D("154.000"), D("61.000"))
        assert (rows[waste, 1], rows[waste, 2]) == (D("142.857"), D("57.143"))
        position = (await conn.execute(text("SELECT * FROM nk_positions WHERE id = :p"), {"p": water})).one()
        assert (position.meter_main, position.meter_sum, position.meter_scale) == (D("215.000"), D("154.000"), "ganz")
        row = await nk.statement(conn, 1)
        result = await nk.compute(conn, row)
        shares = {share.tenant: share for share in result.shares}
        lines = {name: {line.name: line.amount for line in share.lines} for name, share in shares.items()}
        assert lines["Anna Alt"]["Wasser"] == D("308.00") and "Wasser" not in lines["Leerstand"]
        assert shares["Leerstand"].persons == 3
        bernd = shares["Bernd Bleibt"]
        assert bernd.credits == D("-60.00") and bernd.gross == bernd.costs + 60
        # eine von Hand geänderte Menge passt nicht mehr zum Hauptzähler: keine Erläuterung
        await conn.execute(text("UPDATE nk_values SET value = 150 WHERE position_id = :p AND unit_id = 1"), {"p": water})
        result = await nk.compute(conn, row)
        assert not any(line.note for share in result.shares for line in share.lines if line.name == "Wasser")
        await conn.rollback()


async def test_termin_aendern(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    await add_user(engine, "leser", "leser")
    today = date.today()
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO documents (name, path, ext, house_id, category, state) VALUES ('Bescheid.pdf', 'b.pdf', "
                "'pdf', 1, 'bescheid', 'ok')"))
        assert (await client.form("/fristen", {"title": "Wartung", "due_on": today.isoformat()})).status_code == 303
        assert "Termin ändern" not in (await client.get("/fristen")).text
        later = today + timedelta(days=40)
        # erst an das Haus hängen, dann zeigt das Formular dessen Dokumente
        assert (await client.form("/fristen/1/bearbeiten", {"title": "Wartung Heizung", "due_on": later.isoformat(),
                                                             "target": "u:1", "repeat_months": "12"})).status_code == 303
        page = (await client.get("/fristen?bearbeiten=1")).text
        assert "Termin ändern" in page and 'value="Wartung Heizung"' in page and "Bescheid.pdf" in page
        assert (await client.form("/fristen/1/bearbeiten", {
            "title": "Wartung Heizung", "due_on": later.isoformat(), "target": "u:1", "repeat_months": "12",
            "note": "Mertens", "document_id": "1"})).status_code == 303
        assert flash(await client.form("/fristen/1/bearbeiten", {"title": "", "due_on": ""}))[0] == "error"
        assert (await client.form("/fristen/9/bearbeiten", {"title": "x", "due_on": later.isoformat()})).status_code == 404
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT * FROM reminders"))).one()
        assert (row.title, row.due_on, row.house_id, row.unit_id, row.document_id, row.repeat_months, row.note) == (
            "Wartung Heizung", later, 1, 1, 1, 12, "Mertens")
    async with make_client(engine, tmp_path) as client:
        await client.login("leser")
        assert (await client.form("/fristen/1/bearbeiten", {"title": "x", "due_on": later.isoformat()})).status_code == 403
        assert "Termin ändern" not in (await client.get("/fristen?bearbeiten=1")).text


async def test_mieten_erst_ab_auswertung_ab(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    start, since = date(today.year - 3, 3, 15), date(today.year - 1, 1, 1)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika Beispiel", start.isoformat())
        async with engine.connect() as conn:
            before = (await conn.execute(text("SELECT count(*), min(rent_month) FROM bookings"))).one()
        assert before[1] == date(start.year, 3, 1)
        # eine von Hand geänderte Miete aus der Zeit davor bleibt
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE bookings SET auto = false, amount = 300, rent_cold = 300, rent_nk = 0, "
                                    "rent_heat = 0 WHERE rent_month = :m"), {"m": date(start.year, 3, 1)})
        assert (await client.form("/buchungen/mieten/nicht-gezahlt", {"lease": "1", "month": f"{start.year}-05-01"})).status_code == 303
        assert (await client.form("/haeuser/1/bearbeiten", {"name": "Testweg 1", "stats_from": since.isoformat()})).status_code == 303
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT rent_month, auto FROM bookings ORDER BY rent_month"))).all()
            assert [(r.rent_month, r.auto) for r in rows[:2]] == [(date(start.year, 3, 1), False), (since, True)]
            from app import rents
            assert await rents.unpaid_count(conn, scope=access.ALL) == 0 and await rents.unpaid(conn, today, scope=access.ALL, tenants=access.ALL) == []
        assert (await client.form("/haeuser/1/bearbeiten", {"name": "Testweg 1"})).status_code == 303
    async with engine.connect() as conn:
        # ohne Datum wieder ab Mietbeginn; der gekennzeichnete Monat bleibt offen
        after = (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one()
        assert after == before[0] - 1


async def test_vormieter_mit_beginn_spaetestens_ab(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 5
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        response = await client.form("/wohnungen/1/vertrag/neu", {
            "tenant": "Vormieter Alt", "start_unknown": "1", "start_on": f"{year}-01-01", "end_on": f"{year}-09-30",
            "persons": "3"})
        assert response.status_code == 303
        await lease(client, 1, "Nachmieter Neu", f"{year}-11-01")
        clash = await client.form("/wohnungen/1/vertrag/neu", {
            "tenant": "Noch einer", "start_unknown": "1", "start_on": f"{year}-06-01", "end_on": f"{year}-12-31"})
        assert clash.status_code == 422 and "schon vermietet" in clash.text
        page = (await client.get("/wohnungen/1?tab=vertrag")).text
        assert f"spätestens ab 01.01.{year}" in page and "Beginn unbekannt" in page
        assert f'value="{year}-01-01"' in (await client.get("/vertraege/1/bearbeiten")).text
        # in der nacherfassten Abrechnung des Jahres steht er mit seinem Zeitraum
        response = await client.form("/nebenkosten", {"house_id": "1", "start": f"{year}-01-01", "end": f"{year}-12-31",
                                                      "manual": "1"})
        assert response.status_code == 303
        page = (await client.get("/nebenkosten/1")).text
        assert "Vormieter Alt" in page and f"30.09.{year}" in page and "Nachmieter Neu" in page
        assert (await client.form("/nebenkosten/1/nacherfassen", {"costs_1": "900", "advances_1": "810"})).status_code == 303
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM bookings WHERE lease_id = 1"))).scalar_one() == 0
        result = (await conn.execute(text("SELECT lease_id, costs, advances FROM nk_results"))).all()
        assert [tuple(row) for row in result] == [(1, D("900.00"), D("810.00"))]


async def test_protokoll_fuer_laeufe_ohne_oberflaeche(engine, tmp_path):
    await add_user(engine, "chef", "admin")
    async with engine.begin() as conn:
        await audit.note(conn, "Nachpflege Zähler", "18 Zähler, 168 Ablesungen", username="nachpflege")
        with pytest.raises(ValueError):
            await audit.note(conn, "  ")
    assert audit.main([]) == 2 and audit.main(["a", "b", "c"]) == 2
    async with make_client(engine, tmp_path) as client:
        await client.login("chef")
        page = (await client.get("/einstellungen/protokoll")).text
        assert "Nachpflege Zähler" in page and "18 Zähler, 168 Ablesungen" in page and "nachpflege" in page
        assert "Nachpflege Zähler" in (await client.get("/einstellungen/protokoll/export")).text


def test_jahre_des_zeitraums_wachsen_von_selbst():
    first = date(2015, 1, 1)
    period = ledger.period("12m", date(2026, 12, 20), first)
    assert period.years == list(range(2026, 2014, -1)) and period.year is None and period.link == ""
    # mit dem Jahreswechsel kommt das neue Jahr dazu, als Knopf und in der Liste
    later = ledger.period("2019", date(2027, 1, 2), first)
    assert later.years[0] == 2027 and ("2027", "2027") in later.options and ("2026", "2026") in later.options
    assert (later.start, later.end, later.year, later.link) == (date(2019, 1, 1), date(2019, 12, 31), 2019, "?zeitraum=2019")
    assert ledger.period("2027", date(2027, 1, 2), first).year is None  # steht schon als Knopf da
    assert ledger.period("12m", date(2026, 5, 1), None).years == [2026, 2025]


async def test_jahr_ueberall_waehlbar(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    old = today.year - 4
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika Beispiel", date(old, 1, 1).isoformat())
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO bookings (booked_on, house_id, unit_id, category, amount, label) "
                "VALUES (:d, 1, 1, 'reparatur', -1234.5, 'Dachrinne')"), {"d": date(old, 6, 1)})
        for url in ("/", "/haeuser", "/haeuser/1", "/wohnungen/1", "/wohnungen/1?tab=zahlungen", "/statistiken",
                    "/statistiken?haus=1"):
            page = (await client.get(url)).text
            link = "&amp;" if "?" in url else "?"
            assert 'aria-label="Jahr wählen"' in page, url
            assert f"zeitraum={old}" in page and f">{old}</option>" in page, url
            chosen = await client.get(f"{url}{'&' if '?' in url else '?'}zeitraum={old}")
            assert chosen.status_code == 200 and f"selected>{old}</option>" in chosen.text, (url, link)
        # das gewählte Jahr geht von der Liste der Häuser zum Haus und zur Wohnung mit
        assert f'href="/haeuser/1?zeitraum={old}"' in (await client.get(f"/haeuser?zeitraum={old}")).text
        house = (await client.get(f"/haeuser/1?zeitraum={old}")).text
        assert f'href="/wohnungen/1?zeitraum={old}"' in house and f"Ausgaben · {old}" in house and "1.235" in house
        unit = (await client.get(f"/wohnungen/1?zeitraum={old}")).text
        assert f"Ausgaben · {old}" in unit and f"Mieten gebucht · {old}" in unit and "12 von 12" in unit
        assert f"tab=zahlungen&amp;zeitraum={old}" in unit
        # jedes Jahr seit dem ersten steht in „Gewinn und Verlust je Jahr“
        assert all(f'zeitraum={year}">{year}</a>' in unit for year in range(old, today.year + 1))
        paid = (await client.get(f"/wohnungen/1?tab=zahlungen&zeitraum={old}")).text
        assert f"Mieten · {old}" in paid and f"Buchungen · {old}" in paid and "Dachrinne" in paid
        assert "Dachrinne" not in (await client.get(f"/wohnungen/1?tab=zahlungen&zeitraum={old + 1}")).text


def test_freie_zeitspanne():
    today, first = date(2026, 12, 22), date(2015, 1, 1)

    def span(key: str, earliest: date | None = first):
        found = ledger.period(key, today, earliest)
        return found.key, found.start, found.end

    years = ledger.period("2025-2026", today, first)
    assert (years.start, years.end, years.title) == (date(2025, 1, 1), date(2026, 12, 31), "2025–2026")
    assert years.before == (date(2023, 1, 1), date(2024, 12, 31)) and years.link == "?zeitraum=2025-2026"
    assert years.custom and years.bounded and years.year is None
    # dieselbe Spanne aus den Feldern Von und Bis, auch vertauscht; genau ein Jahr ist das Jahr
    assert span("2025-01-01_2026-12-31") == span("2026-12-31_2025-01-01") == span("2026-2025") == span("2025-2026")
    assert span("2025-01-01_2025-12-31") == span("2025-2025") == span("2025")
    # ganze Monate vergleichen sich mit ebenso vielen Monaten, Tage mit ebenso vielen Tagen
    months = ledger.period("2025-03-01_2025-05-31", today, first)
    assert months.before == (date(2024, 12, 1), date(2025, 2, 28)) and months.title == "03.2025–05.2025"
    days = ledger.period("2025-03-10_2025-03-19", today, first)
    assert days.before == (date(2025, 2, 28), date(2025, 3, 9)) and days.title == "10.03.2025 – 19.03.2025"
    # eine Seite offen
    assert span("2024-05-01_")[1:] == (date(2024, 5, 1), date(2026, 12, 31))
    assert span("_2020-06-30")[1:] == (first, date(2020, 6, 30))
    assert span("_2026-06-30", None)[1:] == (date(2026, 1, 1), date(2026, 6, 30))
    # Unlesbares und Jahre außerhalb: zwölf Monate; zu weite Spannen werden gekürzt
    for key in ("_", "2025-02-30_2025-03-01", "abc_def", "2025-", "0001-0002", "9000-9999", "9000-01-01_9001-01-01"):
        assert span(key)[0] == "12m", key
    assert span("0001-01-01_9999-12-31")[1:] == (date(1900, 1, 1), date(2027, 12, 31))
    assert not ledger.period("12m", today, first).custom and not ledger.period("gesamt", today, first).bounded


async def test_zeitspanne_ueberall_waehlbar(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    this = date.today().year
    old = this - 4
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika Beispiel", date(old, 1, 1).isoformat())
        async with engine.begin() as conn:
            for day, amount, label in ((date(old, 2, 1), -1000, "Vorher"), (date(old, 6, 1), -200, "Dachrinne"),
                                       (date(old + 1, 6, 1), -30, "Fenster"), (date(old + 3, 3, 1), -4, "Klingel"),
                                       (date(old + 3, 11, 1), -5000, "Danach")):
                await conn.execute(text(
                    "INSERT INTO bookings (booked_on, house_id, unit_id, category, amount, label) "
                    "VALUES (:d, 1, 1, 'reparatur', :a, :l)"), {"d": day, "a": amount, "l": label})
        years, title = f"{old}-{old + 1}", f"{old}–{old + 1}"
        for url in ("/", "/haeuser", "/haeuser/1", "/wohnungen/1", "/wohnungen/1?tab=zahlungen", "/statistiken",
                    "/statistiken?haus=1", "/statistiken?wohnung=1"):
            mark = "&" if "?" in url else "?"
            for query in (f"zeitraum={years}", f"von={old}-01-01&bis={old + 1}-12-31"):
                page = await client.get(f"{url}{mark}{query}")
                assert page.status_code == 200 and title in page.text, (url, query)
                assert f'name="von" value="{old}-01-01"' in page.text, (url, query)
        assert f'href="/haeuser/1?zeitraum={years}"' in (await client.get(f"/haeuser?zeitraum={years}")).text
        stats = (await client.get(f"/statistiken?haus=1&zeitraum={years}")).text
        assert f'name="zeitraum" value="{years}"' in stats and "1.230" in stats  # bleibt beim Wechsel des Hauses
        assert f"haus=1&amp;zeitraum={years}" in stats  # und im Export
        export = await client.get(f"/statistiken/export?haus=1&zeitraum={years}")
        assert export.status_code == 200 and "1.230" in export.text
        paid = (await client.get(f"/wohnungen/1?tab=zahlungen&zeitraum={years}")).text
        assert "Dachrinne" in paid and "Fenster" in paid and "Klingel" not in paid and f"Buchungen · {title}" in paid
        # mehr als zwei Jahre: Säulen je Jahr, die angebrochenen Jahre am Rand nur mit ihrem Teil
        part = await client.get(f"/statistiken?wohnung=1&von={old}-05-15&bis={old + 3}-04-30")
        assert part.status_code == 200 and "Einnahmen und Ausgaben je Jahr" in part.text
        async with engine.connect() as conn:
            trend = await overview_pages._trend(
                conn, access.ALL, ledger.period(f"{old}-05-15_{old + 3}-04-30", date.today(), None), unit_id=1)
        spent = {group["label"]: group["bars"][1]["text"] for group in trend["groups"]}
        assert trend["unit"] == "Jahr"
        assert spent == {str(old + n): fmt.eur(Decimal(value)) for n, value in enumerate((200, 30, 0, 4))}
        # beginnt die Spanne mitten im Monat, zählt dessen Miete auf beiden Seiten
        unit = (await client.get(f"/wohnungen/1?von={old}-02-10&bis={old}-04-30")).text
        assert "3 von 3" in unit


async def test_oeffnen_nur_nach_der_anmeldung(engine, tmp_path):
    """Nur das Formular der Anmeldung merkt das Öffnen vor; einlösen kann es nur eine Seite mit Anmeldung (data-side)."""
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        page = (await client.get("/anmelden")).text
        assert 'action="/anmelden" data-oeffnen' in page and " data-side>" not in page
        await client.login("verwaltung")
        home = (await client.get("/")).text
        assert "data-oeffnen" not in home and " data-side>" in home
