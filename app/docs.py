"""Dokumente: Volltextsuche, Filter, Zuordnung, Hochladen und Öffnen.

Der Text steht seitenweise in document_pages (deutsche Wortstämme, generierte tsvector-Spalte). Gesucht wird nach
allen Wörtern der Eingabe als Wortanfang: „Wasserschaden“ findet auch „Wasserschadens“ und „Wasserschadenmeldung“.
Ein Treffer im Dateinamen zählt ebenfalls. Je Dokument erscheint die Seite, die am besten passt.
"""

import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from markupsafe import Markup, escape
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import shares
from app.access import Scope
from app.estate import Invalid
from shared import match, smb

CATEGORIES = match.CATEGORIES
SORTS = {"relevanz": "Relevanz", "datum": "Datum", "name": "Name"}
PAGE_SIZE = 25
# Dateien, die im Browser angezeigt werden dürfen; alles andere wird heruntergeladen
INLINE_TYPES = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "gif": "image/gif", "webp": "image/webp", "txt": "text/plain; charset=utf-8"}
MARK_OPEN, MARK_CLOSE = "\x02", "\x03"


def tsquery(query: str) -> str:
    """Eingabe -> Ausdruck für to_tsquery: jedes Wort als Wortanfang, alle müssen vorkommen. Leer, wenn die Eingabe
    kein Wort enthält."""
    terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    return " & ".join(f"{term}:*" for term in terms[:12])


def highlight(snippet: str | None) -> Markup:
    """Ausschnitt mit Markierung: Der Text wird maskiert, nur die Fundstellen bekommen <mark>."""
    if not snippet:
        return Markup("")
    safe = str(escape(re.sub(r"\s+", " ", snippet).strip()))
    return Markup(safe.replace(MARK_OPEN, "<mark>").replace(MARK_CLOSE, "</mark>"))


# Belege, die noch zu buchen sind: Rechnungen und Bescheide ohne Buchung, die an keiner Abrechnung hängen und nicht
# als „bewusst nicht gebucht“ gekennzeichnet sind
UNBOOKED = ("d.category IN ('rechnung', 'bescheid') AND d.no_booking IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.document_id = d.id) "
            "AND NOT EXISTS (SELECT 1 FROM booking_documents bd WHERE bd.document_id = d.id) "
            "AND NOT EXISTS (SELECT 1 FROM nk_positions np WHERE np.document_id = d.id)")


def _filters(*, houses: list[int], unit_id: int | None, categories: list[str], years: list[int], params: dict,
             unassigned: bool = False, unbooked: bool = False) -> str:
    where = " AND d.house_id IS NULL" if unassigned else ""
    if unbooked:
        where += f" AND {UNBOOKED}"
    if houses:
        where += " AND d.house_id = ANY(:houses)"
        params["houses"] = houses
    if unit_id is not None:
        where += " AND d.unit_id = :unit"
        params["unit"] = unit_id
    if categories:
        where += " AND d.category = ANY(:categories)"
        params["categories"] = categories
    if years:
        where += " AND extract(year FROM coalesce(d.doc_date, d.mtime::date, d.added_at::date)) = ANY(:years)"
        params["years"] = years
    return where


