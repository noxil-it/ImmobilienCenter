"""Diagramme führen in die Buchungen: Ein Klick auf einen Monat, ein Jahr, ein Haus oder eine Wohnung öffnet die
Liste dazu, mit den Belegen."""

import re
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


async def test_buchungen_zeigen_den_verlauf_der_gefilterten_auswahl(engine, tmp_path):
    year = date.today().year - 1
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        other_id = await house(conn, "Nebenan 2")
        for booked_on, amount, category, label, target in (
                (date(year, 3, 1), D(700), "sonstige_einnahme", "Pacht März", house_id),
                (date(year, 3, 17), D("-120.50"), "reparatur", "Rohrbruch", house_id),
                (date(year, 6, 2), D(-80), "verwaltung", "Kontoführung", house_id),
                (date(year, 6, 9), D(900), "sonstige_einnahme", "Pacht Nebenan", other_id),
                (date(year - 4, 5, 5), D(-40), "verwaltung", "Altlast", house_id)):
            await ledger.save(conn, None, scope=access.ALL, booked_on=booked_on, house_id=target, unit_id=None,
                              category=category, amount=abs(amount), label=label, party="Jemand")
        # die Auswahl bestimmt Abschnitt und Werte: ein Jahr je Monat, ein Monat je Tag, alles über Jahre je Jahr
        step, parts = await ledger.trend(conn, scope=access.ALL, house_id=house_id, year=year)
        assert step == "month" and len(parts) == 12
        assert parts[2] == (date(year, 3, 1), D(700), D("120.50")) and parts[5] == (date(year, 6, 1), D(0), D(80))
        assert parts[0] == (date(year, 1, 1), D(0), D(0))
        step, parts = await ledger.trend(conn, scope=access.ALL, since=date(year, 3, 1), until=date(year, 3, 31))
        assert step == "day" and len(parts) == 31 and parts[16] == (date(year, 3, 17), D(0), D("120.50"))
        step, parts = await ledger.trend(conn, scope=access.ALL)
        assert step == "year" and [part.year for part, _, _ in parts] == list(range(year - 4, year + 1))
        assert parts[-1][1:] == (D(1600), D("200.50"))
        assert (await ledger.trend(conn, scope=access.ALL, year=year, category="ausgaben"))[1][5][1:] == (D(0), D(80))
        assert (await ledger.trend(conn, scope=access.ALL, year=year, query="Rohr"))[1][2][1:] == (D(0), D("120.50"))
        assert await ledger.trend(conn, scope=access.ALL, query="gibt es nicht") == ("month", [])
        # wer nur ein Haus hat, bekommt nur dessen Verlauf
        own = access.Scope(frozenset({other_id}))
        assert (await ledger.trend(conn, scope=own, year=year))[1][5][1:] == (D(900), D(0))
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        page = (await client.get(f"/buchungen?haus={house_id}&jahr={year}")).text
        assert "Verlauf</h2>" in page and "je Monat" in page
        # ein Klick auf den Monat grenzt die Liste ein und behält die übrigen Filter
        assert f'<a class="chart-group" href="/buchungen?haus={house_id}&amp;jahr={year}&amp;monat=3">' in page
        days = (await client.get(f"/buchungen?haus={house_id}&jahr={year}&monat=3")).text
        assert "je Tag" in days and "chart-labels-sparse" in days and '<a class="chart-group"' not in days
        years = (await client.get("/buchungen?art=verwaltung")).text
        assert "je Jahr" in years and f'<a class="chart-group" href="/buchungen?art=verwaltung&amp;jahr={year - 4}">' in years
        assert "Verlauf</h2>" not in (await client.get("/buchungen?q=gibt+es+nicht")).text


