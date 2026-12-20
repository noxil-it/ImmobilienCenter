"""Zähler: Verbrauch aus den Ständen, Ablesungen einzeln und gesammelt, Übersicht der Zählerstände, Export,
Zählerwechsel und Import einer Tabelle „Zähler × Datum“."""

import io
import re
from datetime import date, datetime, timedelta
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
        assert "Importieren" not in page.text and "Zähler wechseln" not in history.text
        for path in ("/zaehler/neu", f"/zaehler/ablesung?haus={house_id}", f"/zaehler/{kitchen}/bearbeiten",
                     f"/zaehler/import?haus={house_id}", f"/zaehler/import/muster.csv?haus={house_id}"):
            assert (await client.get(path)).status_code == 403, path
        before = await stored(engine)
        for path, data in ((f"/zaehler/{kitchen}/ablesung", {"read_on": "2020-01-01", "value": "1"}),
                           ("/zaehler/ablesung", {"house": str(house_id), "read_on": "2020-01-01", f"v_{kitchen}": "1"}),
                           ("/zaehler/neu", {"target": f"h:{house_id}", "kind": "gas"}),
                           (f"/zaehler/{kitchen}/bearbeiten", {"target": f"h:{house_id}", "kind": "gas"}),
                           (f"/zaehler/{kitchen}/wechsel", {"on": date.today().isoformat(), "number": "2"}),
                           ("/zaehler/import", {"house": str(house_id), f"s_{kitchen}_2020-01-01": "1"}),
                           (f"/zaehler/{kitchen}/loeschen", {})):
            assert (await client.form(path, data)).status_code == 403, path
        assert (await upload(client, house_id, "Zählernummer;31.12.2020\n4711;1\n")).status_code == 403
        assert await stored(engine) == before
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM meters"))).scalar_one() == 3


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
                            f"Verbrauch {last};Letzte Ablesung;Letzter Stand;Ausgebaut;Vermerk")
        assert lines[1] == f"Haus;Kaltwasser Hauptzähler;H-1;m³;1100;100;1234,5;134,5;31.12.{last};1234,5;;"
        assert lines[2] == f"WE 1;Kaltwasser Küche;4711;m³;130,5;30,5;171,75;41,25;31.12.{last};171,75;;"
        assert lines[3] == f"WE 2;Kaltwasser Bad;;m³;;2;;;30.06.{last - 1};9;30.06.{last - 1};"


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
        # je Wohnung drei, je Haus zwei; im letzten Haus dazu der Nachfolger eines gewechselten Zählers
        assert [row.meters - 3 * row.units for row in counts] == [2] * (len(counts) - 1) + [3]
        changed = [line for line in await meters.overview(conn, counts[-1].id, [today.year - 2, today.year - 1])
                   if line.before]
        assert len(changed) == 1 and changed[0].meter.kind == "strom" and changed[0].gaps == {}
        assert all(value is not None and value > 0 for value in changed[0].used.values())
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


# --- Arten ----------------------------------------------------------------------------------------------------------