async def search(conn: AsyncConnection, query: str, *, scope: Scope, houses: list[int] | None = None,
                 unit_id: int | None = None,
                 categories: list[str] | None = None, years: list[int] | None = None, ocr: bool = True,
                 unassigned: bool = False, unbooked: bool = False, sort: str = "relevanz", offset: int = 0,
                 limit: int = PAGE_SIZE, bookings: Scope | None = None) -> dict:
    """Treffer (oder ohne Eingabe: alle Dokumente) nach Filter, dazu ihre Zahl und die Zahlen je Filterwert.
    bookings: die Häuser, an denen der Benutzer das Modul Buchungen hat (ohne Angabe: dieselben wie scope); nur dort
    steht der gebuchte Betrag am Dokument und greift der Filter „ohne Buchung“."""
    bookings = scope if bookings is None else bookings
    expression = tsquery(query)
    params: dict = {"tsq": expression or "x", "like": f"%{query.strip()}%", "limit": limit, "offset": offset}
    filters = _filters(houses=houses or [], unit_id=unit_id, categories=categories or [], years=years or [], params=params,
                       unassigned=unassigned, unbooked=unbooked)
    if unbooked:
        filters += f" AND {bookings.where('d.house_id', params)}"
    if expression:
        matched = f"""
            WITH q AS (SELECT to_tsquery('german', :tsq) AS query),
            hits AS (
              SELECT p.document_id, p.page, ts_rank_cd(p.tsv, q.query) AS rank,
                     row_number() OVER (PARTITION BY p.document_id ORDER BY ts_rank_cd(p.tsv, q.query) DESC, p.page) AS rn
              FROM document_pages p JOIN documents dd ON dd.id = p.document_id, q
              WHERE numnode(q.query) > 0 AND p.tsv @@ q.query {'' if ocr else "AND dd.state <> 'ocr'"}),
            matched AS (
              SELECT d.id, coalesce(b.rank, 0) + CASE WHEN d.name ILIKE :like THEN 1 ELSE 0 END AS score, b.page
              FROM documents d LEFT JOIN hits b ON b.document_id = d.id AND b.rn = 1
              WHERE (b.document_id IS NOT NULL OR d.name ILIKE :like)"""
    else:
        matched = """
            WITH q AS (SELECT NULL::tsquery AS query),
            matched AS (SELECT d.id, 0::real AS score, NULL::int AS page FROM documents d WHERE true"""
    # die Häuser des Benutzers gehören in die Treffer selbst: Sie gelten auch für die Zahlen der Filter
    matched += f" AND {scope.where('d.house_id', params)}"
    order = {"datum": "coalesce(d.doc_date, d.mtime::date) DESC NULLS LAST, d.name, d.id",
             "name": "lower(d.name), d.id"}.get(sort)
    if order is None:
        order = ("m.score DESC, coalesce(d.doc_date, d.mtime::date) DESC NULLS LAST, d.name, d.id" if expression
                 else "coalesce(d.doc_date, d.mtime::date, d.added_at::date) DESC NULLS LAST, d.name, d.id")
    rows = (await conn.execute(text(f"""
        {matched}{filters})
        SELECT r.*, CASE WHEN r.hit_page IS NOT NULL THEN
                 ts_headline('german', left(p.body, 20000), q.query,
                             'StartSel={MARK_OPEN}, StopSel={MARK_CLOSE}, MaxWords=34, MinWords=16, MaxFragments=1')
               ELSE left(first.body, 220) END AS snippet
        FROM (
          SELECT d.id, d.name, d.ext, d.path, d.share_id, d.size_bytes, d.pages, d.state, d.category, d.doc_date,
                 d.mtime, d.house_id, d.unit_id, d.assigned, d.no_booking, m.page AS hit_page, h.name AS house_name,
                 u.label AS unit_label, s.host, s.share, s.subfolder,
                 (SELECT b.amount FROM bookings b WHERE b.document_id = d.id AND {bookings.where("b.house_id", params)}
                  ORDER BY b.id LIMIT 1) AS booking_amount
          FROM matched m JOIN documents d ON d.id = m.id
          LEFT JOIN houses h ON h.id = d.house_id LEFT JOIN units u ON u.id = d.unit_id
          LEFT JOIN shares s ON s.id = d.share_id
          ORDER BY {order} LIMIT :limit OFFSET :offset) r
        CROSS JOIN q
        LEFT JOIN document_pages p ON p.document_id = r.id AND p.page = r.hit_page
        LEFT JOIN document_pages first ON first.document_id = r.id AND first.page = 1 AND r.hit_page IS NULL"""),
        params)).all()
    # Zahlen für die Filter: über alle Treffer der Eingabe, ohne die gewählten Filter
    facet_params = {key: value for key, value in params.items()
                    if key in ("tsq", "like") or key.startswith("scope_houses")}
    facet_rows = (await conn.execute(text(f"""
        {matched})
        SELECT d.category, d.house_id, extract(year FROM coalesce(d.doc_date, d.mtime::date, d.added_at::date))::int AS year,
               count(*) AS n, grouping(d.category) AS g_cat, grouping(d.house_id) AS g_house
        FROM matched m JOIN documents d ON d.id = m.id
        GROUP BY GROUPING SETS ((d.category), (d.house_id), (extract(year FROM coalesce(d.doc_date, d.mtime::date, d.added_at::date))))"""),
        facet_params)).all()
    facets: dict = {"category": {}, "house": {}, "year": {}}
    for row in facet_rows:
        if row.g_cat == 0:
            facets["category"][row.category] = row.n
        elif row.g_house == 0:
            facets["house"][row.house_id] = row.n
        elif row.year is not None:
            facets["year"][row.year] = row.n
    total = (await conn.execute(text(f"{matched}{filters}) SELECT count(*) FROM matched"),
                                {k: v for k, v in params.items() if k not in ("limit", "offset")})).scalar_one()
    return {"rows": rows, "total": total, "facets": facets, "searched": bool(expression)}