def test_viele_reihen_als_linien_auf_einer_achse_ab_null():
    chart = charts.lines(["2023", "2024", "2025"], [
        ("haus", [D(0), D(200), D(360)]),
        ("wohnung", [D(0), D(40), D(90)]),
        ("spaet", [None, D(0), D(30)]),            # beginnt später
        ("einzeln", [None, None, D(5)]),           # ein Wert ist kein Verlauf
        ("luecke", [D(0), None, D(11)])])
    assert [item["key"] for item in chart["series"]] == ["haus", "wohnung", "spaet", "luecke"]
    assert [tick["label"] for tick in chart["ticks"]] == ["0", "100", "200", "300", "400"]
    assert [tick["zero"] for tick in chart["ticks"]] == [True, False, False, False, False]
    house_line, flat, late, gap = chart["series"]
    # die Punkte: links das erste Jahr auf der Nulllinie, 360 von 400 ganz oben
    assert [(point["x"], point["bottom"]) for point in house_line["points"]] == [(0.0, 0.0), (50.0, 50.0), (100.0, 90.0)]
    assert late["points"][0] == {"x": 50.0, "bottom": 0.0}
    assert house_line["parts"][0]["line"].startswith("M0.00,100.00C")
    assert house_line["parts"][0]["fill"].endswith("L100.00,100.00L0.00,100.00Z")
    # eine Lücke trennt die Linie: Zwei einzelne Punkte ergeben kein Stück
    assert gap["parts"] == [] and len(gap["points"]) == 2
    # die Kurve schwingt nicht über ihre Werte hinaus: Sie steigt nur
    heights = [float(number) for number in re.findall(r",(-?[0-9.]+)", flat["parts"][0]["line"])]
    assert min(heights) >= 77.5 and max(heights) <= 100.0
    assert [(label["x"], label["edge"]) for label in chart["labels"]] == [(0.0, "first"), (50.0, ""), (100.0, "last")]
    assert charts.lines(["2024", "2025"], [("a", [None, D(3)])])["empty"]
    # kleine Werte bekommen Nachkommastellen, lauter Nullen trotzdem eine Spanne
    assert [tick["label"] for tick in charts.lines(["1", "2"], [("a", [D(0), D("0.8")])])["ticks"]] == [
        "0,0", "0,2", "0,4", "0,6", "0,8"]
    assert [tick["label"] for tick in charts.lines(["1", "2"], [("a", [D(0), D(0)])])["ticks"]] == ["0", "1"]
    # ohne zero: Hohe Stände bekommen eine Achse um ihre Werte, damit man sie steigen sieht; die Fläche reicht dann
    # bis zum unteren Rand. Nahe an null bleibt die Achse bei null
    high = charts.lines(["1", "2", "3"], [("a", [D(12449), D(12475), D(12495)])], zero=False)
    assert [tick["label"] for tick in high["ticks"]] == ["12.440", "12.460", "12.480", "12.500"]
    assert not any(tick["zero"] for tick in high["ticks"])
    assert high["series"][0]["points"][0] == {"x": 0.0, "bottom": 15.0}
    assert high["series"][0]["parts"][0]["fill"].endswith("L100.00,100.00L0.00,100.00Z")
    near = charts.lines(["1", "2"], [("a", [D(104), D(786)]), ("b", [D(512), D(698)])], zero=False)
    assert [tick["label"] for tick in near["ticks"]] == ["0", "200", "400", "600", "800"]
    assert [tick["label"] for tick in charts.lines(["1", "2"], [("a", [D(500), D(500)])], zero=False)["ticks"]] == [
        "400", "600"]
    # eine Stelle, vor der die Linie neu ansetzt (Zählerwechsel): zwei Stücke, alle Punkte bleiben
    jump = charts.lines(["1", "2", "3", "4"], [("a", [D(900), D(950), D(20), D(70)], {2})])["series"][0]
    assert len(jump["parts"]) == 2 and len(jump["points"]) == 4
    assert jump["parts"][0]["line"].startswith("M0.00,") and jump["parts"][1]["line"].startswith("M66.67,")
    assert jump["soft"] == [] and jump["guesses"] == []
    # geschätzte Stellen: Die gemessene Linie endet davor, eine eigene führt vom letzten gemessenen Punkt weiter –
    # bis zum nächsten gemessenen. Die Punkte stehen getrennt
    soft = charts.lines(["1", "2", "3", "4", "5"], [("a", [D(0), D(100), D(200), D(300), D(400)], set(), {2, 4})])["series"][0]
    assert [point["x"] for point in soft["points"]] == [0.0, 25.0, 75.0]
    assert [point["x"] for point in soft["guesses"]] == [50.0, 100.0]
    assert len(soft["parts"]) == 1 and soft["parts"][0]["line"].startswith("M0.00,") and "25.00,75.00" in soft["parts"][0]["line"]
    assert [part["line"][:12] for part in soft["soft"]] == ["M25.00,75.00", "M75.00,25.00"]
    assert soft["soft"][0]["line"].endswith("75.00,25.00") and soft["soft"][1]["line"].endswith("100.00,0.00")
    # die Achse reicht bis zum geschätzten Wert; ein Zählerwechsel trennt auch die geschätzte Linie
    ahead = charts.lines(["1", "2", "3"], [("a", [D(100), D(300), D(520)], set(), {2})])
    assert ahead["ticks"][-1]["label"] == "600"
    cut = charts.lines(["1", "2", "3"], [("a", [D(900), D(950), D(40)], {2}, {2})])["series"][0]
    assert len(cut["parts"]) == 1 and cut["soft"] == [] and len(cut["guesses"]) == 1


