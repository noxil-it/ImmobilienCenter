"""Sicherheitsprüfung (0.14.1): Zugänge von Mietern aus fremden Häusern, Anmeldesperre je Adresse, Namen der Mieter
nur mit dem Modul Objekt, Lücken im Änderungsprotokoll, Namen von Dokumenten in Fehlerseiten, Grenzen für Datum und
Nummern, Dateien ohne Eintrag, Kopfzeilen und die Reihenfolge des Indexers."""

import re
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from app import access, audit, docs, fmt, portal
from app.auth.service import LoginThrottle
from app.main import create_app
from indexer import service
from shared import smb
from shared.secretbox import SecretBox
from tests import test_mieter
from tests.conftest import KEY, PASSWORD, Client, add_user, make_client, make_settings
from tests.test_ausbau import flash
from tests.test_haeuser_rechte import OWN, limit, prepared

pytestmark = pytest.mark.anyio


async def rows(engine, query: str, **params) -> list:
    async with engine.connect() as conn:
        return (await conn.execute(text(query), params)).all()


async def scalar(engine, query: str, **params):
    return (await rows(engine, query, **params))[0][0]


# --- Zugänge der Mieter ---------------------------------------------------------------------------------------------

async def test_zugang_eines_fremden_hauses_laesst_sich_nicht_uebernehmen(engine, tmp_path):
    found = await test_mieter.prepared(engine)
    one, two = found["one"], found["two"]
    victim = await test_mieter.tenant(engine, "mieter.zwei", two.id)
    await add_user(engine, "teil", "verwalter")
    await limit(engine, "teil", (one.house_id,))
    before = await scalar(engine, "SELECT password_hash FROM users WHERE id = :u", u=victim)
    async with make_client(engine, tmp_path) as teil, make_client(engine, tmp_path) as chefin:
        await teil.login("teil")
        # den Zugang aus dem fremden Haus an ein eigenes Mietverhältnis hängen: Das ging nur über den Benutzernamen
        answer = await teil.form(f"/vertraege/{one.id}/zugang", {"username": "mieter.zwei"})
        assert flash(answer) == ("error", "Diesen Benutzernamen gibt es schon.")
        assert await scalar(engine, "SELECT count(*) FROM user_leases WHERE user_id = :u", u=victim) == 1
        # wer alle Häuser hat, verbindet ihn weiter mit einem zweiten Mietverhältnis
        await chefin.login("chefin")
        assert flash(await chefin.form(f"/vertraege/{one.id}/zugang", {"username": "mieter.zwei"}))[0] == "ok"
        assert await scalar(engine, "SELECT count(*) FROM user_leases WHERE user_id = :u", u=victim) == 2
        # jetzt hängt er auch an einem eigenen Mietverhältnis: Kennwort und Sperre bleiben trotzdem zu
        for fields in ({"active": "1", "password": "Vom-Falschen-gesetzt-1"}, {}):
            answer = await teil.form(f"/vertraege/{one.id}/zugang/{victim}", fields)
            assert flash(answer) == ("error", portal.FOREIGN_ACCOUNT), fields
        assert await rows(engine, "SELECT password_hash, active FROM users WHERE id = :u", u=victim) == [(before, True)]
        # vom eigenen Mietverhältnis lösen darf er ihn; der Zugang zum fremden bleibt
        assert flash(await teil.form(f"/vertraege/{one.id}/zugang/{victim}/loeschen"))[0] == "ok"
        assert await rows(engine, "SELECT lease_id FROM user_leases WHERE user_id = :u", u=victim) == [(two.id,)]
        # im eigenen Haus bleibt alles beim Alten: anlegen, Kennwort setzen, sperren
        assert flash(await teil.form(f"/vertraege/{one.id}/zugang", {"username": "mieter.eins", "password": "Start-Kennwort-123"}))[0] == "ok"
        own = await scalar(engine, "SELECT id FROM users WHERE username = 'mieter.eins'")
        assert flash(await teil.form(f"/vertraege/{one.id}/zugang/{own}", {"password": "Neues-Kennwort-123"}))[0] == "ok"
        assert await scalar(engine, "SELECT active FROM users WHERE id = :u", u=own) is False


# --- Anmeldung ------------------------------------------------------------------------------------------------------

async def attempt(client, name: str, password: str) -> int:
    token = re.search(r'name="login_token" value="([^"]+)"', (await client.get("/anmelden")).text).group(1)
    return (await client.post("/anmelden", data={"username": name, "password": password, "login_token": token})).status_code