# --- Ordneransicht: die Dokumente so, wie sie in den Speicherorten liegen -------------------------------------------

LOCAL_ROOT = "ablage"  # was hochgeladen oder von der Anwendung erzeugt wurde
LOCAL_NAME = "Ablage der Anwendung"
UNASSIGNED = "Ohne Zuordnung"
FOLDER_PAGE = 50
# Ordner einer Datei: in einer Freigabe ihr Pfad ohne den Namen. Die Ablage hat keine Ordner; dort steht das Haus dafür.
DIR = ("CASE WHEN d.share_id IS NULL THEN coalesce(h.name, 'Ohne Zuordnung') "
       "WHEN strpos(d.path, '/') > 0 THEN regexp_replace(d.path, '/[^/]*$', '') ELSE '' END")


async def roots(conn: AsyncConnection, *, scope: Scope) -> list[dict]:
    """Oberste Ebene: jeder Speicherort, dazu die Ablage der Anwendung, wenn dort etwas liegt. Wer nur einzelne Häuser
    hat, sieht nur die Speicherorte, in denen Dokumente seiner Häuser liegen."""
    params: dict = {}
    seen = scope.where("d.house_id", params)
    found = [{"key": str(row.id), "name": row.name, "count": row.n} for row in await conn.execute(text(
        f"SELECT s.id, s.name, (SELECT count(*) FROM documents d WHERE d.share_id = s.id AND {seen}) AS n "
        "FROM shares s ORDER BY lower(s.name), s.id"), params) if row.n or not scope.limited]
    local = (await conn.execute(text(
        f"SELECT count(*) FROM documents d WHERE d.share_id IS NULL AND {seen}"), params)).scalar_one()
    if local or not found:
        found.append({"key": LOCAL_ROOT, "name": LOCAL_NAME, "count": local})
    return found


def _root(root: str, params: dict) -> str:
    if root == LOCAL_ROOT:
        return "d.share_id IS NULL"
    params["share"] = int(root)
    return "d.share_id = :share"


async def folders(conn: AsyncConnection, root: str, *, scope: Scope) -> dict[str, int]:
    """Ordner eines Speicherorts mit der Zahl der Dateien, die direkt darin liegen ('' ist die oberste Ebene)."""
    params: dict = {}
    rows = await conn.execute(text(
        f"SELECT {DIR} AS dir, count(*) AS n FROM documents d LEFT JOIN houses h ON h.id = d.house_id "
        f"WHERE {_root(root, params)} AND {scope.where('d.house_id', params)} GROUP BY 1"), params)
    return {row.dir: row.n for row in rows}


