"""Mieter-Bereich (/mein): Ein Mieter sieht seine Wohnung, seine Abrechnungen ohne die Belege, die Zähler seiner
Wohnung und seine eigenen, schreibt der Verwaltung und liest ihre Mitteilungen – und sonst nichts. Die Verwaltung
legt die Zugänge an, antwortet und veröffentlicht Mitteilungen; die eigenen Zähler der Mieter sieht sie nie."""

import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app import access, docs, fmt, hints, meters, nk, portal
from app.auth.service import TENANT, create_user
from app.bodylimit import ANON_BYTES
from tests.conftest import PASSWORD, add_user, make_client, make_settings
from tests.test_haeuser_rechte import _role, api_routes, limit
from tests.test_seiten import PAGES
from tools import beispieldaten

pytestmark = pytest.mark.anyio

NEW_PASSWORD = "Noch-geheimer-2027"
NOWHERE = 987654
TABLES = ("tenant_threads", "tenant_messages", "tenant_meters", "tenant_meter_readings", "meter_readings",
          "notice_reads", "user_leases")


async def tenant(engine, username: str, *lease_ids: int, must_change: bool = False) -> int:
    """Ein Zugang für diese Mietverhältnisse, wie ihn die Verwaltung anlegt (hier ohne erste Anmeldung)."""
    async with engine.begin() as conn:
        user_id = await create_user(conn, username=username, display_name=username.title(), email=None, role=TENANT,
                                    password=PASSWORD, must_change_password=must_change, settings=make_settings())
        await conn.execute(text("UPDATE users SET all_houses = false WHERE id = :u"), {"u": user_id})
        for lease_id in lease_ids:
            await conn.execute(text("INSERT INTO user_leases (user_id, lease_id) VALUES (:u, :l)"),
                               {"u": user_id, "l": lease_id})
    return user_id


async def prepared(engine) -> dict:
    """Beispieldaten und eine Administratorin. one und two: laufende Mietverhältnisse in zwei Häusern, je mit einem
    Wasserzähler in der Wohnung (Stand 100 vor 200 Tagen, 150 vor 20 Tagen)."""
    await add_user(engine, "chefin", "admin")
    today = date.today()
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, today)
        rows = (await conn.execute(text(
            "SELECT DISTINCT ON (u.house_id) l.id, l.unit_id, u.house_id, l.tenant, l.start_on, u.label AS unit_label, "
            "h.name AS house_name FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
            "WHERE NOT l.start_unknown AND l.start_on < :before AND l.end_on IS NULL ORDER BY u.house_id, l.id"),
            {"before": today - timedelta(days=400)})).all()
        assert len(rows) >= 2
        counters = {}
        for row in rows[:2]:
            counters[row.id] = (await conn.execute(text(
                "INSERT INTO meters (house_id, unit_id, kind, label, number, unit) VALUES (:h, :u, 'wasser_kalt', "
                "'Wasseruhr Bad', 'W-815', 'm³') RETURNING id"), {"h": row.house_id, "u": row.unit_id})).scalar_one()
            await conn.execute(text(
                "INSERT INTO meter_readings (meter_id, read_on, value) VALUES (:m, :a, 100), (:m, :b, 150)"),
                {"m": counters[row.id], "a": today - timedelta(days=200), "b": today - timedelta(days=20)})
    return {"one": rows[0], "two": rows[1], "meters": counters, "today": today}


async def finalized(conn, lease, today: date, *, computed: bool = False) -> tuple[int, int]:
    """Eine abgeschlossene Abrechnung des Hauses mit einem Ergebnis für das Mietverhältnis: (Abrechnung, Ergebnis).
    computed: Das Ergebnis ist das gerechnete, sonst steht ein fester Betrag da."""
    statement = (await conn.execute(text("SELECT min(id) FROM nk_statements WHERE house_id = :h"),
                                    {"h": lease.house_id})).scalar_one()
    if statement is None:
        statement = await nk.create(conn, scope=access.ALL, house_id=lease.house_id, start=date(today.year - 1, 1, 1),
                                    end=date(today.year - 1, 12, 31), user_id=None)
    values = {"s": statement, "u": lease.unit_id, "l": lease.id, "t": lease.tenant, "days": 365,
              "costs": Decimal("1234.56"), "advances": Decimal("1200.00")}
    if computed:
        result = await nk.compute(conn, await nk.statement(conn, statement))
        share = next(item for item in result.tenants if item.lease_id == lease.id)
        values.update(days=share.days, costs=share.costs, advances=share.advances)
    await conn.execute(text("UPDATE nk_statements SET status = 'abgeschlossen', finalized_at = now(), issued_on = :d "
                            "WHERE id = :s"), {"d": today - timedelta(days=30), "s": statement})
    result_id = (await conn.execute(text(
        "INSERT INTO nk_results (statement_id, unit_id, lease_id, tenant, days, costs, advances, balance, advance_new) "
        "VALUES (:s, :u, :l, :t, :days, :costs, :advances, :advances - :costs, 105) RETURNING id"), values)).scalar_one()
    return statement, result_id


async def checksum(engine) -> dict[str, str]:
    async with engine.connect() as conn:
        return {table: (await conn.execute(text(
            f"SELECT count(*) || ':' || md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {table} t"
        ))).scalar_one() for table in TABLES}


async def scalar(engine, query: str, **params):
    async with engine.connect() as conn:
        return (await conn.execute(text(query), params)).scalar_one()


def tenant_routes() -> list:
    return [route for route in api_routes()
            if route.path == access.TENANT_AREA or route.path.startswith(access.TENANT_AREA + "/")]


# --- Struktur --------------------------------------------------------------------------------------------------------

def test_jede_route_des_mieterbereichs_haengt_an_need_tenant():
    inside = tenant_routes()
    assert len(inside) >= 20
    for route in api_routes():
        assert (_role(route) == TENANT) == (route in inside), route.path
    for route in inside:
        names = set(route.param_convertors)
        assert names <= set(portal.PATHS), route.path
        # eine Ablesung ist nur zusammen mit ihrem Zähler gebunden
        assert "reading_id" not in names or names & {"meter_id", "own_id"}, route.path
    assert TENANT not in access.MODULES and TENANT not in ("leser", "verwalter", "admin")


