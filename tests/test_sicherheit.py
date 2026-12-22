"""Sicherheit (0.11.1): Eingaben, die als Skript oder Formel enden könnten, Grenzen für Anmeldung, Uploads und den
Indexer, Speicherorte, Kopfzeilen und die Stellen, an denen ein Modul Angaben eines anderen zeigte."""

import inspect
import re
from datetime import date, timedelta

import openpyxl
import pytest
from sqlalchemy import text

from app import access, docs, hints, importer, ledger, shares
from app.access import Scope
from app.web import common
from indexer import extract, service
from shared import smb
from shared.secretbox import SecretBox
from tests.conftest import KEY, add_user, make_client, make_settings
from tests.test_ausbau import flash, house_with_units, lease, statement
from tests.test_haeuser_rechte import OWN, by_module, limit

pytestmark = pytest.mark.anyio

SCRIPT = "'+alert(1)+'"


async def test_zaehlerart_der_abrechnung_nur_aus_der_liste(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 1
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01")
        await statement(client, year)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM nk_positions"))
            waste = (await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, name, dist_key, amount, allocable, sort, unit) "
                "VALUES (1, 'Abwasser', 'verbrauch', 400, true, 1, 'm³') RETURNING id"))).scalar_one()

        async def kind() -> str:
            async with engine.connect() as conn:
                return (await conn.execute(text("SELECT meter_kind FROM nk_positions WHERE id = :p"),
                                           {"p": waste})).scalar_one()

        assert (await client.form("/nebenkosten/1/werte", {f"mk_{waste}": "wasser_kalt"})).status_code == 303
        assert await kind() == "wasser_kalt"
        # etwas anderes als eine bekannte Art wird nicht gespeichert
        assert (await client.form("/nebenkosten/1/werte", {f"mk_{waste}": SCRIPT})).status_code == 303
        assert await kind() == ""
        # und stünde es doch in der Datenbank (ältere Stände), kommt es nicht als Skript in die Seite
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE nk_positions SET meter_kind = :k WHERE id = :p"), {"k": SCRIPT, "p": waste})
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert f'name="mk_{waste}"' in page and "alert(1)" not in page
        assert 'x-data="icNkMeter" data-kind="" data-scale=""' in page


def test_csv_zellen_die_wie_eine_formel_beginnen():
    for cell in ("=1+1", "+49 30 1234", "-1+cmd|' /C calc'!A0", "@SUM(A1)", "\t=1", "\r=1"):
        assert common.csv_text(cell) == "'" + cell
    # Zahlen mit Vorzeichen, gewöhnlicher Text und andere Typen bleiben
    for cell in ("-12,50", "+3", "-1.234,56", "−12,50", "Miete Januar", "", 5, None):
        assert common.csv_text(cell) == cell
    body = common.csv_response("x.csv", ["A", "B", "C", "D"], [["=HYPERLINK(\"x\")", "-5,00", None, 3]]).body
    assert body.decode("utf-8-sig").splitlines()[1] == "\"'=HYPERLINK(\"\"x\"\")\";-5,00;;3"
    # beim Einlesen fällt das Hochkomma wieder weg: Export und Import gehen auf
    assert importer.clean("'=SUMME(A1)") == "=SUMME(A1)" and importer.clean("'+ Nachzahlung") == "+ Nachzahlung"
    assert importer.clean("'s Haus") == "'s Haus"


async def test_anmeldung_merkt_sich_keine_langen_namen(engine, tmp_path):
    await add_user(engine, "verwalterin", "verwalter")
    async with make_client(engine, tmp_path) as client:
        token = re.search(r'name="login_token" value="([^"]+)"', (await client.get("/anmelden")).text).group(1)
        endless = "x" * 50_000
        response = await client.post("/anmelden", data={"username": endless, "password": "falsch", "login_token": token})
        assert response.status_code == 401 and endless not in response.text
        throttle = client._transport.app.state.throttle
        assert throttle._failures and max(len(name) for name, _ in throttle._failures) <= 64
        # ein Kennwort, das es so lang nicht geben kann, wird gar nicht erst geprüft
        response = await client.post("/anmelden", data={"username": "verwalterin", "password": "x" * 100_000,
                                                        "login_token": token})
        assert response.status_code == 401
        assert (await client.login("verwalterin")).status_code == 303


