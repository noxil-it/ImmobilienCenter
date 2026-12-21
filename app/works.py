"""Arbeiten an den Häusern: wann wurde was gemacht, von wem, wie lange und was hat es gekostet.

Ein Verzeichnis (Tabelle works), zwei Ansichten: die Instandhaltungsübersicht (Arbeiten rund ums Gebäude mit ihren
Dokumenten und Verzeichnissen) und die Tätigkeitsübersicht (alle Einträge mit Dauer, Stundensatz und Betrag).

Eine Eigenleistung kostet Stunden × Stundensatz, auf den Cent; der Satz steht am Eintrag. Eine Fremdleistung trägt
den Rechnungsbetrag und die Rechnung als Dokument und lässt sich als Ausgabe buchen. Alle Funktionen hier laufen auch
ohne Oberfläche (Nachpflege per Skript).
"""

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, docs, fmt, ledger
from app.access import Scope
from app.estate import Invalid

KINDS = {"instandhaltung": "Instandhaltung", "wartung": "Wartung", "reparatur": "Reparatur",
         "modernisierung": "Modernisierung", "pflege": "Pflege", "verwaltung": "Verwaltung", "sonstiges": "Sonstiges"}
# Arbeiten rund ums Gebäude: was die Instandhaltungsübersicht zeigt
BUILDING = ("instandhaltung", "wartung", "reparatur", "modernisierung", "pflege")
# Art der Arbeit -> Art der Buchung, wenn eine Fremdleistung als Ausgabe gebucht wird
BOOK_AS = {"instandhaltung": "instandhaltung", "wartung": "instandhaltung", "pflege": "instandhaltung",
           "reparatur": "reparatur", "modernisierung": "modernisierung", "verwaltung": "verwaltung",
           "sonstiges": "sonstige_ausgabe"}
RATE_KEY = "work_rate"  # settings: Vorgabe für den Stundensatz der Eigenleistung
ZERO = Decimal(0)
HOURS_MAX = Decimal(10000)
FOLDER_CHOICES = 1500  # so viele Ordner bietet die Auswahl höchstens an

COST = "CASE WHEN w.external THEN w.amount ELSE round(w.hours * w.rate, 2) END"
COLUMNS = (f"w.*, {COST} AS cost, h.name AS house_name, u.label AS unit_label, d.name AS invoice_name, "
           "d.ext AS invoice_ext, d.house_id AS invoice_house_id")


def _from(scope: Scope, params: dict) -> str:
    """Der Name der Rechnung kommt nur mit, wenn der Benutzer das Dokument sehen darf."""
    return ("FROM works w JOIN houses h ON h.id = w.house_id LEFT JOIN units u ON u.id = w.unit_id "
            f"LEFT JOIN documents d ON d.id = w.invoice_id AND {scope.where('d.house_id', params)}")


def parse_hours(raw) -> Decimal | None:
    """Dauer in Stunden aus „1,5“, „1.5“ oder „1:30“ (Stunden:Minuten), auch mit „Std.“ oder „h“. Leer: None."""
    value = str(raw or "").strip().lower()
    for suffix in ("stunden", "stunde", "std.", "std", "h"):
        value = value.removesuffix(suffix).strip()
    if not value:
        return None
    clock = re.fullmatch(r"(\d{1,4}):([0-5]?\d)", value)
    try:
        hours = Decimal(clock[1]) + Decimal(clock[2]) / 60 if clock else fmt.parse_decimal(value)
    except ValueError:
        raise Invalid("Bitte die Dauer in Stunden angeben, etwa 1,5 oder 1:30.") from None
    if hours < 0 or hours >= HOURS_MAX:
        raise Invalid("Bitte die Dauer in Stunden angeben, etwa 1,5 oder 1:30.")
    return fmt.cents(hours)


def hours_text(value) -> str:
    """1.50 -> „1,5“, 2.00 -> „2“, 1.33 -> „1,33“."""
    if value is None:
        return "–"
    shown = fmt.number(value, 2)
    return shown.rstrip("0").rstrip(",")


