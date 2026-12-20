"""Berechtigung je Haus: Wer nur einzelne Häuser hat, sieht und ändert nichts von den anderen.

Die Tests arbeiten mit den Beispieldaten. Haus 1 ist das eigene, alle anderen sind fremd; jeder Text der fremden
Häuser trägt die Marke ZZFREMD, alles ohne Haus die Marke ZZOHNE. Geprüft wird von außen (keine Antwort enthält eine
Marke, fremde Nummern geben 404, die fremden Zeilen sind nach allen Versuchen unverändert) und an der Struktur (jede
Route hängt an need(), jeder Parameter und jede Tabelle ist eingeordnet).
"""

import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import text

from app import access, docs, hints, importer, ledger, nk, rents
from app.main import create_app
from tests.conftest import add_user, make_client, make_settings
from tests.test_seiten import PAGES, pdf_text
from tools import beispieldaten

pytestmark = pytest.mark.anyio

MARK, LOOSE, WORD = "ZZFREMD", "ZZOHNE", "quittenbaum"  # WORD steht neben jeder Marke: danach wird gesucht
OWN = 1
NOWHERE = 987654  # eine Nummer, die es nicht gibt

_LEASE = "(SELECT u.house_id FROM leases l JOIN units u ON u.id = l.unit_id WHERE l.id = t.lease_id)"
_STATEMENT = "(SELECT s.house_id FROM nk_statements s WHERE s.id = t.statement_id)"
_POSITION = ("(SELECT s.house_id FROM nk_positions p JOIN nk_statements s ON s.id = p.statement_id "
             "WHERE p.id = t.position_id)")
_DOCUMENT = "(SELECT d.house_id FROM documents d WHERE d.id = t.document_id)"
_WORK = "(SELECT w.house_id FROM works w WHERE w.id = t.work_id)"
# Tabelle -> (Haus der Zeile t, Spalten mit freiem Text). Jede Tabelle steht hier oder in GLOBAL.
HOUSE_OF = {
    "houses": ("t.id", ("name", "street", "city", "notes", "land_register", "tax_ref", "heating", "purchase_note")),
    "units": ("t.house_id", ("label", "position", "features", "extras")),
    "leases": ("(SELECT u.house_id FROM units u WHERE u.id = t.unit_id)",
               ("tenant", "email", "phone", "notes", "deposit_note", "bank", "new_address", "end_reason", "legal_ref",
                "deposit_account")),
    "lease_terms": (_LEASE, ("note", "extra_label")),
    "lease_occupancy": (_LEASE, ()),
    "tenants": (_LEASE, ("name", "phone", "email", "note")),
    "rent_unpaid": (_LEASE, ("note",)),
    "house_owners": ("t.house_id", ("name", "street", "city", "phone", "email", "bank", "note")),
    "house_cost_keys": ("t.house_id", ()),
    "share_folders": ("t.house_id", ("folder",)),
    "documents": ("t.house_id", ("name",)),
    "document_pages": (_DOCUMENT, ("body",)),
    "document_thumbs": (_DOCUMENT, ()),
    "bookings": ("t.house_id", ("label", "party")),
    "booking_documents": ("(SELECT b.house_id FROM bookings b WHERE b.id = t.booking_id)", ()),
    "nk_statements": ("t.house_id", ()),
    "nk_positions": (_STATEMENT, ("name",)),
    "nk_results": (_STATEMENT, ("tenant",)),
    "nk_vacancy": (_STATEMENT, ()),
    "nk_values": (_POSITION, ()),
    "nk_position_units": (_POSITION, ()),
    "nk_lease_values": (_POSITION, ()),
    "nk_vacancy_values": (_POSITION, ()),
    "nk_unit_deducts": (_POSITION, ()),
    "reminders": ("t.house_id", ("title", "note")),
    "claims": ("t.house_id", ("debtor", "label", "reference", "note")),
    "meters": ("t.house_id", ("label", "number", "note")),
    "meter_readings": ("(SELECT m.house_id FROM meters m WHERE m.id = t.meter_id)", ("note",)),
    "works": ("t.house_id", ("title", "note", "party")),
    "work_documents": (_WORK, ()),
    "work_folders": (_WORK, ("folder",)),
}
GLOBAL = {"alembic_version", "users", "sessions", "settings", "cost_types", "shares", "audit_log", "user_houses"}
KIND_TABLE = {"house": "houses", "unit": "units", "lease": "leases", "booking": "bookings", "statement": "nk_statements",
              "meter": "meters", "document": "documents", "claim": "claims", "work": "works", "reminder": "reminders"}
# Pfadparameter ohne eigene Prüfung: die Tabelle, aus der die Tests eine fremde Zeile nehmen
FREE_TABLE = {"owner_id": "house_owners", "terms_id": "lease_terms", "reading_id": "meter_readings"}


def routes(app):
    """Alle Routen der Anwendung, auch die der eingebundenen Router."""
    for route in app.routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from routes(inner)
        else:
            yield route


def _dependants(dependant):
    yield dependant
    for inner in dependant.dependencies:
        yield from _dependants(inner)


def _role(route: APIRoute) -> str | None:
    """Die Rolle, die need() für die Route verlangt; None, wenn sie nicht an need() hängt."""
    return next((item.call.house_check for item in _dependants(route.dependant)
                 if getattr(item.call, "house_check", None)), None)


def _query_names(route: APIRoute) -> set[str]:
    return {param.alias or param.name for item in _dependants(route.dependant) for param in item.query_params}


def api_routes() -> list[APIRoute]:
    return [route for route in routes(create_app(make_settings())) if isinstance(route, APIRoute)]


# --- Struktur --------------------------------------------------------------------------------------------------------

def test_jede_route_haengt_an_need_und_jeder_parameter_ist_eingeordnet():
    open_seen, problems = set(), []
    for route in routes(create_app(make_settings())):
        if not isinstance(route, APIRoute):
            path = getattr(route, "path", None)
            if path not in access.OPEN_ROUTES:
                problems.append(f"unbekannte Art von Route: {route!r}")
            open_seen.add(path)
            continue
        if _role(route) is None:
            if route.path not in access.OPEN_ROUTES:
                problems.append(f"{route.path}: hängt nicht an need() und steht nicht in OPEN_ROUTES")
            open_seen.add(route.path)
            if route.param_convertors:
                problems.append(f"{route.path}: offene Route mit Nummer im Pfad")
        for name in route.param_convertors:
            if name not in access.PATH_KINDS and name not in access.PATH_FREE:
                problems.append(f"{route.path}: Pfadparameter {name} ist nicht eingeordnet")
        for name in _query_names(route):
            if name not in access.QUERY_KINDS and name not in access.QUERY_FREE:
                problems.append(f"{route.path}: Adressparameter {name} ist nicht eingeordnet")
    assert not problems, "\n".join(problems)
    assert open_seen == set(access.OPEN_ROUTES), "OPEN_ROUTES nennt Routen, die es nicht gibt"
    assert not set(access.PATH_KINDS) & set(access.PATH_FREE) and not set(access.QUERY_KINDS) & set(access.QUERY_FREE)
    assert set(access.PATH_KINDS.values()) | set(access.QUERY_KINDS.values()) <= set(access.HOUSE_SQL)
    assert set(access.HOUSE_SQL) == set(KIND_TABLE)