async def test_grosse_uploads_erst_ab_verwalter(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    await add_user(engine, "verwaltung", "verwalter")
    upload = {"files": ("gross.txt", b"x" * (2 << 20), "text/plain")}
    async with make_client(engine, tmp_path, request_max_mb=1, upload_max_mb=3) as client:
        await client.login("lesen")
        refused = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf}, files=upload)
        assert refused.status_code == 413
    async with make_client(engine, tmp_path, request_max_mb=1, upload_max_mb=3) as client:
        await client.login("verwaltung")
        taken = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf}, files=upload)
        assert taken.status_code == 303 and flash(taken)[0] == "ok"


def test_text_der_ganzen_datei_ist_begrenzt(tmp_path, monkeypatch):
    monkeypatch.setattr(extract, "TOTAL_CHARS", 1000)
    monkeypatch.setattr(extract, "MAX_PAGES", 50)
    assert extract.bounded(["a" * 600, "b" * 600, "c" * 600, "d"]) == ["a" * 600, "b" * 600, "", ""]
    assert len(extract.bounded(["x"] * 80)) == 50
    book = openpyxl.Workbook()
    for index in range(200):
        book.create_sheet(f"Blatt {index}").append(["Text " * 40])
    book.save(tmp_path / "viele.xlsx")
    result = extract.extract(str(tmp_path / "viele.xlsx"), "xlsx", "", False, "deu", 0)
    assert 1 <= len(result["pages"]) <= 10
    # das Ergebnis des Leseprozesses geht durch dieselbe Grenze
    assert extract.main([str(tmp_path / "viele.xlsx"), "xlsx", str(tmp_path / "ergebnis.json"), "", "0", "deu", "0"]) == 0
    assert (tmp_path / "ergebnis.json").stat().st_size < 5000


async def test_indexer_liest_und_gibt_nach_drei_abbruechen_auf(engine, tmp_path):
    settings = make_settings(tmp_path)
    async with engine.begin() as conn:
        fine = await docs.store(conn, settings.upload_dir, scope=access.ALL, name="Notiz.txt",
                                data="Zählerstand Küche 1234".encode(), house_id=None, unit_id=None, category=None)
        stuck = await docs.store(conn, settings.upload_dir, scope=access.ALL, name="Bombe.txt", data=b"x",
                                 house_id=None, unit_id=None, category=None)
        await conn.execute(text("UPDATE documents SET tries = :n WHERE id = :id"), {"n": service.MAX_TRIES, "id": stuck})
    assert await service.process_pending(engine, SecretBox(KEY), settings)
    async with engine.connect() as conn:
        rows = {row.id: row for row in await conn.execute(text("SELECT id, state, tries, error FROM documents"))}
        body = (await conn.execute(text("SELECT body FROM document_pages WHERE document_id = :id"),
                                   {"id": fine})).scalar_one()
    assert rows[fine].state == "ok" and rows[fine].tries == 0 and "Zählerstand" in body
    assert rows[stuck].state == "error" and "abgebrochen" in rows[stuck].error
    # der Versuch zählt schon vor dem Lesen: Endet der Dienst mittendrin, steht er trotzdem da
    source = inspect.getsource(service.process_pending)
    assert source.index("tries = tries + 1") < source.index("await index_document(")