# --- Zugriff ---------------------------------------------------------------------------------------------------------

async def test_mieter_sieht_seinen_bereich_und_sonst_nichts(engine, tmp_path):
    found = await prepared(engine)
    one = found["one"]
    await tenant(engine, "mieter.eins", one.id)
    async with engine.connect() as conn:
        others = set((await conn.execute(text("SELECT tenant FROM leases WHERE id <> :l AND tenant <> :t"),
                                         {"l": one.id, "t": one.tenant})).scalars())
    assert len(others) > 5
    async with make_client(engine, tmp_path) as client:
        login = await client.login("mieter.eins")
        assert login.status_code == 303 and login.headers["location"] == "/mein"
        for page in ("/mein", "/mein/vertrag", "/mein/abrechnungen", "/mein/zaehler", "/mein/nachrichten",
                     "/mein/mitteilungen", "/konto"):
            response = await client.get(page)
            assert response.status_code == 200, page
            assert not [name for name in others if name in response.text], page
            # nichts führt in die Verwaltung
            assert not re.search(r'href="/(haeuser|wohnungen|dokumente|buchungen|nebenkosten|zaehler|fristen|'
                                 r'instandhaltung|statistiken|einstellungen|mieterbereich|speicherorte)', response.text), page
        home = (await client.get("/mein")).text
        assert one.house_name in home and one.unit_label in home
        assert (await client.get("/mein/gibt-es-nicht")).status_code == 404
        # jede Route der Verwaltung: zurück in den eigenen Bereich oder abgelehnt, nie eine Antwort mit Inhalt
        closed = 0
        for route in api_routes():
            if _role(route) in (None, TENANT):
                continue
            target = route.path.format(**dict.fromkeys(route.param_convertors, 1))
            if "GET" in route.methods:
                response = await client.get(target)
                assert response.status_code in (303, 403, 404), (target, response.status_code)
                assert response.status_code != 303 or response.headers["location"] == "/mein", target
            else:
                response = await client.form(target, {})
                assert response.status_code in (403, 404), (target, response.status_code)
            closed += 1
        assert closed > 100
        assert (await client.get("/")).headers["location"] == "/mein"
        assert (await client.get("/dokumente/1/datei")).status_code != 200
    async with make_client(engine, tmp_path) as client:  # die Verwaltung hat im Bereich der Mieter nichts verloren
        await client.login("chefin")
        for route in tenant_routes():
            target = route.path.format(**dict.fromkeys(route.param_convertors, 1))
            response = await client.get(target) if "GET" in route.methods else await client.form(target, {})
            assert response.status_code == 403, (target, response.status_code)
    async with make_client(engine, tmp_path) as client:  # ohne Anmeldung
        response = await client.get("/mein")
        assert response.status_code == 303 and response.headers["location"].startswith("/anmelden")


async def test_nummern_anderer_mieter_geben_404(engine, tmp_path):
    found = await prepared(engine)
    today, ids = found["today"], {}
    await tenant(engine, "mieter.eins", found["one"].id)
    await tenant(engine, "mieter.zwei", found["two"].id)
    async with engine.begin() as conn:
        for key in ("one", "two"):
            lease = found[key]
            thread = await portal.start_thread(conn, lease.id, subject=f"Anliegen {key}", topic="allgemein",
                                               body=f"Vertraulich {key}", user=None, from_tenant=True)
            own = await portal.save_own_meter(conn, lease.id, None, kind="strom", label=f"Strom {key}", number="",
                                              unit="")
            await portal.add_own_reading(conn, lease.id, own, today - timedelta(days=3), Decimal(500), "", today)
            statement, result = await finalized(conn, lease, today)
            meter = found["meters"][lease.id]
            ids[key] = {
                "thread": thread, "own": own, "result": result, "statement": statement, "meter": meter,
                "own_reading": (await conn.execute(text("SELECT id FROM tenant_meter_readings WHERE meter_id = :m"),
                                                   {"m": own})).scalar_one(),
                "reading": (await conn.execute(text("SELECT max(id) FROM meter_readings WHERE meter_id = :m"),
                                               {"m": meter})).scalar_one()}
    mine, other = ids["one"], ids["two"]
    before = await checksum(engine)
    reading = {"read_on": today.isoformat(), "value": "999"}
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        for number in (other, dict.fromkeys(other, NOWHERE)):
            for page in (f"/mein/nachrichten/{number['thread']}", f"/mein/zaehler/{number['meter']}",
                         f"/mein/zaehler/eigene/{number['own']}", f"/mein/abrechnungen/{number['result']}"):
                assert (await client.get(page)).status_code == 404, page
            for target, data in (
                    (f"/mein/nachrichten/{number['thread']}", {"body": "Eindringling"}),
                    (f"/mein/zaehler/{number['meter']}/ablesung", reading),
                    (f"/mein/zaehler/{number['meter']}/ablesung/{number['reading']}/loeschen", {}),
                    (f"/mein/zaehler/eigene/{number['own']}", {"kind": "gas", "label": "Eindringling"}),
                    (f"/mein/zaehler/eigene/{number['own']}/ablesung", reading),
                    (f"/mein/zaehler/eigene/{number['own']}/ablesung/{number['own_reading']}/loeschen", {}),
                    (f"/mein/zaehler/eigene/{number['own']}/loeschen", {})):
                assert (await client.form(target, data)).status_code == 404, target
        # die Ablesung eines anderen unter dem eigenen Zähler: Die Antwort verrät nichts, gelöscht wird nichts
        for target in (f"/mein/zaehler/{mine['meter']}/ablesung/{other['reading']}/loeschen",
                       f"/mein/zaehler/eigene/{mine['own']}/ablesung/{other['own_reading']}/loeschen"):
            assert (await client.form(target, {})).status_code == 303, target
        assert (await client.get("/mein/zaehler/x")).status_code in (404, 422)
        assert await checksum(engine) == before
        pages = [(await client.get(page)).text for page in ("/mein", "/mein/nachrichten", "/mein/zaehler",
                                                             "/mein/abrechnungen")]
        assert not [page for page in pages if "Anliegen two" in page or "Strom two" in page or "Vertraulich two" in page]
        # Gegenprobe: die eigenen Nummern
        for page in (f"/mein/nachrichten/{mine['thread']}", f"/mein/zaehler/{mine['meter']}",
                     f"/mein/zaehler/eigene/{mine['own']}", f"/mein/abrechnungen/{mine['result']}"):
            assert (await client.get(page)).status_code == 200, page
        # ein Entwurf ist noch keine Abrechnung für den Mieter
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE nk_statements SET status = 'entwurf' WHERE id = :s"), {"s": mine["statement"]})
        assert (await client.get(f"/mein/abrechnungen/{mine['result']}")).status_code == 404
        assert f"/mein/abrechnungen/{mine['result']}" not in (await client.get("/mein/abrechnungen")).text


