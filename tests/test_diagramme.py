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


def test_viele_reihen_stehen_als_veraenderung_zum_ersten_wert_auf_einer_achse():
    chart = charts.lines(["2023", "2024", "2025"], [
        ("wasser", [D(40), D(50), D(44)]),         # +25 %, +10 %
        ("strom", [D(4000), D(3600), D(3000)]),    # −10 %, −25 %: andere Einheit, andere Größe, dieselbe Achse
        ("spaet", [None, D(10), D(12)]),           # beginnt später: sein erster Wert liegt auf der Nulllinie
        ("einzeln", [None, None, D(5)]),           # ein Wert ist kein Verlauf
        ("null", [D(0), D(3), D(4)]),              # ohne ersten Wert über null keine Veränderung
        ("luecke", [D(10), None, D(11)])])
    assert [item["key"] for item in chart["series"]] == ["wasser", "strom", "spaet", "luecke"]
    assert [tick["label"] for tick in chart["ticks"]] == ["−40\xa0%", "−20\xa0%", "0\xa0%", "+20\xa0%", "+40\xa0%"]
    assert [tick["zero"] for tick in chart["ticks"]] == [False, False, True, False, False]
    water, power, late, gap = chart["series"]
    assert water["change"] == "+10\xa0%" and power["change"] == "−25\xa0%" and late["change"] == "+20\xa0%"
    # die Punkte: links das erste Jahr auf der Nulllinie (Mitte der Fläche), +25 % darüber
    assert [(point["x"], point["bottom"]) for point in water["points"]] == [(0.0, 50.0), (50.0, 81.25), (100.0, 62.5)]
    assert late["points"][0] == {"x": 50.0, "bottom": 50.0, "text": "0\xa0%"}
    assert water["parts"][0]["line"].startswith("M0.00,50.00C") and water["parts"][0]["fill"].endswith("L100.00,50.00L0.00,50.00Z")
    # eine Lücke trennt die Linie: Zwei einzelne Punkte ergeben kein Stück
    assert gap["parts"] == [] and len(gap["points"]) == 2
    # die Kurve schwingt nicht über ihre Werte hinaus
    heights = [float(number) for number in re.findall(r",(-?[0-9.]+)", water["parts"][0]["line"])]
    assert min(heights) >= 18.75 and max(heights) <= 50.0
    assert [(label["x"], label["edge"]) for label in chart["labels"]] == [(0.0, "first"), (50.0, ""), (100.0, "last")]
    assert charts.lines(["2024", "2025"], [("a", [None, D(3)])])["empty"]
    # alle gleich: Die Achse hat trotzdem eine Spanne
    assert [tick["label"] for tick in charts.lines(["1", "2"], [("a", [D(3), D(3)])])["ticks"]] == ["−5\xa0%", "0\xa0%", "+5\xa0%"]


def test_durchschnitt_pro_jahr_als_rate_und_als_zahl():
    from app.web.meter_pages import _average, _signed_amount

    used = {2021: None, 2022: D(100), 2023: D(90), 2024: None, 2025: D(133.1)}
    # von 100 auf 133,1 in drei Jahren: 10 % je Jahr, 11,03 je Jahr; Lücken und Zwischenwerte zählen nicht
    assert _average(used, [2021, 2022, 2023, 2024, 2025], "kWh") == ("+10,0\xa0%", "+11 kWh")
    assert _average({1: D(40), 2: D(36)}, [1, 2], "m³") == ("−10,0\xa0%", "−4 m³")
    assert _average({1: D(40), 2: D(40)}, [1, 2], "m³") == ("0,0\xa0%", "0 m³")
    assert _average({1: D(5000), 2: D(0)}, [1, 2], "kWh") == ("−100,0\xa0%", "−5.000 kWh")
    assert _signed_amount(D("0.456"), "m³") == "+0,46 m³" and _signed_amount(D("12.34"), "") == "+12,3"
    assert _signed_amount(D("-0.001"), "m³") == "0 m³"


async def test_zaehler_zeigen_den_verbrauch_jedes_zaehlers_im_verlauf(engine, tmp_path):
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
        # ein Diagramm für das Haus: die Jahre beginnen mit dem ersten, in dem sich ein Verbrauch ergibt
        assert "Verbrauch im Verlauf</h2>" in page and f"Veränderung zu {year - 2} · je Jahr bis {year}" in page
        assert page.count('class="chart multi"') == 1 and page.count('class="multi-series') == 1
        # nur der Wasserzähler hat einen Verlauf (20, 50, 25,5 m³): +28 % zum ersten Jahr, in der Farbe seiner Art
        assert f'class="multi-series k1" :class="{{ \'is-on\': cur === {water},' in page
        assert f"· {year - 2}: <span" in page and "25,5 m³</span>" in page and f"+28\xa0% seit {year - 2}" in page
        # Durchschnitt pro Jahr: von 20 auf 25,5 m³ in zwei Jahren sind +12,9 % und +2,75 m³ je Jahr
        assert "Ø +12,9\xa0% · +2,75 m³ pro Jahr" in page and "Ø pro Jahr: <span" in page
        assert '<span class="text-muted">Kaltwasser</span>' in page and "Allgemeinstrom</span><span" not in page
        assert f'@click="pin = pin === {water} ? null : {water}"' in page
        assert page.index("Verbrauch im Verlauf") < page.index("Stand zum Jahresende")  # über der Tabelle
    # ein einziges Jahr mit Verbrauch ist kein Verlauf: kein Diagramm
    async with engine.begin() as conn:
        lonely = await house(conn, "Einzelweg 3")
        only = await meter(conn, lonely, None, label="Keller")
        await read(conn, only, (f"{year - 1}-12-31", "10"), (f"{year}-12-31", "15"))
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        assert "Verbrauch im Verlauf" not in (await client.get(f"/zaehler?haus={lonely}")).text