def tree(direct: dict[str, int], current: str) -> tuple[list[dict], list[dict], str]:
    """Aus den Ordnern mit Dateien: der Baum für die Seitenleiste (aufgeklappt entlang des gewählten Ordners), die
    Unterordner des gewählten Ordners und der gewählte Ordner selbst ('' wenn es ihn nicht gibt). Die Zahl an einem
    Ordner zählt alle Dateien darunter."""
    totals: dict[str, int] = {}
    for folder, count in direct.items():
        parts = folder.split("/") if folder else []
        for depth in range(1, len(parts) + 1):
            key = "/".join(parts[:depth])
            totals[key] = totals.get(key, 0) + count
    if current not in totals:
        current = ""
    children: dict[str, list[str]] = {}
    for key in totals:
        children.setdefault(key.rsplit("/", 1)[0] if "/" in key else "", []).append(key)
    for keys in children.values():
        keys.sort(key=lambda key: (key == UNASSIGNED, key.rsplit("/", 1)[-1].lower()))
    nodes: list[dict] = []

    def walk(parent: str, depth: int) -> None:
        for key in children.get(parent, []):
            on_path = current == key or current.startswith(key + "/")
            nodes.append({"path": key, "name": key.rsplit("/", 1)[-1], "count": totals[key], "depth": depth,
                          "current": key == current})
            if on_path:
                walk(key, depth + 1)

    walk("", 0)
    below = [{"path": key, "name": key.rsplit("/", 1)[-1], "count": totals[key]} for key in children.get(current, [])]
    return nodes, below, current


async def folder_files(conn: AsyncConnection, root: str, folder: str, *, scope: Scope, offset: int = 0,
                       limit: int = FOLDER_PAGE, bookings: Scope | None = None) -> tuple[list, int]:
    """Die Dateien, die direkt in einem Ordner liegen, nach Namen. bookings: die Häuser, an denen der Benutzer das
    Modul Buchungen hat (ohne Angabe: dieselben wie scope); nur dort steht der gebuchte Betrag dabei."""
    params: dict = {"dir": folder}
    bookings = scope if bookings is None else bookings
    source = (f"FROM documents d LEFT JOIN houses h ON h.id = d.house_id LEFT JOIN units u ON u.id = d.unit_id "
              f"WHERE {_root(root, params)} AND {DIR} = :dir AND {scope.where('d.house_id', params)}")
    rows = (await conn.execute(text(
        "SELECT d.id, d.name, d.ext, d.pages, d.state, d.category, d.doc_date, d.mtime, d.house_id, d.unit_id, d.no_booking, "
        "NULL::int AS hit_page, NULL::text AS snippet, h.name AS house_name, u.label AS unit_label, "
        f"(SELECT b.amount FROM bookings b WHERE b.document_id = d.id AND {bookings.where('b.house_id', params)} "
        "ORDER BY b.id LIMIT 1) AS booking_amount "
        f"{source} ORDER BY lower(d.name), d.id LIMIT :limit OFFSET :offset"),
        {**params, "limit": limit, "offset": offset})).all()
    total = (await conn.execute(text(f"SELECT count(*) {source}"), params)).scalar_one()
    return list(rows), total


def location(row) -> tuple[str, str]:
    """(Speicherort, Ordner) eines Dokuments, wie die Ordneransicht sie führt."""
    if row.share_id is None:
        return LOCAL_ROOT, row.house_name or UNASSIGNED
    return str(row.share_id), row.path.rsplit("/", 1)[0] if "/" in row.path else ""