async def test_einspeisung_und_heizoel_sind_eigene_arten(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    last = date.today().year - 1
    async with engine.begin() as conn:
        house_id, _, _ = await house(conn)
        power = await meter(conn, house_id, None, "Allgemeinstrom", "strom", number="S-1")
        solar = await meter(conn, house_id, None, "PV-Anlage", "einspeisung", number="PV-1")
        oil = await meter(conn, house_id, None, "Tank", "heizoel")
        await read(conn, power, (f"{last - 1}-12-31", "1000"), (f"{last}-12-31", "1600"))
        await read(conn, solar, (f"{last - 1}-12-31", "20000"), (f"{last}-12-31", "30222"))
        year = (date(last, 1, 1), date(last, 12, 31))
        # der Zähler der PV-Anlage zählt nicht zum Allgemeinstrom
        assert await meters.consumption(conn, house_id, "strom", *year) == ({None: D(600)}, [])
        assert await meters.consumption(conn, house_id, "einspeisung", *year) == ({None: D(10222)}, [])
        units = (await conn.execute(text("SELECT kind, unit FROM meters ORDER BY id"))).all()
        assert [tuple(row) for row in units] == [("strom", "kWh"), ("einspeisung", "kWh"), ("heizoel", "l")]
        assert list(meters.KINDS)[-3:] == ["einspeisung", "heizoel", "sonstiges"]
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        form = (await client.get(f"/zaehler/neu?haus={house_id}")).text
        assert 'value="einspeisung"' in form and "Einspeisung/Erzeugung" in form and 'value="heizoel"' in form
        page = (await client.get(f"/zaehler?haus={house_id}")).text
        assert all(part in page for part in ("Einspeisung/Erzeugung PV-Anlage", "Heizöl Tank", "10.222", ">600<"))
        assert "Heizöl in l" in (await client.get(f"/zaehler/{oil}")).text
        assert "Heizöl Tank" in (await client.get(f"/zaehler/ablesung?haus={house_id}")).text
        export = (await client.get(f"/zaehler/export?haus={house_id}&jahre=1")).content.decode("utf-8-sig")
        assert f"Haus;Einspeisung/Erzeugung PV-Anlage;PV-1;kWh;30222;10222;31.12.{last};30222;;" in export
        assert "Haus;Heizöl Tank;;l;;;;;;" in export


# --- Zählerwechsel --------------------------------------------------------------------------------------------------

async def swapped(conn, year: int, final: str | None = "930") -> tuple[int, int, int, int]:
    """Haus mit einem Zähler in WE 1, der am 14.05. des Jahres gewechselt wurde: (Haus, WE 1, alter, neuer Zähler)."""
    house_id, we1, _ = await house(conn)
    old = await meter(conn, house_id, we1, "Küche", number="1002", calibrated_until=date(year, 12, 31))
    await read(conn, old, (f"{year - 2}-12-31", "850"), (f"{year - 1}-12-31", "900"), (f"{year}-03-31", "920"))
    new = await meters.replace(conn, old, on=date(year, 5, 14), final=D(final) if final else None, number="2001",
                               initial=D("1.5"), calibrated_until=date(year + 6, 12, 31))
    await read(conn, new, (f"{year}-12-31", "41.5"))
    return house_id, we1, old, new


async def test_zaehler_wechseln_in_einem_schritt(engine):
    async with engine.begin() as conn:
        house_id, we1, old, new = await swapped(conn, 2025)
        before, after = await meters.get(conn, old), await meters.get(conn, new)
        assert (before.removed_on, before.replaced_by, before.replaces_id) == (date(2025, 5, 14), new, None)
        assert (after.house_id, after.unit_id, after.kind, after.label, after.unit, after.sort) == (
            before.house_id, we1, "wasser_kalt", "Küche", "m³", before.sort)
        assert (after.number, after.installed_on, after.removed_on, after.replaces_id, after.calibrated_until) == (
            "2001", date(2025, 5, 14), None, old, date(2031, 12, 31))
        rows = (await conn.execute(text(
            "SELECT meter_id, value, note FROM meter_readings WHERE read_on = '2025-05-14' ORDER BY meter_id"))).all()
        assert [tuple(row) for row in rows] == [(old, D(930), "Ausbaustand"), (new, D("1.5"), "Einbaustand")]
        # Verbrauch im Jahr des Wechsels: alter Zähler bis zum Ausbau und neuer ab dem Einbau
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({we1: D(70)}, [])
        assert await meters.consumption(conn, house_id, "wasser_kalt", date(2024, 1, 1), date(2024, 12, 31)) == (
            {we1: D(50)}, [])
        assert await meters.consumption(conn, house_id, "wasser_kalt", date(2025, 4, 1), date(2025, 12, 31)) == (
            {we1: D(50)}, [])
        # in der Übersicht eine Zeile: die des neuen Zählers, mit dem Stand des Zählers, der zum Jahresende lief
        lines = await meters.overview(conn, house_id, [2024, 2025])
        assert len(lines) == 1 and lines[0].meter.id == new and [row.id for row in lines[0].before] == [old]
        assert lines[0].note == "seit 14.05.2025, vorher Nr. 1002"
        assert {year: state.value for year, state in lines[0].states.items()} == {2024: D(900), 2025: D("41.5")}
        assert lines[0].used == {2024: D(50), 2025: D(70)} and lines[0].gaps == {} and lines[0].last.value == D("41.5")
        # Ableseliste und Sammelerfassung: nur, was am Stichtag in Betrieb ist
        assert [entry.meter.id for entry in await meters.sheet(conn, house_id, date(2024, 12, 31))] == [old]
        assert [entry.meter.id for entry in await meters.sheet(conn, house_id, date(2025, 12, 31))] == [new]
        # ein zweiter Wechsel: drei Glieder, weiter eine Zeile
        third = await meters.replace(conn, new, on=date(2026, 2, 1), final=D(45), number="3001")
        await read(conn, third, ("2026-11-30", "30"))
        lines = await meters.overview(conn, house_id, [2025, 2026])
        assert len(lines) == 1 and [row.id for row in (lines[0].meter, *lines[0].before)] == [third, new, old]
        assert lines[0].note == "seit 01.02.2026, vorher Nr. 2001, Nr. 1002" and lines[0].used[2025] == D(70)
        assert await meters.consumption(conn, house_id, "wasser_kalt", date(2025, 1, 1), date(2026, 11, 30)) == (
            {we1: D("103.5")}, [])
        # wird der neue Zähler gelöscht, endet die Reihe wieder beim vorigen (der bleibt ausgebaut)
        await meters.delete(conn, third)
        assert (await meters.get(conn, new)).replaced_by is None
        assert [line.meter.id for line in await meters.overview(conn, house_id, [2025])] == [new]


async def test_zaehlerwechsel_ohne_ausbaustand(engine):
    async with engine.begin() as conn:
        house_id, we1, old, new = await swapped(conn, 2025, final=None)
        assert (await meters.get(conn, old)).removed_on == date(2025, 5, 14)
        assert [row.read_on for row in await meters.readings(conn, old)][0] == date(2025, 3, 31)
        # die Zwischenablesung vom März ist kein Ausbaustand: Die Reihe zählt nicht, der Hinweis sagt, warum
        result, hints = await meters.consumption(conn, house_id, "wasser_kalt", *YEAR)
        assert result == {} and hints == ["WE 1 · Kaltwasser Küche: Zählerwechsel am 14.05.2025, Ausbaustand fehlt"]
        line = (await meters.overview(conn, house_id, [2024, 2025]))[0]
        assert line.used == {2024: D(50), 2025: None} and line.gaps == {2025: "Ausbaustand fehlt"}
        assert line.hints == {2025: "Zählerwechsel am 14.05.2025, Ausbaustand fehlt"}
        assert line.states[2025].value == D("41.5")
        # nachgetragen wie jede Ablesung am alten Zähler
        await read(conn, old, ("2025-05-14", "930"))
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({we1: D(70)}, [])
        assert (await meters.overview(conn, house_id, [2025]))[0].gaps == {}
        # fehlt der Einbaustand, steht auch das da
        await conn.execute(text("DELETE FROM meter_readings WHERE meter_id = :m AND read_on = '2025-05-14'"), {"m": new})
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == (
            {}, ["WE 1 · Kaltwasser Küche: Zählerwechsel am 14.05.2025, Einbaustand fehlt"])


async def test_zaehlerwechsel_wird_abgelehnt(engine):
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        first = await meter(conn, house_id, we1, "Küche", number="1002", installed_on=date(2020, 1, 1))
        await read(conn, first, ("2024-12-31", "900"))
        fresh = await meter(conn, house_id, we1, "Bad", installed_on=date(2020, 1, 1))
        gone = await meter(conn, house_id, we1, "Flur", removed_on=date(2024, 1, 1))
        ok = {"on": date(2025, 5, 14), "final": D(930), "number": "2001"}
        for meter_id, change, message in (
                (first, {"on": None}, "Datum des Wechsels"),
                (first, {"on": date(2024, 6, 30)}, r"vor der letzten Ablesung \(am 31.12.2024\)"),
                (fresh, {"on": date(2019, 12, 31), "final": None}, r"vor dem Einbau \(am 01.01.2020\)"),
                (first, {"final": D(899)}, r"Ausbaustand 899 ist kleiner als der letzte Stand \(900 am 31.12.2024\)"),
                (first, {"final": D(-1)}, "kleiner als der letzte Stand"),
                (first, {"number": " 1002 "}, "andere Nummer"),
                (first, {"initial": D(-1)}, "nicht negativ"),
                (first, {"on": date.today() + timedelta(days=60)}, "zu weit in der Zukunft"),
                (gone, {"on": date(2025, 5, 14), "final": None}, r"schon ausgebaut \(am 01.01.2024\)"),
                (999, {}, "gibt es nicht")):
            with pytest.raises(estate.Invalid, match=message):
                await meters.replace(conn, meter_id, **{**ok, **change})
        assert (await meters.get(conn, first)).removed_on is None and (await meters.get(conn, fresh)).removed_on is None
        assert (await conn.execute(text("SELECT count(*) FROM meters"))).scalar_one() == 3
        assert (await conn.execute(text("SELECT count(*) FROM meter_readings"))).scalar_one() == 1
        # eine Ablesung vom Tag des Wechsels wird durch den Ausbaustand ersetzt; ohne Ausbaustand gilt sie
        await read(conn, first, ("2025-05-14", "925"))
        new = await meters.replace(conn, first, **ok)
        assert [(row.read_on, row.value) for row in await meters.readings(conn, first)][0] == (date(2025, 5, 14), D(930))
        assert [(row.value, row.note) for row in await meters.readings(conn, new)] == [(D(0), "Einbaustand")]
        with pytest.raises(estate.Invalid, match="schon gewechselt"):
            await meters.replace(conn, first, **ok)
        await read(conn, fresh, ("2025-05-14", "12"))
        late = await meters.replace(conn, fresh, on=date(2025, 5, 14))
        await read(conn, late, ("2025-12-31", "8"))
        assert (await meters.get(conn, late)).number == ""
        assert (await meters.overview(conn, house_id, [2025]))[1].note == "seit 14.05.2025"
        # fehlt einem Glied ein Stand, zählt die ganze Reihe nicht (hier: dem neuen der zum Jahresende, dem alten
        # im Bad der zum Jahresanfang)
        assert await meters.consumption(conn, house_id, "wasser_kalt", *YEAR) == ({}, [
            "WE 1 · Kaltwasser Küche: kein Stand um den 31.12.2025", "WE 1 · Kaltwasser Bad: kein Stand um den 31.12.2024"])


async def test_zaehler_wechseln_ueber_die_seite(engine, tmp_path):
    user_id = await add_user(engine, "verwaltung", "verwalter")
    last = date.today().year - 1
    day = f"{last}-05-14"
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        old = await meter(conn, house_id, we1, "Küche", number="1002")
        await read(conn, old, (f"{last - 1}-12-31", "900"))
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = (await client.get(f"/zaehler/{old}")).text
        assert "Zähler wechseln" in page and f'action="/zaehler/{old}/wechsel"' in page and "Vorgänger" not in page
        form = {"on": day, "final": "5", "number": "2001", "initial": "0", "calibrated_until": ""}
        bad = await client.form(f"/zaehler/{old}/wechsel", form)
        assert bad.status_code == 422 and "ist kleiner als der letzte Stand (900 am" in bad.text
        assert 'id="wechsel" open>' in bad.text and 'name="number" value="2001"' in bad.text
        assert 'name="final" value="5"' in bad.text
        unreadable = await client.form(f"/zaehler/{old}/wechsel", {**form, "final": "viel"})
        assert unreadable.status_code == 422 and "ist keine Zahl" in unreadable.text
        assert (await client.form(f"/zaehler/{old}/wechsel", {**form, "on": ""})).status_code == 422
        assert (await client.form("/zaehler/999/wechsel", form)).status_code == 404
        assert (await stored(engine)) == {old: 1}
        # der Ausbaustand ist noch nicht bekannt: Es wird trotzdem gewechselt
        done = await client.form(f"/zaehler/{old}/wechsel", {**form, "final": "", "initial": "",
                                                            "calibrated_until": f"{last + 6}-12-31"})
        async with engine.connect() as conn:
            new = (await conn.execute(text("SELECT id FROM meters WHERE replaces_id = :m"), {"m": old})).scalar_one()
            assert (await conn.execute(text("SELECT created_by FROM meter_readings WHERE meter_id = :m"),
                                       {"m": new})).scalar_one() == user_id
        assert done.status_code == 303 and done.headers["location"] == f"/zaehler/{new}"
        page = (await client.get(f"/zaehler/{new}")).text
        assert "Der Zähler ist gewechselt." in page and "Nr. 2001" in page and f"Eichfrist bis 31.12.{last + 6}" in page
        assert f'Vorgänger <a class="link" href="/zaehler/{old}">Nr. 1002</a> bis 14.05.{last}' in page
        assert "Einbaustand" in page and "Zähler wechseln" in page
        before = (await client.get(f"/zaehler/{old}")).text
        assert f'Nachfolger <a class="link" href="/zaehler/{new}">Nr. 2001</a> seit 14.05.{last}' in before
        assert "Ausbaustand fehlt" in before and "Zähler wechseln" not in before
        assert f'name="read_on" type="date" value="{day}"' in before  # der Tag, an dem der Ausbaustand fehlt
        async with engine.begin() as conn:
            await read(conn, new, (f"{last}-12-31", "40"))
        # Übersicht und Export: eine Zeile, mit Vermerk; für das Jahr steht, woran es liegt
        overview = (await client.get(f"/zaehler?haus={house_id}")).text
        assert f"seit 14.05.{last}, vorher Nr. 1002" in overview and "Ausbaustand fehlt" in overview
        assert f'title="Zählerwechsel am 14.05.{last}, Ausbaustand fehlt"' in overview
        assert f'href="/zaehler/{new}"' in overview and f'href="/zaehler/{old}"' not in overview
        assert f"Testhaus · 1 Zähler · letzte Ablesung 31.12.{last}" in overview
        assert overview.count("Ausbaustand fehlt") == 2  # im Jahr des Wechsels: als Text und als Erklärung dazu
        export = (await client.get(f"/zaehler/export?haus={house_id}&jahre=1")).content.decode("utf-8-sig").split("\r\n")
        assert export[1:] == [f"WE 1;Kaltwasser Küche;2001;m³;40;;31.12.{last};40;;seit 14.05.{last}, vorher Nr. 1002 · "
                              f"{last}: Ausbaustand fehlt", ""]
        late = await client.form(f"/zaehler/{old}/ablesung", {"read_on": day, "value": "930", "note": ""})
        assert late.status_code == 303 and "Ausbaustand fehlt" not in (await client.get(f"/zaehler/{old}")).text
        overview = (await client.get(f"/zaehler?haus={house_id}")).text
        assert "Ausbaustand fehlt" not in overview and ">70<" in overview
        sheet = (await client.get(f"/zaehler/ablesung?haus={house_id}&stichtag={last}-12-31")).text
        assert f'name="v_{new}"' in sheet and f'name="v_{old}"' not in sheet
        # ein Wechsel im laufenden Jahr: Der fehlende Ausbaustand steht in der Spalte des Jahres oder, solange es
        # (vor Mitte November) noch keine hat, beim Zähler
        today = date.today()
        third = await client.form(f"/zaehler/{new}/wechsel", {"on": today.isoformat(), "number": "3001"})
        assert third.status_code == 303
        overview = (await client.get(f"/zaehler?haus={house_id}")).text
        assert overview.count("Ausbaustand fehlt") == 2
        assert f"seit {today:%d.%m.%Y}, vorher Nr. 2001, Nr. 1002" in overview


# --- Import einer Tabelle „Zähler × Datum“ --------------------------------------------------------------------------

DAYS = [date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31)]


