"""Indexer: gleicht die Speicherorte ab und liest den Text der Dokumente.

Ein Durchlauf:
1. Freigaben, die an der Reihe sind (Intervall abgelaufen oder in der Oberfläche angefordert), auflisten: neue und
   geänderte Dateien vormerken, verschwundene austragen, Ordner und Dateien Häusern und Wohnungen zuordnen.
2. Vorgemerkte Dokumente lesen (indexer/extract.py in einem eigenen Prozess mit Frist): Text je Seite für die
   Volltextsuche, Vorschaubild der ersten Seite, Art und Zuordnung aus dem Inhalt, wenn der Pfad nichts verrät.

Start: python -m indexer.service
"""

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import shares
from app.config import Settings, get_settings
from app.logsetup import setup_logging
from indexer import extract
from shared import match, smb
from shared.secretbox import SecretBox

log = logging.getLogger("ic.indexer")
EXCLUDED_DIRS = frozenset({"$RECYCLE.BIN", "System Volume Information", "#recycle", "@eaDir", "lost+found"})
SKIP_NAMES = {"thumbs.db", "desktop.ini"}
HEARTBEAT_KEY = "indexer_seen"
# So oft wird ein Dokument begonnen. Bricht der Dienst beim Lesen ab (zu wenig Arbeitsspeicher, Absturz), steht es
# danach wieder an erster Stelle: ohne Grenze hielte eine einzige Datei das Lesen aller anderen für immer auf.
MAX_TRIES = 3
TIMED_OUT = "Lesen abgebrochen nach"  # Anfang der Meldung, wenn das Lesen die Frist überschreitet
RESULT_MAX_BYTES = 128 << 20  # größer wird das Ergebnis von extract.py nicht (TOTAL_CHARS); sonst nicht einlesen
# Zugangsdaten, die der Leseprozess nicht braucht. Er verarbeitet fremde Dateien.
SECRET_ENV = ("DATABASE_URL", "TEST_DATABASE_URL", "SETTINGS_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD")


class TooLarge(Exception):
    """Die Datei auf der Freigabe ist inzwischen größer als INDEX_MAX_MB."""


def accept(name: str) -> bool:
    return not (name.startswith(("~$", ".")) or name.lower() in SKIP_NAMES or name.lower().endswith((".tmp", ".lnk")))


def split_ext(name: str) -> str:
    return name.rsplit(".", 1)[1].lower()[:12] if "." in name.strip(".") else ""


async def catalog(conn) -> tuple[list, dict[int, list], list]:
    """Häuser [(Nummer, Name, Straße)], Wohnungen je Haus [(Nummer, Bezeichnung)], Mieter [(Wohnung, Name)]."""
    houses = [(row.id, row.name, row.street) for row in await conn.execute(text("SELECT id, name, street FROM houses"))]
    units: dict[int, list] = {}
    for row in await conn.execute(text("SELECT id, house_id, label FROM units")):
        units.setdefault(row.house_id, []).append((row.id, row.label))
    tenants = [(row.unit_id, row.tenant) for row in await conn.execute(text(
        "SELECT unit_id, tenant FROM leases WHERE end_on IS NULL OR end_on >= current_date - 365"))]
    return houses, units, tenants


async def house_leases(conn) -> dict[int, list[tuple[int, int, str]]]:
    """Mietverhältnisse je Haus, auch beendete: [(Nummer, Wohnung, Name des Mieters)]."""
    found: dict[int, list] = {}
    for row in await conn.execute(text(
            "SELECT l.id, l.unit_id, l.tenant, u.house_id FROM leases l JOIN units u ON u.id = l.unit_id")):
        found.setdefault(row.house_id, []).append((row.id, row.unit_id, row.tenant))
    return found