def test_leseprozess_endet_mit_der_frist_und_erbt_keine_zugangsdaten(tmp_path, monkeypatch):
    (tmp_path / "datei.txt").write_text("Hallo", encoding="utf-8")
    result, thumb = service.run_extract(tmp_path / "datei.txt", "txt", tmp_path, False, make_settings(parse_timeout_s=0))
    assert result == {"error": "Lesen abgebrochen nach 0 Sekunden"} and thumb is None
    seen = {}

    class Finished:
        pid = 0

        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setenv("DATABASE_URL", "postgresql://geheim")
    monkeypatch.setenv("SETTINGS_KEY", "geheim")
    monkeypatch.setenv("POSTGRES_PASSWORD", "geheim")
    monkeypatch.setattr(service.subprocess, "Popen", Finished)
    service.run_extract(tmp_path / "datei.txt", "txt", tmp_path, False, make_settings())
    assert seen["start_new_session"] and "PATH" in seen["env"]
    assert not {"DATABASE_URL", "SETTINGS_KEY", "POSTGRES_PASSWORD"} & set(seen["env"])


async def test_gespeichertes_kennwort_gilt_nur_fuer_seinen_server(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    values = {"name": "Verwaltung", "host": "server", "share": "immobilien", "username": "dienst"}
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        assert flash(await client.form("/speicherorte", {**values, "password": "geheim-123"}))[0] == "ok"
        elsewhere = {**values, "host": "fremd.example"}
        # weder die Prüfung noch das Speichern schicken das gespeicherte Kennwort an einen anderen Server
        answer = (await client.form("/speicherorte/test", {**elsewhere, "id": "1"})).json()
        assert answer == {"ok": False, "message": shares.NEW_HOST, "folders": []}
        assert flash(await client.form("/speicherorte/1", elsewhere)) == ("error", shares.NEW_HOST)
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT host FROM shares"))).scalar_one() == "server"
        # derselbe Server (Groß- und Kleinschreibung zählt nicht): das Kennwort bleibt; mit neuem Kennwort geht jeder
        assert flash(await client.form("/speicherorte/1", {**values, "host": "SERVER", "name": "Büro"}))[0] == "ok"
        assert flash(await client.form("/speicherorte/1", {**elsewhere, "password": "anders-456"}))[0] == "ok"
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT host FROM shares"))).scalar_one() == "fremd.example"


def test_smb_wartet_nicht_ohne_ende_und_verschluesselt_auf_wunsch(monkeypatch):
    from smbprotocol.connection import Connection

    smb._client()
    assert Connection.receive.ic_deadline
    # die Vorgabe hängt an der Aufrufform der Bibliothek: Ändert sie sich, fällt es hier auf
    assert list(inspect.signature(Connection.receive.__wrapped__).parameters) == [
        "self", "request", "wait", "timeout", "resolve_symlinks"]
    target = smb.SmbTarget("server", "freigabe", username="dienst", password="geheim")
    assert "encrypt" not in target._auth()
    monkeypatch.setattr(smb, "REQUIRE_ENCRYPTION", True)
    assert target._auth()["encrypt"] is True
    assert smb.describe(Exception("Connection timeout of 60 seconds exceeded while waiting for a message id 7 "
                                  "response from the server")) == "Der Server antwortet nicht."


async def test_seiten_und_umleitung_werden_nicht_zwischengespeichert(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        assert (await client.get("/anmelden")).headers["cache-control"] == "no-store"
        await client.login("verwaltung")
        assert (await client.get("/")).headers["cache-control"] == "no-store"
        assert (await client.get("/gibt-es-nicht")).headers["cache-control"] == "no-store"
        assert (await client.get("/static/js/app.js")).headers.get("cache-control") != "no-store"
    async with make_client(engine, tmp_path, https=True) as client:
        moved = await client.get("/", headers={"x-forwarded-proto": "http", "x-forwarded-host": "fremd.example"})
        assert moved.status_code == 308 and moved.headers["cache-control"] == "no-store"


async def test_ordneransicht_nennt_den_betrag_nur_mit_buchungen(engine, tmp_path):
    found = await by_module(engine, tmp_path)
    booked = found["links"]["bookings", "document_id"]
    mine = Scope(frozenset({OWN}))
    async with engine.connect() as conn:
        root, folder = docs.location(await docs.get(conn, booked, scope=access.ALL))

        async def amount(**more):
            rows, _ = await docs.folder_files(conn, root, folder, scope=mine, limit=500, **more)
            return next(row.booking_amount for row in rows if row.id == booked)

        assert await amount() is not None and await amount(bookings=mine) is not None
        assert await amount(bookings=access.NONE) is None


async def test_teile_einer_buchung_nur_aus_den_eigenen_haeusern(engine, tmp_path):
    found = await by_module(engine, tmp_path)
    own, other = found["own"]["booking"], found["foreign"]["booking"]
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE bookings SET split_of = :head WHERE id = :id"), {"head": own, "id": other})
        row = await ledger.booking(conn, own, scope=access.ALL)
        assert [part.id for part in await ledger.parts(conn, row, scope=access.ALL)] == [other]
        assert await ledger.parts(conn, row, scope=Scope(frozenset({OWN}))) == []


async def test_hinweis_zur_kaution_nennt_die_verrechnung_nur_mit_buchungen(engine, tmp_path):
    found = await by_module(engine, tmp_path)
    today = date.today()
    async with engine.begin() as conn:
        await conn.execute(text(
            "UPDATE leases SET end_on = :end, deposit = 1500, deposit_returned_on = NULL, start_unknown = false "
            "WHERE id = :l"), {"end": today - timedelta(days=40), "l": found["own"]["lease"]})
        changed = await conn.execute(text(
            "UPDATE bookings SET rent_deposit = 200 WHERE id = (SELECT min(id) FROM bookings WHERE category = 'miete' "
            "AND lease_id = :l)"), {"l": found["own"]["lease"]})
        assert changed.rowcount == 1
        mine = Scope(frozenset({OWN}))

        async def deposit(**rights) -> str:
            listed = await hints.items(conn, today, scope=mine, of=lambda module, write=False: rights.get(module, mine))
            return next(hint.text for hint in listed if hint.title.startswith("Kaution noch nicht abgerechnet"))

        assert "mit Miete verrechnet" in await deposit()
        assert "mit Miete verrechnet" not in await deposit(buchungen=access.NONE)


async def test_forderung_fuellt_den_schuldner_nicht_aus_einem_unsichtbaren_vertrag(engine, tmp_path):
    found = await by_module(engine, tmp_path)
    claim = found["own"]["claim"]
    await limit(engine, "teil", (OWN,), {"buchungen": True})
    async with engine.connect() as conn:
        before = (await conn.execute(text("SELECT lease_id, debtor FROM claims WHERE id = :c"), {"c": claim})).one()
    assert before.lease_id is not None
    fields = {"id": str(claim), "target": f"h:{OWN}", "kind": "schaden", "label": "Kratzer im Parkett", "amount": "120"}
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        # dieselbe Nummer wie an der Forderung und kein Schuldner: Der Name käme sonst aus dem Vertrag. Das Formular
        # zeigt den Schuldner ohne das Modul Objekt nicht (0.14.1); ohne Eingabe bleibt er deshalb, wie er ist.
        page = (await client.get(f"/buchungen/offen?forderung={claim}")).text
        assert 'name="debtor" value=""' in page and f'value="{before.debtor}"' not in page
        for extra in ({"lease_id": str(before.lease_id)}, {}):
            answer = await client.form("/buchungen/offen", {**fields, **extra, "debtor": ""})
            assert flash(answer)[0] == "ok", extra
    async with engine.connect() as conn:
        after = (await conn.execute(text("SELECT lease_id, debtor FROM claims WHERE id = :c"), {"c": claim})).one()
    assert after == before
