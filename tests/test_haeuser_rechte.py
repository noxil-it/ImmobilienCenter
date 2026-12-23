"""Berechtigung je Haus: Wer nur einzelne Häuser hat, sieht und ändert nichts von den anderen.

Die Tests arbeiten mit den Beispieldaten. Haus 1 ist das eigene, alle anderen sind fremd; jeder Text der fremden
Häuser trägt die Marke ZZFREMD, alles ohne Haus die Marke ZZOHNE. Geprüft wird von außen (keine Antwort enthält eine
Marke, fremde Nummern geben 404, die fremden Zeilen sind nach allen Versuchen unverändert) und an der Struktur (jede
Route hängt an need(), jeder Parameter und jede Tabelle ist eingeordnet).

Rechte je Modul (zweiter Teil): Im eigenen Haus trägt jeder Text die Marke seines Moduls (ZZM…), nur Hausname und
Wohnungsbezeichnung nicht – sie dürfen überall als Beschriftung stehen. Wer ein Modul allein hat, bekommt in keiner
Antwort eine Marke der anderen, öffnet nur die Dokumente, die an seinen Einträgen hängen, und schreibt nur in seinem
Modul.
"""

import difflib
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import text

from app import access, docs, hints, importer, ledger, nk, portal, rents
from app.auth.service import TENANT, create_user
from app.main import create_app
from app.web import common
from tests.conftest import PASSWORD, add_user, make_client, make_settings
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
_THREAD = ("(SELECT u.house_id FROM tenant_threads x JOIN leases l ON l.id = x.lease_id JOIN units u ON u.id = l.unit_id "
           "WHERE x.id = t.thread_id)")
_OWN_METER = ("(SELECT u.house_id FROM tenant_meters x JOIN leases l ON l.id = x.lease_id JOIN units u ON u.id = l.unit_id "
              "WHERE x.id = t.meter_id)")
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
    # Mieter-Bereich: Zugänge, Nachrichten und Mitteilungen gehören zum Haus des Mietverhältnisses; die eigenen Zähler
    # des Mieters sieht die Verwaltung nie
    "user_leases": (_LEASE, ()),
    "tenant_threads": (_LEASE, ("subject",)),
    "tenant_messages": (_THREAD, ("author", "body")),
    "notices": ("t.house_id", ("title", "body")),
    "notice_reads": (_LEASE, ()),
    "tenant_meters": (_LEASE, ("label", "number")),
    "tenant_meter_readings": (_OWN_METER, ("note",)),
}
GLOBAL = {"alembic_version", "users", "sessions", "settings", "cost_types", "shares", "audit_log", "user_houses"}
KIND_TABLE = {"house": "houses", "unit": "units", "lease": "leases", "booking": "bookings", "statement": "nk_statements",
              "meter": "meters", "document": "documents", "claim": "claims", "work": "works", "reminder": "reminders",
              "thread": "tenant_threads", "notice": "notices"}
# Pfadparameter ohne eigene Prüfung: die Tabelle, aus der die Tests eine fremde Zeile nehmen
FREE_TABLE = {"owner_id": "house_owners", "terms_id": "lease_terms", "reading_id": "meter_readings"}
# Tabelle -> Modul, zu dem ihre Zeilen gehören. Jede Tabelle aus HOUSE_OF steht hier.
TABLE_MODULE = {
    **dict.fromkeys(("houses", "units", "leases", "lease_terms", "lease_occupancy", "tenants", "house_owners",
                     "reminders", "user_leases", "tenant_threads", "tenant_messages", "notices", "notice_reads"),
                    "objekt"),
    **dict.fromkeys(("bookings", "booking_documents", "claims", "rent_unpaid"), "buchungen"),
    **dict.fromkeys(("nk_statements", "nk_positions", "nk_results", "nk_vacancy", "nk_values", "nk_position_units",
                     "nk_lease_values", "nk_vacancy_values", "nk_unit_deducts", "house_cost_keys"), "nebenkosten"),
    **dict.fromkeys(("meters", "meter_readings", "tenant_meters", "tenant_meter_readings"), "zaehler"),
    **dict.fromkeys(("documents", "document_pages", "document_thumbs", "share_folders"), "dokumente"),
    **dict.fromkeys(("works", "work_documents", "work_folders"), "instandhaltung"),
}
MODULE_MARK = {module: f"ZZM{module.upper()}" for module in access.MODULES}
LABELS = {("houses", "name"), ("units", "label")}  # Beschriftung der Einträge aller Module: ohne Marke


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
    assert set(TABLE_MODULE) == set(HOUSE_OF) and set(TABLE_MODULE.values()) == set(access.MODULES)


def test_jede_route_gehoert_zu_einem_modul_oder_steht_als_zusammengesetzt_da():
    """Jede Route, die an need() hängt und nicht nur Administratoren offensteht, hat ein Modul (ROUTE_MODULES), ist
    als Seite aus Teilen mehrerer Module begründet (MIXED) oder öffnet ein Dokument über seinen Verweis (LINKED)."""
    problems, seen, mixed = [], set(), set()
    for route in api_routes():
        role = _role(route)
        if role in (None, "admin", TENANT):  # die Routen der Mieter hängen am Mietverhältnis, nicht an einem Modul
            continue
        for method in route.methods - {"HEAD"}:
            module = access.module_of(route.path, method)
            if module is None:
                problems.append(f"{method} {route.path}: keinem Modul zugeordnet")
            elif module == "gemischt":
                mixed.add(route.path)
            elif module != access.LINKED and module not in access.MODULES:
                problems.append(f"{method} {route.path}: unbekanntes Modul {module}")
            seen.add(module)
    assert not problems, "\n".join(problems)
    assert mixed == set(access.MIXED) and all(len(reason) > 20 for reason in access.MIXED.values())
    assert seen == set(access.MODULES) | {access.LINKED, "gemischt"}
    paths = {route.path for route in api_routes()}
    unused = [prefix for prefix in access.ROUTE_MODULES
              if not any(path == prefix or path.startswith(prefix + "/") for path in paths)]
    assert not unused, unused
    assert set(access.KIND_MODULE) == set(access.HOUSE_SQL) and set(access.KIND_MODULE.values()) == set(access.MODULES)
    assert {entry[4] for _, entries in common.NAV for entry in entries if entry[4]} == set(access.MODULES)