def lease_for(path: str, leases: list[tuple[int, int, str]], unit_id: int | None) -> tuple[int | None, int | None]:
    """Mietverhältnis und Wohnung, wenn der Pfad einen Mieter nennt; nennt er auch eine Wohnung, zählt nur deren Mieter."""
    scope = [(lease_id, tenant) for lease_id, unit, tenant in leases if unit_id is None or unit == unit_id]
    lease_id = match.tenant_for_path(path, scope)
    if lease_id is None:
        return None, unit_id
    return lease_id, next(unit for found, unit, _ in leases if found == lease_id)


async def scan_share(engine: AsyncEngine, box: SecretBox, share) -> None:
    """Eine Freigabe auflisten und die Dokumente der Datenbank daran angleichen."""
    started = datetime.now(UTC)
    try:
        target = shares.target(share, box)
        files, _ = await asyncio.to_thread(smb.walk, target, EXCLUDED_DIRS, (), accept, None, [])
        top = await asyncio.to_thread(smb.top_folders, target)
    except Exception as exc:  # noqa: BLE001 - jede Störung steht danach bei der Freigabe
        message = str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)
        log.warning("Freigabe %s nicht erreichbar: %s", share.name, message)
        async with engine.begin() as conn:
            await conn.execute(text(
                "UPDATE shares SET status = 'fehler', status_text = :m, last_scan_at = now(), scan_requested = false "
                "WHERE id = :id"), {"m": message[:300], "id": share.id})
        return
    if not share.recursive:
        depth = 1 if share.purpose == "haeuser" else 0
        files = [file for file in files if file.path.count("/") <= depth]
    async with engine.begin() as conn:
        # Abrechnungen, die die Anwendung selbst auf die Freigabe gelegt hat, stehen schon als Dokument da:
        # dieselbe Datei (Name und Größe) nicht ein zweites Mal aufnehmen
        own = {(row.name, row.size_bytes) for row in await conn.execute(text(
            "SELECT name, size_bytes FROM documents WHERE share_id IS NULL AND category = 'abrechnung'"))}
        if own:
            files = [file for file in files if (file.path.rsplit("/", 1)[-1], file.size_bytes) not in own]
        houses, units, _ = await catalog(conn)
        folder_house: dict[str, int | None] = {}
        if share.purpose == "haeuser":
            known = {row.folder: row for row in await conn.execute(text(
                "SELECT id, folder, house_id, manual FROM share_folders WHERE share_id = :s"), {"s": share.id})}
            for folder in top:
                row = known.get(folder)
                house_id = row.house_id if row and row.manual else match.house_for_folder(folder, houses)
                folder_house[folder] = house_id
                if row is None:
                    await conn.execute(text(
                        "INSERT INTO share_folders (share_id, folder, house_id) VALUES (:s, :f, :h)"),
                        {"s": share.id, "f": folder, "h": house_id})
                elif not row.manual and row.house_id != house_id:
                    await conn.execute(text("UPDATE share_folders SET house_id = :h WHERE id = :id"),
                                       {"h": house_id, "id": row.id})
            gone = [row.id for folder, row in known.items() if folder not in top]
            if gone:
                await conn.execute(text("DELETE FROM share_folders WHERE id = ANY(:ids)"), {"ids": gone})
        else:
            await conn.execute(text("DELETE FROM share_folders WHERE share_id = :s"), {"s": share.id})
        existing = {row.path: row for row in await conn.execute(text(
            "SELECT id, path, size_bytes, mtime, assigned, house_id, unit_id, lease_id FROM documents "
            "WHERE share_id = :s"), {"s": share.id})}
        leases = await house_leases(conn)
        state = "pending" if share.fulltext else "skipped"
        inserts, changed, moved = [], [], []
        for file in files:
            name = file.path.rsplit("/", 1)[-1]
            house_id = unit_id = lease_id = None
            if share.purpose == "haeuser" and "/" in file.path:
                folder, rest = file.path.split("/", 1)
                house_id = folder_house.get(folder)
                if house_id is not None and share.auto_assign:
                    unit_id = match.unit_for_path(rest, units.get(house_id, []))
                    lease_id, unit_id = lease_for(rest, leases.get(house_id, []), unit_id)
            row = existing.get(file.path)
            if row is None:
                ext = split_ext(name)
                inserts.append({"s": share.id, "path": file.path, "name": name, "ext": ext, "size": file.size_bytes,
                                "mtime": file.mtime, "h": house_id, "u": unit_id, "l": lease_id,
                                "c": match.classify(file.path, ext), "d": match.date_in_name(name), "state": state,
                                "assigned": "auto" if house_id is not None else ""})
                continue
            if row.size_bytes != file.size_bytes or row.mtime != file.mtime:
                changed.append({"id": row.id, "size": file.size_bytes, "mtime": file.mtime, "state": state})
            # eine Wohnung, die erst der Text ergeben hat (Name des Mieters), bleibt, solange der Pfad keine nennt
            if row.assigned != "manual" and house_id is not None and (
                    row.house_id != house_id or (unit_id is not None and row.unit_id != unit_id)
                    or (lease_id is not None and row.lease_id != lease_id)):
                moved.append({"id": row.id, "h": house_id, "u": unit_id, "l": lease_id})
        if inserts:
            await conn.execute(text(
                "INSERT INTO documents (share_id, path, name, ext, size_bytes, mtime, house_id, unit_id, lease_id, "
                "category, doc_date, state, assigned) VALUES (:s, :path, :name, :ext, :size, :mtime, :h, :u, :l, :c, "
                ":d, :state, :assigned) ON CONFLICT DO NOTHING"), inserts)
        if changed:
            await conn.execute(text(
                "UPDATE documents SET size_bytes = :size, mtime = :mtime, state = :state, tries = 0, error = '' "
                "WHERE id = :id"), changed)
        if moved:
            await conn.execute(text(
                "UPDATE documents SET house_id = :h, unit_id = :u, lease_id = :l, assigned = 'auto' WHERE id = :id"),
                moved)
        present = {file.path for file in files}
        removed = [row.id for path, row in existing.items() if path not in present]
        if removed:
            await conn.execute(text("DELETE FROM documents WHERE id = ANY(:ids)"), {"ids": removed})
        if share.fulltext:
            await conn.execute(text(
                "UPDATE documents SET state = 'pending' WHERE share_id = :s AND state = 'skipped' AND error = ''"),
                {"s": share.id})
        await conn.execute(text(
            "UPDATE shares SET status = 'ok', status_text = '', file_count = :files, folder_count = :folders, "
            "last_scan_at = now(), scan_requested = false WHERE id = :id"),
            {"files": len(files), "folders": len(top), "id": share.id})
    log.info("Freigabe %s: %d Dateien, %d neu, %d geändert, %d entfernt (%.1f s)", share.name, len(files),
             len(inserts), len(changed), len(removed), (datetime.now(UTC) - started).total_seconds())