async def upload(client, house_id: int | str, data: str | bytes, name: str = "staende.csv"):
    if isinstance(data, str):
        data = data.encode("utf-8-sig")
    return await client.post("/zaehler/import/vorschau", data={"csrf_token": client.csrf, "house": str(house_id)},
                             files={"file": (name, data, "text/csv")})


def states(row) -> dict:
    """Jahr -> Stand der Zelle, bei abgelehnten mit Grund."""
    return {day.year: cell.state + (f": {cell.error}" if cell.error else "") for day, cell in row.cells.items()}


def test_import_liest_zaehler_in_zeilen_und_in_spalten():
    grid = meters.import_read(("Zählernummer;Wohnung;Zähler;31.12.2023;2024-12-31;2025\n"
                               "4711;WE 1;Kaltwasser Küche;100;1.130,5;1.171,750 m³\n"
                               ";Haus;Hauptzähler;1000;;–\n"
                               ";WE 9;;;;\n").encode("utf-8-sig"))
    assert grid.days == DAYS and not grid.turned
    assert meters.import_read(b"Nr;2025;31.12.2023;2024\n1;3;1;2\n").days == DAYS  # zeitlich geordnet
    assert [(row.line, row.number, row.unit, row.label) for row in grid.rows] == [
        (2, "4711", "WE 1", "Kaltwasser Küche"), (3, "", "Haus", "Hauptzähler")]  # Zeilen ohne Stand zählen nicht
    assert [cell.value for cell in grid.rows[0].cells.values()] == [D(100), D("1130.5"), D("1171.75")]
    assert list(grid.rows[1].cells) == DAYS[:1] and grid.rows[0].text == "4711 · WE 1 · Kaltwasser Küche"
    # gedreht: Datum in der ersten Spalte, Zähler als Spaltenköpfe; Komma, englische Zahlen, Windows-1252
    grid = meters.import_read(("Zählerstände Testhaus\n\nDatum,4711,Hauptzähler,leer\n31.12.2023,100,1000,\n"
                               '31.12.24,"1,130.5",,\n2025-12-31,1171.750,12.345,\n').encode("cp1252"))
    assert grid.days == DAYS and grid.turned
    assert [(row.line, row.other, row.number) for row in grid.rows] == [(2, ["4711"], ""), (3, ["Hauptzähler"], "")]
    assert [cell.value for cell in grid.rows[0].cells.values()] == [D(100), D("1130.5"), D("1171.75")]
    assert {day.year: cell.value for day, cell in grid.rows[1].cells.items()} == {2023: D(1000), 2025: D("12.345")}
    # gedreht mit den Angaben zum Zähler in mehreren Zeilen, durch Tabulator getrennt
    grid = meters.import_read("Zähler-Nr.\t4711\t\nWohnung\tWE 1\tHaus\nZähler\tKüche\tHauptzähler\n"
                              "2023\t100\t1000\n2024\t12,345\t1.100\n".encode())
    assert grid.turned and grid.days == DAYS[:2]
    assert [(row.number, row.unit, row.label) for row in grid.rows] == [("4711", "WE 1", "Küche"), ("", "Haus", "Hauptzähler")]
    assert [cell.value for row in grid.rows for cell in row.cells.values()] == [D(100), D("12.345"), D(1000), D(1100)]
    # Zählernummern und Stände, die wie Jahreszahlen aussehen, drehen die Tabelle nicht
    grid = meters.import_read(b"Nr;31.12.2023;31.12.2024\n2001;1980;2010\n2002;1990;2020\n2003;1;2\n")
    assert not grid.turned and grid.days == DAYS[:2] and [row.number for row in grid.rows] == ["2001", "2002", "2003"]
    grid = meters.import_read(b"Haus;Wohnung;Nr;2023;2024\nTesthaus;WE 1;2001;1980;2010\n")
    assert not grid.turned and grid.days == DAYS[:2] and (grid.rows[0].number, grid.rows[0].unit) == ("2001", "WE 1")
    grid = meters.import_read(b"Datum;2001;4711\n31.12.2023;1;2\n31.12.2024;3;4\n")
    assert grid.turned and grid.days == DAYS[:2] and [row.other for row in grid.rows] == [["2001"], ["4711"]]
    # unlesbare Stände bleiben stehen und sind abgelehnt
    grid = meters.import_read(b"Nr;2023;2024;2025\n4711;viel;1.2.3;-5\n")
    assert [(cell.shown, cell.state, cell.error) for cell in grid.rows[0].cells.values()][:2] == [
        ("viel", "abgelehnt", "nicht lesbar"), ("1.2.3", "abgelehnt", "nicht lesbar")]
    assert grid.rows[0].cells[DAYS[2]].value == D(-5)