async def test_jeder_verweis_auf_ein_dokument_ist_eingeordnet(engine):
    """Jede Spalte, die auf documents verweist, steht in access.LINKS (mit dem Modul ihres Eintrags) – außer den
    Tabellen der Dokumente selbst."""
    async with engine.connect() as conn:
        columns = {tuple(row) for row in await conn.execute(text(
            "SELECT k.table_name, k.column_name FROM information_schema.referential_constraints r "
            "JOIN information_schema.key_column_usage k ON k.constraint_name = r.constraint_name "
            "AND k.constraint_schema = r.constraint_schema "
            "JOIN information_schema.constraint_column_usage c ON c.constraint_name = r.unique_constraint_name "
            "AND c.constraint_schema = r.unique_constraint_schema "
            "WHERE c.table_name = 'documents' AND k.table_schema = 'public'"))}
    own = {("document_pages", "document_id"), ("document_thumbs", "document_id")}
    assert columns - own == {(table, column) for table, column, _, _ in access.LINKS}
    assert all(TABLE_MODULE[table] == module for table, _, module, _ in access.LINKS)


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


async def limit(engine, username: str, houses: tuple[int, ...], rights: dict[str, bool] | None = None) -> None:
    """Beschränkt den Benutzer auf diese Häuser. rights: Modul -> bearbeiten; ohne Angabe jedes Modul mit
    „bearbeiten“ (so stehen nach der Migration die Zuweisungen von vorher da)."""
    rights = dict.fromkeys(access.MODULES, True) if rights is None else rights
    async with engine.begin() as conn:
        user_id = (await conn.execute(text("UPDATE users SET all_houses = false WHERE username = :u RETURNING id"),
                                      {"u": username})).scalar_one()
        await conn.execute(text("DELETE FROM user_houses WHERE user_id = :u"), {"u": user_id})
        for house_id in houses:
            for module, write in rights.items():
                await conn.execute(text(
                    "INSERT INTO user_houses (user_id, house_id, module, write) VALUES (:u, :h, :m, :w)"),
                    {"u": user_id, "h": house_id, "m": module, "w": write})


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
            await _portal_rows(conn, key, lease, house_id)
        await conn.execute(text("INSERT INTO notices (house_id, title, body) VALUES (NULL, 'Betriebsferien', 'Büro zu')"))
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


async def _portal_rows(conn, key: str, lease: int, house_id: int) -> None:
    """Mieter-Bereich eines Mietverhältnisses: ein Zugang, ein Anliegen mit Antwort, eine Mitteilung (gelesen) und ein
    eigener Zähler des Mieters mit einer Ablesung."""
    user_id = await create_user(conn, username=f"mieter-{key}", display_name="Mieterin", email=None, role=TENANT,
                                password=PASSWORD, must_change_password=False, settings=make_settings())
    await conn.execute(text("UPDATE users SET all_houses = false WHERE id = :u"), {"u": user_id})
    await conn.execute(text("INSERT INTO user_leases (user_id, lease_id) VALUES (:u, :l)"), {"u": user_id, "l": lease})
    thread = (await conn.execute(text(
        # von beiden Seiten gelesen: Das Öffnen eines Anliegens ändert sonst die Zahl der neuen in jeder Antwort
        "INSERT INTO tenant_threads (lease_id, subject, topic, staff_seen_at, tenant_seen_at) VALUES (:l, 'Heizung kalt', "
        "'schaden', now(), now()) RETURNING id"),
        {"l": lease})).scalar_one()
    await conn.execute(text(
        "INSERT INTO tenant_messages (thread_id, from_tenant, user_id, author, body) VALUES "
        "(:t, true, :u, 'Mieterin', 'Der Heizkörper bleibt kalt'), (:t, false, NULL, 'Verwaltung', 'Wir kommen vorbei')"),
        {"t": thread, "u": user_id})
    notice = (await conn.execute(text(
        "INSERT INTO notices (house_id, title, body) VALUES (:h, 'Wasser abgestellt', 'Am Montag') RETURNING id"),
        {"h": house_id})).scalar_one()
    await conn.execute(text("INSERT INTO notice_reads (notice_id, lease_id) VALUES (:n, :l)"), {"n": notice, "l": lease})
    meter = (await conn.execute(text(
        "INSERT INTO tenant_meters (lease_id, kind, label, number, unit) VALUES (:l, 'strom', 'Stromzähler', 'E-77', 'kWh') "
        "RETURNING id"), {"l": lease})).scalar_one()
    await conn.execute(text(
        "INSERT INTO tenant_meter_readings (meter_id, read_on, value, note) VALUES (:m, :d, 1234, 'abgelesen')"),
        {"m": meter, "d": date.today() - timedelta(days=30)})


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


def difference(page: str, before: tuple[int, str], after: tuple[int, str]) -> str:
    """Für die Fehlermeldung: die Seite und die Zeilen, in denen sich ihre zwei Antworten unterscheiden."""
    lines = [line[:300] for line in difflib.unified_diff(before[1].splitlines(), after[1].splitlines(), "vorher",
                                                         "nachher", n=1, lineterm="")]
    return f"{page}: Status {before[0]} -> {after[0]}\n" + "\n".join(lines[:40])