async def scan_due(engine: AsyncEngine, box: SecretBox) -> bool:
    async with engine.connect() as conn:
        due = (await conn.execute(text(
            "SELECT * FROM shares WHERE scan_requested OR last_scan_at IS NULL "
            "OR last_scan_at < now() - make_interval(mins => interval_min) ORDER BY last_scan_at NULLS FIRST"))).all()
    for share in due:
        await scan_share(engine, box, share)
    return bool(due)


def run_extract(source: Path, ext: str, work: Path, ocr: bool, settings: Settings) -> tuple[dict, bytes | None]:
    """extract.py als eigenen Prozess mit Frist starten; liefert sein Ergebnis und das Vorschaubild."""
    result_path, thumb_path = work / "ergebnis.json", work / "vorschau.jpg"
    env = {name: value for name, value in os.environ.items()
           if name not in SECRET_ENV and not name.startswith("POSTGRES_")}
    # eigene Prozessgruppe: Nach der Frist endet mit dem Leser auch eine laufende Texterkennung (tesseract)
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "indexer.extract", str(source), ext, str(result_path), str(thumb_path),
         "1" if ocr else "0", settings.ocr_langs, str(settings.ocr_max_pages)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
        start_new_session=True)
    try:
        process.wait(timeout=settings.parse_timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait()
        return {"error": f"{TIMED_OUT} {settings.parse_timeout_s} Sekunden"}, None
    if not result_path.exists():
        return {"error": "Lesen fehlgeschlagen"}, None
    if result_path.stat().st_size > RESULT_MAX_BYTES:
        return {"error": "Lesen fehlgeschlagen (zu viel Text)"}, None
    result = json.loads(result_path.read_text(encoding="utf-8"))
    return result, thumb_path.read_bytes() if thumb_path.exists() else None


def fetch(document, share, box: SecretBox, settings: Settings, work: Path) -> Path:
    """Die Datei bereitstellen: aus der Ablage der Anwendung direkt, von der Freigabe als Kopie im Arbeitsordner."""
    if document.share_id is None:
        return Path(settings.upload_dir) / Path(document.path).name
    ext = document.ext.lower()
    local = work / (f"datei.{ext}" if re.fullmatch(r"[a-z0-9]{1,8}", ext) else "datei")  # manche Leser prüfen die Endung
    # die Größe aus dem Abgleich kann überholt sein: beim Kopieren mitzählen
    limit, written = settings.index_max_mb << 20, 0
    with local.open("wb") as handle:
        for chunk in smb.iter_chunks(shares.target(share, box), document.path):
            written += len(chunk)
            if written > limit:
                raise TooLarge
            handle.write(chunk)
    return local


async def index_document(engine: AsyncEngine, box: SecretBox, settings: Settings, document, share, houses, units,
                         tenants) -> str:
    """Ein Dokument lesen und das Ergebnis festhalten. Zurück kommt die Fehlermeldung, sonst ""."""
    ext = document.ext.lower()
    outcome: dict = {}
    thumb = None
    if ext not in extract.SUPPORTED:
        outcome = {"skipped": "Dateityp ohne Text"}
    elif document.size_bytes > settings.index_max_mb * 1024 * 1024:
        outcome = {"skipped": f"größer als {settings.index_max_mb} MB"}
    else:
        ocr = settings.ocr_enabled and (share is None or share.ocr)
        with tempfile.TemporaryDirectory(prefix="ic-index-") as folder:
            work = Path(folder)
            try:
                source = await asyncio.to_thread(fetch, document, share, box, settings, work)
                outcome, thumb = await asyncio.to_thread(run_extract, source, ext, work, ocr, settings)
            except FileNotFoundError:
                outcome = {"error": "Datei nicht gefunden"}
            except TooLarge:
                outcome = {"skipped": f"größer als {settings.index_max_mb} MB"}
            except Exception as exc:  # noqa: BLE001 - steht danach am Dokument
                outcome = {"error": str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)}
    pages = [page for page in outcome.get("pages", [])]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM document_pages WHERE document_id = :id"), {"id": document.id})
        if outcome.get("error"):
            await conn.execute(text(
                "UPDATE documents SET state = 'error', error = :e, indexed_at = now() WHERE id = :id"),
                {"e": outcome["error"][:300], "id": document.id})
            return outcome["error"]
        rows = [{"id": document.id, "page": number, "body": body} for number, body in enumerate(pages, start=1) if body]
        if rows:
            await conn.execute(text(
                "INSERT INTO document_pages (document_id, page, body) VALUES (:id, :page, :body)"), rows)
        if thumb:
            await conn.execute(text(
                "INSERT INTO document_thumbs (document_id, image) VALUES (:id, :image) "
                "ON CONFLICT (document_id) DO UPDATE SET image = excluded.image"), {"id": document.id, "image": thumb})
        state = "skipped" if outcome.get("skipped") else ("ocr" if outcome.get("ocr") else "ok")
        values = {"id": document.id, "state": state, "error": outcome.get("skipped", ""),
                  "pages": outcome.get("count", 0), "h": document.house_id, "u": document.unit_id,
                  "assigned": document.assigned, "c": document.category}
        head = "\n".join(pages[:2])
        auto = share is None or share.auto_assign
        if head and auto and document.assigned != "manual":
            if document.unit_id is None:
                scope = [item for item in tenants if document.house_id is None
                         or item[0] in {unit_id for unit_id, _ in units.get(document.house_id, [])}]
                unit_id = match.tenant_in_text(head, scope)
                if unit_id is not None:
                    values["u"] = unit_id
                    values["h"] = next(house_id for house_id, items in units.items()
                                       if unit_id in {item[0] for item in items})
                    values["assigned"] = "auto"
            if values["h"] is None:
                house_id = match.house_in_text(head, houses)
                if house_id is not None:
                    values["h"], values["assigned"] = house_id, "auto"
        if not document.category_manual and document.category in ("sonstiges", "foto"):
            values["c"] = match.classify(document.path if document.share_id else document.name, ext, pages[0] if pages else "")
        await conn.execute(text(
            "UPDATE documents SET state = :state, error = :error, pages = :pages, house_id = :h, unit_id = :u, "
            "assigned = :assigned, category = :c, tries = 0, indexed_at = now() WHERE id = :id"), values)
    return ""