def test_import_lehnt_unlesbare_dateien_ab():
    for data, message in ((b"", "leer"), (b"a;b;c\n1;2;3\n", "keine Tabelle mit Stichtagen"),
                          (b"Nr;31.12.2023;2023-12-31\n1;2;3\n", "31.12.2023 steht zweimal"),
                          (b"Nr;31.12.2023;31.12.2024\n;;\n", "keine Stände"),
                          (b"\xd0\xcf\x11\xe0" + b"\x00" * 100, "als .xlsx oder CSV"),
                          (b"PK\x03\x04kaputt", "Excel-Datei lässt sich nicht lesen"),
                          (b"Nr;2023\n" + b"x" * (2 << 20), "größer als 2 MB"),
                          (b"Nr;2023;2024\n" + b"1;2;3\n" * 1501, "mehr als 3.000 Stände")):
        with pytest.raises(meters.Unreadable, match=message):
            meters.import_read(data)
    assert len(meters.import_read(b"Nr;2023;2024\n" + b"1;2;3\n" * 1500).rows) == 1500


def test_import_liest_excel():
    from openpyxl import Workbook

    book = Workbook()
    page = book.active
    page["B1"] = "Zählerstände Testhaus"  # Titel über der Tabelle, Spalte A leer
    for column, value in zip("BCDEF", ("Zählernummer", "Zähler", datetime(2023, 12, 31), 2024, "31.12.2025"), strict=True):
        page[f"{column}3"] = value
    for column, value in zip("BCDEF", (4711, "Küche", 100, 12.345, "171,75"), strict=True):
        page[f"{column}4"] = value
    page["B5"], page["F5"] = "H-1", 1234.5
    book.create_sheet("Notizen")["A1"] = "nicht gemeint"
    buffer = io.BytesIO()
    book.save(buffer)
    grid = meters.import_read(buffer.getvalue())
    assert grid.days == DAYS and not grid.turned
    assert [(row.line, row.number, row.label) for row in grid.rows] == [(4, "4711", "Küche"), (5, "H-1", "")]
    assert [cell.value for cell in grid.rows[0].cells.values()] == [D(100), D("12.345"), D("171.75")]
    assert {day.year: cell.value for day, cell in grid.rows[1].cells.items()} == {2025: D("1234.5")}