# --- Nebenkostenabrechnung --------------------------------------------------------------------------------------------

async def test_abrechnung_zeigt_das_ergebnis_aber_keine_belege(engine, tmp_path):
    found = await prepared(engine)
    one, today = found["one"], found["today"]
    await tenant(engine, "mieter.eins", one.id)
    upload_dir = make_settings(tmp_path).upload_dir
    async with engine.begin() as conn:
        statement, result = await finalized(conn, one, today, computed=True)
        stored = (await conn.execute(text("SELECT costs, advances, balance FROM nk_results WHERE id = :r"),
                                     {"r": result})).one()
        positions = list((await conn.execute(text(
            "SELECT name FROM nk_positions WHERE statement_id = :s AND allocable AND amount > 0"),
            {"s": statement})).scalars())
        letter = await docs.store(conn, upload_dir, scope=access.ALL, name="Schreiben Vertraulich.pdf",
                                  data=b"%PDF-1.4 kein echtes PDF", house_id=one.house_id, unit_id=one.unit_id,
                                  category="abrechnung")
        receipt = await docs.store(conn, upload_dir, scope=access.ALL, name="Rechnung Stadtwerke Vertraulich.pdf",
                                   data=b"%PDF-1.4 kein echtes PDF", house_id=one.house_id, unit_id=None,
                                   category="rechnung")
        await conn.execute(text("UPDATE nk_results SET document_id = :d WHERE id = :r"), {"d": letter, "r": result})
        await conn.execute(text("UPDATE nk_positions SET document_id = :d WHERE statement_id = :s"),
                           {"d": receipt, "s": statement})
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        listing = await client.get("/mein/abrechnungen")
        assert listing.status_code == 200 and f'href="/mein/abrechnungen/{result}"' in listing.text
        page = await client.get(f"/mein/abrechnungen/{result}")
        assert page.status_code == 200
        for amount in (stored.costs, stored.advances, abs(stored.balance)):
            assert fmt.number(amount, 2) in page.text, amount
        if stored.costs:  # gerechnet: die Anteile je Kostenart stehen da
            assert [name for name in positions if name in page.text]
        for content in (listing.text, page.text, (await client.get("/mein")).text):
            assert "Vertraulich" not in content and "/dokumente" not in content and "/nebenkosten" not in content
        for target in (f"/dokumente/{letter}/datei", f"/dokumente/{receipt}/datei", f"/dokumente/{letter}/vorschau.jpg",
                       f"/dokumente?d={receipt}", f"/nebenkosten/{statement}", f"/nebenkosten/{statement}/belege",
                       f"/nebenkosten/{statement}/pdf/{one.id}"):
            response = await client.get(target)
            assert response.status_code in (303, 403, 404) and b"%PDF" not in response.content, target
    async with make_client(engine, tmp_path) as client:  # Gegenprobe: Die Verwaltung öffnet die Datei
        await client.login("chefin")
        assert (await client.get(f"/dokumente/{receipt}/datei")).content.startswith(b"%PDF")


# --- Zähler ----------------------------------------------------------------------------------------------------------