async def process_pending(engine: AsyncEngine, box: SecretBox, settings: Settings) -> bool:
    async with engine.connect() as conn:
        pending = (await conn.execute(text(
            # kleine Dateien zuerst: Ein großer Scan hält sonst alles dahinter auf. Ganz hinten stehen die Uploads
            # eines Benutzers, bei dem am letzten Tag ein Upload an der Frist gescheitert ist: Wer viele kleine
            # Dateien hochlädt, die sich nicht lesen lassen, hält so nur noch die eigenen auf.
            "SELECT d.* FROM documents d WHERE d.state = 'pending' ORDER BY (d.uploaded_by IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM documents x WHERE x.uploaded_by = d.uploaded_by AND x.state = 'error' "
            "AND x.error LIKE :slow AND x.indexed_at > now() - interval '1 day')), "
            "(d.share_id IS NOT NULL), d.size_bytes, d.id LIMIT :n"),
            {"n": settings.index_batch, "slow": TIMED_OUT + "%"})).all()
        if not pending:
            return False
        share_rows = {row.id: row for row in await conn.execute(text("SELECT * FROM shares"))}
        houses, units, tenants = await catalog(conn)
    for document in pending:
        share = share_rows.get(document.share_id)
        # den Versuch vor dem Lesen festhalten: Endet der Dienst mittendrin, zählt er trotzdem
        async with engine.begin() as conn:
            if document.tries >= MAX_TRIES:
                log.warning("Dokument %s nach %s Versuchen aufgegeben", document.id, document.tries)
                await conn.execute(text(
                    "UPDATE documents SET state = 'error', error = :e, indexed_at = now() WHERE id = :id"),
                    {"id": document.id, "e": f"Lesen {document.tries}-mal abgebrochen; die Datei wird übersprungen"})
                continue
            await conn.execute(text("UPDATE documents SET tries = tries + 1 WHERE id = :id"), {"id": document.id})
        try:
            if (await index_document(engine, box, settings, document, share, houses, units, tenants)).startswith(TIMED_OUT):
                break  # die Reihenfolge neu bestimmen: Der Rest dieses Benutzers rückt nach hinten
        except Exception:
            log.exception("Dokument %s nicht gelesen", document.id)
            async with engine.begin() as conn:
                await conn.execute(text(
                    "UPDATE documents SET state = 'error', error = 'Unerwarteter Fehler beim Lesen' "
                    "WHERE id = :id"), {"id": document.id})
    return True