async def test_import_bewertet_jede_zelle(engine):
    async with engine.begin() as conn:
        house_id, we1, we2 = await house(conn)
        other_house, _, _ = await house(conn, "Nebenhaus")
        foreign = await meter(conn, other_house, None, "Hauptzähler", number="9999")
        main = await meter(conn, house_id, None, "Hauptzähler", number="H-1")
        kitchen = await meter(conn, house_id, we1, "Küche", number="04711", installed_on=date(2021, 1, 1))
        bath = await meter(conn, house_id, we2, "Bad")
        await meter(conn, house_id, we2, "Küche")
        await read(conn, main, ("2022-12-31", "1000"), ("2023-12-31", "1100"))
        await read(conn, kitchen, ("2022-12-31", "100"))
        grid = meters.import_read((
            "Zählernummer;Wohnung;Zähler;31.12.2020;31.12.2021;31.12.2022;31.12.2023;31.12.2024;31.12.2025\n"
            "H-1;;;800;900;1000;1.150;1200;1250\n"
            "4711;;;5;50;100;9000;130;150\n"  # ohne die führende Null; 9000 ist ein Ausreißer
            ";WE 2;Kaltwasser Bad;7;viel;;9;8;\n"
            "9999;WE 1;Küche;1;;;;;\n"  # die Nummer gibt es nur im anderen Haus
            ";;Küche;1;;;;;\n"  # zwei Zähler heißen so
            ";;;1;;;;;\n"
            "h-1;;;;;;;1300;\n").encode())
        await meters.import_check(conn, house_id, grid)
        rows = grid.rows
        assert [row.meter.id if row.meter else row.error for row in rows] == [
            main, kitchen, bath, "kein Zähler mit der Nummer 9999", "nicht eindeutig: 2 Zähler passen",
            "ohne Angabe zum Zähler", main]
        assert states(rows[0]) == {2020: "neu", 2021: "neu", 2022: "gleich", 2023: "geaendert", 2024: "neu", 2025: "neu"}
        assert rows[0].cells[date(2023, 12, 31)].old == D(1100) and rows[0].cells[date(2023, 12, 31)].value == D(1150)
        assert states(rows[1]) == {
            2020: "abgelehnt: Der Zähler wurde erst am 01.01.2021 eingebaut", 2021: "neu", 2022: "gleich",
            2023: "abgelehnt: größer als der folgende (130 am 31.12.2024)", 2024: "neu", 2025: "neu"}
        assert states(rows[2]) == {2020: "neu", 2021: "abgelehnt: nicht lesbar", 2023: "neu",
                                   2024: "abgelehnt: kleiner als der vorige (9 am 31.12.2023)"}
        assert states(rows[6]) == {2024: "abgelehnt: steht schon in Zeile 2"}
        assert grid.counts() == {"neu": 9, "geaendert": 1, "gleich": 2, "abgelehnt": 5}
        assert (await conn.execute(text("SELECT count(*) FROM meter_readings"))).scalar_one() == 3  # nichts geschrieben
        # Übernahme: die neuen und geänderten, mit Notiz; ein zweites Mal ändert nichts
        values = {(cell.meter.id, cell.day): cell.value for row in rows if row.meter
                  for cell in row.cells.values() if cell.state in ("neu", "geaendert")}
        assert await meters.import_save(conn, house_id, values, None) == {"neu": 9, "geaendert": 1, "gleich": 0, "abgelehnt": 0}
        assert [(row.read_on.year, row.value, row.note) for row in await meters.readings(conn, main)] == [
            (2025, D(1250), "Import"), (2024, D(1200), "Import"), (2023, D(1150), "Import"), (2022, D(1000), ""),
            (2021, D(900), "Import"), (2020, D(800), "Import")]
        assert [row.value for row in await meters.readings(conn, kitchen)] == [D(150), D(130), D(100), D(50)]
        assert await meters.import_save(conn, house_id, values, None) == {"neu": 0, "geaendert": 0, "gleich": 10, "abgelehnt": 0}
        # ein Stand, der inzwischen nicht mehr passt, bleibt weg; fremde Zähler gehen nicht
        counts = await meters.import_save(conn, house_id, {(main, date(2024, 6, 30)): D(1500), (bath, date(2026, 6, 30)): D(10)})
        assert counts == {"neu": 1, "geaendert": 0, "gleich": 0, "abgelehnt": 1}
        with pytest.raises(estate.Invalid, match="nicht zu diesem Haus"):
            await meters.import_save(conn, house_id, {(foreign, date(2024, 6, 30)): D(1)})
        # die Notiz „Import“ entschuldigt keinen kleineren Stand
        with pytest.raises(estate.Invalid, match="kleiner als der vorige"):
            await meters.save_reading(conn, main, date(2026, 6, 30), D(5))
        with pytest.raises(estate.Invalid, match="größer als der folgende"):
            await meters.save_reading(conn, main, date(2025, 6, 30), D(5000))