async def get(conn: AsyncConnection, document_id: int, *, scope: Scope, tenants: Scope | None = None):
    """Ein Dokument; None auch, wenn der Benutzer es nicht sehen darf (fremdes Haus oder ohne Haus). tenants: die
    Häuser, an denen er das Modul Objekt hat (ohne Angabe: dieselben wie scope); nur dort kommt der Name des Mieters
    mit."""
    params = {"id": document_id}
    named = (scope if tenants is None else tenants).where("d.house_id", params)
    return (await conn.execute(text(f"""
        SELECT d.*, h.name AS house_name, u.label AS unit_label, s.name AS share_name, s.host, s.share, s.subfolder,
               (SELECT l.tenant FROM leases l WHERE l.unit_id = d.unit_id AND (l.end_on IS NULL OR l.end_on >= current_date)
                AND {named} ORDER BY l.start_on, l.id LIMIT 1) AS tenant,
               (SELECT l.tenant FROM leases l WHERE l.id = d.lease_id AND {named}) AS lease_tenant,
               EXISTS (SELECT 1 FROM document_thumbs t WHERE t.document_id = d.id) AS has_thumb
        FROM documents d LEFT JOIN houses h ON h.id = d.house_id LEFT JOIN units u ON u.id = d.unit_id
        LEFT JOIN shares s ON s.id = d.share_id
        WHERE d.id = :id AND {scope.where("d.house_id", params)}"""), params)).one_or_none()


async def linked_bookings(conn: AsyncConnection, document_id: int, *, scope: Scope) -> list:
    params = {"id": document_id}
    return (await conn.execute(text(
        "SELECT b.id, b.booked_on, b.label, b.amount FROM bookings b WHERE (b.document_id = :id OR b.id IN "
        f"(SELECT booking_id FROM booking_documents WHERE document_id = :id)) AND {scope.where('b.house_id', params)} "
        "ORDER BY b.booked_on, b.id"), params)).all()


async def for_unit(conn: AsyncConnection, unit_id: int, limit: int = 6) -> tuple[list, int]:
    rows = (await conn.execute(text(
        "SELECT d.id, d.name, d.ext, d.category, d.pages, d.doc_date, d.mtime, d.state, d.path, d.share_id, "
        "(SELECT l.tenant FROM leases l WHERE l.id = d.lease_id) AS lease_tenant, "
        "EXISTS (SELECT 1 FROM bookings b WHERE b.document_id = d.id) AS booked FROM documents d "
        "WHERE d.unit_id = :u ORDER BY coalesce(d.doc_date, d.mtime::date, d.added_at::date) DESC NULLS LAST, d.name, "
        "d.id LIMIT :limit"), {"u": unit_id, "limit": limit})).all()
    total = (await conn.execute(text("SELECT count(*) FROM documents WHERE unit_id = :u"), {"u": unit_id})).scalar_one()
    return rows, total


async def pick_list(conn: AsyncConnection, house_id: int, query: str = "", limit: int = 20, *, scope: Scope) -> list:
    """Dokumente eines Hauses zur Auswahl als Beleg (Buchung, Kostenposition); dazu die ohne Zuordnung, für
    Benutzer mit allen Häusern."""
    if not scope.allows(house_id):
        return []
    params = {"h": house_id, "limit": limit, "q": f"%{query.strip()}%", "free": not scope.limited}
    return (await conn.execute(text(
        "SELECT d.id, d.name, d.category, d.doc_date, u.label AS unit_label FROM documents d "
        "LEFT JOIN units u ON u.id = d.unit_id WHERE (d.house_id = :h OR (d.house_id IS NULL AND :free)) "
        "AND d.name ILIKE :q "
        "ORDER BY (d.house_id IS NULL), coalesce(d.doc_date, d.mtime::date, d.added_at::date) DESC NULLS LAST, "
        "d.name, d.id LIMIT :limit"), params)).all()