async def test_mieter_meldet_zaehlerstaende(engine, tmp_path):
    found = await prepared(engine)
    one, today = found["one"], found["today"]
    meter = found["meters"][one.id]
    user_id = await tenant(engine, "mieter.eins", one.id)
    base = f"/mein/zaehler/{meter}"

    async def readings() -> list[tuple]:
        async with engine.connect() as conn:
            return [tuple(row) for row in await conn.execute(text(
                "SELECT read_on, value, by_tenant, created_by FROM meter_readings WHERE meter_id = :m ORDER BY read_on"),
                {"m": meter})]

    def day(back: int) -> str:
        return (today - timedelta(days=back)).isoformat()

    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        listing = (await client.get("/mein/zaehler")).text
        assert "Wasseruhr Bad" in listing and "W-815" in listing and "150" in listing
        sent = await client.form(f"{base}/ablesung", {"read_on": day(0), "value": "162,5", "note": "Im Bad abgelesen"})
        assert sent.status_code == 303 and sent.headers["location"] == base
        assert (await readings())[-1] == (today, Decimal("162.500"), True, user_id)
        # derselbe Tag noch einmal: die eigene Meldung wird ersetzt
        assert (await client.form(f"{base}/ablesung", {"read_on": day(0), "value": "163"})).status_code == 303
        assert len(await readings()) == 3 and (await readings())[-1][1] == Decimal(163)
        before = await readings()
        for data in ({"read_on": day(-1), "value": "170"},  # morgen
                     {"read_on": day(40), "value": "155"},  # zu weit zurück
                     {"read_on": day(1), "value": "140"},  # kleiner als der vorige Stand
                     {"read_on": day(1), "value": "165"},  # größer als der folgende
                     {"read_on": day(20), "value": "151"},  # an dem Tag hat die Verwaltung abgelesen
                     {"read_on": "", "value": "170"}, {"read_on": day(1), "value": ""},
                     {"read_on": day(1), "value": "viel"}, {"read_on": "irgendwann", "value": "160"}):
            response = await client.form(f"{base}/ablesung", data)
            assert response.status_code == 303, data
            assert await readings() == before, data
        detail = (await client.get(base)).text
        assert "Im Bad abgelesen" not in detail and "163" in detail  # die Notiz ging mit dem zweiten Stand verloren
        assert (await client.form(f"{base}/ablesung", {"read_on": day(2), "value": "158", "note": "Zwischenstand"})
                ).status_code == 303
        assert "Zwischenstand" in (await client.get(base)).text
    async with make_client(engine, tmp_path) as client:  # die Verwaltung sieht, wer gemeldet hat
        await client.login("chefin")
        page = (await client.get(f"/zaehler/{meter}")).text
        assert page.count(">Mieter</span>") == 2 and "Zwischenstand" in page
    async with engine.connect() as conn:
        by_day = {row.read_on: row.id for row in await conn.execute(text(
            "SELECT id, read_on FROM meter_readings WHERE meter_id = :m"), {"m": meter})}
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        # die Ablesung der Verwaltung bleibt, die eigene geht zurück
        await client.form(f"{base}/ablesung/{by_day[today - timedelta(days=20)]}/loeschen", {})
        assert len(await readings()) == 4
        await client.form(f"{base}/ablesung/{by_day[today - timedelta(days=2)]}/loeschen", {})
        assert len(await readings()) == 3
        # nach einer Woche gilt die Meldung
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE meter_readings SET created_at = now() - interval '8 days' WHERE id = :id"),
                               {"id": by_day[today]})
        await client.form(f"{base}/ablesung/{by_day[today]}/loeschen", {})
        assert len(await readings()) == 3
        # nach dem Auszug: ansehen ja, melden nein
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM meter_readings WHERE id = :id"), {"id": by_day[today]})
            await conn.execute(text("UPDATE leases SET end_on = :d WHERE id = :l"),
                               {"d": today - timedelta(days=1), "l": one.id})
        before = await readings()
        assert (await client.form(f"{base}/ablesung", {"read_on": day(0), "value": "170"})).status_code == 303
        assert await readings() == before
        assert (await client.get(base)).status_code == 200 and (await client.get("/mein")).status_code == 200


async def test_zaehlerwechsel_im_mieterbereich(engine, tmp_path):
    """Nach einem Wechsel stehen beide Zähler da: Der alte nimmt nichts mehr an, der neue beginnt seine eigene Reihe
    (auch mit kleinerem Stand). Das gilt mit Datum und für den Wechsel ohne Datum."""
    found = await prepared(engine)
    one, two, today = found["one"], found["two"], found["today"]
    old, old_two = found["meters"][one.id], found["meters"][two.id]
    await tenant(engine, "mieter.eins", one.id)
    await tenant(engine, "mieter.zwei", two.id)
    reading = {"read_on": today.isoformat(), "value": "175"}

    async def count(meter: int) -> int:
        return await scalar(engine, "SELECT count(*) FROM meter_readings WHERE meter_id = :m", m=meter)

    async with make_client(engine, tmp_path) as client:  # vor dem Wechsel: Ein kleinerer Stand kommt nicht an
        await client.login("mieter.eins")
        refused = await client.form(f"/mein/zaehler/{old}/ablesung", {"read_on": today.isoformat(), "value": "4"})
        assert refused.status_code == 303 and await count(old) == 2
        assert "Wurde der Zähler gewechselt" in (await client.get(f"/mein/zaehler/{old}")).text
    async with engine.begin() as conn:
        # mit Datum: vor zehn Tagen bei 160 ausgebaut, der neue beginnt bei 0
        new = await meters.replace(conn, old, on=today - timedelta(days=10), final=Decimal(160), number="W-900",
                                   initial=Decimal(0))
        # ohne Datum: Ausbaustand 170 und Einbaustand 3 stehen beim neuen Zähler
        new_two = await meters.replace(conn, old_two, final=Decimal(170), number="W-901", initial=Decimal(3))
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        listing = (await client.get("/mein/zaehler")).text
        assert "W-815" in listing and "W-900" in listing and listing.count(">ausgebaut</span>") == 1
        assert f'action="/mein/zaehler/{new}/ablesung"' in listing and f'action="/mein/zaehler/{old}/ablesung"' not in listing
        before = await count(old)
        for data in (reading, {"read_on": (today - timedelta(days=12)).isoformat(), "value": "155"}):
            assert (await client.form(f"/mein/zaehler/{old}/ablesung", data)).status_code == 303
        assert await count(old) == before == 3
        page = (await client.get(f"/mein/zaehler/{old}")).text
        assert "Ausbaustand" in page and 'id="ablesung"' not in page and ">60<" in page.replace(" ", "").replace("\n", "")
        assert (await client.form(f"/mein/zaehler/{new}/ablesung", {"read_on": today.isoformat(), "value": "4,5"})
                ).status_code == 303
        assert await count(new) == 2
        page = (await client.get(f"/mein/zaehler/{new}")).text
        assert "Einbaustand" in page and 'id="ablesung"' in page and "4,5" in page
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.zwei")
        listing = (await client.get("/mein/zaehler")).text
        assert listing.count(">ausgebaut</span>") == 1 and f'action="/mein/zaehler/{old_two}/ablesung"' not in listing
        assert (await client.form(f"/mein/zaehler/{old_two}/ablesung", reading)).status_code == 303
        assert await count(old_two) == 2
        page = (await client.get(f"/mein/zaehler/{old_two}")).text
        assert "Ausbaustand 170" in page and 'id="ablesung"' not in page
        assert (await client.form(f"/mein/zaehler/{new_two}/ablesung", {"read_on": today.isoformat(), "value": "10"})
                ).status_code == 303
        assert await count(new_two) == 1
        assert "Einbaustand 3" in (await client.get(f"/mein/zaehler/{new_two}")).text
        async with engine.connect() as conn:
            lease = (await portal.leases(conn, await scalar(engine, "SELECT id FROM users WHERE username = 'mieter.zwei'")))[0]
            by_id = {meter.id: meter for meter in await portal.unit_meters(conn, lease, 0, today)}
        # 100 -> 150 abgelesen, bis zum Ausbau bei 170; der neue von 3 auf 10
        assert by_id[old_two].used == Decimal(70) and by_id[new_two].used == Decimal(7)
        assert by_id[old_two].gone and not by_id[old_two].open and by_id[new_two].open
        # wer nach dem Wechsel einzieht, sieht den alten Zähler nicht mehr
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE leases SET start_on = :d WHERE id = :l"),
                               {"d": today - timedelta(days=5), "l": two.id})
        assert (await client.get(f"/mein/zaehler/{old_two}")).status_code == 404
        assert (await client.get(f"/mein/zaehler/{new_two}")).status_code == 200
        assert "W-815" not in (await client.get("/mein/zaehler")).text