def cost(*, external: bool, hours: Decimal | None = None, rate: Decimal | None = None,
         amount: Decimal | None = None) -> Decimal | None:
    """Kosten eines Eintrags: der Rechnungsbetrag bzw. Stunden × Satz auf den Cent. None, wenn eine Angabe fehlt."""
    if external:
        return fmt.cents(amount) if amount is not None else None
    if hours is None or rate is None:
        return None
    return fmt.cents(hours * rate)


# --- Vorgabe des Stundensatzes ---------------------------------------------------------------------------------------

async def default_rate(conn: AsyncConnection) -> Decimal | None:
    """Stundensatz der Eigenleistung aus den Einstellungen; None, wenn keiner hinterlegt ist."""
    raw = (await conn.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": RATE_KEY})).scalar_one_or_none()
    try:
        return fmt.parse_decimal(raw)
    except ValueError:
        return None


async def save_default_rate(conn: AsyncConnection, rate: Decimal | None) -> None:
    """Die Vorgabe setzen (None: keine). Einträge behalten den Satz, mit dem sie gespeichert wurden."""
    if rate is None:
        await conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": RATE_KEY})
        return
    if rate < 0 or rate >= 1_000_000:
        raise Invalid("Bitte den Stundensatz als Betrag in € angeben.")
    await conn.execute(text(
        "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
        {"k": RATE_KEY, "v": fmt.number(fmt.cents(rate), 2)})


# --- Lesen -----------------------------------------------------------------------------------------------------------

def _where(params: dict, *, scope: Scope, house_id: int | None, unit_id: int | None, year: int | None,
           since: date | None, until: date | None, kinds, external: bool | None, query: str) -> str:
    where = scope.where("w.house_id", params)
    if house_id is not None:
        where += " AND w.house_id = :house"
        params["house"] = house_id
    if unit_id is not None:
        where += " AND w.unit_id = :unit"
        params["unit"] = unit_id
    if year:
        where += " AND extract(year FROM w.done_on) = :year"
        params["year"] = year
    if since is not None:
        where += " AND w.done_on >= :since"
        params["since"] = since
    if until is not None:
        where += " AND w.done_on <= :until"
        params["until"] = until
    if kinds:
        where += " AND w.kind = ANY(:kinds)"
        params["kinds"] = [kinds] if isinstance(kinds, str) else list(kinds)
    if external is not None:
        where += " AND w.external = :external"
        params["external"] = external
    if query.strip():
        where += " AND (w.title ILIKE :q OR w.note ILIKE :q OR w.party ILIKE :q)"
        params["q"] = f"%{query.strip()}%"
    return where


async def listing(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, unit_id: int | None = None,
                  year: int | None = None, since: date | None = None, until: date | None = None, kinds=None,
                  external: bool | None = None, query: str = "", limit: int = 100, offset: int = 0) -> tuple[list, int]:
    """Einträge nach Filter, der jüngste zuerst, dazu ihre Zahl über alle Seiten.

    year: ein Kalenderjahr; since/until: ein Zeitraum (beide Tage eingeschlossen); kinds: eine Art oder mehrere
    (BUILDING für die Instandhaltung); external: nur Fremd- (True) oder nur Eigenleistung (False); query sucht in
    Titel, Notiz und „wer“."""
    params: dict = {"limit": limit, "offset": offset}
    where = _where(params, scope=scope, house_id=house_id, unit_id=unit_id, year=year, since=since, until=until,
                   kinds=kinds, external=external, query=query)
    rows = (await conn.execute(text(
        f"SELECT {COLUMNS} {_from(scope, params)} WHERE {where} ORDER BY w.done_on DESC, w.id DESC "
        "LIMIT :limit OFFSET :offset"),
        params)).all()
    count = (await conn.execute(text(f"SELECT count(*) FROM works w WHERE {where}"),
                                {key: value for key, value in params.items() if key not in ("limit", "offset")}
                                )).scalar_one()
    return list(rows), count


async def summary(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, unit_id: int | None = None,
                  year: int | None = None, since: date | None = None, until: date | None = None, kinds=None,
                  external: bool | None = None, query: str = ""):
    """Summen über dieselben Filter wie listing: n, n_own, n_external, hours (Stunden der Eigenleistung), own
    (Eigenleistung in €), external (Fremdleistung in €), total und missing (Fremdleistungen ohne Rechnung)."""
    params: dict = {}
    where = _where(params, scope=scope, house_id=house_id, unit_id=unit_id, year=year, since=since, until=until,
                   kinds=kinds, external=external, query=query)
    return (await conn.execute(text(
        "SELECT count(*) AS n, count(*) FILTER (WHERE NOT w.external) AS n_own, "
        "count(*) FILTER (WHERE w.external) AS n_external, "
        "coalesce(sum(w.hours) FILTER (WHERE NOT w.external), 0) AS hours, "
        "coalesce(sum(round(w.hours * w.rate, 2)) FILTER (WHERE NOT w.external), 0) AS own, "
        "coalesce(sum(w.amount) FILTER (WHERE w.external), 0) AS external, "
        f"coalesce(sum({COST}), 0) AS total, "
        "count(*) FILTER (WHERE w.external AND w.invoice_id IS NULL) AS missing "
        f"FROM works w WHERE {where}"), params)).one()


async def get(conn: AsyncConnection, work_id: int, *, scope: Scope):
    """Ein Eintrag; None auch, wenn er zu einem Haus gehört, das der Benutzer nicht hat."""
    params = {"id": work_id}
    return (await conn.execute(text(
        f"SELECT {COLUMNS} {_from(scope, params)} WHERE w.id = :id AND {scope.where('w.house_id', params)}"),
        params)).one_or_none()


async def years(conn: AsyncConnection, *, scope: Scope) -> list[int]:
    """Jahre mit Einträgen, absteigend; mindestens das laufende."""
    params: dict = {}
    found = {row[0] for row in await conn.execute(text(
        f"SELECT DISTINCT extract(year FROM w.done_on)::int FROM works w WHERE {scope.where('w.house_id', params)}"),
        params)}
    return sorted(found | {date.today().year}, reverse=True)


def folder_entry(root: str, folder: str, root_name: str | None) -> dict:
    """Ein Verzeichnis für Listen und Auswahl: name ist der Ordner selbst, label der ganze Pfad, mit dem Speicherort
    davor, wenn root_name ihn nennt."""
    return {"root": root, "folder": folder, "name": folder.rsplit("/", 1)[-1] or (root_name or folder),
            "label": " / ".join([root_name or "", *folder.split("/")]).strip(" /")}


async def attachments(conn: AsyncConnection, work_ids: list[int], *,
                      scope: Scope) -> tuple[dict[int, list], dict[int, list[dict]]]:
    """Weitere Dokumente und Verzeichnisse der genannten Einträge, je Eintrag. Wer nur einzelne Häuser hat, bekommt
    die Dokumente seiner Häuser und – mit dem Modul Dokumente – die Verzeichnisse, in denen solche liegen."""
    documents: dict[int, list] = {}
    folders: dict[int, list[dict]] = {}
    if not work_ids:
        return documents, folders
    params: dict = {"ids": work_ids}
    for row in await conn.execute(text(
            "SELECT x.work_id, d.id, d.name, d.ext, d.house_id FROM work_documents x JOIN documents d ON d.id = x.document_id "
            f"WHERE x.work_id = ANY(:ids) AND {scope.where('d.house_id', params)} ORDER BY lower(d.name), d.id"),
            params):
        documents.setdefault(row.work_id, []).append(row)
    for row in await conn.execute(text(
            "SELECT f.work_id, f.root, f.folder, CASE WHEN f.root = :local THEN :local_name ELSE s.name END AS root_name "
            "FROM work_folders f LEFT JOIN shares s ON s.id::text = f.root WHERE f.work_id = ANY(:ids) "
            "ORDER BY f.root, lower(f.folder), f.folder"),
            {"ids": work_ids, "local": docs.LOCAL_ROOT, "local_name": docs.LOCAL_NAME}):
        folders.setdefault(row.work_id, []).append((row.root, row.folder, row.root_name))
    seen = await _seen_folders(conn, scope.documents) if scope.limited and folders else None
    return documents, {work_id: [folder_entry(*entry) for entry in entries if seen is None or entry[:2] in seen]
                       for work_id, entries in folders.items()}


async def documents_by_id(conn: AsyncConnection, document_ids: list[int], *, scope: Scope) -> list:
    """Dokumente (id, name, ext) zu den Nummern, nach Namen; was es nicht gibt oder der Benutzer nicht sehen darf,
    fehlt."""
    if not document_ids:
        return []
    params: dict = {"ids": document_ids}
    return (await conn.execute(text(
        f"SELECT d.id, d.name, d.ext, d.house_id FROM documents d WHERE d.id = ANY(:ids) "
        f"AND {scope.where('d.house_id', params)} "
        "ORDER BY lower(d.name), d.id"), params)).all()


async def folder_choices(conn: AsyncConnection, house_id: int | None, *, scope: Scope,
                         everything: bool = False) -> dict:
    """Ordner zur Auswahl, wie die Ordneransicht der Dokumente sie kennt (auch solche, die nur Unterordner haben).

    Zuerst die Ordner des Hauses: in den Speicherorten sein zugeordneter Ordner mit allem darunter, in der Ablage der
    Ordner mit seinem Namen. Hat das Haus welche, bleibt es dabei, bis everything die übrigen dazunimmt; „more“ sagt,
    ob es weitere gibt. Wer nur einzelne Häuser hat, bekommt nur Ordner, in denen Dokumente seiner Häuser liegen."""
    if not scope.allows(house_id) and house_id is not None:
        return {"folders": [], "more": False}
    name = (await conn.execute(text("SELECT name FROM houses WHERE id = :h"), {"h": house_id})).scalar_one_or_none()
    own = [(str(row.share_id), row.folder) for row in await conn.execute(text(
        "SELECT share_id, folder FROM share_folders WHERE house_id = :h"), {"h": house_id})]
    if name:
        own.append((docs.LOCAL_ROOT, name))
    roots = await docs.roots(conn, scope=scope)
    preferred, others = [], []
    for root in roots:
        paths: set[str] = set()
        for folder in await docs.folders(conn, root["key"], scope=scope):
            parts = folder.split("/") if folder else []
            paths.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
        for path in sorted(paths, key=str.lower):
            mine = any(key == root["key"] and (path == base or path.startswith(base + "/")) for key, base in own)
            (preferred if mine else others).append(folder_entry(root["key"], path, root["name"] if len(roots) > 1 else None))
    shown = preferred + others if everything or not preferred else preferred
    return {"folders": shown[:FOLDER_CHOICES], "more": bool(preferred and others)}


async def recent(conn: AsyncConnection, house_id: int, limit: int = 5, *, scope: Scope) -> tuple[list, int]:
    """Die letzten Arbeiten am Gebäude für die Kachel der Hausseite, dazu ihre Zahl."""
    return await listing(conn, scope=scope, house_id=house_id, kinds=BUILDING, limit=limit)


# --- Schreiben -------------------------------------------------------------------------------------------------------

async def save(conn: AsyncConnection, work_id: int | None, *, scope: Scope, house_id: int | None,
               unit_id: int | None = None, done_on: date | None, kind: str, title: str, note: str = "", external: bool = False, party: str = "",
               hours: Decimal | None = None, rate: Decimal | None = None, amount: Decimal | None = None,
               invoice_id: int | None = None, document_ids: list[int] | None = None,
               folders: list[tuple[str, str]] | None = None, user_id: int | None = None) -> int:
    """Eintrag anlegen oder ändern. Eine Wohnung bestimmt das Haus.

    Eigenleistung (external=False): hours und rate, Kosten = Stunden × Satz. Fremdleistung: amount (Rechnungsbetrag)
    und invoice_id (die Rechnung als Dokument); was zur anderen Form gehört, wird geleert. document_ids und folders
    ersetzen die weiteren Dokumente bzw. die Verzeichnisse ((Speicherort, Ordner) wie in der Ordneransicht); None
    lässt sie, wie sie sind. Hängt am Eintrag schon eine Buchung ohne Beleg, bekommt sie die Rechnung."""
    if kind not in KINDS:
        raise Invalid("Bitte eine Art wählen.")
    if done_on is None:
        raise Invalid("Bitte das Datum angeben.")
    title = " ".join(title.split())[:200]
    if not title:
        raise Invalid("Bitte angeben, was gemacht wurde.")
    if unit_id is not None:
        found = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"), {"u": unit_id})).scalar_one_or_none()
        if found is None:
            raise scope.unknown(Invalid("Diese Wohnung gibt es nicht."))
        house_id = found
    if house_id is not None:
        scope.check(house_id)
    if house_id is None or not (await conn.execute(text("SELECT 1 FROM houses WHERE id = :h"), {"h": house_id})).first():
        raise Invalid("Bitte ein Haus oder eine Wohnung wählen.")
    if scope.limited:  # das Haus steht fest und ist seins; der Eintrag (beim Ändern) und die Rechnung gehören dazu
        current = None
        if work_id is not None:
            await access.require(conn, scope, "work", work_id)
            current = (await conn.execute(text("SELECT invoice_id FROM works WHERE id = :id"),
                                          {"id": work_id})).scalar_one_or_none()
        if external:
            invoice_id = await access.kept_document(conn, scope, invoice_id, current)
    if external:
        hours = rate = None
        if amount is not None and (amount < 0 or amount >= 10_000_000_000):
            raise Invalid("Bitte den Rechnungsbetrag ohne Vorzeichen angeben.")
        amount = fmt.cents(amount) if amount is not None else None
        if invoice_id is not None and not (await conn.execute(text("SELECT 1 FROM documents WHERE id = :d"),
                                                             {"d": invoice_id})).first():
            raise Invalid("Dieses Dokument gibt es nicht.")
    else:
        amount = invoice_id = None
        if hours is not None and (hours < 0 or hours >= HOURS_MAX):
            raise Invalid("Bitte die Dauer in Stunden angeben, etwa 1,5 oder 1:30.")
        if rate is not None and (rate < 0 or rate >= 1_000_000):
            raise Invalid("Bitte den Stundensatz als Betrag in € angeben.")
        hours = fmt.cents(hours) if hours is not None else None
        rate = fmt.cents(rate) if rate is not None else None
    values = {"h": house_id, "u": unit_id, "on": done_on, "kind": kind, "title": title, "note": note.strip()[:2000],
              "external": external, "party": party.strip()[:200], "hours": hours, "rate": rate, "amount": amount,
              "invoice": invoice_id}
    if work_id is None:
        work_id = (await conn.execute(text(
            "INSERT INTO works (house_id, unit_id, done_on, kind, title, note, external, party, hours, rate, amount, "
            "invoice_id, created_by) VALUES (:h, :u, :on, :kind, :title, :note, :external, :party, :hours, :rate, "
            ":amount, :invoice, :user) RETURNING id"), {**values, "user": user_id})).scalar_one()
    else:
        changed = (await conn.execute(text(
            "UPDATE works SET house_id = :h, unit_id = :u, done_on = :on, kind = :kind, title = :title, note = :note, "
            "external = :external, party = :party, hours = :hours, rate = :rate, amount = :amount, "
            "invoice_id = :invoice WHERE id = :id RETURNING booking_id"), {**values, "id": work_id})).one_or_none()
        if changed is None:
            raise Invalid("Diesen Eintrag gibt es nicht.")
        if changed.booking_id is not None and invoice_id is not None:
            await _receipt(conn, changed.booking_id, invoice_id)
    if document_ids is not None:
        await set_documents(conn, work_id, document_ids, scope=scope)
    elif invoice_id is not None:
        await remove_document(conn, work_id, invoice_id)  # die Rechnung steht am Eintrag, nicht doppelt
    if folders is not None:
        await set_folders(conn, work_id, folders, scope=scope)
    return work_id


async def _receipt(conn: AsyncConnection, booking_id: int, document_id: int) -> None:
    """Die Rechnung als Beleg an die Buchung, wenn sie noch keinen hat."""
    empty = (await conn.execute(text("SELECT 1 FROM bookings WHERE id = :b AND document_id IS NULL"),
                                {"b": booking_id})).first()
    if empty:
        await ledger.add_document(conn, booking_id, document_id, None)


async def set_invoice(conn: AsyncConnection, work_id: int, document_id: int | None, *, scope: Scope,
                      linked: bool = False) -> None:
    """Die Rechnung einer Fremdleistung setzen oder lösen (None). linked: eben in diesem Formular hochgeladen, nicht
    aus dem Bestand gewählt (das verlangt das Modul Dokumente)."""
    await access.require(conn, scope, "work", work_id)
    if linked:
        await access.require_all(conn, scope, "document", [] if document_id is None else [document_id])
    else:
        await access.require_document(conn, scope, document_id)
    row = (await conn.execute(text(
        "UPDATE works SET invoice_id = (SELECT id FROM documents WHERE id = :d) WHERE id = :id AND external "
        "RETURNING invoice_id, booking_id"), {"d": document_id, "id": work_id})).one_or_none()
    if row is None:
        raise Invalid("Eine Rechnung gehört zu einer Fremdleistung.")
    if row.invoice_id is not None:
        await remove_document(conn, work_id, row.invoice_id)  # die Rechnung steht am Eintrag, nicht doppelt
        if row.booking_id is not None:
            await _receipt(conn, row.booking_id, row.invoice_id)


async def set_documents(conn: AsyncConnection, work_id: int, document_ids: list[int], *, scope: Scope) -> None:
    """Die weiteren Dokumente des Eintrags ersetzen. Nummern, die es nicht gibt, fallen weg; die Rechnung steht am
    Eintrag selbst und nicht noch einmal hier. Dokumente, die der Benutzer nicht sieht, bleiben am Eintrag. Was schon
    daran hängt, muss er dort sehen; was neu dazukommt, verlangt das Modul Dokumente."""
    attached = set((await conn.execute(text(
        "SELECT document_id FROM work_documents WHERE work_id = :w UNION "
        "SELECT invoice_id FROM works WHERE id = :w AND invoice_id IS NOT NULL"), {"w": work_id})).scalars())
    await access.require_all(conn, scope, "document", [number for number in document_ids if number in attached])
    await access.require_documents(conn, scope, [number for number in document_ids if number not in attached])
    params: dict = {"w": work_id}
    await conn.execute(text(
        "DELETE FROM work_documents x USING documents d WHERE d.id = x.document_id AND x.work_id = :w "
        f"AND {scope.where('d.house_id', params)}"), params)
    if document_ids:
        await add_documents(conn, work_id, document_ids, scope=scope, linked=True)


async def add_documents(conn: AsyncConnection, work_id: int, document_ids: list[int], *, scope: Scope,
                        linked: bool = False) -> None:
    """Dokumente an den Eintrag hängen. linked: eben in diesem Formular hochgeladen oder schon geprüft, nicht aus dem
    Bestand gewählt (das verlangt das Modul Dokumente)."""
    await access.require(conn, scope, "work", work_id)
    if linked:
        await access.require_all(conn, scope, "document", document_ids)
    else:
        await access.require_documents(conn, scope, document_ids)
    await conn.execute(text(
        "INSERT INTO work_documents (work_id, document_id) SELECT w.id, d.id FROM works w, documents d "
        "WHERE w.id = :w AND d.id = ANY(:ids) AND d.id IS DISTINCT FROM w.invoice_id ON CONFLICT DO NOTHING"),
        {"w": work_id, "ids": list(document_ids)})


async def remove_document(conn: AsyncConnection, work_id: int, document_id: int) -> None:
    await conn.execute(text("DELETE FROM work_documents WHERE work_id = :w AND document_id = :d"),
                       {"w": work_id, "d": document_id})


async def _seen_folders(conn: AsyncConnection, scope: Scope) -> set[tuple[str, str]]:
    """Ordner, die ein Benutzer mit einzelnen Häusern sieht: die, in oder unter denen Dokumente seiner Häuser liegen."""
    seen: set[tuple[str, str]] = set()
    for root in await docs.roots(conn, scope=scope):
        for folder in await docs.folders(conn, root["key"], scope=scope):
            parts = folder.split("/") if folder else []
            seen.update((root["key"], "/".join(parts[:depth])) for depth in range(1, len(parts) + 1))
    return seen


async def set_folders(conn: AsyncConnection, work_id: int, folders: list[tuple[str, str]], *, scope: Scope) -> None:
    """Die Verzeichnisse des Eintrags ersetzen: (Speicherort, Ordner) wie in der Ordneransicht der Dokumente. Wer nur
    einzelne Häuser hat, ordnet nur Verzeichnisse zu, die er dort sieht (Modul Dokumente, sonst 404); was er nicht
    sieht, bleibt am Eintrag."""
    await access.require(conn, scope, "work", work_id)
    known = {str(row[0]) for row in await conn.execute(text("SELECT id FROM shares"))} | {docs.LOCAL_ROOT}
    seen = await _seen_folders(conn, scope.documents) if scope.limited else None
    wanted = []
    if seen is not None:
        wanted = [(row.root, row.folder) for row in await conn.execute(text(
            "SELECT root, folder FROM work_folders WHERE work_id = :w ORDER BY root, folder"), {"w": work_id})
            if (row.root, row.folder) not in seen]
    for root, folder in folders:
        folder = "/".join(part for part in folder.replace("\\", "/").split("/") if part.strip())
        if root not in known:
            raise Invalid("Diesen Speicherort gibt es nicht.")
        if not folder or len(folder) > 1000 or any(ch < " " for ch in folder) or ".." in folder.split("/"):
            raise Invalid("Dieser Ordner lässt sich nicht zuordnen.")
        if seen is not None and (root, folder) not in seen:
            raise access.Denied
        if (root, folder) not in wanted:
            wanted.append((root, folder))
    await conn.execute(text("DELETE FROM work_folders WHERE work_id = :w"), {"w": work_id})
    if wanted:
        await conn.execute(text("INSERT INTO work_folders (work_id, root, folder) VALUES (:w, :root, :folder)"),
                           [{"w": work_id, "root": root, "folder": folder} for root, folder in wanted])


async def book(conn: AsyncConnection, work_id: int, user_id: int | None = None, *, scope: Scope) -> int:
    """Eine Fremdleistung als Ausgabe buchen: Datum, Haus und Wohnung des Eintrags, Art nach BOOK_AS, der
    Rechnungsbetrag, der Titel als Bezeichnung, die Firma als Empfänger und die Rechnung als Beleg. Die Buchung wird am
    Eintrag gemerkt und bleibt, wenn er gelöscht wird. Liefert ihre Nummer. scope: die Häuser, an denen der Benutzer
    Buchungen bearbeitet."""
    row = await get(conn, work_id, scope=scope)
    if row is None:
        raise Invalid("Diesen Eintrag gibt es nicht.")
    if not row.external:
        raise Invalid("Nur eine Fremdleistung lässt sich als Ausgabe buchen.")
    if row.booking_id is not None:
        raise Invalid("Dieser Eintrag ist schon gebucht.")
    if row.amount is None or row.amount <= 0:
        raise Invalid("Zum Buchen bitte den Rechnungsbetrag angeben.")
    visible = await access.document_visible(conn, scope, row.invoice_id)
    booking_id = await ledger.save(conn, None, scope=scope, booked_on=row.done_on, house_id=row.house_id,
                                   unit_id=row.unit_id, category=BOOK_AS[row.kind], amount=row.amount,
                                   label=row.title, party=row.party,
                                   document_id=row.invoice_id if visible else None, user_id=user_id,
                                   document_linked=True)
    await conn.execute(text("UPDATE works SET booking_id = :b WHERE id = :id"), {"b": booking_id, "id": work_id})
    return booking_id


async def delete(conn: AsyncConnection, work_id: int) -> None:
    """Eintrag löschen. Dokumente, Ordner und eine verknüpfte Buchung bleiben; nur die Zuordnung geht."""
    await conn.execute(text("DELETE FROM works WHERE id = :id"), {"id": work_id})