async def assign(conn: AsyncConnection, document_id: int, *, scope: Scope, house_id: int | None, unit_id: int | None,
                 category: str, doc_date: date | None, lease_id: int | None = None) -> None:
    """Von Hand zuordnen; der Abgleich lässt die Zuordnung danach in Ruhe. Ein Mietverhältnis bestimmt die Wohnung."""
    if category not in CATEGORIES:
        raise Invalid("Unbekannte Art.")
    if lease_id is not None:
        unit_id = (await conn.execute(text("SELECT unit_id FROM leases WHERE id = :l"), {"l": lease_id})).scalar_one_or_none()
        if unit_id is None:
            raise scope.unknown(Invalid("Dieses Mietverhältnis gibt es nicht."))
    if unit_id is not None:
        house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"), {"u": unit_id})).scalar_one_or_none()
        if house_id is None:
            raise scope.unknown(Invalid("Diese Wohnung gibt es nicht."))
    _own_house(scope, house_id)
    await conn.execute(text(
        "UPDATE documents SET house_id = (SELECT id FROM houses WHERE id = :h), unit_id = :u, lease_id = :l, "
        "category = :c, doc_date = :d, assigned = 'manual', category_manual = true WHERE id = :id"),
        {"id": document_id, "h": house_id, "u": unit_id, "l": lease_id, "c": category, "d": doc_date})


def _own_house(scope: Scope, house_id: int | None) -> None:
    """Wer nur einzelne Häuser hat, ordnet jedes Dokument einem davon zu: Eins ohne Haus sähe er selbst nicht mehr."""
    if scope.limited and house_id is None:
        raise Invalid("Bitte ein Haus oder eine Wohnung wählen.")
    scope.check(house_id)


def safe_name(name: str) -> str:
    """Dateiname ohne Pfad und ohne Zeichen, die im Dateisystem oder auf einer Freigabe stören."""
    name = Path((name or "").replace("\\", "/")).name
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:180] or "Dokument"


def discard(files: list[Path]) -> None:
    """Dateien aus der Ablage entfernen und die Liste leeren."""
    while files:
        files.pop().unlink(missing_ok=True)


@asynccontextmanager
async def undo_on_error(written: list[Path]):
    """Um eine Transaktion, in der store Dateien ablegt: Endet sie mit einem Fehler, nimmt die Datenbank die Zeilen
    zurück, und hier verschwinden die Dateien dazu. Sonst blieben sie ohne Eintrag in der Ablage liegen.

        written: list[Path] = []
        async with docs.undo_on_error(written), engine.begin() as conn:
            await docs.store(conn, ..., written=written)
    """
    try:
        yield
    except BaseException:
        discard(written)
        raise


async def store(conn: AsyncConnection, upload_dir: str, *, scope: Scope, name: str, data: bytes,
                house_id: int | None, unit_id: int | None, category: str | None, doc_date: date | None = None,
                user_id: int | None = None, written: list[Path] | None = None) -> int:
    """Datei in der Ablage der Anwendung speichern (Upload oder hier erzeugt) und zum Lesen vormerken. written: nimmt
    den Ort der Datei auf, damit der Aufrufer sie nach einer zurückgenommenen Transaktion entfernt (undo_on_error)."""
    name = safe_name(name)
    ext = name.rsplit(".", 1)[1].lower() if "." in name else ""
    if unit_id is not None:
        house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"), {"u": unit_id})).scalar_one_or_none()
        if house_id is None and scope.limited:
            raise scope.unknown(Invalid("Diese Wohnung gibt es nicht."))
    _own_house(scope, house_id)
    chosen = category if category in CATEGORIES else None
    document_id = (await conn.execute(text(
        "INSERT INTO documents (share_id, path, name, ext, size_bytes, mtime, house_id, unit_id, category, doc_date, "
        "assigned, category_manual, uploaded_by) VALUES (NULL, '', :name, :ext, :size, now(), "
        "(SELECT id FROM houses WHERE id = :h), :u, :c, :d, :assigned, :manual, :user) RETURNING id"),
        {"name": name, "ext": ext, "size": len(data), "h": house_id, "u": unit_id,
         "c": chosen or match.classify(name, ext), "d": doc_date or match.date_in_name(name),
         "assigned": "manual" if house_id is not None else "", "manual": chosen is not None,
         "user": user_id})).scalar_one()
    stored = f"{document_id}.{ext}" if re.fullmatch(r"[a-z0-9]{1,8}", ext) else str(document_id)
    folder = Path(upload_dir)
    folder.mkdir(parents=True, exist_ok=True)
    if written is not None:
        written.append(folder / stored)  # vor dem Schreiben: auch eine halb geschriebene Datei soll wieder weg
    (folder / stored).write_bytes(data)
    await conn.execute(text("UPDATE documents SET path = :p WHERE id = :id"), {"p": stored, "id": document_id})
    return document_id