async def test_eigene_zaehler_sieht_nur_der_mieter(engine, tmp_path):
    found = await prepared(engine)
    one, today = found["one"], found["today"]
    await tenant(engine, "mieter.eins", one.id)
    private = ("PRIV-4711", "Privatstrom", "Privatnotiz")
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        created = await client.form("/mein/zaehler/eigene", {"kind": "strom", "label": "Privatstrom Keller",
                                                             "number": "PRIV-4711"})
        assert created.status_code == 303
        own = created.headers["location"]
        assert re.fullmatch(r"/mein/zaehler/eigene/\d+", own)
        for back, value in ((30, "1000"), (0, "1250,5")):
            saved = await client.form(f"{own}/ablesung", {"read_on": (today - timedelta(days=back)).isoformat(),
                                                           "value": value, "note": "Privatnotiz vom Keller"})
            assert saved.status_code == 303
        page = (await client.get(own)).text
        assert "Privatstrom Keller" in page and "PRIV-4711" in page and "250,5" in page and "kWh" in page
        assert "Privatstrom Keller" in (await client.get("/mein/zaehler")).text
        assert "Privatstrom Keller" in (await client.get("/mein")).text
        assert (await client.form(own, {"kind": "strom", "label": "Privatstrom Flur", "number": "PRIV-4711"})
                ).status_code == 303
        assert (await client.form(own, {"kind": "atomkraft", "label": "Unsinn"})).status_code == 303
        assert await scalar(engine, "SELECT label FROM tenant_meters") == "Privatstrom Flur"
        # ein Stand in der Zukunft oder ohne Zahl kommt nicht an
        for data in ({"read_on": (today + timedelta(days=1)).isoformat(), "value": "1300"},
                     {"read_on": today.isoformat(), "value": "-5"}, {"read_on": "", "value": "1300"}):
            assert (await client.form(f"{own}/ablesung", data)).status_code == 303
        assert await scalar(engine, "SELECT count(*) FROM tenant_meter_readings") == 2
    async with make_client(engine, tmp_path) as client:  # die Verwaltung findet davon nichts, auch nicht im Protokoll
        await client.login("chefin")
        pages = [*PAGES, f"/wohnungen/{one.unit_id}", f"/wohnungen/{one.unit_id}?tab=vertrag", "/zaehler/export",
                 f"/zaehler?haus={one.house_id}", f"/zaehler/ablesung?haus={one.house_id}", "/mieterbereich?tab=zugaenge",
                 "/einstellungen/protokoll?q=mein", "/einstellungen/protokoll?q=PRIV", "/schnellzugriff?q=PRIV",
                 "/schnellzugriff?q=Privatstrom"]
        for page in pages:
            response = await client.get(page)
            assert response.status_code < 500, page
            assert not [word for word in private if word in response.text], page
    assert await scalar(engine, "SELECT count(*) FROM audit_log WHERE path LIKE '/mein/zaehler/eigene%'") >= 3
    assert await scalar(engine, "SELECT count(*) FROM audit_log t WHERE t::text ~* 'PRIV-4711|Privatstrom|Privatnotiz'") == 0
    assert await scalar(engine, "SELECT count(*) FROM meters WHERE label LIKE 'Privat%'") == 0
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.eins")
        first = await scalar(engine, "SELECT min(id) FROM tenant_meter_readings")
        assert (await client.form(f"{own}/ablesung/{first}/loeschen", {})).status_code == 303
        assert await scalar(engine, "SELECT count(*) FROM tenant_meter_readings") == 1
        assert (await client.form(f"{own}/loeschen", {})).status_code == 303
        assert await scalar(engine, "SELECT (SELECT count(*) FROM tenant_meters) + "
                                    "(SELECT count(*) FROM tenant_meter_readings)") == 0


# --- Nachrichten -----------------------------------------------------------------------------------------------------