SEARCHES = ("/buchungen?q={w}", "/buchungen/export?q={w}", "/wohnungen?q={w}", "/dokumente?q={w}", "/schnellzugriff?q={w}",
            "/instandhaltung?q={w}", "/taetigkeiten?q={w}", "/taetigkeiten/export?q={w}", "/einstellungen/protokoll?q={w}",
            "/dokumente?ort={share}", "/dokumente?ort={share}&pfad=Ordner%20own", "/dokumente?ort={share}&pfad=" + MARK,
            "/dokumente?ort={local}", "/dokumente?ohne=1", "/dokumente?offen=1&sort=datum", "/zaehler/export?haus={house}",
            "/zaehler/ablesung?haus={house}", "/zaehler/neu?haus={house}", "/buchungen/neu?beleg={document}",
            "/buchungen/offen?forderung={claim}", "/fristen?dokument={document}", "/fristen?bearbeiten={reminder}",
            "/dokumente?d={document}", "/instandhaltung/auswahl?haus={house}&alle=1", "/buchungen/import/muster.csv",
            "/nebenkosten/{statement}/belege?q={w}", "/nebenkosten/{statement}/belege",
            # Bereiche und Schritte zusammengesetzter Seiten, Filter mit den Nummern des Hauses
            "/wohnungen/{unit}?tab=vertrag", "/wohnungen/{unit}?tab=zahlungen", "/wohnungen/{unit}?tab=nebenkosten",
            "/wohnungen/{unit}?tab=dokumente", "/wohnungen/{unit}?zeitraum=gesamt", "/haeuser/{house}?zeitraum=gesamt",
            "/nebenkosten/{statement}?schritt=1", "/nebenkosten/{statement}?schritt=2", "/nebenkosten/{statement}?schritt=3",
            "/nebenkosten/{statement}?schritt=4", "/nebenkosten/kostenarten?haus={house}", "/statistiken?haus={house}",
            "/statistiken?wohnung={unit}", "/statistiken/export?haus={house}", "/buchungen?haus={house}",
            "/buchungen?wohnung={unit}", "/buchungen/mieten", "/buchungen/offen/export", "/dokumente?haus={house}",
            "/dokumente?wohnung={unit}", "/dokumente?q=Verweis", "/schnellzugriff?q=Verweis", "/schnellzugriff?q=ZZM",
            "/schnellzugriff?q=Linden", "/zaehler?haus={house}", "/instandhaltung?haus={house}", "/fristen?wohnung={unit}",
            "/?zeitraum=gesamt", "/buchungen/neu?wohnung={unit}", "/instandhaltung/neu?haus={house}")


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
            thread = (await conn.execute(text(
                "INSERT INTO tenant_threads (lease_id, subject) VALUES (:l, 'Neu') RETURNING id"),
                {"l": foreign["lease"]})).scalar_one()
            await conn.execute(text(
                "INSERT INTO tenant_messages (thread_id, from_tenant, author, body) VALUES (:t, true, 'Neu', 'Neu')"),
                {"t": thread})
            await conn.execute(text("INSERT INTO notices (house_id, title) VALUES (:h, 'Neu'), (NULL, 'Neu')"),
                               {"h": foreign["house"]})
            await nk.create(conn, scope=access.ALL, house_id=foreign["house"], start=date(today.year - 3, 1, 1),
                            end=date(today.year - 3, 12, 31), user_id=None)
        changed = []
        for page in pages:
            response = await client.get(page)
            if (response.status_code, body_of(response)) != before[page]:
                changed.append(difference(page, before[page], (response.status_code, body_of(response))))
        assert not changed, "\n\n".join(changed[:5]) + f"\n({len(changed)} Seiten)"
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
            expected = 403 if role in ("admin", TENANT) else 404  # der Mieter-Bereich ist für die Verwaltung zu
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
        ("/mieterbereich/nachrichten", {"lease_id": probe["lease"], "subject": "Probe", "topic": "allgemein",
                                        "body": "Probe"}),
        ("/mieterbereich/mitteilungen", {"house_id": probe["house"], "title": "Probe"}),
        (f"/mieterbereich/mitteilungen/{own['notice']}", {"house_id": probe["house"], "title": "Probe"}),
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
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id, module) SELECT id, :h, 'objekt' FROM users "
                                "WHERE username = 'alle'"), {"h": OWN})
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
            # kein Modul an irgendeinem Haus: Die Seiten der Module sind zu (403), die zusammengesetzten leer
            for house_id in (OWN, foreign):
                assert (await client.get(f"/haeuser/{house_id}")).status_code == 403
            for page in ("/haeuser", "/wohnungen", "/buchungen", "/buchungen/mieten", "/nebenkosten", "/dokumente",
                         "/statistiken", "/zaehler", "/instandhaltung", "/taetigkeiten", "/buchungen/offen",
                         "/buchungen/export"):
                response = await client.get(page)
                assert response.status_code == 403, page
                assert "Lindenstraße" not in response.text and MARK not in response.text and LOOSE not in response.text
            for page in ("/", "/fristen"):
                response = await client.get(page)
                assert response.status_code == 200, page
                assert "Lindenstraße" not in response.text and MARK not in response.text and LOOSE not in response.text
                assert not re.search(r'href="/(haeuser|wohnungen|buchungen|nebenkosten|dokumente|zaehler|instandhaltung)',
                                     response.text), page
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
        # die Tabelle: je Haus und Modul ein Feld mit der Stufe, für teil (alles bearbeiten) steht „w“ darin
        for module, label in access.MODULES.items():
            assert f'name="r_{OWN}_{module}" value="w"' in page and f">{label}</th>" in page
        assert 'name="r_2_objekt" value=""' in page and "<select" not in page.split('id="haeuser"')[1].split("</section>")[0]
        saved = await client.post(f"/einstellungen/benutzer/{user_id}/haeuser", data={
            "csrf_token": client.csrf, **{f"r_1_{module}": "w" for module in access.MODULES}, "r_2_objekt": "r",
            "r_2_instandhaltung": "w", "r_2_zaehler": "", "r_3_buchungen": "x", "r_99_objekt": "w", "r_x_objekt": "w",
            "r_2_unsinn": "w"})
        assert saved.status_code == 303
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT all_houses FROM users WHERE id = :u"), {"u": user_id})).scalar_one() is False
            stored = [tuple(row) for row in await conn.execute(text(
                "SELECT house_id, module, write FROM user_houses WHERE user_id = :u AND house_id <> 1 ORDER BY 1, 2"),
                {"u": user_id})]
            assert stored == [(2, "instandhaltung", True), (2, "objekt", False)]
            assert (await conn.execute(text("SELECT count(*), bool_and(write) FROM user_houses WHERE user_id = :u "
                                            "AND house_id = 1"), {"u": user_id})).one() == (6, True)
            entry = (await conn.execute(text(
                "SELECT action, details FROM audit_log WHERE path LIKE '%/haeuser' ORDER BY id DESC LIMIT 1"))).one()
        assert entry.action == "Häuser eines Benutzers geändert" and "neu" in entry.details
        assert "Lindenstraße 12 (alles bearbeiten)" in entry.details
        assert "(Objekt lesen, Instandhaltung bearbeiten)" in entry.details
        page = (await client.get("/einstellungen?tab=benutzer")).text
        assert "2 Häuser" in page and 'name="r_2_objekt" value="r"' in page
        assert 'name="r_2_instandhaltung" value="w"' in page and 'name="r_2_zaehler" value=""' in page
        assert (await client.form(f"/einstellungen/benutzer/{NOWHERE}/haeuser", {"all_houses": "1"})).status_code == 404
    async with make_client(engine, tmp_path) as client:
        await client.login("neu")
        assert (await client.get("/haeuser/2")).status_code == 200 and (await client.get("/haeuser/3")).status_code == 404
        assert (await client.get("/instandhaltung/neu?haus=2")).status_code == 200  # dort bearbeiten
        assert (await client.get("/haeuser/2/bearbeiten")).status_code == 404  # das Objekt dort nur lesen
        assert (await client.get("/zaehler?haus=2")).status_code == 404 and (await client.get("/zaehler")).status_code == 200
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        # bei der Rolle Leser wird aus „bearbeiten“ „lesen“
        async with engine.connect() as conn:
            reader = (await conn.execute(text("SELECT id FROM users WHERE username = 'gast'"))).scalar_one()
        assert (await client.form(f"/einstellungen/benutzer/{reader}/haeuser", {"r_1_objekt": "w"})).status_code == 303
        async with engine.connect() as conn:
            assert [tuple(row) for row in await conn.execute(text(
                "SELECT house_id, module, write FROM user_houses WHERE user_id = :u"), {"u": reader})] == [
                    (1, "objekt", False)]
        again = await client.form(f"/einstellungen/benutzer/{user_id}/haeuser", {"all_houses": "1", "r_1_objekt": "r"})
        assert again.status_code == 303
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT all_houses FROM users WHERE id = :u"), {"u": user_id})).scalar_one() is True
    async with make_client(engine, tmp_path) as client:
        await client.login("neu")
        assert (await client.get("/haeuser/3")).status_code == 200