def test_zuwachs_und_durchschnitt_eines_zaehlers():
    from types import SimpleNamespace as N

    from app.web.meter_pages import _average, _growth, _signed_amount, _stands

    def line(used, states, unit="m³"):
        return N(used=used, states={year: N(value=value) if value is not None else None for year, value in states.items()},
                 meter=N(unit=unit), guess={})

    span = [2021, 2022, 2023, 2024, 2025]
    # wie die Tabelle: Stand zum Jahresende, darunter der Verbrauch. Der Zuwachs zählt ab dem Ende des ersten Jahres
    plain = line({2021: D(79), 2022: D(76), 2023: D(76), 2024: D(80), 2025: D(77)},
                 {2021: D(1519), 2022: D(1595), 2023: D(1671), 2024: D(1751), 2025: D(1828)})
    assert _growth(plain, span) == (2021, [(2022, D(76)), (2023, D(152)), (2024, D(232)), (2025, D(309))])
    # im Schnitt 77,25 m³ je Jahr; der Stand wächst von 1.519 auf 1.828 in vier Jahren um 4,7 % je Jahr
    assert _average(plain, *_growth(plain, span)) == ("+77,3 m³", "+4,7\xa0%")
    # das Jahr vor dem ersten Verbrauch ist die Nulllinie, wenn es in der Übersicht steht
    late = line({2021: None, 2022: None, 2023: D(40), 2024: D(50), 2025: D(60)},
                {2021: None, 2022: D(500), 2023: D(540), 2024: D(590), 2025: D(650)})
    assert _growth(late, span) == (2022, [(2023, D(40)), (2024, D(90)), (2025, D(150))])
    assert _average(late, *_growth(late, span)) == ("+50 m³", "+9,1\xa0%")
    # eine Lücke: Es zählt die letzte lückenlose Folge
    broken = line({2021: D(10), 2022: None, 2023: None, 2024: D(7), 2025: D(9)}, dict.fromkeys(span))
    assert _growth(broken, span) == (2023, [(2024, D(7)), (2025, D(16))])
    assert _average(broken, *_growth(broken, span)) == ("+8 m³", "")  # ohne Stände keine Prozentzahl
    # Zählerwechsel: Der Stand beginnt neu, der Zuwachs läuft weiter; eine Prozentzahl gibt es dann nicht
    swapped = line({2021: D(224), 2022: D(213), 2023: D(167)}, {2021: D(9000), 2022: D(100), 2023: D(267)})
    assert _growth(swapped, [2021, 2022, 2023]) == (2021, [(2022, D(213)), (2023, D(380))])
    assert _average(swapped, *_growth(swapped, [2021, 2022, 2023])) == ("+190 m³", "")
    # die Stände, wie sie in der Tabelle stehen; wo sie nicht zum Verbrauch passen, setzt die Linie neu an
    assert _stands(swapped, [2021, 2022, 2023]) == ([D(9000), D(100), D(267)], {1}, set())
    assert _stands(plain, span) == ([D(1519), D(1595), D(1671), D(1751), D(1828)], set(), set())
    assert _stands(late, span) == ([None, D(500), D(540), D(590), D(650)], set(), set())
    # geschätzte Stände (Line.guess) füllen die Reihe und sind als solche genannt; das Jahr der Prognose steht hinten
    plain.guess = {2026: N(state=D(1906), used=D(78))}
    assert _stands(plain, [2024, 2025, 2026]) == ([D(1751), D(1828), D(1906)], set(), {2})
    late.guess = {2021: N(state=D(465), used=None)}
    assert _stands(late, span)[0][0] == D(465) and _stands(late, span)[2] == {0}
    # nach einem Wechsel im laufenden Jahr beginnt auch der geschätzte Stand neu
    swapped.guess = {2024: N(state=D(60), used=D(190))}
    assert _stands(swapped, [2022, 2023, 2024]) == ([D(100), D(267), D(60)], {2}, {2})
    assert _growth(line({2021: None, 2022: None}, {}), [2021, 2022]) is None
    assert _growth(line({2021: D(5), 2022: None}, {}), [2021, 2022]) is None  # nur das Ausgangsjahr: kein Zuwachs
    assert _signed_amount(D("0.456"), "m³") == "+0,46 m³" and _signed_amount(D("12.34"), "") == "+12,3"
    assert _signed_amount(D("-0.001"), "m³") == "0 m³" and _signed_amount(D(5200), "kWh") == "+5.200 kWh"