async def test_nachrichten_zwischen_mieter_und_verwaltung(engine, tmp_path):
    found = await prepared(engine)
    one, today = found["one"], found["today"]
    await tenant(engine, "mieter.eins", one.id)
    await add_user(engine, "leserin", "leser")

    async def state(thread_id: int):
        async with engine.connect() as conn:
            return (await conn.execute(text(
                "SELECT closed_at IS NOT NULL AS closed, staff_seen_at, (SELECT count(*) FROM tenant_messages n "
                "WHERE n.thread_id = t.id) AS messages FROM tenant_threads t WHERE id = :t"), {"t": thread_id})).one()

    async def waiting() -> tuple[int, int]:
        """(neu für die Verwaltung, neu für den Mieter)"""
        async with engine.connect() as conn:
            lease = (await portal.leases(conn, await scalar(engine, "SELECT id FROM users WHERE username = 'mieter.eins'")))[0]
            return ((await hints.nav(conn, today, scope=access.ALL)).portal_new,
                    (await portal.tenant_counts(conn, lease, today)).t_messages)

    async with make_client(engine, tmp_path) as mieter, make_client(engine, tmp_path) as chefin:
        await mieter.login("mieter.eins")
        await chefin.login("chefin")
        sent = await mieter.form("/mein/nachrichten", {"subject": "Heizung bleibt kalt", "topic": "schaden",
                                                       "body": "Seit gestern.\nBitte um Rückruf."})
        assert sent.status_code == 303
        thread = int(sent.headers["location"].rsplit("/", 1)[1])
        assert await waiting() == (1, 0)
        inbox = (await chefin.get("/mieterbereich")).text
        assert "Heizung bleibt kalt" in inbox and one.tenant in inbox and ">neu</span>" in inbox
        # wer nur liest, sieht das Anliegen, antwortet nicht und nimmt es der Verwaltung nicht als gelesen ab
        async with make_client(engine, tmp_path) as leserin:
            await leserin.login("leserin")
            page = await leserin.get(f"/mieterbereich/nachrichten/{thread}")
            assert page.status_code == 200 and "Seit gestern." in page.text and 'id="antwort"' not in page.text
            assert (await leserin.form(f"/mieterbereich/nachrichten/{thread}", {"body": "Hallo"})).status_code == 403
            assert (await leserin.form(f"/mieterbereich/nachrichten/{thread}/status", {"closed": "1"})).status_code == 403
        assert await waiting() == (1, 0) and (await state(thread)).messages == 1
        page = await chefin.get(f"/mieterbereich/nachrichten/{thread}")
        assert page.status_code == 200 and "Seit gestern." in page.text and 'id="antwort"' in page.text
        assert await waiting() == (0, 0)
        answered = await chefin.form(f"/mieterbereich/nachrichten/{thread}", {"body": "Der Monteur kommt morgen.",
                                                                              "close": "1"})
        assert answered.status_code == 303 and (await state(thread)).closed
        assert await waiting() == (0, 1)
        assert "Heizung bleibt kalt" in (await chefin.get("/mieterbereich?stand=erledigt")).text
        # der Mieter liest die Antwort; seine nächste Nachricht öffnet das Anliegen wieder
        page = (await mieter.get(f"/mein/nachrichten/{thread}")).text
        assert "Der Monteur kommt morgen." in page and "Chefin" in page
        assert await waiting() == (0, 0)
        assert (await mieter.form(f"/mein/nachrichten/{thread}", {"body": "Danke!"})).status_code == 303
        assert not (await state(thread)).closed and await waiting() == (1, 0)
        assert (await chefin.form(f"/mieterbereich/nachrichten/{thread}/status", {"closed": "1"})).status_code == 303
        assert (await state(thread)).closed
        # die Verwaltung schreibt von sich aus
        started = await chefin.form("/mieterbereich/nachrichten", {
            "lease_id": one.id, "subject": "Ablesetermin", "topic": "zaehler", "body": "Am Dritten kommt der Ableser."})
        assert started.status_code == 303
        assert "Ablesetermin" in (await mieter.get("/mein/nachrichten")).text
        assert "Ablesetermin" in (await mieter.get("/mein")).text
        for data in ({"lease_id": "x", "subject": "Probe", "body": "Probe"}, {"lease_id": one.id, "subject": "", "body": "x"}):
            assert (await chefin.form("/mieterbereich/nachrichten", data)).status_code == 303
        assert (await chefin.form("/mieterbereich/nachrichten", {"lease_id": NOWHERE, "subject": "Probe", "body": "x"})
                ).status_code == 404
        # Grenzen: Länge und Menge
        count = await scalar(engine, "SELECT count(*) FROM tenant_messages")
        for target, data in (("/mein/nachrichten", {"subject": "x" * (portal.SUBJECT_MAX + 1), "body": "y"}),
                             ("/mein/nachrichten", {"subject": "Leer", "body": "   "}),
                             (f"/mein/nachrichten/{thread}", {"body": "z" * (portal.BODY_MAX + 1)}),
                             (f"/mein/nachrichten/{thread}", {"body": ""})):
            assert (await mieter.form(target, data)).status_code == 303
        assert await scalar(engine, "SELECT count(*) FROM tenant_messages") == count
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO tenant_messages (thread_id, from_tenant, body) SELECT :t, true, 'Flut' "
                "FROM generate_series(1, :n)"), {"t": thread, "n": portal.HOURLY})
        assert (await mieter.form(f"/mein/nachrichten/{thread}", {"body": "noch eine"})).status_code == 303
        assert (await mieter.form("/mein/nachrichten", {"subject": "Noch eins", "body": "noch eine"})).status_code == 303
        assert await scalar(engine, "SELECT count(*) FROM tenant_messages") == count + portal.HOURLY
        big = await mieter.form("/mein/nachrichten", {"subject": "Groß", "body": "x" * (ANON_BYTES + 10)})
        assert big.status_code == 413


# --- Mitteilungen ----------------------------------------------------------------------------------------------------