async def delete(conn: AsyncConnection, upload_dir: str, document_id: int, *, removed: list[Path] | None = None) -> bool:
    """Ein hochgeladenes oder hier erzeugtes Dokument löschen. Dateien auf Freigaben löscht die Anwendung nie.
    removed: nimmt den Ort der Datei auf, statt sie gleich zu löschen. Der Aufrufer entfernt sie nach dem Ende der
    Transaktion (discard); scheitert die, steht der Eintrag sonst ohne seine Datei da."""
    row = (await conn.execute(text("SELECT share_id, path FROM documents WHERE id = :id"), {"id": document_id})).one_or_none()
    if row is None or row.share_id is not None:
        return False
    await conn.execute(text("DELETE FROM documents WHERE id = :id"), {"id": document_id})
    if row.path:
        path = Path(upload_dir) / Path(row.path).name
        if removed is None:
            path.unlink(missing_ok=True)
        else:
            removed.append(path)
    return True


def local_path(upload_dir: str, row) -> Path:
    return Path(upload_dir) / Path(row.path).name


def chunks(row, share_row, box, upload_dir: str) -> Iterator[bytes]:
    """Inhalt der Datei in Stücken: aus der Ablage oder von der Freigabe."""
    if row.share_id is None:
        with local_path(upload_dir, row).open("rb") as handle:
            while chunk := handle.read(1 << 20):
                yield chunk
        return
    yield from smb.iter_chunks(shares.target(share_row, box), row.path)


def display_path(row) -> str:
    r"""Ordner der Datei wie im Windows-Explorer (\\server\freigabe\ordner\); für die Ablage „Ablage“."""
    if row.share_id is None or not getattr(row, "host", None):
        return "Ablage der Anwendung"
    folder = row.path.rsplit("/", 1)[0] if "/" in row.path else ""
    try:
        return smb.SmbTarget(row.host, row.share, row.subfolder or "").unc(folder) + "\\"
    except smb.SmbError:
        return folder


async def counts(conn: AsyncConnection, *, scope: Scope, bookings: Scope | None = None):
    """Zahlen zur Dokumentenseite. bookings: die Häuser mit dem Modul Buchungen (ohne Angabe: dieselben wie scope);
    nur deren Belege zählen als „ohne Buchung“."""
    params: dict = {}
    booked = (scope if bookings is None else bookings).where("d.house_id", params)
    return (await conn.execute(text(
        "SELECT count(*) AS total, count(*) FILTER (WHERE state = 'pending') AS pending, "
        "count(*) FILTER (WHERE state = 'error') AS failed, count(*) FILTER (WHERE house_id IS NULL) AS unassigned, "
        f"count(*) FILTER (WHERE {UNBOOKED} AND {booked}) AS unbooked, max(indexed_at) AS indexed_at FROM documents d "
        f"WHERE {scope.where('d.house_id', params)}"), params)).one()


async def set_no_booking(conn: AsyncConnection, document_id: int, reason: str | None, user_id: int | None) -> None:
    """Einen Beleg als geprüft und bewusst nicht gebucht kennzeichnen (reason: der Grund, auch leer) oder das
    Kennzeichen wieder nehmen (None)."""
    found = (await conn.execute(text(
        "UPDATE documents SET no_booking = :r, no_booking_by = :u WHERE id = :id RETURNING id"),
        {"r": None if reason is None else reason.strip()[:300], "u": None if reason is None else user_id,
         "id": document_id})).first()
    if found is None:
        raise Invalid("Dieses Dokument gibt es nicht.")