# --- Rechte je Modul --------------------------------------------------------------------------------------------------

# Felder eines Formulars, die in ein anderes Modul greifen (vorhandenes Dokument oder Verzeichnis wählen, einem
# Mietverhältnis zuordnen): Ohne dieses Modul lehnt der Server sie ab.
CROSS_FIELDS = {"document_id", "invoice_id", "document_ids", "folders", "lease_id", "loeschen", "json"}


def link_name(table: str, column: str) -> str:
    """Name des Dokuments, das im eigenen Haus an genau diesem Verweis hängt."""
    return f"Verweis {table} {column}.pdf"


async def by_module(engine, tmp_path) -> dict:
    """Wie prepared; dazu hängt im eigenen Haus an jedem Verweis aus access.LINKS ein eigenes Dokument (mit Datei und
    Vorschaubild), und jeder Text des eigenen Hauses trägt die Marke seines Moduls. Dokumente, die an einem Eintrag
    hängen, bleiben ohne Marke: Ihr Name darf dort stehen. Zurück kommt found mit "links" (Verweis -> Dokument),
    "plain" (ein Dokument des Hauses ohne Verweis) und "own_free" (Unterzeilen des eigenen Hauses)."""
    found = await prepared(engine, tmp_path)
    own, upload_dir, today = found["own"], make_settings(tmp_path).upload_dir, date.today()
    targets = {  # Verweis -> (SQL, das ihn auf das Dokument :d setzt)
        ("bookings", "document_id"): "UPDATE bookings SET document_id = :d WHERE id = :booking",
        ("booking_documents", "document_id"): "INSERT INTO booking_documents (booking_id, document_id) VALUES (:booking, :d)",
        ("claims", "document_id"): "UPDATE claims SET document_id = :d WHERE id = :claim",
        ("nk_positions", "document_id"): "UPDATE nk_positions SET document_id = :d WHERE id = (SELECT min(id) FROM "
                                         "nk_positions WHERE statement_id = :statement)",
        ("nk_results", "document_id"): "INSERT INTO nk_results (statement_id, unit_id, lease_id, tenant, days, costs, "
                                       "advances, balance, document_id) VALUES (:statement, :unit, :lease, 'Mieter', 365, "
                                       "100, 90, -10, :d)",
        ("meters", "swap_document_id"): "UPDATE meters SET swap_document_id = :d WHERE id = :meter",
        ("meter_readings", "document_id"): "UPDATE meter_readings SET document_id = :d WHERE id = (SELECT min(id) FROM "
                                           "meter_readings WHERE meter_id = :meter)",
        ("lease_terms", "document_id"): "UPDATE lease_terms SET document_id = :d WHERE id = (SELECT min(id) FROM "
                                        "lease_terms WHERE lease_id = :lease)",
        ("reminders", "document_id"): "UPDATE reminders SET document_id = :d WHERE id = :reminder",
        ("works", "invoice_id"): "UPDATE works SET invoice_id = :d WHERE id = :work",
        ("work_documents", "document_id"): "INSERT INTO work_documents (work_id, document_id) VALUES (:work, :d)",
    }
    assert set(targets) == {(table, column) for table, column, _, _ in access.LINKS}
    numbers = {kind: own[kind] for kind in ("booking", "claim", "statement", "unit", "lease", "meter", "reminder", "work")}
    links = {}
    async with engine.begin() as conn:
        if not (await conn.execute(text("SELECT count(*) FROM nk_positions WHERE statement_id = :s"),
                                   {"s": own["statement"]})).scalar_one():
            await conn.execute(text("INSERT INTO nk_positions (statement_id, name, dist_key, amount) VALUES "
                                    "(:s, 'Müllabfuhr', 'flaeche', 480)"), {"s": own["statement"]})
        for (table, column), statement in targets.items():
            document_id = await docs.store(conn, upload_dir, scope=access.ALL, name=link_name(table, column),
                                           data=b"%PDF-1.4 kein echtes PDF", house_id=OWN, unit_id=None,
                                           category="rechnung")
            changed = await conn.execute(text(statement), {"d": document_id, **numbers})
            assert changed.rowcount == 1, (table, column)
            links[table, column] = document_id
        found["plain"] = await docs.store(conn, upload_dir, scope=access.ALL, name="Ohne Verweis.pdf",
                                          data=b"%PDF-1.4 kein echtes PDF", house_id=OWN, unit_id=None,
                                          category="vertrag")
        await conn.execute(text("INSERT INTO document_thumbs (document_id, image) SELECT id, :i FROM documents "
                                "WHERE house_id = :own ON CONFLICT DO NOTHING"), {"i": b"\xff\xd8\xff\xd9", "own": OWN})
        # die Marken der Module; ein Dokument an einem Eintrag behält seinen Namen
        linked = " OR ".join(f"EXISTS (SELECT 1 FROM {table} x WHERE x.{column} = t.id)"
                             for table, column, _, _ in access.LINKS)
        for table, (house, columns) in HOUSE_OF.items():
            for column in columns:
                if (table, column) in LABELS:
                    continue
                extra = f" AND NOT ({linked})" if (table, column) == ("documents", "name") else ""
                await conn.execute(text(
                    f"UPDATE {table} t SET {column} = {column} || :mark WHERE ({house}) = :own{extra}"),
                    {"own": OWN, "mark": f" {MODULE_MARK[TABLE_MODULE[table]]}"})
        await conn.execute(text(
            f"UPDATE documents t SET path = :mark || path WHERE share_id IS NOT NULL AND house_id = :own "
            f"AND NOT ({linked})"), {"own": OWN, "mark": MODULE_MARK["dokumente"]})
        # ein Verzeichnis der Dokumente an der eigenen Arbeit: Es gehört zu den Dokumenten
        await conn.execute(text("INSERT INTO work_folders (work_id, root, folder) VALUES (:w, :r, :f)"),
                           {"w": own["work"], "r": str(found["share"]), "f": f"{MODULE_MARK['dokumente']}Ordner own"})
        found["own_free"] = {name: await _first(conn, table, OWN) for name, table in FREE_TABLE.items()}
        # in jedem Modul steht im eigenen Haus etwas mit Marke
        for module, mark in MODULE_MARK.items():
            total = 0
            for table, (house, columns) in HOUSE_OF.items():
                for column in columns:
                    if TABLE_MODULE[table] == module:
                        total += (await conn.execute(text(
                            f"SELECT count(*) FROM {table} t WHERE ({house}) = :own AND {column} LIKE :m"),
                            {"own": OWN, "m": f"%{mark}%"})).scalar_one()
            assert total, module
    found["links"], found["today"] = links, today
    assert all(found["own_free"].values()), found["own_free"]
    return found