async def test_mitteilungen_erreichen_die_mieter_des_hauses(engine, tmp_path):
    found = await prepared(engine)
    one, two, today = found["one"], found["two"], found["today"]
    user_id = await tenant(engine, "mieter.eins", one.id)
    await add_user(engine, "teil", "verwalter")
    await limit(engine, "teil", (one.house_id,))
    url = "/mieterbereich/mitteilungen"

    async def unread() -> int:
        async with engine.connect() as conn:
            return (await portal.tenant_counts(conn, (await portal.leases(conn, user_id))[0], today)).t_notices

    async with make_client(engine, tmp_path) as chefin:
        await chefin.login("chefin")
        for data in ({"house_id": one.house_id, "title": "Wasser wird abgestellt", "body": "Montag von 8 bis 12 Uhr.",
                      "important": "1"},
                     {"house_id": "", "title": "Büro geschlossen"},
                     {"house_id": two.house_id, "title": "Treppenhaus wird gestrichen"},
                     {"house_id": one.house_id, "title": "Kommt erst noch",
                      "published_on": (today + timedelta(days=1)).isoformat()},
                     {"house_id": one.house_id, "title": "Schon vorbei", "published_on": (today - timedelta(days=10)).isoformat(),
                      "expires_on": (today - timedelta(days=1)).isoformat()}):
            assert (await chefin.form(url, data)).status_code == 303, data
        for data in ({"house_id": one.house_id, "title": ""}, {"house_id": "x", "title": "Unsinn"},
                     {"house_id": one.house_id, "title": "Verkehrt", "published_on": today.isoformat(),
                      "expires_on": (today - timedelta(days=1)).isoformat()}):
            assert (await chefin.form(url, data)).status_code == 303, data
        assert (await chefin.form(url, {"house_id": NOWHERE, "title": "Nirgends"})).status_code == 404
        assert await scalar(engine, "SELECT count(*) FROM notices") == 5
        async with engine.begin() as conn:  # vor dem Einzug erschienen: nicht für diesen Mieter
            await conn.execute(text("INSERT INTO notices (house_id, title, published_on) VALUES (:h, 'Vor dem Einzug', :d)"),
                               {"h": one.house_id, "d": one.start_on - timedelta(days=5)})
        water = await scalar(engine, "SELECT id FROM notices WHERE title = 'Wasser wird abgestellt'")
        everyone = await scalar(engine, "SELECT id FROM notices WHERE house_id IS NULL")
        elsewhere = await scalar(engine, "SELECT id FROM notices WHERE house_id = :h", h=two.house_id)
        async with make_client(engine, tmp_path) as mieter:
            await mieter.login("mieter.eins")
            assert await unread() == 2
            assert "Wasser wird abgestellt" in (await mieter.get("/mein")).text and await unread() == 2
            page = (await mieter.get("/mein/mitteilungen")).text
            assert "Wasser wird abgestellt" in page and "Montag von 8 bis 12 Uhr." in page and "Büro geschlossen" in page
            for hidden in ("Treppenhaus", "Kommt erst noch", "Schon vorbei", "Vor dem Einzug"):
                assert hidden not in page, hidden
            assert await unread() == 0
            assert await scalar(engine, "SELECT count(*) FROM notice_reads WHERE lease_id = :l", l=one.id) == 2
        listing = (await chefin.get("/mieterbereich?tab=mitteilungen")).text
        assert "Treppenhaus wird gestrichen" in listing and "1 von 1" in listing and "geplant" in listing
        form = (await chefin.get(f"/mieterbereich?tab=mitteilungen&mitteilung={water}")).text
        assert 'value="Wasser wird abgestellt"' in form and f'action="{url}/{water}"' in form
        changed = await chefin.form(f"{url}/{water}", {"house_id": one.house_id, "title": "Wasser am Dienstag abgestellt"})
        assert changed.status_code == 303
        assert await scalar(engine, "SELECT title || ':' || important FROM notices WHERE id = :n", n=water) == \
            "Wasser am Dienstag abgestellt:false"
    async with make_client(engine, tmp_path) as teil:  # wer nur ein Haus hat, schreibt nur dessen Mietern
        await teil.login("teil")
        listing = (await teil.get("/mieterbereich?tab=mitteilungen")).text
        assert "Wasser am Dienstag" in listing and "Treppenhaus" not in listing and "Büro geschlossen" not in listing
        for data in ({"house_id": "", "title": "An alle"}, {"house_id": two.house_id, "title": "Nebenan"}):
            assert (await teil.form(url, data)).status_code == 404, data
        for number in (everyone, elsewhere):
            assert (await teil.form(f"{url}/{number}", {"house_id": one.house_id, "title": "Meins"})).status_code == 404
            assert (await teil.form(f"{url}/{number}/loeschen", {})).status_code == 404
            assert (await teil.get(f"/mieterbereich?tab=mitteilungen&mitteilung={number}")).status_code == 404
        assert (await teil.form(f"{url}/{water}", {"house_id": "", "title": "Für alle"})).status_code == 404
        assert (await teil.form(url, {"house_id": one.house_id, "title": "Hof wird gekehrt"})).status_code == 303
        assert await scalar(engine, "SELECT count(*) FROM notices") == 7
        assert (await teil.form(f"{url}/{water}/loeschen", {})).status_code == 303
    assert await scalar(engine, "SELECT count(*) FROM notices WHERE id = :n", n=water) == 0
    assert await scalar(engine, "SELECT count(*) FROM notice_reads") == 1


# --- Zugänge ---------------------------------------------------------------------------------------------------------