async def heartbeat(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
            {"k": HEARTBEAT_KEY, "v": datetime.now(UTC).isoformat(timespec="seconds")})


RULES = "3"  # Stand der Regeln (shared/match.py, lesbare Dateitypen); höher setzen, wenn sie sich ändern
RULES_KEY = "match_rules"


async def apply_rules(engine: AsyncEngine) -> None:
    """Nach geänderten Regeln die bekannten Dateien neu einordnen, ohne sie erneut zu lesen: Art und Wohnung aus Pfad
    und gespeichertem Text. Was von Hand zugeordnet wurde, bleibt. Dateien, die jetzt lesbar sind, kommen neu dran."""
    async with engine.begin() as conn:
        current = (await conn.execute(text("SELECT value FROM settings WHERE key = :k"),
                                      {"k": RULES_KEY})).scalar_one_or_none()
        if current == RULES:
            return
        _, units, tenants = await catalog(conn)
        leases = await house_leases(conn)
        folders = {(row.share_id, row.folder): row.house_id for row in await conn.execute(text(
            "SELECT share_id, folder, house_id FROM share_folders"))}
        share_rows = {row.id: row for row in await conn.execute(text("SELECT id, purpose, auto_assign FROM shares"))}
        rows = (await conn.execute(text(
            "SELECT d.id, d.share_id, d.path, d.name, d.ext, d.house_id, d.unit_id, d.lease_id, d.assigned, d.category, "
            "d.category_manual, (SELECT left(string_agg(p.body, ' ' ORDER BY p.page), 20000) FROM document_pages p "
            "WHERE p.document_id = d.id AND p.page <= 2) AS head "
            "FROM documents d WHERE d.assigned <> 'manual' OR NOT d.category_manual"))).all()
        changed = []
        for row in rows:
            values = {"id": row.id, "h": row.house_id, "u": row.unit_id, "l": row.lease_id, "c": row.category,
                      "assigned": row.assigned}
            if not row.category_manual:
                values["c"] = match.classify(row.path if row.share_id else row.name, row.ext, row.head or "")
            share = share_rows.get(row.share_id)
            if row.assigned != "manual" and share is not None and share.purpose == "haeuser" and share.auto_assign \
                    and "/" in row.path:
                folder, rest = row.path.split("/", 1)
                house_id = folders.get((row.share_id, folder))
                if house_id is not None:
                    in_house = units.get(house_id, [])
                    unit_id = match.unit_for_path(rest, in_house)
                    lease_id, unit_id = lease_for(rest, leases.get(house_id, []), unit_id)
                    values["l"] = lease_id
                    if unit_id is None and row.head:
                        known = {unit for unit, _ in in_house}
                        unit_id = match.tenant_in_text(row.head, [item for item in tenants if item[0] in known])
                    values.update(h=house_id, u=unit_id, assigned="auto")
            if (values["h"], values["u"], values["l"], values["c"]) != (row.house_id, row.unit_id, row.lease_id,
                                                                        row.category):
                changed.append(values)
        if changed:
            await conn.execute(text(
                "UPDATE documents SET house_id = :h, unit_id = :u, lease_id = :l, category = :c, assigned = :assigned "
                "WHERE id = :id"), changed)
        again = (await conn.execute(text(
            "UPDATE documents SET state = 'pending', tries = 0, error = '' WHERE (lower(ext) = 'xlsx' AND state = 'error') "
            "OR (lower(ext) IN ('odt', 'ods') AND state = 'skipped')"))).rowcount
        await conn.execute(text(
            "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
            {"k": RULES_KEY, "v": RULES})
    log.info("Regeln neu angewandt", extra={"documents": len(rows), "changed": len(changed), "queued": again})


async def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    box = SecretBox(settings.settings_key)
    smb.REQUIRE_ENCRYPTION = settings.smb_encrypt
    log.info("Indexer gestartet")
    try:
        await apply_rules(engine)
    except Exception:
        log.exception("Die Regeln ließen sich nicht neu anwenden")
    while True:
        worked = False
        try:
            await heartbeat(engine)
            worked = await scan_due(engine, box)
            worked = await process_pending(engine, box, settings) or worked
        except Exception:
            log.exception("Durchlauf abgebrochen")
            await asyncio.sleep(settings.index_idle_seconds)
        if not worked:
            await asyncio.sleep(settings.index_idle_seconds)


if __name__ == "__main__":
    asyncio.run(run())