async def test_fehlversuche_von_fremder_adresse_sperren_das_konto_nicht(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    app = create_app(make_settings(tmp_path, https=False))
    app.state.engine = engine

    def client(address: str) -> Client:
        return Client(transport=httpx.ASGITransport(app=app, client=(address, 4711)), base_url="http://test")

    async with client("203.0.113.9") as stranger, client("198.51.100.7") as owner:
        assert [await attempt(stranger, "chefin", "falsch") for _ in range(5)] == [401] * 5
        assert await attempt(stranger, "chefin", PASSWORD) == 429  # von dort ist der Name gesperrt, auch mit Kennwort
        assert await attempt(owner, "chefin", PASSWORD) == 303  # die Inhaberin kommt von ihrer Adresse hinein


def test_sperre_je_name_und_adresse_und_ueber_alle_adressen():
    throttle = LoginThrottle(3, 15, name_failures=6)
    for _ in range(3):
        throttle.failed("anna", "a")
    assert throttle.locked("anna", "a") and not throttle.locked("anna", "b") and not throttle.locked("bert", "a")
    throttle.succeeded("anna", "b")
    # ein Angreifer mit vielen Adressen: Ab der Schwelle ist der Name überall zu, nur nicht dort, wo zuletzt eine
    # Anmeldung mit dem richtigen Kennwort gelang
    for address in ("c", "d", "e"):
        throttle.failed("anna", address)
    assert throttle.locked("anna", "z") and not throttle.locked("anna", "b")
    # eine richtige Anmeldung hebt die Zählung der eigenen Adresse auf, nicht die der anderen
    throttle.succeeded("anna", "b")
    assert throttle.locked("anna", "a")
    # ohne Schwelle über alle Adressen zählt nur das Paar
    plain = LoginThrottle(3, 15)
    for index in range(50):
        plain.failed("anna", f"adresse-{index}")
    assert not plain.locked("anna", "neu")


# --- Namen der Mieter -----------------------------------------------------------------------------------------------

async def test_name_des_mieters_an_buchung_und_forderung_nur_mit_objekt(engine, tmp_path):
    await prepared(engine, tmp_path)
    names = [row[0] for row in await rows(engine, (
        "SELECT DISTINCT b.party FROM bookings b WHERE b.house_id = :h AND b.lease_id IS NOT NULL AND b.party <> ''"),
        h=OWN)]
    crafts = [row[0] for row in await rows(engine, (
        "SELECT DISTINCT b.party FROM bookings b WHERE b.house_id = :h AND b.lease_id IS NULL AND b.party <> ''"), h=OWN)]
    assert names and crafts
    booking = await scalar(engine, "SELECT min(id) FROM bookings WHERE house_id = :h AND category = 'miete' AND "
                                   "party = :p", h=OWN, p=names[0])
    async with engine.begin() as conn:  # der Schuldner der Forderung am Mietverhältnis: der Mieter
        await conn.execute(text("UPDATE claims SET debtor = 'Zacharias Schuldig' WHERE house_id = :h"), {"h": OWN})
    await limit(engine, "gast", (OWN,), {"buchungen": False})  # liest Buchungen, hat das Modul Objekt nicht
    await limit(engine, "teil", (OWN,), {"buchungen": True})
    pages = ("/buchungen?art=miete", "/buchungen/export?art=miete", "/buchungen/offen", "/buchungen/offen/export",
             f"/buchungen/export?q={names[0]}")  # die Seite mit der Suche wiederholt das Suchwort selbst
    async with make_client(engine, tmp_path) as gast, make_client(engine, tmp_path) as teil:
        await gast.login("gast")
        for page in pages:
            answer = await gast.get(page)
            assert answer.status_code == 200, page
            assert not [name for name in (*names, "Zacharias Schuldig") if name in answer.text], page
        # Handwerker und Versorger stehen weiter da, und die Suche findet sie
        listed = (await gast.get("/buchungen/export")).text
        assert any(name in listed for name in crafts)
        assert crafts[0] in (await gast.get(f"/buchungen/export?q={crafts[0]}")).text
        # die Suche nach dem Namen eines Mieters findet nichts: Auch die Trefferzahl verriete ihn sonst
        assert (await gast.get(f"/buchungen/export?q={names[0]}")).text.count("\n") <= 1
        # das Formular zeigt den Namen nicht, und Speichern ohne ihn lässt ihn stehen
        await teil.login("teil")
        form = (await teil.get(f"/buchungen/{booking}/bearbeiten")).text
        assert names[0] not in form
        row = (await rows(engine, "SELECT booked_on, unit_id, amount, rent_month FROM bookings WHERE id = :b", b=booking))[0]
        answer = await teil.form(f"/buchungen/{booking}/bearbeiten", {
            "target": f"u:{row.unit_id}", "category": "miete", "booked_on": row.booked_on.isoformat(),
            "amount": fmt.number(row.amount, 2), "label": "Miete geändert", "party": "",
            "rent_month": f"{row.rent_month:%m.%Y}"})
        assert answer.status_code == 303 and flash(answer)[0] == "ok", answer.text[:300]
        assert await rows(engine, "SELECT label, party FROM bookings WHERE id = :b", b=booking) == [
            ("Miete geändert", names[0])]
    # mit dem Modul Objekt steht alles da wie bisher
    await limit(engine, "gast", (OWN,), {"buchungen": False, "objekt": False})
    async with make_client(engine, tmp_path) as gast:
        await gast.login("gast")
        assert names[0] in (await gast.get("/buchungen/export?art=miete")).text
        assert "Zacharias Schuldig" in (await gast.get("/buchungen/offen")).text
        assert names[0] in (await gast.get(f"/buchungen/export?q={names[0]}")).text


# --- Änderungsprotokoll ---------------------------------------------------------------------------------------------

async def test_protokoll_laesst_sich_nicht_unterdruecken(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    statement = found["own"]["statement"]
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        head = {"X-CSRF-Token": teil.csrf, "Content-Type": "application/json"}
        items = '[{"name": "Probe", "amount": "1,00", "key": "flaeche"}]'
        before = await scalar(engine, "SELECT count(*) FROM audit_log")
        # ein halbes Zeichenpaar als Feldname: Die Zeile ließ sich nicht schreiben und fehlte dann ganz
        answer = await teil.post(f"/nebenkosten/{statement}/positionen",
                                 content='{"items": ' + items + ', "\\ud800": 0, "id\\u0000x": 1}', headers=head)
        assert answer.status_code == 200
        assert await scalar(engine, "SELECT count(*) FROM audit_log") == before + 1
        # ein gewöhnliches Formular, als Formular mit Dateien geschickt: Da stand nur „Datei-Upload“
        answer = await teil.post("/fristen", files={"csrf_token": (None, teil.csrf), "title": (None, "Heimlich"),
                                                    "due_on": (None, date.today().isoformat()),
                                                    "password": (None, "streng geheim")})
        assert answer.status_code == 303
        last = (await rows(engine, "SELECT details FROM audit_log ORDER BY id DESC LIMIT 1"))[0].details
        assert last.startswith("Datei-Upload") and "title=Heimlich" in last and "geheim" not in last
        assert "csrf" not in last
        # die eigentlichen Felder hinter Füllfeldern: Der Schluss nennt, wie viel fehlt
        filler = {f"x{index:03d}": "y" * 80 for index in range(40)}
        answer = await teil.form("/fristen", {**filler, "title": "Versteckt", "due_on": date.today().isoformat()})
        assert answer.status_code == 303
        last = (await rows(engine, "SELECT details FROM audit_log ORDER BY id DESC LIMIT 1"))[0].details
        assert len(last) <= audit.DETAILS_MAX and re.search(r"… und \d+ weitere Felder$", last)


def test_einzelheiten_des_protokolls():
    assert audit._clean("a\x00b \ud800 c") == "ab ? c"
    assert audit.details("/fristen", "multipart/form-data; boundary=x", b"", 10) == "Datei-Upload"
    assert audit.details("/fristen", "multipart/form-data", b"", 10, [("title", "Dach"), ("files", "Plan.pdf")]) == (
        "Datei-Upload; title=Dach; files=Plan.pdf")
    assert audit.details("/konto/kennwort", "multipart/form-data", b"", 10, [("new", "geheim")]) == ""
    short = audit.field_details([("a", "1"), ("b", "2")])
    assert short == "a=1; b=2"
    long = audit.field_details([(f"feld{index}", "w" * 80) for index in range(60)])
    assert len(long) <= audit.DETAILS_MAX and long.endswith("weitere Felder") and long.startswith("feld0=")


# --- Namen von Dokumenten -------------------------------------------------------------------------------------------

async def test_fehlerseite_nennt_kein_dokument_ohne_das_modul_dokumente(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    document = found["own"]["document"]
    numbers = [str(row[0]) for row in await rows(engine, "SELECT id FROM documents WHERE house_id = :h", h=OWN)]
    await limit(engine, "teil", (OWN,), {"buchungen": True, "instandhaltung": True})
    wrong = {"/buchungen/neu": {"category": "x", "document_id": document, "target": f"h:{OWN}"},
             "/instandhaltung": {"title": "", "target": f"h:{OWN}", "document_ids": numbers, "invoice_id": document}}
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        assert (await teil.get(f"/dokumente/{document}/datei")).status_code in (403, 404)
        for url, fields in wrong.items():
            answer = await teil.form(url, fields)
            assert answer.status_code == 422, url
            assert "Rechnung own.pdf" not in answer.text and "Bescheid.pdf" not in answer.text, url
    # mit dem Modul steht der Name weiter im Formular: Die Eingabe geht bei einem Fehler nicht verloren
    await limit(engine, "teil", (OWN,), {"buchungen": True, "instandhaltung": True, "dokumente": False})
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        for url, fields in wrong.items():
            answer = await teil.form(url, fields)
            assert answer.status_code == 422 and "Rechnung own.pdf" in answer.text, url


# --- Grenzen --------------------------------------------------------------------------------------------------------

def test_datum_und_nummern_haben_grenzen():
    assert fmt.parse_date("1900-01-01") == date(1900, 1, 1) and fmt.parse_date("31.12.2199") == date(2199, 12, 31)
    for raw in ("0001-01-01", "1899-12-31", "01.01.2200", "9999-12-31"):
        with pytest.raises(ValueError):
            fmt.parse_date(raw)
    assert fmt.digits("17") == 17 and fmt.digits(" 5 ") == 5
    for raw in ("²", "١٢", "1" * 19, "-1", "1.5", "", None, 7):
        assert fmt.digits(raw) is None, raw


async def test_unsinnige_angaben_geben_keinen_serverfehler(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    async with engine.begin() as conn:
        unit = (await conn.execute(text("INSERT INTO units (house_id, label) VALUES (:h, 'Probe') RETURNING id"),
                                   {"h": OWN})).scalar_one()
    before = await scalar(engine, "SELECT count(*) FROM bookings")
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        for url in ("/?zeitraum=%C2%B2", "/statistiken?zeitraum=%C2%B2", f"/buchungen?seite={10 ** 30}",
                    f"/buchungen?seite={2 ** 62}", "/buchungen/mieten?monat=0001-01", "/buchungen/mieten?monat=9998-12",
                    f"/haeuser/{OWN}?zeitraum=%C2%B2%C2%B2%C2%B2%C2%B2", "/dokumente?seite=99999999999999999999"):
            assert (await teil.get(url)).status_code < 500, url
        for url, fields in (("/dokumente/hochladen", {"target": "h:²"}), ("/fristen", {"title": "x", "target": "h:²",
                            "due_on": date.today().isoformat(), "document_id": "²"}),
                            ("/buchungen/mieten/zeitraum", {"lease": "²", "from": "01.0001", "to": "12.9999"}),
                            ("/zaehler/ablesung", {"house": "²", "v_²": "1"}),
                            ("/zaehler/import/vorschau", {"house": "²"})):
            assert (await teil.form(url, fields)).status_code < 500, url
        head = {"X-CSRF-Token": teil.csrf, "Content-Type": "application/json"}
        answer = await teil.post(f"/nebenkosten/{found['own']['statement']}/positionen", headers=head,
                                 content='{"items": [{"id": [1], "name": "Probe", "amount": "1", "key": "flaeche"}]}')
        assert answer.status_code < 500
        # ein Mietbeginn im Jahr 1 legte für jeden Monat seither eine Mietbuchung an
        answer = await teil.form(f"/wohnungen/{unit}/vertrag/neu", {
            "tenant": "Uralt", "start_on": "0001-01-01", "cold": "500", "nk": "100"})
        assert answer.status_code == 422
    assert await scalar(engine, "SELECT count(*) FROM leases WHERE tenant = 'Uralt'") == 0
    assert await scalar(engine, "SELECT count(*) FROM bookings") == before


# --- Dateien --------------------------------------------------------------------------------------------------------

def files_in(folder) -> set[str]:
    return {path.name for path in Path(folder).iterdir()}


async def test_dateien_ohne_eintrag_bleiben_nicht_liegen(engine, tmp_path):
    await prepared(engine, tmp_path)
    upload_dir = make_settings(tmp_path).upload_dir
    await limit(engine, "teil", (OWN,), {"instandhaltung": True, "dokumente": True})  # ohne Buchungen
    start = files_in(upload_dir)
    fields = {"target": f"h:{OWN}", "kind": "reparatur", "title": "Rohrbruch", "done_on": date.today().isoformat(),
              "external": "1", "party": "Klempner", "amount": "100"}
    upload = {"files": ("Foto.txt", b"Wasser im Keller", "text/plain"),
              "invoice_file": ("Rechnung.txt", b"100 Euro", "text/plain")}
    async with make_client(engine, tmp_path) as teil:
        await teil.login("teil")
        # buchen ohne das Modul Buchungen: 404, und zwar bevor Dateien in der Ablage stehen
        answer = await teil.post("/instandhaltung", data={"csrf_token": teil.csrf, **fields, "book": "1"}, files=upload)
        assert answer.status_code == 404
        assert files_in(upload_dir) == start
        assert await scalar(engine, "SELECT count(*) FROM works WHERE title = 'Rohrbruch'") == 0
        # ohne den Haken geht es durch; beide Dateien liegen dann mit Eintrag da
        answer = await teil.post("/instandhaltung", data={"csrf_token": teil.csrf, **fields}, files=upload)
        assert answer.status_code == 303
        assert len(files_in(upload_dir) - start) == 2
    stored = [row.path for row in await rows(engine, "SELECT path FROM documents WHERE share_id IS NULL")]
    assert files_in(upload_dir) == set(stored)
    # eine Transaktion, die nach dem Ablegen scheitert, nimmt die Datei wieder mit
    written: list = []
    with pytest.raises(RuntimeError):
        async with docs.undo_on_error(written), engine.begin() as conn:
            await docs.store(conn, upload_dir, scope=access.ALL, name="Verloren.txt", data=b"x", house_id=OWN,
                             unit_id=None, category=None, written=written)
            assert len(files_in(upload_dir)) == len(stored) + 1
            raise RuntimeError
    assert files_in(upload_dir) == set(stored) and written == []
    # löschen: die Datei geht erst nach der Transaktion; scheitert die, sind Eintrag und Datei noch da
    document = await scalar(engine, "SELECT max(id) FROM documents WHERE share_id IS NULL")
    removed: list = []
    with pytest.raises(RuntimeError):
        async with engine.begin() as conn:
            assert await docs.delete(conn, upload_dir, document, removed=removed)
            raise RuntimeError
    assert files_in(upload_dir) == set(stored) and len(removed) == 1
    assert await scalar(engine, "SELECT count(*) FROM documents WHERE id = :d", d=document) == 1


# --- Härtung --------------------------------------------------------------------------------------------------------

async def test_exporte_werden_nicht_zwischengespeichert(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        for url in ("/buchungen/export", "/buchungen/offen/export", "/api/health"):
            answer = await client.get(url)
            assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store", url
        assert (await client.get("/static/js/app.js")).headers.get("cache-control") != "no-store"
        assert "max-age" in (await client.get("/favicon.ico")).headers["cache-control"]


def test_kennwort_der_freigabe_steht_in_keiner_ausgabe():
    target = smb.SmbTarget("server", "freigabe", username="dienst", password="Sehr-Geheim-9")
    assert "Sehr-Geheim-9" not in repr(target) and "Sehr-Geheim-9" not in str(target)
    assert target.password == "Sehr-Geheim-9"


async def test_indexer_stellt_uploads_nach_einem_abbruch_hinten_an(engine, tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    slow, other = await add_user(engine, "langsam", "verwalter"), await add_user(engine, "andere", "verwalter")
    async with engine.begin() as conn:
        async def stored(name: str, size: int, user_id: int | None) -> int:
            return await docs.store(conn, settings.upload_dir, scope=access.ALL, name=name, data=b"x" * size,
                                    house_id=None, unit_id=None, category=None, user_id=user_id)

        first = await stored("a.txt", 1, slow)
        rest = [await stored(f"b{index}.txt", 2, slow) for index in range(3)]
        theirs = await stored("c.txt", 500, other)
        nobody = await stored("d.txt", 900, None)
    seen: list[int] = []

    async def reading(engine, box, settings, document, *more) -> str:
        seen.append(document.id)
        error = f"{service.TIMED_OUT} 300 Sekunden" if document.id == first else ""
        async with engine.begin() as conn:
            await conn.execute(text(
                "UPDATE documents SET state = :s, error = :e, indexed_at = now() WHERE id = :id"),
                {"s": "error" if error else "ok", "e": error, "id": document.id})
        return error

    monkeypatch.setattr(service, "index_document", reading)
    while await service.process_pending(engine, SecretBox(KEY), settings):
        pass
    # nach dem Abbruch kommen erst die Dateien der anderen, dann der Rest desselben Benutzers
    assert seen == [first, theirs, nobody, *rest]