def forbidden(module: str) -> list[str]:
    """Was in keiner Antwort stehen darf, wenn der Benutzer nur dieses Modul hat: die Marken der anderen Module und
    die Namen der Dokumente, die an Einträgen anderer Module hängen (mit dem Modul Dokumente sieht er jeden Namen)."""
    words = [mark for other, mark in MODULE_MARK.items() if other != module]
    if module != "dokumente":
        words += [link_name(table, column) for table, column, other, _ in access.LINKS if other != module]
    return words


async def answers(client, pages) -> dict[str, tuple[int, str]]:
    result = {}
    for page in pages:
        response = await client.get(page)
        result[page] = (response.status_code, body_of(response))
    return result


def leaks(found_answers: dict, words: list[str]) -> list[tuple[str, str, str]]:
    return [(page, word, content[max(content.find(word) - 160, 0):content.find(word) + 40])
            for page, (_, content) in found_answers.items() for word in words if word in content]


async def checksum(engine, tables) -> dict[str, str]:
    """Je Tabelle eine Prüfsumme über alle Zeilen (auch die des eigenen Hauses)."""
    async with engine.connect() as conn:
        return {table: (await conn.execute(text(
            f"SELECT count(*) || ':' || md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {table} t"
        ))).scalar_one() for table in sorted(tables)}


def post_routes(found: dict) -> list[tuple[str, str]]:
    """Jede Route zum Ändern mit den Nummern des eigenen Hauses: (Muster, Adresse)."""
    own = {**{name: found["own"][kind] for name, kind in access.PATH_KINDS.items()}, **found["own_free"]}
    return [(route.path, route.path.format(**{name: own.get(name, 1) for name in route.param_convertors}))
            for route in api_routes() if "POST" in route.methods and _role(route) is not None]


async def test_nur_instandhaltung_lesen_wie_im_beispiel_des_anwenders(engine, tmp_path):
    """„Leserechte auf Instandhaltung, aber keine Rechte auf das Objekt und die Dokumente, welche nicht verlinkt
    sind“: Der Benutzer sieht die Arbeiten des Hauses und öffnet, was an ihnen hängt – sonst nichts, und er ändert
    nichts, obwohl seine Rolle Verwalter ist."""
    found = await by_module(engine, tmp_path)
    own, links = found["own"], found["links"]
    await limit(engine, "teil", (OWN,), {"instandhaltung": False})
    everything = await checksum(engine, HOUSE_OF)
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        for page in ("/instandhaltung", "/taetigkeiten", "/taetigkeiten/export", f"/instandhaltung/{own['work']}",
                     f"/instandhaltung?haus={OWN}", "/", "/fristen"):
            assert (await client.get(page)).status_code == 200, page
        work = (await client.get(f"/instandhaltung/{own['work']}")).text
        assert MODULE_MARK["instandhaltung"] in work and "Lindenstraße 12" in work
        assert link_name("works", "invoice_id") in work and link_name("work_documents", "document_id") in work
        # Haus und Wohnung sind Beschriftung, kein Verweis; nichts führt auf die Dokumentenseite oder zum Ändern
        assert not re.search(r'href="/(haeuser|wohnungen|dokumente\?|buchungen|zaehler|nebenkosten)', work)
        assert "/bearbeiten" not in work and "Einzelheiten" not in work
        assert MODULE_MARK["instandhaltung"] in (await client.get("/taetigkeiten/export")).text
        # die Rechnung und das weitere Dokument der Arbeit: Datei und Vorschaubild
        for key in (("works", "invoice_id"), ("work_documents", "document_id")):
            assert (await client.get(f"/dokumente/{links[key]}/datei")).status_code == 200, key
            assert (await client.get(f"/dokumente/{links[key]}/vorschau.jpg")).status_code == 200, key
            assert (await client.get(f"/dokumente?d={links[key]}")).status_code == 403, key
        # nicht verlinkt, oder an einem Eintrag eines anderen Moduls: gibt es für ihn nicht
        hidden = [found["plain"], own["document"], *(number for key, number in links.items() if not key[0].startswith("work"))]
        for number in hidden:
            assert (await client.get(f"/dokumente/{number}/datei")).status_code == 404, number
            assert (await client.get(f"/dokumente/{number}/vorschau.jpg")).status_code == 404, number
        for page in (f"/haeuser/{OWN}", "/haeuser", f"/wohnungen/{own['unit']}", "/wohnungen", "/dokumente",
                     f"/dokumente?haus={OWN}", "/buchungen", "/buchungen/mieten", "/buchungen/offen", "/buchungen/export",
                     "/nebenkosten", f"/nebenkosten/{own['statement']}", "/zaehler", f"/zaehler/{own['meter']}",
                     "/statistiken", "/statistiken/export", f"/wohnungen/{own['unit']}/ergebnis.csv"):
            assert (await client.get(page)).status_code == 403, page
        for page in (f"/instandhaltung/{found['foreign']['work']}", f"/instandhaltung?haus={found['foreign']['house']}",
                     f"/instandhaltung/{own['work']}/bearbeiten", "/instandhaltung/neu",
                     f"/dokumente/{found['foreign']['document']}/datei", f"/dokumente/{NOWHERE}/datei"):
            assert (await client.get(page)).status_code in (403, 404), page
        # die Navigation nennt nur sein Modul, der Schnellzugriff findet nichts aus den anderen
        home = (await client.get("/")).text
        assert 'href="/instandhaltung"' in home
        assert not re.search(r'href="/(haeuser|wohnungen|buchungen|nebenkosten|dokumente|zaehler|statistiken)', home)
        assert (await client.get("/schnellzugriff?q=lin")).json() == {"groups": []}
        assert (await client.get("/schnellzugriff?q=Verweis")).json() == {"groups": []}
        # in keiner Antwort steht etwas aus einem anderen Modul des Hauses
        got = await answers(client, urls(found))
        assert all(status in (200, 403, 404) for status, _ in got.values()), {
            page: status for page, (status, _) in got.items() if status not in (200, 403, 404)}
        found_leaks = leaks(got, [*forbidden("instandhaltung"), MARK, LOOSE])
        assert not found_leaks, (found_leaks[:5], len(found_leaks))
        assert sum(status == 200 for status, _ in got.values()) >= 8
        # kein Schreibweg kommt an
        wrong = []
        for _, target in post_routes(found):
            response = await client.form(target, {})
            if response.status_code not in (403, 404):
                wrong.append((target, response.status_code))
        for url, data in _cases(own, {**own, "folder": "Ordner own"}, found["share"]):
            response = await _send(client, url, data)
            if response.status_code not in (403, 404):
                wrong.append((url, sorted(data), response.status_code))
        assert not wrong, wrong
    assert await checksum(engine, HOUSE_OF) == everything