async def test_import_rechnet_ueber_die_ganze_reihe(engine):
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        meter_id = await meter(conn, house_id, we1, "Küche", number="4711")
        await read(conn, meter_id, ("2020-12-31", "100"), ("2021-12-31", "150"))
        await meters.save_reading(conn, meter_id, date(2022, 12, 31), D(20), "Zählerwechsel")
        # gedreht; 2021 soll 90 werden (passt nicht, also bleibt 150 und zählt für den Stand danach)
        grid = meters.import_read(b"Datum;4711\n31.12.2019;500\n31.12.2021;90\n30.06.2022;120\n31.12.2022;25\n"
                                  b"31.12.2023;15\n31.12.2024;40\n31.12.2050;60\n")
        await meters.import_check(conn, house_id, grid)
        assert grid.turned and grid.rows[0].meter.id == meter_id
        assert {day.isoformat(): cell.state + (f": {cell.error}" if cell.error else "")
                for day, cell in grid.rows[0].cells.items()} == {
            "2019-12-31": "abgelehnt: größer als der folgende (100 am 31.12.2020)",
            "2021-12-31": "abgelehnt: kleiner als der vorige (100 am 31.12.2020)",
            "2022-06-30": "abgelehnt: kleiner als der vorige (150 am 31.12.2021)",
            "2022-12-31": "geaendert",  # die Ablesung mit Notiz darf kleiner sein und behält ihre Notiz
            "2023-12-31": "abgelehnt: kleiner als der vorige (25 am 31.12.2022)",
            "2024-12-31": "neu",
            "2050-12-31": "abgelehnt: Das Datum liegt zu weit in der Zukunft"}
        values = {(meter_id, day): cell.value for day, cell in grid.rows[0].cells.items()}
        assert (await meters.import_save(conn, house_id, values))["abgelehnt"] == 5
        assert [(row.read_on.year, row.value, row.note) for row in await meters.readings(conn, meter_id)] == [
            (2024, D(40), "Import"), (2022, D(25), "Zählerwechsel"), (2021, D(150), ""), (2020, D(100), "")]