async def test_jede_tabelle_ist_einem_haus_zugeordnet_oder_gilt_fuer_alle(engine):
    async with engine.connect() as conn:
        tables = set((await conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"))).scalars())
    assert tables == set(HOUSE_OF) | GLOBAL


def test_geltungsbereich():
    one, none = access.Scope(frozenset({1, 3})), access.Scope(frozenset())
    assert not access.ALL.limited and access.ALL.allows(7) and access.ALL.allows(None)
    assert one.limited and one.allows(3) and not one.allows(2) and not one.allows(None)
    assert none.limited and not none.allows(1)
    params: dict = {}
    assert access.ALL.where("x.house_id", params) == "true" and params == {}
    assert one.where("x.house_id", params) == "x.house_id = ANY(:scope_houses)" and params == {"scope_houses": [1, 3]}
    with pytest.raises(access.Denied):
        one.check(2)
    assert isinstance(one.unknown(ValueError("x")), access.Denied) and isinstance(access.ALL.unknown(ValueError("x")),
                                                                                  ValueError)


# --- Daten -----------------------------------------------------------------------------------------------------------

async def _first(conn, table: str, house_id: int | None, extra: str = "true") -> int | None:
    return (await conn.execute(text(
        f"SELECT min(t.id) FROM {table} t WHERE ({HOUSE_OF[table][0]}) IS NOT DISTINCT FROM :h AND {extra}"),
        {"h": house_id})).scalar_one()


async def limit(engine, username: str, houses: tuple[int, ...]) -> None:
    async with engine.begin() as conn:
        user_id = (await conn.execute(text("UPDATE users SET all_houses = false WHERE username = :u RETURNING id"),
                                      {"u": username})).scalar_one()
        await conn.execute(text("DELETE FROM user_houses WHERE user_id = :u"), {"u": user_id})
        for house_id in houses:
            await conn.execute(text("INSERT INTO user_houses (user_id, house_id) VALUES (:u, :h)"),
                               {"u": user_id, "h": house_id})


async def prepared(engine, tmp_path) -> dict:
    """Beispieldaten; in Haus 1 und Haus 2 gibt es danach von jeder Art einen Eintrag, dazu Dokumente und einen Termin
    ohne Haus. Einträge von Haus 1 verweisen auf fremde und hauslose Dokumente (falsch zugeordnete Belege gibt es).
    Zurück kommen die Nummern: {"own": {Art: Nummer}, "foreign": …, "loose": …, "free": …}."""
    await add_user(engine, "chefin", "admin")
    await add_user(engine, "teil", "verwalter")
    await add_user(engine, "gast", "leser")
    today = date.today()
    upload_dir = make_settings(tmp_path).upload_dir
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, today)
        foreign = (await conn.execute(text("SELECT min(id) FROM houses WHERE id <> :own"), {"own": OWN})).scalar_one()
        share = (await conn.execute(text(
            "INSERT INTO shares (name, host, share) VALUES ('Verwaltung', 'server', 'immobilien') RETURNING id"))).scalar_one()
        stored = {}
        for key, house_id in (("own", OWN), ("foreign", foreign), ("loose", None)):
            # eine Datei in der Ablage (zum Herunterladen), eine auf dem Speicherort (für die Ordner), beide mit Text
            stored[key] = await docs.store(conn, upload_dir, scope=access.ALL, name=f"Rechnung {key}.pdf",
                                           data=b"%PDF-1.4 kein echtes PDF", house_id=house_id, unit_id=None,
                                           category="rechnung")
            await conn.execute(text(
                "INSERT INTO documents (share_id, path, name, ext, state, house_id, category) VALUES "
                "(:s, :p, 'Bescheid.pdf', 'pdf', 'ok', :h, 'abrechnung')"),
                {"s": share, "p": f"Ordner {key}/Bescheide/Bescheid.pdf", "h": house_id})
            await conn.execute(text(
                "INSERT INTO share_folders (share_id, folder, house_id) VALUES (:s, :f, :h)"),
                {"s": share, "f": f"Ordner {key}", "h": house_id})
            await conn.execute(text(
                "INSERT INTO reminders (title, due_on, house_id, note) VALUES ('Schornsteinfeger', :d, :h, 'Termin')"),
                {"d": today + timedelta(days=5), "h": house_id})
            if house_id is None:
                continue
            unit = await _first(conn, "units", house_id)
            lease = await _first(conn, "leases", house_id)
            if await _first(conn, "nk_statements", house_id) is None:
                await nk.create(conn, scope=access.ALL, house_id=house_id, start=date(today.year - 1, 1, 1),
                                end=date(today.year - 1, 12, 31), user_id=None)
            await conn.execute(text(
                "INSERT INTO claims (house_id, unit_id, lease_id, debtor, kind, label, amount, due_on) VALUES "
                "(:h, :u, :l, 'Schuldner', 'schaden', 'Kratzer im Parkett', 120, :d)"),
                {"h": house_id, "u": unit, "l": lease, "d": today - timedelta(days=20)})
            await conn.execute(text("INSERT INTO house_owners (house_id, name, role) VALUES (:h, 'Eigentümerin', 'eigentum')"),
                               {"h": house_id})
            await conn.execute(text(
                "INSERT INTO rent_unpaid (lease_id, month, note) VALUES (:l, :m, 'Mahnung') ON CONFLICT DO NOTHING"),
                {"l": lease, "m": date(today.year - 1, 1, 1)})
        await conn.execute(text("INSERT INTO document_pages (document_id, page, body) SELECT id, 1, "
                                "'Abrechnung über Trinkwasser und Heizung' FROM documents"))
        # Verweise aus dem eigenen Haus auf ein fremdes Dokument und auf eines ohne Haus
        own = {kind: await _first(conn, table, OWN) for kind, table in KIND_TABLE.items()}
        own["booking"] = await _first(conn, "bookings", OWN, "t.category = 'reparatur'")
        own["document"] = stored["own"]
        other, loose = stored["foreign"], stored["loose"]
        await conn.execute(text("UPDATE bookings SET document_id = :d WHERE id = :id"), {"d": other, "id": own["booking"]})
        await conn.execute(text("INSERT INTO booking_documents (booking_id, document_id) VALUES (:b, :d)"),
                           {"b": own["booking"], "d": loose})
        await conn.execute(text("UPDATE works SET invoice_id = :d WHERE id = :id"), {"d": other, "id": own["work"]})
        await conn.execute(text("INSERT INTO work_documents (work_id, document_id) VALUES (:w, :d), (:w, :l)"),
                           {"w": own["work"], "d": other, "l": loose})
        await conn.execute(text("INSERT INTO work_folders (work_id, root, folder) VALUES (:w, :r, 'Ordner foreign')"),
                           {"w": own["work"], "r": str(share)})
        await conn.execute(text("UPDATE reminders SET document_id = :d WHERE house_id = :h"), {"d": other, "h": OWN})
        await conn.execute(text("UPDATE lease_terms SET document_id = :d WHERE lease_id = :l"),
                           {"d": other, "l": own["lease"]})
        await conn.execute(text("UPDATE meter_readings SET document_id = :d WHERE meter_id = :m"),
                           {"d": other, "m": own["meter"]})
        await conn.execute(text("UPDATE meters SET swap_document_id = :d WHERE id = :m"), {"d": loose, "m": own["meter"]})
        await conn.execute(text("UPDATE nk_positions SET document_id = :d WHERE statement_id = :s"),
                           {"d": other, "s": own["statement"]})
        await conn.execute(text("UPDATE claims SET document_id = :d WHERE house_id = :h"), {"d": other, "h": OWN})
        # die Marken
        for table, (house, columns) in HOUSE_OF.items():
            for column in columns:
                await conn.execute(text(
                    f"UPDATE {table} t SET {column} = {column} || CASE WHEN ({house}) IS NULL THEN :loose ELSE :mark END "
                    f"WHERE ({house}) IS DISTINCT FROM :own"),
                    {"own": OWN, "mark": f" {MARK} {WORD}", "loose": f" {LOOSE} {WORD}"})
        await conn.execute(text(
            "UPDATE documents SET path = CASE WHEN house_id IS NULL THEN :loose ELSE :mark END || path "
            "WHERE share_id IS NOT NULL AND house_id IS DISTINCT FROM :own"), {"own": OWN, "mark": MARK, "loose": LOOSE})
        await rents.sync(conn)
        found = {
            "own": own,
            "foreign": {kind: await _first(conn, table, foreign) for kind, table in KIND_TABLE.items()},
            "loose": {"document": loose, "reminder": await _first(conn, "reminders", None)},
            "free": {name: await _first(conn, table, foreign) for name, table in FREE_TABLE.items()},
            "share": share,
        }
        found["foreign"]["document"] = other
        # ein zweites fremdes Dokument, an dem noch kein eigener Eintrag hängt
        found["unlinked"] = (await conn.execute(text("SELECT max(id) FROM documents WHERE house_id = :h"),
                                                {"h": foreign})).scalar_one()
    await limit(engine, "teil", (OWN,))
    await limit(engine, "gast", (OWN,))
    assert all(found["own"].values()) and all(found["foreign"].values()) and all(found["free"].values()), found
    return found


async def fingerprint(engine) -> dict[str, str]:
    """Je Tabelle eine Prüfsumme über alle Zeilen, die nicht zum eigenen Haus gehören."""
    async with engine.connect() as conn:
        return {table: (await conn.execute(text(
            f"SELECT count(*) || ':' || md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {table} t "
            f"WHERE ({house}) IS DISTINCT FROM :own"), {"own": OWN})).scalar_one() for table, (house, _) in HOUSE_OF.items()}


def body_of(response) -> str:
    """Der Text einer Antwort; bei einem PDF der Text seiner Seiten (ohne Erstellzeit und Kennung der Datei)."""
    if response.headers.get("content-type", "").startswith("application/pdf") and response.content.rstrip().endswith(b"%%EOF"):
        return pdf_text(response.content)
    return response.content.decode("utf-8", "replace")


SEARCHES = ("/buchungen?q={w}", "/buchungen/export?q={w}", "/wohnungen?q={w}", "/dokumente?q={w}", "/schnellzugriff?q={w}",
            "/instandhaltung?q={w}", "/taetigkeiten?q={w}", "/taetigkeiten/export?q={w}", "/einstellungen/protokoll?q={w}",
            "/dokumente?ort={share}", "/dokumente?ort={share}&pfad=Ordner%20own", "/dokumente?ort={share}&pfad=" + MARK,
            "/dokumente?ort={local}", "/dokumente?ohne=1", "/dokumente?offen=1&sort=datum", "/zaehler/export?haus={house}",
            "/zaehler/ablesung?haus={house}", "/zaehler/neu?haus={house}", "/buchungen/neu?beleg={document}",
            "/buchungen/offen?forderung={claim}", "/fristen?dokument={document}", "/fristen?bearbeiten={reminder}",
            "/dokumente?d={document}", "/instandhaltung/auswahl?haus={house}&alle=1", "/buchungen/import/muster.csv",
            "/nebenkosten/{statement}/belege?q={w}", "/nebenkosten/{statement}/belege")


def urls(found: dict) -> list[str]:
    """Die Seiten der Beispieldaten, jede GET-Route mit den Nummern des eigenen Hauses und die Suchen."""
    own = found["own"]
    pages = list(PAGES)
    for route in api_routes():
        if "GET" in route.methods and route.param_convertors:
            pages.append(route.path.format(**{name: own.get(access.PATH_KINDS.get(name), 1)
                                              for name in route.param_convertors}))
    pages += [page.format(w=WORD, share=found["share"], local=docs.LOCAL_ROOT, **own) for page in SEARCHES]
    return list(dict.fromkeys(pages))


# --- Lecks -----------------------------------------------------------------------------------------------------------

async def test_keine_seite_zeigt_etwas_aus_fremden_haeusern(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    pages = urls(found)
    async with make_client(engine, tmp_path) as client:  # Gegenprobe: Ohne Beschränkung stehen die Marken da
        await client.login("chefin")
        marked, loose = set(), set()
        for page in pages:
            response = await client.get(page)
            assert response.status_code < 500, page
            content = body_of(response)
            if MARK in content:
                marked.add(page)
            if LOOSE in content:
                loose.add(page)
        searching = {page.format(w=WORD) for page in SEARCHES[:8]}
        assert searching <= marked, sorted(searching - marked)
        assert len(marked) >= 40 and len(loose) >= 5, (len(marked), len(loose))
    for username in ("teil", "gast"):
        async with make_client(engine, tmp_path) as client:
            await client.login(username)
            leaks, fine = [], 0
            for page in pages:
                response = await client.get(page)
                assert response.status_code in (200, 403, 404), (username, page, response.status_code)
                fine += response.status_code == 200
                content = body_of(response)
                if MARK in content or LOOSE in content:
                    at = content.find(MARK) if MARK in content else content.find(LOOSE)
                    leaks.append((page, content[max(at - 150, 0):at + 30]))
            assert not leaks, (username, leaks[:5], len(leaks))
            assert fine >= (100 if username == "teil" else 60), (username, fine)
            own_house = (await client.get(f"/haeuser/{OWN}")).text
            assert "Lindenstraße 12" in own_house and "Wohnungen" in own_house


async def test_antworten_haengen_nicht_an_fremden_daten(engine, tmp_path):
    """Kommen in fremden Häusern und ohne Haus Daten dazu, bleibt jede Antwort eines Beschränkten gleich: keine Summe,
    kein Zähler und keine Liste rechnet sie mit."""
    found = await prepared(engine, tmp_path)
    pages = urls(found)
    foreign, today = found["foreign"], date.today()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        before = {}
        for page in pages:
            response = await client.get(page)
            before[page] = (response.status_code, body_of(response))
        async with engine.begin() as conn:
            await ledger.save(conn, None, scope=access.ALL, booked_on=today - timedelta(days=3), house_id=foreign["house"],
                              unit_id=foreign["unit"], category="reparatur", amount=Decimal("4321.09"),
                              label="Dach neu", party="Dachdecker", user_id=None)
            await conn.execute(text("UPDATE bookings SET amount = amount * 3 WHERE house_id <> :own"), {"own": OWN})
            await conn.execute(text("UPDATE lease_terms t SET cold = cold + 111 WHERE " + HOUSE_OF["lease_terms"][0]
                                    + " <> :own"), {"own": OWN})
            await conn.execute(text("UPDATE units SET area = area + 50 WHERE house_id <> :own"), {"own": OWN})
            await conn.execute(text(
                "INSERT INTO units (house_id, label, area) SELECT id, 'WE neu', 70 FROM houses WHERE id <> :own"),
                {"own": OWN})
            await conn.execute(text("INSERT INTO houses (name) VALUES ('Neubau')"))
            await conn.execute(text(
                "INSERT INTO claims (house_id, debtor, kind, label, amount, due_on) VALUES (:h, 'Neu', 'schaden', "
                "'Fenster', 999, :d)"), {"h": foreign["house"], "d": today - timedelta(days=90)})
            await conn.execute(text(
                "INSERT INTO reminders (title, due_on, house_id) VALUES ('Neu', :d, :h), ('Neu', :d, NULL)"),
                {"h": foreign["house"], "d": today + timedelta(days=2)})
            await conn.execute(text(
                "INSERT INTO works (house_id, done_on, kind, title, hours, rate) SELECT :h, :d, kind, 'Neu', 5, 40 "
                "FROM works LIMIT 1"), {"h": foreign["house"], "d": today - timedelta(days=2)})
            await conn.execute(text(
                "INSERT INTO meter_readings (meter_id, read_on, value) VALUES (:m, :d, 999999)"),
                {"m": foreign["meter"], "d": today})
            await conn.execute(text("UPDATE meters SET calibrated_until = :d WHERE house_id <> :own"),
                               {"d": today + timedelta(days=10), "own": OWN})
            await conn.execute(text("UPDATE houses SET energy_valid = :d WHERE id <> :own"),
                               {"d": today + timedelta(days=10), "own": OWN})
            await conn.execute(text(
                "INSERT INTO documents (path, name, ext, state, house_id, category) VALUES "
                "('neu1.pdf', 'Rechnung neu.pdf', 'pdf', 'ok', :h, 'rechnung'), "
                "('neu2.pdf', 'Rechnung neu.pdf', 'pdf', 'pending', NULL, 'rechnung')"), {"h": foreign["house"]})
            await conn.execute(text("UPDATE shares SET status = 'fehler', status_text = 'kaputt'"))
            await nk.create(conn, scope=access.ALL, house_id=foreign["house"], start=date(today.year - 3, 1, 1),
                            end=date(today.year - 3, 12, 31), user_id=None)
        changed = []
        for page in pages:
            response = await client.get(page)
            if (response.status_code, body_of(response)) != before[page]:
                changed.append(page)
        assert not changed, changed
    async with make_client(engine, tmp_path) as client:  # Gegenprobe
        await client.login("chefin")
        assert "Neubau" in (await client.get("/haeuser")).text
        assert "nicht erreichbar" in (await client.get("/fristen")).text


# --- fremde Nummern ---------------------------------------------------------------------------------------------------

def _fills(route: APIRoute, found: dict) -> list[dict]:
    """Belegungen der Pfadparameter mit mindestens einer fremden Nummer: alle fremd und je eine fremd."""
    kinds = {name: access.PATH_KINDS[name] for name in route.param_convertors if name in access.PATH_KINDS}
    free = {name: found["free"].get(name, 1) for name in route.param_convertors if name not in kinds}
    fills = [{**free, **{name: found["foreign"][kind] for name, kind in kinds.items()}}]
    if len(kinds) > 1:
        fills += [{**free, **{name: found["foreign" if name == one else "own"][kind] for name, kind in kinds.items()}}
                  for one in kinds]
    fills.append({**free, **{name: NOWHERE for name in kinds}})
    return fills


async def test_fremde_nummern_in_pfad_und_adresse_geben_404(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    before = await fingerprint(engine)
    wrong, tried = [], 0
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        for route in api_routes():
            role = _role(route)
            if role is None:
                continue
            expected = 403 if role == "admin" else 404
            method = "GET" if "GET" in route.methods else "POST"
            checked = [name for name in route.param_convertors if name in access.PATH_KINDS]
            targets = [route.path.format(**fill) for fill in _fills(route, found)] if checked else []
            own_path = route.path.format(**{name: found["own"].get(access.PATH_KINDS.get(name), 1)
                                            for name in route.param_convertors})
            if method == "GET":  # jede Nummer in der Adresse, die die Seite kennt
                for name in _query_names(route) & set(access.QUERY_KINDS):
                    for number in (found["foreign"][access.QUERY_KINDS[name]], NOWHERE, "x"):
                        targets.append(f"{own_path}?{name}={number}")
            for target in targets:
                response = await client.get(target) if method == "GET" else await client.form(target, {})
                tried += 1
                if response.status_code != expected:
                    wrong.append((method, target, response.status_code))
            # Unterzeilen fremder Einträge unter einer eigenen Nummer: die Antwort ist gleich, geändert wird nichts
            if method == "POST" and set(route.param_convertors) & set(FREE_TABLE):
                await client.form(route.path.format(**{
                    name: found["free"].get(name, found["own"].get(access.PATH_KINDS.get(name), 1))
                    for name in route.param_convertors}), {})
        # Dokumente ohne Haus sind für Beschränkte wie fremde
        for target in (f"/dokumente/{found['loose']['document']}/datei", f"/dokumente?d={found['loose']['document']}",
                       f"/fristen?bearbeiten={found['loose']['reminder']}"):
            assert (await client.get(target)).status_code == 404, target
        assert (await client.form(f"/fristen/{found['loose']['reminder']}/loeschen", {})).status_code == 404
    assert not wrong, (wrong[:10], len(wrong))
    assert tried > 200
    assert await fingerprint(engine) == before
    async with make_client(engine, tmp_path) as client:  # Gegenprobe: Ohne Beschränkung gibt es die Seiten
        await client.login("chefin")
        foreign = found["foreign"]
        for target in (f"/haeuser/{foreign['house']}", f"/wohnungen/{foreign['unit']}", f"/zaehler/{foreign['meter']}",
                       f"/dokumente/{foreign['document']}/datei", f"/buchungen?haus={foreign['house']}",
                       f"/dokumente/{found['loose']['document']}/datei", f"/nebenkosten/{foreign['statement']}"):
            assert (await client.get(target)).status_code == 200, target


def _cases(own: dict, probe: dict, share: int) -> list[tuple[str, dict]]:
    """Formulare eines Verwalters mit einer Nummer im Körper. own: die eigenen Nummern; probe: woher die geprüfte
    Nummer kommt (fremd, unbekannt oder zur Gegenprobe eigen)."""
    today = date.today()
    month = date(today.year - 1, 1, 1).isoformat()
    day = (today - timedelta(days=400)).isoformat()
    booking = {"category": "reparatur", "booked_on": day, "amount": "10,00", "label": "Probe", "party": "Probe"}
    claim = {"kind": "schaden", "amount": "30", "due_on": day, "label": "Probe", "debtor": "Probe"}
    reminder = {"title": "Probe", "due_on": today.isoformat()}
    work = {"done_on": day, "kind": "wartung", "title": "Probe", "hours": "1:00", "rate": "40", "party": "Probe"}
    bill = {**work, "external": "1", "amount": "50", "hours": ""}
    meter = {"kind": "wasser_kalt", "label": "Probe", "number": "4711", "unit": "m³"}
    own_house, own_unit = f"h:{own['house']}", f"u:{own['unit']}"
    return [
        ("/buchungen/neu", {**booking, "target": f"h:{probe['house']}"}),
        ("/buchungen/neu", {**booking, "target": f"u:{probe['unit']}"}),
        ("/buchungen/neu", {**booking, "target": own_house, "document_id": probe["document"]}),
        (f"/buchungen/{own['booking']}/bearbeiten", {**booking, "target": f"h:{probe['house']}"}),
        (f"/buchungen/{own['booking']}/bearbeiten", {**booking, "target": own_house, "document_id": probe["document"]}),
        (f"/buchungen/{own['booking']}/belege", {"document_id": probe["document"]}),
        (f"/buchungen/{own['booking']}/belege", {"loeschen": probe["document"]}),
        ("/buchungen/mieten/nicht-gezahlt", {"lease": probe["lease"], "month": month}),
        ("/buchungen/mieten/gezahlt", {"lease": probe["lease"], "month": month}),
        ("/buchungen/mieten/zahlung", {"lease": probe["lease"], "month": month, "amount": "1,00", "how": "zahlung"}),
        ("/buchungen/mieten/zeitraum", {"lease": probe["lease"], "from": month[:7], "to": month[:7]}),
        ("/buchungen/offen/miete", {"lease": probe["lease"], "month": month, "level": "1", "note": "Probe"}),
        ("/buchungen/offen", {**claim, "target": f"h:{probe['house']}"}),
        ("/buchungen/offen", {**claim, "target": f"u:{probe['unit']}"}),
        ("/buchungen/offen", {**claim, "lease_id": probe["lease"]}),
        ("/buchungen/offen", {**claim, "target": own_house, "id": probe["claim"]}),
        ("/fristen", {**reminder, "target": f"h:{probe['house']}"}),
        ("/fristen", {**reminder, "target": f"u:{probe['unit']}"}),
        ("/fristen", {**reminder, "target": own_unit, "document_id": probe["document"]}),
        (f"/fristen/{own['reminder']}/bearbeiten", {**reminder, "target": f"h:{probe['house']}"}),
        (f"/fristen/{own['reminder']}/bearbeiten", {**reminder, "target": own_house, "document_id": probe["document"]}),
        ("/nebenkosten", {"house_id": probe["house"], "start": "2015-01-01", "end": "2015-12-31"}),
        (f"/nebenkosten/{own['statement']}/positionen", {"json": {"items": [
            {"name": "Probe", "dist_key": "flaeche", "amount": "10", "allocable": True,
             "document_id": probe["document"]}]}}),
        (f"/dokumente/{own['document']}/zuordnen", {"target": f"h:{probe['house']}", "category": "sonstiges"}),
        (f"/dokumente/{own['document']}/zuordnen", {"target": f"u:{probe['unit']}", "category": "sonstiges"}),
        (f"/dokumente/{own['document']}/zuordnen", {"target": own_house, "lease_id": probe["lease"],
                                                     "category": "sonstiges"}),
        ("/dokumente/hochladen", {"target": f"h:{probe['house']}", "files": ("Probe.txt", b"Probe", "text/plain")}),
        ("/dokumente/hochladen", {"target": f"u:{probe['unit']}", "files": ("Probe.txt", b"Probe", "text/plain")}),
        ("/zaehler/ablesung", {"house": probe["house"], "read_on": today.isoformat()}),
        ("/zaehler/ablesung", {"house": own["house"], "read_on": today.isoformat(), f"v_{probe['meter']}": "999999"}),
        ("/zaehler/import", {"house": probe["house"]}),
        ("/zaehler/import", {"house": own["house"], f"s_{probe['meter']}_{today.isoformat()}": "999999"}),
        ("/zaehler/import/vorschau", {"house": probe["house"], "files": ("Probe.csv", b"Nummer;Stand\n1;2\n", "text/csv")}),
        ("/zaehler/neu", {**meter, "target": f"h:{probe['house']}"}),
        ("/zaehler/neu", {**meter, "target": f"u:{probe['unit']}"}),
        (f"/zaehler/{own['meter']}/bearbeiten", {**meter, "target": f"h:{probe['house']}"}),
        (f"/zaehler/{own['meter']}/wechsel", {"on": today.isoformat(), "installed_on": today.isoformat(),
                                               "final": "999999", "number": "4712", "initial": "0",
                                               "document_id": probe["document"]}),
        (f"/zaehler/{own['meter']}/vorgaenger", {"previous": probe["meter"]}),
        (f"/zaehler/{own['meter']}/vorgaenger", {"document_id": probe["document"]}),
        ("/instandhaltung", {**work, "target": f"h:{probe['house']}"}),
        ("/instandhaltung", {**work, "target": f"u:{probe['unit']}"}),
        ("/instandhaltung", {**bill, "target": own_house, "invoice_id": probe["document"]}),
        ("/instandhaltung", {**work, "target": own_house, "document_ids": probe["document"]}),
        ("/instandhaltung", {**work, "target": own_house, "folders": f"{share}:{probe['folder']}"}),
        (f"/instandhaltung/{own['work']}", {**work, "target": f"h:{probe['house']}"}),
        (f"/instandhaltung/{own['work']}", {**work, "target": own_house, "document_ids": probe["document"]}),
        (f"/vertraege/{own['lease']}/miete", {"valid_from": today.isoformat(), "cold": "500", "nk": "100", "heat": "50",
                                               "document_id": probe["document"]}),
        ("/buchungen/import", {"kind": "liste", "r0_date": "01.03.2021", "r0_amount": "10,00", "r0_flow": "out",
                               "r0_target": f"h:{probe['house']}", "r0_category": "reparatur", "r0_label": "Probe",
                               "r0_pick": "1"}),
        ("/buchungen/import", {"kind": "liste", "r0_date": "01.03.2021", "r0_amount": "10,00", "r0_flow": "out",
                               "r0_target": f"u:{probe['unit']}", "r0_category": "reparatur", "r0_label": "Probe",
                               "r0_pick": "1"}),
    ]


async def _send(client, url: str, data: dict):
    if "json" in data:
        return await client.post(url, json=data["json"], headers={"X-CSRF-Token": client.csrf})
    files = {"files": data["files"]} if "files" in data else None
    fields = {key: str(value) for key, value in data.items() if key != "files"}
    if "/zaehler/import/vorschau" in url and files:
        files = {"file": data["files"]}
    return await client.post(url, data={"csrf_token": client.csrf, **fields}, files=files)


async def test_fremde_nummern_im_formular_geben_404_und_aendern_nichts(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    own, share = found["own"], found["share"]
    before = await fingerprint(engine)
    async with engine.connect() as conn:
        own_rows = {table: (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()
                    for table in ("bookings", "claims", "reminders", "documents", "meters", "works", "nk_statements",
                                  "meter_readings")}
        references = "SELECT (SELECT document_id FROM bookings WHERE id = :b), (SELECT invoice_id FROM works WHERE id = :w)"
        linked = tuple((await conn.execute(text(references), {"b": own["booking"], "w": own["work"]})).one())
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        wrong = []
        for name, probe in (("fremd", {**found["foreign"], "document": found["unlinked"], "folder": f"{MARK}Ordner foreign"}),
                            ("unbekannt", {**dict.fromkeys(KIND_TABLE, NOWHERE), "folder": "Gibt es nicht"})):
            for url, data in _cases(own, probe, share):
                response = await _send(client, url, data)
                if response.status_code != 404:
                    wrong.append((name, url, sorted(data), response.status_code))
        assert not wrong, wrong
        assert await fingerprint(engine) == before
        async with engine.connect() as conn:
            for table, count in own_rows.items():
                assert (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == count, table
            # die Verweise auf Dokumente, die der Benutzer nicht sieht, sind geblieben
            assert tuple((await conn.execute(text(references), {"b": own["booking"], "w": own["work"]})).one()) == linked
        # Gegenprobe: Dieselben Formulare mit eigenen Nummern kommen an (gespeichert oder mit einer Meldung zur Eingabe)
        refused = []
        for url, data in _cases(own, {**own, "folder": "Ordner own"}, share):
            response = await _send(client, url, data)
            if response.status_code not in (200, 303, 422):
                refused.append((url, sorted(data), response.status_code))
        assert not refused, refused
    after = await fingerprint(engine)
    assert after == before, [table for table in before if before[table] != after[table]]
    async with engine.connect() as conn:
        grown = [table for table, count in own_rows.items()
                 if (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() > count]
    assert {"bookings", "claims", "reminders", "documents", "meters", "works", "nk_statements"} <= set(grown), grown


async def test_verweise_auf_unsichtbare_dokumente_bleiben_beim_speichern(engine, tmp_path):
    """Ein eigener Eintrag hängt an einem Beleg, den der Benutzer nicht sieht. Speichert er den Eintrag, bleibt der
    Beleg daran; angezeigt wird er ihm nicht."""
    found = await prepared(engine, tmp_path)
    own, other = found["own"], found["foreign"]["document"]
    day = (date.today() - timedelta(days=400)).isoformat()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        page = (await client.get(f"/buchungen/{own['booking']}/bearbeiten")).text
        assert f'name="document_id" value="{other}"' not in page and MARK not in page
        saved = await client.form(f"/buchungen/{own['booking']}/bearbeiten", {
            "category": "reparatur", "booked_on": day, "amount": "77,00", "label": "Geändert", "target": f"h:{OWN}"})
        assert saved.status_code == 303
        saved = await client.form(f"/instandhaltung/{own['work']}", {
            "target": f"h:{OWN}", "done_on": day, "kind": "wartung", "title": "Geändert", "hours": "1:00", "rate": "40"})
        assert saved.status_code == 303
        saved = await client.form(f"/fristen/{own['reminder']}/bearbeiten", {
            "title": "Geändert", "due_on": date.today().isoformat(), "target": f"h:{OWN}"})
        assert saved.status_code == 303
    async with engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT (SELECT document_id FROM bookings WHERE id = :b) AS booking, (SELECT label FROM bookings WHERE id = :b) "
            "AS label, (SELECT document_id FROM reminders WHERE id = :r) AS reminder, "
            "(SELECT count(*) FROM work_documents WHERE work_id = :w) AS attached, "
            "(SELECT count(*) FROM work_folders WHERE work_id = :w) AS folders"),
            {"b": own["booking"], "r": own["reminder"], "w": own["work"]})).one()
    assert (row.booking, row.label, row.reminder, row.attached, row.folders) == (other, "Geändert", other, 2, 1)


# --- Regeln ----------------------------------------------------------------------------------------------------------

async def test_admin_und_alle_haeuser_sehen_alles_ohne_eintrag_sieht_man_nichts(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    foreign = found["foreign"]["house"]
    await add_user(engine, "alle", "verwalter")
    await add_user(engine, "niemand", "leser")
    await add_user(engine, "einsam", "leser")
    await limit(engine, "chefin", (OWN,))  # bei Administratoren zählt der Eintrag nicht
    await limit(engine, "niemand", ())
    await limit(engine, "einsam", (3,))
    async with engine.begin() as conn:  # „alle Häuser“ gilt, auch wenn Häuser eingetragen sind
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id) SELECT id, :h FROM users WHERE username = 'alle'"),
                           {"h": OWN})
        await conn.execute(text("DELETE FROM houses WHERE id = 3"))  # das einzige Haus von „einsam“
        assert (await conn.execute(text(
            "SELECT all_houses, (SELECT count(*) FROM user_houses h WHERE h.user_id = u.id) FROM users u "
            "WHERE username = 'einsam'"))).one() == (False, 0)
    for username in ("chefin", "alle"):
        async with make_client(engine, tmp_path) as client:
            await client.login(username)
            assert (await client.get(f"/haeuser/{foreign}")).status_code == 200
            overview = (await client.get("/")).text
            assert MARK in overview and "Lindenstraße 12" in overview
            assert MARK in (await client.get("/buchungen/export")).text
            assert LOOSE in (await client.get("/fristen")).text
            assert (await client.get("/haeuser/neu")).status_code == 200
    for username in ("niemand", "einsam"):  # kein Haus eingetragen oder das letzte gelöscht: nichts, nicht alles
        async with make_client(engine, tmp_path) as client:
            await client.login(username)
            for house_id in (OWN, foreign):
                assert (await client.get(f"/haeuser/{house_id}")).status_code == 404
            for page in ("/", "/haeuser", "/wohnungen", "/buchungen", "/buchungen/mieten", "/nebenkosten", "/dokumente",
                         "/statistiken", "/fristen", "/zaehler", "/instandhaltung", "/taetigkeiten", "/buchungen/offen"):
                response = await client.get(page)
                assert response.status_code == 200, page
                assert "Lindenstraße" not in response.text and MARK not in response.text and LOOSE not in response.text
            assert (await client.get("/buchungen/export")).text.count("\n") <= 1
            assert (await client.get("/schnellzugriff?q=lin")).json() == {"groups": []}
            assert (await client.get(f"/schnellzugriff?q={WORD}")).json() == {"groups": []}


async def test_haus_anlegen_und_katalog_nur_mit_allen_haeusern(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    async with engine.connect() as conn:
        cost_type = (await conn.execute(text("SELECT id, name, dist_key FROM cost_types ORDER BY id LIMIT 1"))).one()
        types = (await conn.execute(text("SELECT count(*) FROM cost_types"))).scalar_one()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        assert (await client.get("/haeuser/neu")).status_code == 403
        assert (await client.form("/haeuser/neu", {"name": "Noch eins"})).status_code == 403
        assert (await client.form("/nebenkosten/kostenarten", {"name": "Eigene", "dist_key": "flaeche"})).status_code == 403
        assert (await client.form("/nebenkosten/kostenarten", {"id": cost_type.id, "name": "Umbenannt",
                                                               "dist_key": cost_type.dist_key})).status_code == 403
        assert (await client.form(f"/nebenkosten/kostenarten/{cost_type.id}/loeschen", {})).status_code == 403
        assert (await client.form(f"/haeuser/{found['foreign']['house']}/loeschen", {})).status_code == 403
        catalog = (await client.get(f"/nebenkosten/kostenarten?haus={OWN}")).text
        assert "Hinzufügen" not in catalog and "Eigene Kostenart" not in catalog and "Schlüssel speichern" in catalog
        assert "Haus anlegen" not in (await client.get("/haeuser")).text
        assert 'href="/haeuser/neu"' not in (await client.get("/")).text
        # die Schlüssel des eigenen Hauses bleiben erlaubt
        keys = await client.form(f"/nebenkosten/kostenarten/haus/{OWN}", {f"k_{cost_type.id}": "einheiten"})
        assert keys.status_code == 303
        assert (await client.form(f"/nebenkosten/kostenarten/haus/{found['foreign']['house']}",
                                  {f"k_{cost_type.id}": "einheiten"})).status_code == 404
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM houses WHERE name = 'Noch eins'"))).scalar_one() == 0
        assert (await conn.execute(text("SELECT count(*) FROM cost_types"))).scalar_one() == types
        assert (await conn.execute(text("SELECT name FROM cost_types WHERE id = :id"),
                                   {"id": cost_type.id})).scalar_one() == cost_type.name
        assert (await conn.execute(text("SELECT house_id FROM house_cost_keys"))).scalars().all() == [OWN]


async def test_ohne_haus_geht_fuer_beschraenkte_nichts(engine, tmp_path):
    """Dokumente und Termine ohne Haus sieht ein Beschränkter nicht; anlegen muss er sie mit einem eigenen Haus."""
    await prepared(engine, tmp_path)
    async with engine.connect() as conn:
        counts = (await conn.execute(text("SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM reminders)"))).one()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        upload = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf},
                                   files={"files": ("Lose.txt", b"Text", "text/plain")})
        assert upload.status_code == 303
        assert "Haus oder eine Wohnung" in (await client.get(upload.headers["location"])).text
        termin = await client.form("/fristen", {"title": "Lose", "due_on": date.today().isoformat()})
        assert termin.status_code == 303 and "Haus oder eine Wohnung" in (await client.get("/fristen")).text
        async with engine.connect() as conn:
            assert (await conn.execute(text(
                "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM reminders)"))).one() == counts
        assert (await client.form(f"/dokumente/{(await _own_document(engine))}/zuordnen",
                                  {"target": "", "category": "sonstiges"})).status_code == 303
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM documents WHERE house_id IS NULL"))).scalar_one() == 2
        page = (await client.get("/dokumente")).text
        assert re.search(r'id="up-target"[^>]*>\s*<option value="">Haus oder Wohnung wählen', page)
        assert "ohne Zuordnung" not in page and "Keine Zuordnung" not in (await client.get(f"/dokumente?haus={OWN}")).text
        fristen = (await client.get("/fristen")).text
        assert "Alle Häuser" not in fristen and "Rauchwarnmelder" not in fristen and "Wartung Heizung" in fristen
        # mit einem eigenen Haus geht beides
        upload = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf, "target": f"h:{OWN}"},
                                   files={"files": ("Eigen.txt", b"Text", "text/plain")})
        assert upload.status_code == 303 and "Eigen.txt" in (await client.get(f"/dokumente?haus={OWN}")).text
        assert (await client.form("/fristen", {"title": "Eigener Termin", "due_on": date.today().isoformat(),
                                               "target": f"h:{OWN}"})).status_code == 303
        assert "Eigener Termin" in (await client.get("/fristen")).text