async def test_jedes_modul_allein_zeigt_nichts_aus_den_anderen(engine, tmp_path):
    """Reihum hat der Benutzer genau ein Modul (lesen) am eigenen Haus: Keine Antwort enthält die Marke eines anderen
    Moduls oder den Namen eines Dokuments, das an einem Eintrag eines anderen Moduls hängt; öffnen lässt sich genau,
    was an den eigenen Einträgen hängt."""
    found = await by_module(engine, tmp_path)
    pages, links = urls(found), found["links"]
    lists = {"objekt": "/haeuser", "buchungen": "/buchungen", "nebenkosten": "/nebenkosten", "zaehler": "/zaehler",
             "dokumente": "/dokumente", "instandhaltung": "/instandhaltung"}
    async with make_client(engine, tmp_path) as client:  # Gegenprobe: Mit allen Modulen steht jede Marke und jeder Name da
        await client.login("gast")
        got = await answers(client, pages)
        text_of_all = "\n".join(content for _, content in got.values())
        missing = [word for word in (*MODULE_MARK.values(), *(link_name(table, column) for table, column in links))
                   if word not in text_of_all]
        assert not missing, missing
    everything = await checksum(engine, HOUSE_OF)
    for module in access.MODULES:
        await limit(engine, "gast", (OWN,), {module: False})
        async with make_client(engine, tmp_path) as client:
            await client.login("gast")
            got = await answers(client, pages)
            bad = {page: status for page, (status, _) in got.items() if status not in (200, 403, 404)}
            assert not bad, (module, bad)
            found_leaks = leaks(got, [*forbidden(module), MARK, LOOSE])
            assert not found_leaks, (module, found_leaks[:5], len(found_leaks))
            # das eigene Modul ist da, mit seinen Texten; die Listen der anderen sind zu
            assert MODULE_MARK[module] in "\n".join(content for _, content in got.values()), module
            for other, page in lists.items():
                assert got[page][0] == (200 if other == module else 403), (module, page)
            assert got["/"][0] == 200 and got["/fristen"][0] == 200
            # Dokumente: mit dem Modul Dokumente jedes des Hauses, sonst genau die an den eigenen Einträgen
            for (table, column), number in links.items():
                expected = 200 if module in ("dokumente", TABLE_MODULE[table]) else 404
                for part in ("datei", "vorschau.jpg"):
                    status = (await client.get(f"/dokumente/{number}/{part}")).status_code
                    assert status == expected, (module, table, column, part, status)
            plain = (await client.get(f"/dokumente/{found['plain']}/datei")).status_code
            assert plain == (200 if module == "dokumente" else 404), module
            assert (await client.get(f"/dokumente/{found['foreign']['document']}/datei")).status_code == 404
            # lesen heißt nicht ändern
            wrong = [(target, status) for target, status in [
                (target, (await client.form(target, {})).status_code) for _, target in post_routes(found)]
                if status not in (403, 404)]
            assert not wrong, (module, wrong)
    assert await checksum(engine, HOUSE_OF) == everything


@pytest.mark.parametrize("module", list(access.MODULES))
async def test_bearbeiten_in_einem_modul_schreibt_nur_dort(engine, tmp_path, module):
    """Der Benutzer bearbeitet genau ein Modul am eigenen Haus: Die Schreibwege dieses Moduls kommen an, die aller
    anderen nicht, und die Zeilen der anderen Module sind danach unverändert."""
    found = await by_module(engine, tmp_path)
    own = found["own"]
    await limit(engine, "teil", (OWN,), {module: True})
    others = [table for table in HOUSE_OF if TABLE_MODULE[table] != module]
    before, mine = await checksum(engine, others), await checksum(engine, set(HOUSE_OF) - set(others))
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        wrong = []
        for pattern, target in post_routes(found):
            if access.module_of(pattern, "POST") == module:
                continue
            response = await client.form(target, {})
            if response.status_code not in (403, 404):
                wrong.append((target, response.status_code))
        cases = _cases(own, {**own, "folder": "Ordner own"}, found["share"])
        patterns = sorted({pattern for pattern, _ in post_routes(found)}, key=len, reverse=True)

        def module_for(url: str) -> str:
            route = next(pattern for pattern in patterns if re.fullmatch(re.sub(r"\{[^}]+\}", r"[^/]+", pattern), url))
            return access.module_of(route, "POST")

        arrived = 0
        for url, data in cases:
            response = await _send(client, url, data)
            if module_for(url) != module:
                if response.status_code not in (403, 404):
                    wrong.append((url, sorted(data), response.status_code))
            elif response.status_code in (200, 303, 422):
                arrived += response.status_code == 303
            elif not (response.status_code == 404 and CROSS_FIELDS & set(data)):
                wrong.append((url, sorted(data), response.status_code))
        assert not wrong, wrong
        assert arrived >= 1, arrived
        # die Seiten zum Ändern des eigenen Moduls gibt es, die der anderen nicht
        forms = {"objekt": f"/haeuser/{OWN}/bearbeiten", "buchungen": "/buchungen/neu", "zaehler": "/zaehler/neu",
                 "nebenkosten": f"/nebenkosten/{own['statement']}", "instandhaltung": "/instandhaltung/neu",
                 "dokumente": f"/dokumente?d={own['document']}"}
        for other, page in forms.items():
            if other in ("nebenkosten", "dokumente"):  # Seiten zum Lesen und Ändern zugleich
                continue
            assert (await client.get(page)).status_code == (200 if other == module else 403), (module, page)
    after = await checksum(engine, others)
    assert after == before, (module, [table for table in before if before[table] != after[table]])
    assert await checksum(engine, set(HOUSE_OF) - set(others)) != mine, module


