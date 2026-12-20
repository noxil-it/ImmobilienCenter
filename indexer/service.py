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
            "SELECT id, path, size_bytes, mtime, assigned, house_id, unit_id FROM documents WHERE share_id = :s"),
            {"s": share.id})}
        state = "pending" if share.fulltext else "skipped"
        inserts, changed, moved = [], [], []
        for file in files:
            name = file.path.rsplit("/", 1)[-1]
            house_id = unit_id = None
            if share.purpose == "haeuser" and "/" in file.path:
                folder, rest = file.path.split("/", 1)
                house_id = folder_house.get(folder)
                if house_id is not None and share.auto_assign:
                    unit_id = match.unit_for_path(rest, units.get(house_id, []))
            row = existing.get(file.path)
            if row is None:
                ext = split_ext(name)
                inserts.append({"s": share.id, "path": file.path, "name": name, "ext": ext, "size": file.size_bytes,
                                "mtime": file.mtime, "h": house_id, "u": unit_id,
                                "c": match.classify(file.path, ext), "d": match.date_in_name(name), "state": state,
                                "assigned": "auto" if house_id is not None else ""})
                continue
            if row.size_bytes != file.size_bytes or row.mtime != file.mtime:
                changed.append({"id": row.id, "size": file.size_bytes, "mtime": file.mtime, "state": state})
            if row.assigned != "manual" and house_id is not None and (row.house_id, row.unit_id) != (house_id, unit_id):
                moved.append({"id": row.id, "h": house_id, "u": unit_id})
        if inserts:
            await conn.execute(text(
                "INSERT INTO documents (share_id, path, name, ext, size_bytes, mtime, house_id, unit_id, category, "
                "doc_date, state, assigned) VALUES (:s, :path, :name, :ext, :size, :mtime, :h, :u, :c, :d, :state, "
                ":assigned) ON CONFLICT DO NOTHING"), inserts)
        if changed:
            await conn.execute(text(
                "UPDATE documents SET size_bytes = :size, mtime = :mtime, state = :state, tries = 0, error = '' "
                "WHERE id = :id"), changed)
        if moved:
            await conn.execute(text(
                "UPDATE documents SET house_id = :h, unit_id = :u, assigned = 'auto' WHERE id = :id"), moved)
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
    try:
        subprocess.run([sys.executable, "-m", "indexer.extract", str(source), ext, str(result_path), str(thumb_path),  # noqa: S603
                        "1" if ocr else "0", settings.ocr_langs, str(settings.ocr_max_pages)],
                       timeout=settings.parse_timeout_s, check=False, capture_output=True)
    except subprocess.TimeoutExpired:
        return {"error": f"Lesen abgebrochen nach {settings.parse_timeout_s} Sekunden"}, None
    if not result_path.exists():
        return {"error": "Lesen fehlgeschlagen"}, None
    result = json.loads(result_path.read_text(encoding="utf-8"))
    return result, thumb_path.read_bytes() if thumb_path.exists() else None


def fetch(document, share, box: SecretBox, settings: Settings, work: Path) -> Path:
    """Die Datei bereitstellen: aus der Ablage der Anwendung direkt, von der Freigabe als Kopie im Arbeitsordner."""
    if document.share_id is None:
        return Path(settings.upload_dir) / Path(document.path).name
    local = work / "datei"
    with local.open("wb") as handle:
        for chunk in smb.iter_chunks(shares.target(share, box), document.path):
            handle.write(chunk)
    return local


async def index_document(engine: AsyncEngine, box: SecretBox, settings: Settings, document, share, houses, units,
                         tenants) -> None:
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
            except Exception as exc:  # noqa: BLE001 - steht danach am Dokument
                outcome = {"error": str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)}
    pages = [page for page in outcome.get("pages", [])]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM document_pages WHERE document_id = :id"), {"id": document.id})
        if outcome.get("error"):
            await conn.execute(text(
                "UPDATE documents SET state = 'error', error = :e, tries = tries + 1, indexed_at = now() WHERE id = :id"),
                {"e": outcome["error"][:300], "id": document.id})
            return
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
            "assigned = :assigned, category = :c, indexed_at = now() WHERE id = :id"), values)


async def process_pending(engine: AsyncEngine, box: SecretBox, settings: Settings) -> bool:
    async with engine.connect() as conn:
        pending = (await conn.execute(text(
            "SELECT * FROM documents WHERE state = 'pending' ORDER BY (share_id IS NOT NULL), id LIMIT :n"),
            {"n": settings.index_batch})).all()
        if not pending:
            return False
        share_rows = {row.id: row for row in await conn.execute(text("SELECT * FROM shares"))}
        houses, units, tenants = await catalog(conn)
    for document in pending:
        share = share_rows.get(document.share_id)
        try:
            await index_document(engine, box, settings, document, share, houses, units, tenants)
        except Exception:
            log.exception("Dokument %s nicht gelesen", document.id)
            async with engine.begin() as conn:
                await conn.execute(text(
                    "UPDATE documents SET state = 'error', error = 'Unerwarteter Fehler beim Lesen', tries = tries + 1 "
                    "WHERE id = :id"), {"id": document.id})
    return True


async def heartbeat(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
            {"k": HEARTBEAT_KEY, "v": datetime.now(UTC).isoformat(timespec="seconds")})


async def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    box = SecretBox(settings.settings_key)
    log.info("Indexer gestartet")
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