async def test_import_ueber_einen_zaehlerwechsel(engine):
    async with engine.begin() as conn:
        house_id, we1, _ = await house(conn)
        old = await meter(conn, house_id, we1, "Küche")
        await read(conn, old, ("2023-12-31", "900"))
        new = await meters.replace(conn, old, on=date(2024, 5, 14), final=D(930))
        await read(conn, new, ("2024-12-31", "40"))
        # das Muster nennt beide Zähler der Reihe; ohne Nummern entscheidet der Zeitraum, welche Zeile wem gehört
        header, lines = await meters.import_sample(conn, house_id)
        assert header == ["Zählernummer", "Wohnung", "Zähler", "31.12.2023", "14.05.2024", "31.12.2024"]
        assert lines == [["", "WE 1", "Kaltwasser Küche", "900", "930", ""], ["", "WE 1", "Kaltwasser Küche", "", "0", "40"]]
        grid = meters.import_read("\n".join(";".join(line) for line in (header, *lines)).encode())
        await meters.import_check(conn, house_id, grid)
        assert [[cell.meter.id for cell in row.cells.values()] for row in grid.rows] == [[old, old], [new, new]]
        assert grid.counts() == {"neu": 0, "geaendert": 0, "gleich": 4, "abgelehnt": 0}
        # eine Zeile über den Wechsel hinweg: Jeder Stand geht an den Zähler, der am Stichtag eingebaut war
        grid = meters.import_read(b"Wohnung;Z\xc3\xa4hler;31.12.2022;14.05.2024;30.06.2024;31.12.2024\n"
                                  b"WE 1;Kaltwasser K\xc3\xbcche;880;930;7;40\n")
        await meters.import_check(conn, house_id, grid)
        row = grid.rows[0]
        assert row.meter.id == new and [cell.meter.id for cell in row.cells.values()] == [old, new, new, new]
        assert {day.isoformat(): cell.state for day, cell in row.cells.items()} == {
            "2022-12-31": "neu", "2024-05-14": "abgelehnt", "2024-06-30": "neu", "2024-12-31": "gleich"}
        assert row.cells[date(2024, 5, 14)].error == "Tag des Zählerwechsels: bitte mit Zählernummer"


