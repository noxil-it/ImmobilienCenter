"""Zähler: Verbrauch aus den Ständen, Ablesungen einzeln und gesammelt, Übersicht der Zählerstände, Export."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import estate, meters
from tests.conftest import add_user, make_client
from tools import beispieldaten

pytestmark = pytest.mark.anyio
YEAR = (date(2025, 1, 1), date(2025, 12, 31))


async def house(conn, name: str = "Testhaus") -> tuple[int, int, int]:
    """Haus mit zwei Wohnungen."""
    house_id = await estate.save_house(conn, None, name=name, street="Testweg 1", zip_code="04109", city="Leipzig",
                                       year_built=None, purchased_on=None, purchase_price=None, notes="")
    units = [await estate.save_unit(conn, None, house_id=house_id, label=f"WE {number}", position="", area=D(60),
                                    rooms=D(2), features="", extras="", mea=None) for number in (1, 2)]
    return house_id, units[0], units[1]


async def meter(conn, house_id: int, unit_id: int | None = None, label: str = "Küche", kind: str = "wasser_kalt",
                **more) -> int:
    return await meters.save(conn, None, house_id=house_id, unit_id=unit_id, kind=kind, label=label, **more)


async def read(conn, meter_id: int, *pairs: tuple[str, str]) -> None:
    for day, value in pairs:
        await meters.save_reading(conn, meter_id, date.fromisoformat(day), D(value))


async def stored(engine, day: str | None = None) -> dict:
    """Zähler -> Stand, für einen Tag oder (ohne) die Zahl der Ablesungen je Zähler."""
    async with engine.connect() as conn:
        if day is None:
            rows = await conn.execute(text("SELECT meter_id, count(*) FROM meter_readings GROUP BY meter_id"))
        else:
            rows = await conn.execute(text("SELECT meter_id, value FROM meter_readings WHERE read_on = :d"),
                                      {"d": date.fromisoformat(day)})
        return dict(rows.all())


async def test_verbrauch_aus_jahresstaenden(engine):
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        await read(conn, await meter(conn, house_id, None, "Hauptzähler"), ("2024-12-31", "1000"), ("2025-12-31", "1180.5"))
        await read(conn, await meter(conn, house_id, we1, "Küche"), ("2024-12-31", "100"), ("2025-12-31", "130.25"))
        await read(conn, await meter(conn, house_id, we1, "Bad"), ("2024-12-31", "50"), ("2025-12-31", "62"))
        await read(conn, await meter(conn, house_id, we2), ("2024-12-31", "10"), ("2025-12-31", "55.125"))
        await read(conn, await meter(conn, house_id, we1, "Bad", "wasser_warm"), ("2024-12-31", "5"), ("2025-12-31", "20"))
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", *YEAR)
        assert result == {None: D("180.5"), we1: D("42.25"), we2: D("45.125")} and hints == []
        assert await meters.consumption(conn, house_id, "wasser_warm", *YEAR) == ({we1: D(15)}, [])
        assert await meters.consumption(conn, house_id, "gas", *YEAR) == ({}, [])
        # ein Jahr früher fehlt der Anfang: kein Zähler zählt, zu jedem steht ein Hinweis
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", date(2024, 1, 1), date(2024, 12, 31))
        assert result == {} and len(hints) == 4
        assert hints[0] == "Haus · Kaltwasser Hauptzähler: kein Stand um den 31.12.2023"


async def test_verbrauch_mit_toleranz(engine):
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        meter_id = await meter(conn, house_id, we1)
        # 51 Tage vor dem Jahreswechsel ist zu weit weg, zehn Tage danach und zwölf davor gelten
        await read(conn, meter_id, ("2024-11-11", "90"), ("2025-01-10", "100"), ("2025-12-20", "140"), ("2026-03-01", "150"))
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({we1: D(40)}, [])
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", *YEAR, tolerance_days=5)
        assert result == {}
        assert hints == ["WE 1 · Kaltwasser Küche: kein Stand um den 31.12.2024 und um den 31.12.2025"]
        # liegt eine Ablesung näher am Stichtag, gilt sie; der Vortag ist so gut wie der Tag selbst
        await read(conn, meter_id, ("2024-12-31", "99"), ("2026-01-01", "141"))
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({we1: D(42)}, [])
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR, tolerance_days=0) == ({we1: D(42)}, [])


async def test_fehlender_stand_gibt_einen_hinweis(engine):
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        await read(conn, await meter(conn, house_id, we1, "Bad"), ("2024-12-31", "10"), ("2025-12-31", "30"))
        await read(conn, await meter(conn, house_id, we2, "Küche"), ("2024-12-31", "10"))
        await meter(conn, house_id, we2, "Bad")
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", *YEAR)
        assert result == {we1: D(20)}
        assert hints == ["WE 2 · Kaltwasser Küche: kein Stand um den 31.12.2025",
                         "WE 2 · Kaltwasser Bad: noch keine Ablesung"]


async def test_zaehlerwechsel(engine):
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        old = await meter(conn, house_id, we1, "Küche", removed_on=date(2024, 5, 15))
        new = await meter(conn, house_id, we1, "Küche neu", installed_on=date(2024, 5, 15))
        await read(conn, old, ("2023-12-31", "900"), ("2024-05-15", "930"))
        await read(conn, new, ("2024-05-15", "0"), ("2024-12-31", "41.5"))
        assert await meters.consumption(conn, house_id, "wasser_kalt", date(2024, 1, 1), date(2024, 12, 31)) == ({we1: D("71.5")}, [])
        # im Jahr danach läuft nur noch der neue; der alte fehlt ohne Hinweis
        await read(conn, new, ("2025-12-31", "101.5"))
        assert await meters.consumption(conn, house_id, "wasser_kalt", date(2025, 1, 1), date(2025, 12, 31)) == (
            {we1: D(60)}, [])
        # Stände vor dem Einbau oder nach dem Ausbau gibt es nicht
        with pytest.raises(estate.Invalid, match="eingebaut"):
            await read(conn, new, ("2024-05-01", "0"))
        with pytest.raises(estate.Invalid, match="ausgebaut"):
            await read(conn, old, ("2024-12-31", "940"))
        # ein Zähler, der im Zeitraum eingebaut wurde und nur einen Stand hat, zählt nicht
        late = await meter(conn, house_id, we2, "Bad", installed_on=date(2024, 11, 1))
        await read(conn, late, ("2024-12-31", "3"))
        # derselbe Zähler mit kleinerem Stand: der Verbrauch wäre negativ
        same = await meter(conn, house_id, we2, "Küche")
        await read(conn, same, ("2023-12-31", "500"))
        await meters.save_reading(conn, same, date(2024, 12, 31), D(20), "Zählerwechsel")
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", date(2024, 1, 1), date(2024, 12, 31))
        assert result == {we1: D("71.5")}
        assert hints == ["WE 2 · Kaltwasser Bad: nur ein Stand im Zeitraum (vom 31.12.2024)",
                         "WE 2 · Kaltwasser Küche: Stand am 31.12.2024 (20) kleiner als am 31.12.2023 (500), Zählerwechsel?"]


async def test_teilzeitraum_mit_zwischenablesung(engine):
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        await read(conn, await meter(conn, house_id, we1), ("2024-12-31", "100"), ("2025-09-30", "160"), ("2025-12-31", "175"))
        first, hints = await meters.consumption(conn, house_id, "wasser_kalt", date(2025, 1, 1), date(2025, 9, 30))
        second, more = await meters.consumption(conn, house_id, "wasser_kalt", date(2025, 10, 1), date(2025, 12, 31))
        assert (first, second, hints + more) == ({we1: D(60)}, {we1: D(15)}, [])
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({we1: D(75)}, [])


async def test_ablesungen_speichern(engine):
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        other_house, _, _ = await house(conn, "Nebenhaus")
        a, b = await meter(conn, house_id, we1), await meter(conn, house_id, we2)
        foreign = await meter(conn, other_house)
        await read(conn, a, ("2023-12-31", "100"), ("2023-12-31", "101.2345"))  # derselbe Tag überschreibt
        rows = await meters.readings(conn, a)
        assert [(row.read_on, row.value) for row in rows] == [(date(2023, 12, 31), D("101.235"))]
        with pytest.raises(estate.Invalid, match="kleiner als der vorige"):
            await read(conn, a, ("2024-12-31", "99"))
        with pytest.raises(estate.Invalid, match="größer als der folgende"):
            await read(conn, a, ("2022-12-31", "200"))
        await meters.save_reading(conn, a, date(2024, 12, 31), D(4), "neuer Zähler")  # mit Notiz geht es
        first = await meters.save_reading(conn, a, date(2022, 12, 31), D(80))
        # eine Ablesung ändern, auch ihr Datum; ein schon belegter Tag geht nicht
        assert await meters.save_reading(conn, a, date(2023, 1, 2), D(81), reading_id=first) == first
        with pytest.raises(estate.Invalid, match="schon eine Ablesung"):
            await meters.save_reading(conn, a, date(2023, 12, 31), D(81), reading_id=first)
        rows = await meters.readings(conn, a)  # die neueste zuerst, mit Verbrauch und Tagen seit der vorigen
        assert [(row.read_on.year, row.value, row.used, row.days) for row in rows] == [
            (2024, D(4), D("-97.235"), 366), (2023, D("101.235"), D("20.235"), 363), (2023, D(81), None, None)]
        # Sammelerfassung: leere und unveränderte Felder zählen nicht, fremde Zähler gehen nicht
        assert await meters.save_readings(conn, house_id, date(2025, 6, 30), {a: D(30), b: D(7)}, None) == 2
        assert await meters.save_readings(conn, house_id, date(2025, 6, 30), {a: D(30), b: D(8)}, None) == 1
        with pytest.raises(estate.Invalid, match="nicht zu diesem Haus"):
            await meters.save_readings(conn, house_id, date(2025, 6, 30), {foreign: D(1)}, None)
        with pytest.raises(meters.Rejected) as caught:
            await meters.save_readings(conn, house_id, date(2025, 12, 31), {a: D(31), b: D(2)}, None)
        assert list(caught.value.by_meter) == [b] and str(caught.value).startswith("WE 2 · Kaltwasser Küche: Der Stand 2 ")
        assert len(await meters.readings(conn, a)) == 4  # auch der passende Stand ist nicht gespeichert
        await meters.delete_reading(conn, a, first)
        assert len(await meters.readings(conn, a)) == 3


async def test_zaehler_anlegen_aendern_loeschen(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        _, foreign, _ = await house(conn, "Nebenhaus")
        with pytest.raises(estate.Invalid, match="gehört nicht zu diesem Haus"):
            await meter(conn, house_id, foreign)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert (await client.get(f"/zaehler/neu?haus={house_id}")).status_code == 200
        form = {"target": f"u:{we1}", "kind": "wasser_warm", "label": "Bad", "number": "4711", "unit": "",
                "installed_on": "2020-03-01", "removed_on": "", "calibrated_until": "2026-12-31", "note": ""}
        created = await client.form("/zaehler/neu", form)
        assert created.status_code == 303 and created.headers["location"] == f"/zaehler?haus={house_id}"
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT * FROM meters"))).one()
        assert (row.house_id, row.unit_id, row.kind, row.unit, row.installed_on) == (
            house_id, we1, "wasser_warm", "m³", date(2020, 3, 1))
        missing = await client.form("/zaehler/neu", {**form, "target": ""})
        assert missing.status_code == 422 and "Bitte ein Haus oder eine Wohnung wählen." in missing.text
        wrong = await client.form(f"/zaehler/{row.id}/bearbeiten", {**form, "removed_on": "2019-01-01"})
        assert wrong.status_code == 422 and "Der Ausbau liegt vor dem Einbau." in wrong.text
        edit = (await client.get(f"/zaehler/{row.id}/bearbeiten")).text
        assert 'name="number" value="4711"' in edit and 'name="installed_on" type="date" value="2020-03-01"' in edit
        changed = await client.form(f"/zaehler/{row.id}/bearbeiten", {**form, "target": f"h:{house_id}", "kind": "strom",
                                                                    "label": "Allgemeinstrom", "unit": "kWh"})
        assert changed.status_code == 303 and changed.headers["location"] == f"/zaehler/{row.id}"
        page = (await client.get(f"/zaehler/{row.id}")).text
        assert "Allgemeinstrom" in page and "Nr. 4711" in page and "Eichfrist bis 31.12.2026" in page
        assert (await client.get("/zaehler/999")).status_code == 404
        assert (await client.form(f"/zaehler/{row.id}/loeschen")).status_code == 303
        assert await stored(engine) == {} and (await client.get(f"/zaehler/{row.id}")).status_code == 404


async def test_sammelerfassung_ueber_das_formular(engine, tmp_path):
    user_id = await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        a, b, c = (await meter(conn, house_id, None, "Hauptzähler"), await meter(conn, house_id, we1),
                   await meter(conn, house_id, we2))
        gone = await meter(conn, house_id, we2, "Bad", removed_on=date(2023, 6, 30))
        for meter_id in (a, b, c):
            await read(conn, meter_id, ("2022-12-31", "100"))
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = await client.get(f"/zaehler/ablesung?haus={house_id}&stichtag=2023-12-31")
        assert page.status_code == 200 and "Stand am 31.12.2023" in page.text and "31.12.2022" in page.text
        assert all(f'name="v_{meter_id}"' in page.text for meter_id in (a, b, c))
        assert f'name="v_{gone}"' not in page.text  # am Stichtag schon ausgebaut
        saved = await client.form("/zaehler/ablesung", {"house": str(house_id), "read_on": "2023-12-31",
                                                        f"v_{a}": "1.250,5", f"v_{b}": "130", f"v_{c}": ""})
        assert saved.status_code == 303 and saved.headers["location"] == f"/zaehler?haus={house_id}"
        assert "2 Stände zum 31.12.2023 gespeichert." in (await client.get(saved.headers["location"])).text
        assert await stored(engine, "2023-12-31") == {a: D("1250.5"), b: D(130)}
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT DISTINCT created_by FROM meter_readings WHERE read_on = '2023-12-31'")
                                       )).scalars().all() == [user_id]
        # der erfasste Stand steht beim nächsten Aufruf im Feld
        again = (await client.get(f"/zaehler/ablesung?haus={house_id}&stichtag=2023-12-31")).text
        assert f'name="v_{a}" value="1250,5"' in again
        # ein kleinerer Stand wird abgelehnt, und mit ihm die ganze Eingabe
        bad = await client.form("/zaehler/ablesung", {"house": str(house_id), "read_on": "2024-06-30",
                                                      f"v_{a}": "1300", f"v_{b}": "120", f"v_{c}": "101"})
        assert bad.status_code == 422 and "Ein Stand passt nicht. Gespeichert ist nichts." in bad.text
        assert "Der Stand 120 ist kleiner als der vorige (130 am 31.12.2023)." in bad.text
        assert f'name="v_{a}" value="1300"' in bad.text and f'name="v_{b}" value="120"' in bad.text
        assert await stored(engine, "2024-06-30") == {}
        unreadable = await client.form("/zaehler/ablesung", {"house": str(house_id), "read_on": "2024-06-30",
                                                             f"v_{a}": "viel"})
        assert unreadable.status_code == 422 and "ist keine Zahl" in unreadable.text
        empty = await client.form("/zaehler/ablesung", {"house": str(house_id), "read_on": "2024-06-30", f"v_{a}": ""})
        assert empty.status_code == 303 and empty.headers["location"].startswith("/zaehler/ablesung?haus=")
        assert (await client.form("/zaehler/ablesung", {"house": "999", "read_on": "2024-06-30"})).status_code == 404


async def test_kleinerer_stand_nur_beim_zaehler_mit_notiz(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        meter_id = await meter(conn, house_id, we1)
        await read(conn, meter_id, ("2022-12-31", "100"), ("2023-12-31", "130"))
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        form = {"read_on": "2024-03-31", "value": "5", "note": ""}
        refused = await client.form(f"/zaehler/{meter_id}/ablesung", form)
        assert refused.status_code == 422 and "ist kleiner als der vorige (130 am 31.12.2023)" in refused.text
        assert 'name="value" value="5"' in refused.text and (await stored(engine))[meter_id] == 2
        done = await client.form(f"/zaehler/{meter_id}/ablesung", {**form, "note": "Zählerwechsel"})
        assert done.status_code == 303 and done.headers["location"] == f"/zaehler/{meter_id}"
        page = (await client.get(f"/zaehler/{meter_id}")).text
        assert "Die Ablesung ist gespeichert." in page and "Zählerwechsel" in page and "−125" in page
        assert "30" in page and ">365<" in page  # Verbrauch und Tage seit der vorigen Ablesung
        # ändern und löschen
        async with engine.connect() as conn:
            reading_id = (await conn.execute(text("SELECT id FROM meter_readings WHERE read_on = '2023-12-31'"))).scalar_one()
        edit = (await client.get(f"/zaehler/{meter_id}?ablesung={reading_id}")).text
        assert f'name="reading" value="{reading_id}"' in edit and 'name="value" value="130"' in edit
        changed = await client.form(f"/zaehler/{meter_id}/ablesung", {"reading": str(reading_id), "read_on": "2023-12-30",
                                                                    "value": "131,5", "note": ""})
        assert changed.status_code == 303 and await stored(engine, "2023-12-30") == {meter_id: D("131.5")}
        assert (await stored(engine))[meter_id] == 3
        assert (await client.form(f"/zaehler/{meter_id}/ablesung/{reading_id}/loeschen")).status_code == 303
        assert (await stored(engine))[meter_id] == 2


async def filled(conn, last: int) -> tuple[int, int]:
    """Haus mit Ständen dreier Jahresenden bis zum Jahr last; dazu ein ausgebauter Zähler."""
    house_id, we1, we2 = await house(conn)
    main = await meter(conn, house_id, None, "Hauptzähler", number="H-1")
    kitchen = await meter(conn, house_id, we1, "Küche", number="4711")
    await read(conn, main, (f"{last - 2}-12-31", "1000"), (f"{last - 1}-12-31", "1100"), (f"{last}-12-31", "1234.5"))
    await read(conn, kitchen, (f"{last - 2}-12-31", "100"), (f"{last - 1}-12-31", "130.5"), (f"{last}-12-31", "171.75"))
    old = await meter(conn, house_id, we2, "Bad", removed_on=date(last - 1, 6, 30))
    await read(conn, old, (f"{last - 2}-12-31", "7"), (f"{last - 1}-06-30", "9"))
    return house_id, kitchen


async def test_uebersicht_zeigt_staende_und_verbrauch(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    last = date.today().year - 1
    async with engine.begin() as conn:
        house_id, kitchen = await filled(conn, last)
        lines = await meters.overview(conn, house_id, [last - 1, last])
        assert [meters.name(line.meter) for line in lines] == [
            "Haus · Kaltwasser Hauptzähler", "WE 1 · Kaltwasser Küche", "WE 2 · Kaltwasser Bad"]
        assert {year: state.value for year, state in lines[1].states.items()} == {last - 1: D("130.5"), last: D("171.75")}
        assert lines[1].used == {last - 1: D("30.5"), last: D("41.25")} and lines[1].last.read_on == date(last, 12, 31)
        assert lines[2].states == {last - 1: None, last: None}  # ausgebaut: kein Stand zum Jahresende
        assert lines[2].used == {last - 1: D(2), last: None} and lines[2].last.value == D(9)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        response = await client.get("/zaehler")  # bei genau einem Haus direkt
        page = response.text
        assert response.status_code == 200 and f"Testhaus · 2 Zähler · letzte Ablesung 31.12.{last}" in page
        assert all(part in page for part in ("Kaltwasser Küche", "4711", "130,5", "171,75", "41,25", "30,5", "1.234,5",
                                             "134,5", f">{last}</th>", f">{last - 4}</th>", "WE 1", "Hauptzähler"))
        assert f">{last - 5}</th>" not in page and f">{last + 1}</th>" not in page
        assert f"ausgebaut 30.06.{last - 1}" in page and 'class="opacity-60"' in page
        assert f'href="/zaehler/{kitchen}"' in page and "Ablesung erfassen" in page
        ten = (await client.get(f"/zaehler?haus={house_id}&jahre=99")).text
        assert f">{last - 9}</th>" in ten and f">{last - 10}</th>" not in ten
        assert (await client.get("/zaehler?haus=999")).status_code == 404
        assert f'href="/zaehler?haus={house_id}"' in (await client.get(f"/haeuser/{house_id}")).text
        # mit mehreren Häusern erst die Auswahl
        async with engine.begin() as conn:
            await house(conn, "Nebenhaus")
        choice = (await client.get("/zaehler")).text
        assert "Nebenhaus" in choice and f'href="/zaehler?haus={house_id}"' in choice and "Kaltwasser Küche" not in choice


async def test_leser_sieht_und_schreibt_nicht(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    async with engine.begin() as conn:
        house_id, kitchen = await filled(conn, date.today().year - 1)
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        page = await client.get(f"/zaehler?haus={house_id}")
        assert page.status_code == 200 and "171,75" in page.text and "Ablesung erfassen" not in page.text
        assert 'href="/zaehler"' in page.text  # Eintrag in der Seitenleiste
        history = await client.get(f"/zaehler/{kitchen}")
        assert history.status_code == 200 and "171,75" in history.text and "<form method=\"post\" action=\"/zaehler" not in history.text
        assert (await client.get(f"/zaehler/export?haus={house_id}")).status_code == 200
        for path in ("/zaehler/neu", f"/zaehler/ablesung?haus={house_id}", f"/zaehler/{kitchen}/bearbeiten"):
            assert (await client.get(path)).status_code == 403, path
        before = await stored(engine)
        for path, data in ((f"/zaehler/{kitchen}/ablesung", {"read_on": "2020-01-01", "value": "1"}),
                           ("/zaehler/ablesung", {"house": str(house_id), "read_on": "2020-01-01", f"v_{kitchen}": "1"}),
                           ("/zaehler/neu", {"target": f"h:{house_id}", "kind": "gas"}),
                           (f"/zaehler/{kitchen}/bearbeiten", {"target": f"h:{house_id}", "kind": "gas"}),
                           (f"/zaehler/{kitchen}/loeschen", {})):
            assert (await client.form(path, data)).status_code == 403, path
        assert await stored(engine) == before


async def test_csv_export(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    last = date.today().year - 1
    async with engine.begin() as conn:
        house_id, _ = await filled(conn, last)
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        response = await client.get(f"/zaehler/export?haus={house_id}&jahre=2")
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
        assert "Z%C3%A4hlerst%C3%A4nde%20Testhaus.csv" in response.headers["content-disposition"]
        lines = response.content.decode("utf-8-sig").split("\r\n")
        assert lines[0] == (f"Wohnung;Zähler;Zählernummer;Einheit;Stand {last - 1};Verbrauch {last - 1};Stand {last};"
                            f"Verbrauch {last};Letzte Ablesung;Letzter Stand;Ausgebaut")
        assert lines[1] == f"Haus;Kaltwasser Hauptzähler;H-1;m³;1100;100;1234,5;134,5;31.12.{last};1234,5;"
        assert lines[2] == f"WE 1;Kaltwasser Küche;4711;m³;130,5;30,5;171,75;41,25;31.12.{last};171,75;"
        assert lines[3] == f"WE 2;Kaltwasser Bad;;m³;;2;;;30.06.{last - 1};9;30.06.{last - 1}"


async def test_eichfrist(engine):
    today = date.today()
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        soon = await meter(conn, house_id, we1, "Küche", calibrated_until=today + timedelta(days=100))
        over = await meter(conn, house_id, None, "Hauptzähler", calibrated_until=today - timedelta(days=5))
        await meter(conn, house_id, we1, "Bad", calibrated_until=today + timedelta(days=300))
        await meter(conn, house_id, we1, "alt", calibrated_until=today - timedelta(days=400),
                    removed_on=today - timedelta(days=30))
        await meter(conn, house_id, we1, "ohne Frist")
        rows = await meters.due(conn, today)
        assert [row.id for row in rows] == [over, soon]
        assert (rows[1].house_name, rows[1].unit_label, meters.name(rows[1])) == ("Testhaus", "WE 1", "WE 1 · Kaltwasser Küche")


async def test_beispieldaten_haben_zaehler(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    today = date.today()
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, today)
        counts = (await conn.execute(text(
            "SELECT h.id, (SELECT count(*) FROM units u WHERE u.house_id = h.id) AS units, "
            "(SELECT count(*) FROM meters m WHERE m.house_id = h.id) AS meters FROM houses h ORDER BY h.id"))).all()
        assert all(row.meters == 3 * row.units + 2 for row in counts)
        year = (date(today.year - 1, 1, 1), date(today.year - 1, 12, 31))
        cold, hints = await meters.consumption(conn, 1, "wasser_kalt", *year)
        warm, more = await meters.consumption(conn, 1, "wasser_warm", *year)
        assert hints + more == [] and len(cold) == counts[0].units + 1 and all(value > 0 for value in cold.values())
        assert cold[None] > sum(value for unit, value in cold.items() if unit) + sum(warm.values())
        assert len(await meters.due(conn, today)) == 1
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        for path in ("/zaehler", "/zaehler?haus=1", "/zaehler?haus=2&jahre=10", "/zaehler/1", "/zaehler/1/bearbeiten",
                     "/zaehler/neu?haus=1", "/zaehler/ablesung?haus=1", "/zaehler/export?haus=3"):
            assert (await client.get(path)).status_code == 200, path
        with_note = (await client.get("/zaehler?haus=1")).status_code  # dazu der Verlauf mit einer Zwischenablesung
        async with engine.connect() as conn:
            moved = (await conn.execute(text("SELECT meter_id FROM meter_readings WHERE note <> '' LIMIT 1"))).scalar_one()
        assert with_note == 200 and "Zwischenablesung Mieterwechsel" in (await client.get(f"/zaehler/{moved}")).text