async def _grow(conn, found: dict, skip: str, step: int) -> None:
    """Im eigenen Haus kommt in jedem Modul außer skip etwas dazu – nichts, wovon ein anderes Modul fachlich abhängt
    (Flächen, Mieten und Mietzeiten bleiben, wie sie sind)."""
    own, today = found["own"], date.today()
    if skip != "buchungen":
        await ledger.save(conn, None, scope=access.ALL, booked_on=today - timedelta(days=4), house_id=OWN,
                          unit_id=own["unit"], category="reparatur", amount=Decimal("1234.56") + step, label="Zusatz",
                          party="Firma Zusatz", user_id=None)
        await conn.execute(text("INSERT INTO claims (house_id, unit_id, debtor, kind, label, amount, due_on) VALUES "
                                "(:h, :u, 'Zusatz', 'schaden', 'Zusatz', 555, :d)"),
                           {"h": OWN, "u": own["unit"], "d": today - timedelta(days=60)})
    if skip != "instandhaltung":
        await conn.execute(text("INSERT INTO works (house_id, done_on, kind, title, hours, rate) SELECT :h, :d, kind, "
                                "'Zusatz', 5, 40 FROM works LIMIT 1"), {"h": OWN, "d": today - timedelta(days=2)})
    if skip != "zaehler":
        await conn.execute(text("INSERT INTO meter_readings (meter_id, read_on, value) VALUES (:m, :d, 999999)"),
                           {"m": own["meter"], "d": date(1990 + step, 1, 1)})
        await conn.execute(text("UPDATE meters SET calibrated_until = :d, note = note || ' Zusatz' WHERE house_id = :h"),
                           {"d": today + timedelta(days=10 + step), "h": OWN})
    if skip != "dokumente":
        await conn.execute(text(
            "INSERT INTO documents (path, name, ext, state, house_id, category) VALUES (:p, 'Zusatz.pdf', 'pdf', 'ok', "
            ":h, 'rechnung')"), {"p": f"zusatz{step}.pdf", "h": OWN})
    if skip != "nebenkosten":
        await nk.create(conn, scope=access.ALL, house_id=OWN, start=date(2000 + step, 1, 1), end=date(2000 + step, 12, 31),
                        user_id=None)
        await conn.execute(text("UPDATE nk_positions SET name = name || ' Zusatz' WHERE statement_id = :s"),
                           {"s": own["statement"]})
    if skip != "objekt":
        await conn.execute(text("INSERT INTO reminders (title, due_on, house_id) VALUES ('Zusatz', :d, :h)"),
                           {"d": today + timedelta(days=3), "h": OWN})
        await conn.execute(text("UPDATE houses SET notes = notes || ' Zusatz', energy_valid = :d WHERE id = :h"),
                           {"d": today + timedelta(days=20 + step), "h": OWN})
        await conn.execute(text("UPDATE house_owners SET note = note || ' Zusatz' WHERE house_id = :h"), {"h": OWN})
        await conn.execute(text("UPDATE leases SET phone = phone || ' 0', notes = notes || ' Zusatz' WHERE id = :l"),
                           {"l": own["lease"]})
        await portal.start_thread(conn, own["lease"], subject=f"Zusatz {step}", topic="allgemein", body="Zusatz",
                                  user=None, from_tenant=True)


async def test_antworten_eines_moduls_haengen_nicht_an_den_anderen(engine, tmp_path):
    """Kommen in den anderen Modulen desselben Hauses Daten dazu, bleibt jede Antwort eines Benutzers gleich, der nur
    ein Modul hat."""
    found = await by_module(engine, tmp_path)
    pages = urls(found)
    for step, module in enumerate(access.MODULES):
        await limit(engine, "gast", (OWN,), {module: False})
        async with make_client(engine, tmp_path) as client:
            await client.login("gast")
            before = await answers(client, pages)
            async with engine.begin() as conn:
                await _grow(conn, found, module, step)
            after = await answers(client, pages)
        changed = [difference(page, before[page], after[page]) for page in pages if before[page] != after[page]]
        assert not changed, f"nur {module}:\n" + "\n\n".join(changed[:5]) + f"\n({len(changed)} Seiten)"
    await limit(engine, "gast", (OWN,))
    async with make_client(engine, tmp_path) as client:  # Gegenprobe: Mit allen Modulen steht das Neue da
        await client.login("gast")
        assert "Zusatz" in (await client.get("/buchungen")).text and "Zusatz" in (await client.get("/instandhaltung")).text
        assert "Zusatz" in (await client.get("/fristen")).text and "Zusatz.pdf" in (await client.get(f"/dokumente?haus={OWN}")).text


async def test_formularteile_aus_anderen_modulen_verlangen_deren_recht(engine, tmp_path):
    """Wer ein Modul bearbeitet, greift aus dessen Formularen nicht in die anderen: keine Buchung aus einer Arbeit ohne
    die Buchungen, aus der Abrechnung keine gebuchten Beträge, Zählerstände, Schreiben mit Mieternamen oder Mietstände
    ohne das jeweilige Modul. Hochladen im eigenen Formular bleibt erlaubt."""
    found = await by_module(engine, tmp_path)
    statement = found["own"]["statement"]
    day = (date.today() - timedelta(days=30)).isoformat()
    bill = {"target": f"h:{OWN}", "done_on": day, "kind": "reparatur", "title": "Rohrbruch", "external": "1",
            "amount": "250", "party": "Firma", "book": "1"}
    async with engine.connect() as conn:
        bookings = (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one()
        documents = (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one()
    await limit(engine, "teil", (OWN,), {"instandhaltung": True})
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        form = (await client.get("/instandhaltung/neu")).text
        assert '"bookable": []' in form.replace("&#34;", '"') and '"library": []' in form.replace("&#34;", '"')
        assert (await client.form("/instandhaltung", bill)).status_code == 404  # buchen: Modul Buchungen
        # die Rechnung im Formular der Arbeit hochladen: erlaubt, und er sieht sie danach an der Arbeit
        saved = await client.post("/instandhaltung", data={"csrf_token": client.csrf, **bill, "book": ""},
                                  files={"invoice_file": ("Rechnung Rohrbruch.pdf", b"%PDF-1.4 Probe", "application/pdf")})
        assert saved.status_code == 303, saved.text[:300]
        listing = (await client.get("/instandhaltung")).text
        assert "Rohrbruch" in listing and "Rechnung Rohrbruch.pdf" in listing
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one() == bookings
        assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == documents + 1
        assert (await conn.execute(text("SELECT count(*) FROM works WHERE title = 'Rohrbruch' AND invoice_id IS NOT NULL "
                                        "AND booking_id IS NULL"))).scalar_one() == 1
    # Abrechnung: bearbeiten ja, aber nichts aus Buchungen, Zählern, Objekt und Dokumenten
    await limit(engine, "teil", (OWN,), {"nebenkosten": True})
    before = await checksum(engine, [table for table in HOUSE_OF if TABLE_MODULE[table] != "nebenkosten"])
    async with engine.connect() as conn:
        lease = (await conn.execute(text(
            "SELECT l.id FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = :h ORDER BY l.id LIMIT 1"),
            {"h": OWN})).scalar_one()
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        for step in (1, 2, 3, 4):
            page = (await client.get(f"/nebenkosten/{statement}?schritt={step}")).text
            assert MODULE_MARK["objekt"] not in page and "/pdf/" not in page and "Abrechnung abschließen" not in page
            assert "aus Buchungen" not in page and "Verbrauch aus Zählerständen" not in page, step
        assert (await client.form(f"/nebenkosten/{statement}/uebernehmen", {})).status_code == 403
        assert (await client.form(f"/nebenkosten/{statement}/werte", {"zaehler": "1"})).status_code == 403
        assert (await client.get(f"/nebenkosten/{statement}/pdf/{lease}")).status_code == 403
        assert (await client.form(f"/nebenkosten/{statement}/abschliessen", {})).status_code == 403
        assert (await client.form(f"/nebenkosten/{statement}/vorauszahlungen", {})).status_code == 403
        assert (await client.get(f"/nebenkosten/{statement}/belege")).json() == {"items": []}
        assert (await client.form(f"/nebenkosten/{statement}/abschliessen", {"nur_speichern": "1"})).status_code == 303
    assert await checksum(engine, [table for table in HOUSE_OF if TABLE_MODULE[table] != "nebenkosten"]) == before
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT status FROM nk_statements WHERE id = :s"),
                                   {"s": statement})).scalar_one() == "entwurf"
    # mit dem Objekt dazu (lesen) gibt es das Schreiben
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id, module, write) SELECT id, :h, 'objekt', "
                                "false FROM users WHERE username = 'teil'"), {"h": OWN})
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        assert (await client.get(f"/nebenkosten/{statement}/pdf/{lease}")).status_code in (200, 404)
        assert MODULE_MARK["objekt"] in (await client.get(f"/nebenkosten/{statement}?schritt=4")).text