async def test_verwaltung_legt_zugaenge_an_und_sperrt_sie(engine, tmp_path):
    found = await prepared(engine)
    one, two = found["one"], found["two"]
    await add_user(engine, "kollege", "verwalter")

    async def account():
        async with engine.connect() as conn:
            return (await conn.execute(text(
                "SELECT a.id, a.role, a.display_name, a.active, a.must_change_password, a.all_houses, "
                "(SELECT count(*) FROM user_leases x WHERE x.user_id = a.id) AS leases, "
                "(SELECT count(*) FROM sessions s WHERE s.user_id = a.id) AS sessions "
                "FROM users a WHERE a.username = 'mieter.eins'"))).one_or_none()

    async with make_client(engine, tmp_path) as chefin, make_client(engine, tmp_path) as mieter:
        await chefin.login("chefin")
        page = (await chefin.get(f"/mieterbereich?tab=zugaenge&haus={one.house_id}")).text
        assert one.tenant in page and "Zugang anlegen" in page and two.tenant not in page
        assert f"/mieterbereich?tab=zugaenge&haus={one.house_id}#v{one.id}" in (
            await chefin.get(f"/wohnungen/{one.unit_id}?tab=vertrag")).text
        target = f"/vertraege/{one.id}/zugang"
        for data in ({"username": "mieter.eins", "password": "kurz"}, {"username": "kollege", "password": PASSWORD},
                     {"username": "", "password": PASSWORD}, {"username": "mit leerzeichen", "password": PASSWORD}):
            assert (await chefin.form(target, data)).status_code == 303, data
        assert await account() is None and await scalar(engine, "SELECT count(*) FROM user_leases") == 0
        assert (await chefin.form(target, {"username": " Mieter.Eins ", "password": PASSWORD})).status_code == 303
        created = await account()
        assert (created.role, created.display_name, created.active, created.must_change_password, created.all_houses,
                created.leases) == (TENANT, one.tenant, True, True, False, 1)
        assert "mieter.eins" in (await chefin.get("/mieterbereich?tab=zugaenge")).text
        # derselbe Zugang für ein zweites Mietverhältnis; ein zweites Mal ändert nichts
        for _ in range(2):
            assert (await chefin.form(f"/vertraege/{two.id}/zugang", {"username": "mieter.eins"})).status_code == 303
        assert (await account()).leases == 2 and await scalar(engine, "SELECT count(*) FROM users WHERE role = 'mieter'") == 1
        # in den Einstellungen gibt es die Konten der Mieter nicht
        assert "mieter.eins" not in (await chefin.get("/einstellungen?tab=benutzer")).text
        for path in ("", "/haeuser", "/loeschen"):
            response = await chefin.form(f"/einstellungen/benutzer/{created.id}{path}", {
                "role": "admin", "display_name": "Befördert", "active": "1", "all_houses": "1"})
            assert response.status_code == 404, path
        assert (await account()).role == TENANT and (await account()).display_name == one.tenant
        # erste Anmeldung: erst ein eigenes Kennwort, dann der Bereich
        login = await mieter.login("mieter.eins")
        assert login.status_code == 303 and login.headers["location"] == "/konto"
        first = await mieter.get("/mein")
        assert first.status_code == 303 and first.headers["location"] == "/konto"
        konto = await mieter.get("/konto")
        assert konto.status_code == 200 and "Kennwort" in konto.text
        mieter.csrf = re.search(r'name="csrf-token" content="([^"]*)"', konto.text).group(1)
        changed = await mieter.form("/konto/kennwort", {"current": PASSWORD, "new": NEW_PASSWORD, "repeat": NEW_PASSWORD})
        assert changed.status_code == 303 and changed.headers["location"] == "/mein"
        home = (await mieter.get("/mein")).text
        assert not (await account()).must_change_password
        # zwei Mietverhältnisse: das laufende, jüngere zuerst; gewählt wird nur aus den eigenen
        current, other = (one, two) if one.house_name in home else (two, one)
        assert current.house_name in home and 'action="/mein/wohnung"' in home
        assert (await mieter.form("/mein/wohnung", {"lease": other.id})).status_code == 303
        assert other.house_name in (await mieter.get("/mein")).text
        assert (await mieter.form("/mein/wohnung", {"lease": NOWHERE})).status_code == 303
        assert other.house_name in (await mieter.get("/mein")).text
        # sperren meldet ab; ein neues Kennwort gilt wieder bis zur ersten Anmeldung
        admin_id = await scalar(engine, "SELECT id FROM users WHERE username = 'chefin'")
        assert (await chefin.form(f"{target}/{admin_id}", {"password": NEW_PASSWORD})).status_code == 404
        assert (await chefin.form(f"{target}/{admin_id}/loeschen", {})).status_code == 404
        assert (await chefin.form(f"{target}/{created.id}", {"active": "1", "password": "kurz"})).status_code == 303
        assert (await account()).sessions == 1
        assert (await chefin.form(f"{target}/{created.id}", {})).status_code == 303
        locked = await account()
        assert not locked.active and locked.sessions == 0
        gone = await mieter.get("/mein")
        assert gone.status_code == 303 and gone.headers["location"].startswith("/anmelden")
        assert (await chefin.form(f"{target}/{created.id}", {"active": "1", "password": PASSWORD})).status_code == 303
        assert (await account()).active and (await account()).must_change_password
        assert (await chefin.get("/")).status_code == 200  # das eigene Konto der Verwaltung blieb, wie es war
        # löschen: erst von einem Mietverhältnis lösen, mit dem letzten geht das Konto
        assert (await chefin.form(f"{target}/{created.id}/loeschen", {})).status_code == 303
        assert (await account()).leases == 1
        assert (await chefin.form(f"{target}/{created.id}/loeschen", {})).status_code == 404
        assert (await chefin.form(f"/vertraege/{two.id}/zugang/{created.id}/loeschen", {})).status_code == 303
        assert await account() is None
    actions = await scalar(engine, "SELECT string_agg(DISTINCT action, '|') FROM audit_log WHERE path LIKE '/vertraege/%/zugang%'")
    assert actions and NEW_PASSWORD not in await scalar(engine, "SELECT string_agg(t::text, '') FROM audit_log t")


async def test_zugang_ohne_mietverhaeltnis_und_beschraenkte_verwaltung(engine, tmp_path):
    found = await prepared(engine)
    one, two = found["one"], found["two"]
    await tenant(engine, "mieter.ohne")
    await add_user(engine, "teil", "verwalter")
    await limit(engine, "teil", (one.house_id,))
    async with make_client(engine, tmp_path) as client:
        await client.login("mieter.ohne")
        for page in ("/mein", "/mein/zaehler", "/mein/nachrichten"):
            assert (await client.get(page)).status_code == 403, page
        assert (await client.get("/konto")).status_code == 200
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        page = (await teil.get("/mieterbereich?tab=zugaenge")).text
        assert one.tenant in page and two.tenant not in page
        assert (await teil.form(f"/vertraege/{two.id}/zugang", {"username": "fremd", "password": PASSWORD})).status_code == 404
        assert (await teil.form(f"/vertraege/{one.id}/zugang", {"username": "eigen", "password": PASSWORD})).status_code == 303
        assert (await teil.get(f"/mieterbereich?tab=zugaenge&haus={two.house_id}")).status_code == 404
        assert (await teil.form("/mieterbereich/nachrichten", {"lease_id": two.id, "subject": "Probe", "body": "x"})
                ).status_code == 404
    assert await scalar(engine, "SELECT string_agg(username, ',') FROM users WHERE role = 'mieter' AND username <> 'mieter.ohne'") == "eigen"