async def test_zaehler_zeigen_den_zuwachs_aller_zaehler_im_verlauf(engine, tmp_path):
    from tests.test_zaehler import meter, read

    year = date.today().year - 1  # das letzte Jahr der Übersicht
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        unit_id = await unit(conn, house_id)
        water = await meter(conn, house_id, unit_id, label="Küche")
        power = await meter(conn, house_id, None, label="Allgemeinstrom", kind="strom")
        await meter(conn, house_id, None, label="Garten")  # ohne Ablesung: kein Diagramm
        await read(conn, water, (f"{year - 3}-12-31", "100"), (f"{year - 2}-12-31", "120"), (f"{year - 1}-12-31", "170"),
                   (f"{year}-12-31", "195.5"))
        await read(conn, power, (f"{year - 1}-12-31", "4000"), (f"{year}-12-31", "5200"))
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        page = (await client.get(f"/zaehler?haus={house_id}")).text
        # die Jahre beginnen ein Jahr vor dem ersten Verbrauch: mit dem Stand, von dem aus er zählt
        assert "Zählerstände im Verlauf</h2>" in page and f"Stand zum Jahresende · {year - 3} bis {year}" in page
        # je Zählerart ein Diagramm, Haus und Wohnungen getrennt; die Farbe gehört zur Wohnung, das Haus ist grau
        assert page.count('class="chart multi"') == 2 and page.count('class="multi-series') == 2
        assert page.count('class="meter-tiles meter-tiles-2"') == 1  # zwei Diagramme: eine Reihe
        assert f'class="multi-series k1" data-key="{water}" :class="{{ \'is-on\': cur === $el.dataset.key,' in page
        assert f'class="multi-series k0" data-key="{power}" :class="{{ \'is-on\': cur === $el.dataset.key,' in page
        assert 'Strom<span class="font-normal text-muted"> · Haus</span>' in page
        assert 'Kaltwasser<span class="font-normal text-muted"> · Wohnungen</span>' in page
        assert page.index("· Haus</span>") < page.index("· Wohnungen</span>")  # erst die Zähler des Hauses
        # die Fläche unter jeder Linie: ein Verlauf je Diagramm und Farbe, eindeutig auf der Seite
        assert '<linearGradient id="fill-1-0" class="k0"' in page and 'fill="url(#fill-2-1)"' in page
        # die Achsen zeigen die Stände: Wasser 100 … 195,5 ab null, Strom 4.000 … 5.200 um seine Werte
        assert ">200</span>" in page and ">4.000</span>" in page and ">5.200</span>" in page
        # Wasser: von 100 auf 195,5 in drei Jahren, im Schnitt +31,8 m³ und +25,0 % je Jahr; die Stände stehen dabei
        assert ">Ø +31,8 m³ · +25,0\xa0%</span>" in page and f"+95,5 m³ seit Ende {year - 3}" in page
        assert f'· {year}: <span class="text-fg tabular-nums">195,5</span>' in page
        assert ">WE 1 · Küche</span>" in page and ">Allgemeinstrom</span>" in page
        # Strom: zwei Stände genügen
        assert ">Ø +1.200 kWh · +30,0\xa0%</span>" in page and f"+1.200 kWh seit Ende {year - 1}" in page
        # die Farben erklärt eine Zeile: Haus und Wohnung
        assert '<span class="k0 inline-flex items-center gap-1.5">' in page and '<span class="text-muted">Haus</span>' in page
        assert '<span class="text-muted">WE 1</span>' in page
        assert f'data-key="{water}" @mouseenter="on = $el.dataset.key"' in page
        assert '@click="pin = pin === $el.dataset.key ? null : $el.dataset.key"' in page
        assert page.index("Zählerstände im Verlauf") < page.index("Stand zum Jahresende")  # über der Tabelle
    # ein Zähler mit einer einzigen Ablesung hat keinen Verlauf: kein Diagramm
    async with engine.begin() as conn:
        lonely = await house(conn, "Einzelweg 3")
        only = await meter(conn, lonely, None, label="Keller")
        await read(conn, only, (f"{year}-12-31", "15"))
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        assert "Zählerstände im Verlauf" not in (await client.get(f"/zaehler?haus={lonely}")).text