async def test_import_ueber_die_seiten(engine, tmp_path):
    user_id = await add_user(engine, "verwaltung", "verwalter")
    last = date.today().year - 1
    async with engine.begin() as conn:
        house_id, kitchen = await filled(conn, last)
        main = (await conn.execute(text("SELECT id FROM meters WHERE number = 'H-1'"))).scalar_one()
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert f'href="/zaehler/import?haus={house_id}"' in (await client.get(f"/zaehler?haus={house_id}")).text
        start = await client.get(f"/zaehler/import?haus={house_id}")
        assert start.status_code == 200 and 'action="/zaehler/import/vorschau"' in start.text
        assert f'href="/zaehler/import/muster.csv?haus={house_id}"' in start.text and 'type="file"' in start.text
        assert (await client.get("/zaehler/import")).status_code == 200  # bei einem Haus ohne Angabe
        assert (await client.get("/zaehler/import?haus=999")).status_code == 404
        assert (await client.get("/zaehler/import/muster.csv?haus=999")).status_code == 404
        # das Muster: Zähler des Hauses als Zeilen, vorhandene Stichtage als Spalten
        sample = await client.get(f"/zaehler/import/muster.csv?haus={house_id}")
        assert sample.status_code == 200 and sample.headers["content-type"].startswith("text/csv")
        lines = sample.content.decode("utf-8-sig").split("\r\n")
        assert lines[0] == f"Zählernummer;Wohnung;Zähler;31.12.{last - 2};30.06.{last - 1};31.12.{last - 1};31.12.{last}"
        assert lines[1:4] == ["H-1;Haus;Kaltwasser Hauptzähler;1000;;1100;1234,5",
                              "4711;WE 1;Kaltwasser Küche;100;;130,5;171,75", ";WE 2;Kaltwasser Bad;7;9;;"]
        # unverändert wieder eingelesen ändert es nichts
        same = await upload(client, house_id, sample.content)
        assert same.status_code == 200 and "8 unverändert" in same.text and "0 neu" in same.text
        assert "0 abgelehnt" in same.text and "Nichts zu übernehmen." in same.text and 'name="s_' not in same.text
        assert "staende.csv" in same.text and "3 Zähler · 4 Stichtage" in same.text
        # geändert, ergänzt, falsch und unbekannt
        lines[0] += f";30.06.{last}"
        lines[1] += ";1200"  # neu
        lines[2] = "4711;WE 1;Kaltwasser Küche;100;;135;171,75;120"  # 130,5 -> 135; 120 ist kleiner als 135
        lines[3] += ";"
        lines.insert(4, "0815;WE 2;Kaltwasser Flur;1;;;;")
        preview = await upload(client, house_id, "\r\n".join(lines))
        assert preview.status_code == 200
        assert all(part in preview.text for part in (
            "1 neu", "1 geändert", "7 unverändert", "1 abgelehnt", "1 Zeile nicht erkannt",
            "Zeile 5: kein Zähler mit der Nummer 0815", "130,5 →", f"kleiner als der vorige (135 am 31.12.{last - 1})",
            "2 Stände übernehmen", "Abgelehnt"))
        fields = dict(re.findall(r'name="(s_[^"]+)" value="([^"]*)"', preview.text))
        assert fields == {f"s_{main}_{last}-06-30": "1200", f"s_{kitchen}_{last - 1}-12-31": "135"}
        assert await stored(engine, f"{last}-06-30") == {}
        done = await client.form("/zaehler/import", {"house": str(house_id), **fields})
        assert done.status_code == 303 and done.headers["location"] == f"/zaehler?haus={house_id}"
        assert "2 Stände übernommen, 1 davon geändert." in (await client.get(done.headers["location"])).text
        assert await stored(engine, f"{last}-06-30") == {main: D(1200)}
        assert await stored(engine, f"{last - 1}-12-31") == {main: D(1100), kitchen: D(135)}
        async with engine.connect() as conn:
            assert [tuple(row) for row in await conn.execute(text(
                "SELECT meter_id, created_by FROM meter_readings WHERE note = 'Import' ORDER BY read_on DESC"))] == [
                (main, user_id), (kitchen, None)]  # die geänderte Ablesung behält, wer sie erfasst hat
        # noch einmal abgeschickt, leer, verfälscht, ohne Datei, keine Tabelle
        again = await client.form("/zaehler/import", {"house": str(house_id), **fields})
        assert again.status_code == 303 and again.headers["location"] == f"/zaehler/import?haus={house_id}"
        assert "Kein Stand übernommen" in (await client.get(again.headers["location"])).text
        for data in ({}, {f"s_{main}_{last}-06-30": "viel"}, {"s_999_2020-12-31": "1"}, {f"s_{main}_{last}-02-30": "1"}):
            failed = await client.form("/zaehler/import", {"house": str(house_id), **data})
            assert failed.status_code == 303 and failed.headers["location"] == f"/zaehler/import?haus={house_id}", data
        assert (await client.form("/zaehler/import", {"house": "999", **fields})).status_code == 404
        missing = await client.post("/zaehler/import/vorschau", data={"csrf_token": client.csrf, "house": str(house_id)})
        assert missing.status_code == 422 and "Bitte eine Datei wählen." in missing.text
        wrong = await upload(client, house_id, "a;b;c\n1;2;3\n")
        assert wrong.status_code == 422 and "keine Tabelle mit Stichtagen" in wrong.text
        assert (await upload(client, 999, sample.content)).status_code == 404
        assert (await upload(client, "", sample.content)).status_code == 422
        assert (await client.post("/zaehler/import/vorschau", data={"house": str(house_id)},
                                  files={"file": ("a.csv", sample.content, "text/csv")})).status_code == 403
        assert (await stored(engine))[main] == 4
        # mehr Stände, als ein Formular sonst Felder liest
        first = date(last - 9, 1, 1)
        many = await upload(client, house_id, "Datum;H-1\n" + "".join(
            f"{first + timedelta(days=n):%d.%m.%Y};{n // 10},{n % 10}\n" for n in range(1100)))
        fields = dict(re.findall(r'name="(s_[^"]+)" value="([^"]*)"', many.text))
        assert many.status_code == 200 and "1.100 neu" in many.text and len(fields) == 1100
        done = await client.form("/zaehler/import", {"house": str(house_id), **fields})
        assert done.status_code == 303 and "1.100 Stände übernommen." in (await client.get(done.headers["location"])).text
        assert (await stored(engine))[main] == 1104 and await stored(engine, f"{last - 9}-01-12") == {main: D("1.1")}