async def _own_document(engine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT min(id) FROM documents WHERE house_id = :h"), {"h": OWN})).scalar_one()


async def test_hinweise_zaehler_und_import_nur_fuer_die_eigenen_haeuser(engine, tmp_path):
    found = await prepared(engine, tmp_path)
    today, one = date.today(), access.Scope(frozenset({OWN}))
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE shares SET status = 'fehler', status_text = 'kaputt'"))
        everything = await hints.nav(conn, today, scope=access.ALL)
        nav = await hints.nav(conn, today, scope=one)
        assert (nav.houses, nav.shares, nav.shares_failed, nav.documents, nav.pending) == (1, 0, 0, 0, 0)
        assert everything.houses == 3 and everything.shares == 1 and everything.documents == 6
        assert nav.units == (await conn.execute(text("SELECT count(*) FROM units WHERE house_id = :h"),
                                                {"h": OWN})).scalar_one() < everything.units
        mine = await hints.items(conn, today, scope=one)
        every = await hints.items(conn, today, scope=access.ALL)
        texts = " ".join(f"{hint.title} {hint.text}" for hint in mine)
        assert mine and len(mine) < len(every)
        assert MARK not in texts and LOOSE not in texts and "Speicherort" not in texts and "ohne Zuordnung" not in texts
        assert any("Speicherort" in hint.title for hint in every) and any("ohne Zuordnung" in hint.title for hint in every)
        # der Bankimport kennt nur die eigenen Häuser, Wohnungen, Verträge und Empfänger
        known = await importer.catalog(conn, scope=one)
        full = await importer.catalog(conn, scope=access.ALL)
        assert [house_id for house_id, _, _ in known.houses] == [OWN] and len(full.houses) == 3
        assert {house_id for _, house_id, _ in known.units} == {OWN}
        assert {lease.house_id for lease in known.leases} == {OWN} and len(known.leases) < len(full.leases)
        assert {party.house_id for party in known.parties} == {OWN} and len(known.parties) < len(full.parties)
        assert not any(MARK in " ".join(map(str, entry)) for entry in (*known.houses, *known.units))
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        home = (await client.get("/")).text
        assert "Speicherorte verbunden" not in home and "Dateien im Index" not in home and "nicht erreichbar" not in home
        # eine Zeile der Bank, die zu einem fremden Mieter passt: kein Vorschlag, in der Auswahl nur das eigene Haus
        async with engine.connect() as conn:
            tenant = (await conn.execute(text("SELECT tenant FROM leases WHERE id = :l"),
                                         {"l": found["foreign"]["lease"]})).scalar_one().replace(f" {MARK} {WORD}", "")
        csv = ("Buchungstag;Name Zahlungsbeteiligter;Verwendungszweck;Betrag\n"
               f"03.02.{today.year};{tenant};Miete Februar;700,00\n").encode()
        preview = await client.post("/buchungen/import/vorschau", data={"csrf_token": client.csrf},
                                    files={"file": ("umsatz.csv", csv, "text/csv")})
        assert preview.status_code == 200 and MARK not in preview.text
        assert f'value="h:{OWN}"' in preview.text and f'value="h:{found["foreign"]["house"]}"' not in preview.text
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        home = (await client.get("/fristen")).text
        assert "Speicherorte verbunden" in home and "nicht erreichbar" in home


async def test_admin_legt_die_haeuser_eines_benutzers_fest(engine, tmp_path):
    await prepared(engine, tmp_path)
    await add_user(engine, "neu", "verwalter")
    async with engine.connect() as conn:
        user_id = (await conn.execute(text("SELECT id FROM users WHERE username = 'neu'"))).scalar_one()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        assert (await client.form(f"/einstellungen/benutzer/{user_id}/haeuser", {"all_houses": "1"})).status_code == 403
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        page = (await client.get("/einstellungen?tab=benutzer")).text
        assert "Zugriff auf Häuser" in page and f'action="/einstellungen/benutzer/{user_id}/haeuser"' in page
        assert "alle Häuser" in page and "1 Haus" in page  # teil und gast haben eins
        saved = await client.post(f"/einstellungen/benutzer/{user_id}/haeuser",
                                  data={"csrf_token": client.csrf, "house": ["1", "2", "99", "x"]})
        assert saved.status_code == 303
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT all_houses FROM users WHERE id = :u"), {"u": user_id})).scalar_one() is False
            assert (await conn.execute(text("SELECT house_id FROM user_houses WHERE user_id = :u ORDER BY 1"),
                                       {"u": user_id})).scalars().all() == [1, 2]
            entry = (await conn.execute(text(
                "SELECT action, details FROM audit_log WHERE path LIKE '%/haeuser' ORDER BY id DESC LIMIT 1"))).one()
        assert entry.action == "Häuser eines Benutzers geändert" and "neu" in entry.details
        assert "Lindenstraße 12" in entry.details
        assert "2 Häuser" in (await client.get("/einstellungen?tab=benutzer")).text
        assert (await client.form(f"/einstellungen/benutzer/{NOWHERE}/haeuser", {"all_houses": "1"})).status_code == 404
    async with make_client(engine, tmp_path) as client:
        await client.login("neu")
        assert (await client.get("/haeuser/2")).status_code == 200 and (await client.get("/haeuser/3")).status_code == 404
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        again = await client.form(f"/einstellungen/benutzer/{user_id}/haeuser", {"all_houses": "1", "house": "1"})
        assert again.status_code == 303
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT all_houses FROM users WHERE id = :u"), {"u": user_id})).scalar_one() is True
    async with make_client(engine, tmp_path) as client:
        await client.login("neu")
        assert (await client.get("/haeuser/3")).status_code == 200


def test_abfragen_ohne_filter_fallen_auf():
    """Jede Listen- und Summenfunktion verlangt den Geltungsbereich: Ein vergessener Aufruf ist ein TypeError."""
    import inspect

    from app import claims, estate, meters, works

    wanted = {
        estate: ("houses", "units", "counts", "vacancies"),
        ledger: ("totals", "by_month", "by_year", "by_house", "by_house_year", "largest_expenses", "listing", "booking",
                 "years", "documents", "earliest", "save"),
        rents: ("month", "unpaid", "unpaid_count"),
        claims: ("listing", "get", "summary", "save", "pay", "rent_arrears"),
        docs: ("search", "roots", "folders", "folder_files", "get", "linked_bookings", "pick_list", "assign", "store",
               "counts"),
        works: ("listing", "summary", "get", "years", "attachments", "documents_by_id", "folder_choices", "recent",
                "save", "set_invoice", "set_documents", "add_documents", "set_folders", "book"),
        meters: ("summary", "save", "swap_document", "due", "readings"),
        nk: ("statements", "positions", "create", "save_positions"),
        hints: ("nav", "items"),
        importer: ("catalog", "assess", "book"),
    }
    for module, names in wanted.items():
        for name in names:
            param = inspect.signature(getattr(module, name)).parameters.get("scope")
            assert param is not None and param.default is inspect.Parameter.empty, f"{module.__name__}.{name}"
            assert param.kind is inspect.Parameter.KEYWORD_ONLY, f"{module.__name__}.{name}"


def test_marken_stehen_nicht_in_den_beispieldaten():
    source = open(beispieldaten.__file__, encoding="utf-8").read()
    assert not re.search(f"{MARK}|{LOOSE}|{WORD}", source)