async def test_migration_gibt_bestehenden_zuweisungen_jedes_modul(engine):
    """Rückwärts bleibt je Haus eine Zeile, vorwärts wird daraus jedes Modul mit „bearbeiten“. Läuft in einer
    Transaktion, die am Ende verworfen wird."""
    import importlib.util
    from pathlib import Path

    path = Path(access.__file__).parent / "db" / "migrations" / "versions" / "0013_rechte_je_modul.py"
    spec = importlib.util.spec_from_file_location("migration_0013", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert set(migration.MODULES) == set(access.MODULES)
    first, second = await add_user(engine, "eins", "verwalter"), await add_user(engine, "zwei", "leser")
    async with engine.connect() as conn:
        transaction = await conn.begin()
        houses = (await conn.execute(text("INSERT INTO houses (name) VALUES ('A'), ('B') RETURNING id"))).scalars().all()
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id, module, write) VALUES "
                                "(:a, :h, 'zaehler', false), (:a, :h, 'objekt', true), (:b, :g, 'dokumente', false)"),
                           {"a": first, "b": second, "h": houses[0], "g": houses[1]})
        for statement in migration.DOWNGRADE:
            await conn.execute(text(statement))
        assert sorted(tuple(row) for row in await conn.execute(text("SELECT * FROM user_houses"))) == sorted(
            [(first, houses[0]), (second, houses[1])])
        for statement in migration.UPGRADE:
            await conn.execute(text(statement))
        rows = [tuple(row) for row in await conn.execute(text(
            "SELECT user_id, house_id, module, write FROM user_houses ORDER BY 1, 2, 3"))]
        assert rows == sorted([(first, houses[0], module, True) for module in access.MODULES]
                              + [(second, houses[1], module, True) for module in access.MODULES])
        await transaction.rollback()


async def test_rolle_bleibt_die_obergrenze_und_alle_haeuser_gilt_wie_bisher(engine, tmp_path):
    found = await by_module(engine, tmp_path)
    own = found["own"]
    await add_user(engine, "alle", "verwalter")
    everything = await checksum(engine, HOUSE_OF)
    # ein Leser, bei dem überall „bearbeiten“ steht, schreibt nicht
    async with engine.connect() as conn:
        assert (await conn.execute(text(
            "SELECT count(*), bool_and(h.write) FROM user_houses h JOIN users u ON u.id = h.user_id "
            "WHERE u.username = 'gast'"))).one() == (6, True)
    async with make_client(engine, tmp_path) as client:
        await client.login("gast")
        assert (await client.get("/buchungen")).status_code == 200
        assert (await client.get("/buchungen/neu")).status_code == 403
        assert "/bearbeiten" not in (await client.get(f"/instandhaltung/{own['work']}")).text
        wrong = [(target, status) for target, status in [
            (target, (await client.form(target, {})).status_code) for _, target in post_routes(found)]
            if status not in (403, 404)]
        assert not wrong, wrong
    assert await checksum(engine, HOUSE_OF) == everything
    # die Zuweisung von vor den Modulen (jedes Modul, bearbeiten): Ein Verwalter arbeitet im Haus wie vorher
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        for page in (f"/haeuser/{OWN}", f"/haeuser/{OWN}/bearbeiten", "/buchungen/neu", "/instandhaltung/neu", "/zaehler/neu",
                     f"/nebenkosten/{own['statement']}", f"/dokumente?d={own['document']}", "/statistiken", "/fristen"):
            assert (await client.get(page)).status_code == 200, page
        house = (await client.get(f"/haeuser/{OWN}")).text
        for part in ("Letzte Buchungen", "Instandhaltung", "Dokumente ansehen", "Nebenkostenabrechnung", "Zähler"):
            assert part in house, part
        assert (await client.get(f"/haeuser/{found['foreign']['house']}")).status_code == 404
    # „alle Häuser“ und Administratoren: alles, mit und ohne Zeilen in user_houses
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id, module, write) SELECT id, :h, 'zaehler', "
                                "false FROM users WHERE username IN ('alle', 'chefin')"), {"h": OWN})
    for username in ("alle", "chefin"):
        async with make_client(engine, tmp_path) as client:
            await client.login(username)
            for page in (f"/haeuser/{found['foreign']['house']}", "/buchungen/neu", "/haeuser/neu", "/dokumente",
                         f"/dokumente/{found['plain']}/datei", f"/dokumente/{found['loose']['document']}/datei"):
                assert (await client.get(page)).status_code == 200, (username, page)


def test_abfragen_ohne_filter_fallen_auf():
    """Jede Listen- und Summenfunktion verlangt den Geltungsbereich: Ein vergessener Aufruf ist ein TypeError."""
    import inspect

    from app import claims, estate, meters, works

    wanted = {
        estate: ("houses", "units", "counts", "vacancies", "choices"),
        ledger: ("totals", "by_month", "by_year", "by_house", "by_house_year", "largest_expenses", "listing", "booking",
                 "years", "documents", "earliest", "save"),
        rents: ("month", "unpaid", "unpaid_count"),
        claims: ("listing", "get", "summary", "save", "pay", "rent_arrears"),
        docs: ("search", "roots", "folders", "folder_files", "get", "linked_bookings", "pick_list", "assign", "store",
               "counts"),
        works: ("listing", "summary", "get", "years", "attachments", "documents_by_id", "folder_choices", "recent",
                "save", "set_invoice", "set_documents", "add_documents", "set_folders", "book"),
        meters: ("summary", "save", "swap_document", "due", "readings"),
        nk: ("statements", "positions", "create", "save_positions", "by_house", "by_year", "by_cost_type"),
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
