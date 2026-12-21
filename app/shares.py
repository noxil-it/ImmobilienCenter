"""Speicherorte: SMB-Freigaben, in denen die Dokumente liegen.

Die Freigaben werden nicht auf dem Server eingehängt. App und Indexer melden sich mit den hier hinterlegten
Zugangsdaten selbst an (shared/smb.py); das Kennwort liegt verschlüsselt in der Datenbank (shared/secretbox.py).
Den Abgleich macht der Indexer (indexer/service.py): Er sieht nach `scan_requested` und dem Intervall.
"""

import asyncio
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.estate import Invalid
from shared import match, smb
from shared.secretbox import SecretBox, SecretError

PURPOSES = {"haeuser": "Alle Häuser (Ordner)", "eingang": "Posteingang", "belege": "Belege"}
INTERVALS = ((5, "Alle 5 Minuten"), (15, "Alle 15 Minuten"), (60, "Stündlich"), (360, "Alle 6 Stunden"),
             (1440, "Täglich"))
TEST_TIMEOUT_S = 25


def target(row, box: SecretBox, password: str | None = None) -> smb.SmbTarget:
    """Zugang zu einer gespeicherten Freigabe. SmbError, wenn das Kennwort nicht lesbar ist."""
    if password is None:
        try:
            password = box.decrypt(row.password_enc) if row.password_enc else ""
        except SecretError as exc:
            raise smb.SmbError(f"Das gespeicherte Kennwort ist nicht lesbar. {exc}") from None
    return smb.SmbTarget(server=row.host, share=row.share, path=row.subfolder, username=row.username,
                         password=password, domain=row.domain)


def location(row) -> str:
    return smb.SmbTarget(row.host, row.share, row.subfolder).location


def unc(row, relative: str) -> str:
    try:
        return smb.SmbTarget(row.host, row.share, row.subfolder).unc(relative)
    except smb.SmbError:
        return relative


async def listing(conn: AsyncConnection) -> list:
    return (await conn.execute(text(
        "SELECT s.*, (SELECT count(*) FROM documents d WHERE d.share_id = s.id) AS documents, "
        "(SELECT count(*) FROM documents d WHERE d.share_id = s.id AND d.state = 'pending') AS pending "
        "FROM shares s ORDER BY s.name"))).all()


async def get(conn: AsyncConnection, share_id: int):
    return (await conn.execute(text("SELECT * FROM shares WHERE id = :id"), {"id": share_id})).one_or_none()


NEW_HOST = "Der Server hat sich geändert: Bitte das Kennwort neu eingeben."


def password_needed(stored, host: str) -> bool:
    """Das gespeicherte Kennwort gilt nur für den Server, für den es eingegeben wurde. Sonst ginge die Anmeldung
    damit an jeden Server, den jemand in das Formular schreibt."""
    return stored is not None and bool(stored.password_enc) and stored.host.strip().lower() != host.strip().lower()


def parse_form(form: dict) -> dict:
    """Angaben aus dem Formular prüfen. Der Server darf als „\\\\server\\freigabe“ im Feld Server stehen."""
    host = str(form.get("host") or "").strip()
    share = str(form.get("share") or "").strip().strip("\\/")
    subfolder = str(form.get("subfolder") or "").strip().replace("\\", "/").strip("/")
    if host.startswith(("\\\\", "//", "smb:")):
        host, parsed_share, rest = smb.SmbTarget.parse_location(host)
        share = share or parsed_share
        subfolder = subfolder or rest
    if not host or not share:
        raise Invalid("Bitte Server und Freigabe angeben.")
    if not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", host):
        raise Invalid("Der Name des Servers enthält ungültige Zeichen.")
    if "/" in share or "\\" in share:
        raise Invalid("Die Freigabe ist nur ihr Name; Unterordner gehören in das Feld daneben.")
    try:
        smb.safe_parts(subfolder)
    except smb.SmbError:
        raise Invalid("Der Unterordner enthält ungültige Bestandteile.") from None
    purpose = str(form.get("purpose") or "haeuser")
    if purpose not in PURPOSES:
        raise Invalid("Unbekannte Zuordnung.")
    try:
        interval = int(form.get("interval_min") or 15)
    except ValueError:
        interval = 15
    name = str(form.get("name") or "").strip() or share
    return {"name": name[:80], "host": host, "share": share, "subfolder": subfolder,
            "domain": str(form.get("domain") or "").strip(), "username": str(form.get("username") or "").strip(),
            "purpose": purpose, "writable": form.get("access") == "rw", "fulltext": bool(form.get("fulltext")),
            "ocr": bool(form.get("ocr")), "auto_assign": bool(form.get("auto_assign")),
            "recursive": bool(form.get("recursive")), "interval_min": max(1, min(interval, 10080))}


async def save(conn: AsyncConnection, box: SecretBox, share_id: int | None, values: dict, password: str) -> int:
    """Freigabe anlegen oder ändern. Ein leeres Kennwort lässt beim Ändern das gespeicherte stehen, solange der
    Server derselbe bleibt (password_needed)."""
    if share_id is not None and not password and password_needed(await get(conn, share_id), values["host"]):
        raise Invalid(NEW_HOST)
    if password and not box.enabled:
        raise Invalid(f"Das Kennwort lässt sich nicht speichern: {box.problem}")
    encrypted = box.encrypt(password) if password else None
    if share_id is None:
        return (await conn.execute(text(
            "INSERT INTO shares (name, host, share, subfolder, domain, username, password_enc, purpose, writable, "
            "fulltext, ocr, auto_assign, recursive, interval_min) VALUES (:name, :host, :share, :subfolder, :domain, "
            ":username, :password, :purpose, :writable, :fulltext, :ocr, :auto_assign, :recursive, :interval_min) "
            "RETURNING id"), {**values, "password": encrypted or ""})).scalar_one()
    await conn.execute(text(
        "UPDATE shares SET name = :name, host = :host, share = :share, subfolder = :subfolder, domain = :domain, "
        "username = :username, password_enc = coalesce(:password, password_enc), purpose = :purpose, "
        "writable = :writable, fulltext = :fulltext, ocr = :ocr, auto_assign = :auto_assign, recursive = :recursive, "
        "interval_min = :interval_min, scan_requested = true WHERE id = :id"),
        {**values, "password": encrypted, "id": share_id})
    return share_id


async def request_scan(conn: AsyncConnection, share_id: int | None = None) -> None:
    await conn.execute(text("UPDATE shares SET scan_requested = true WHERE :id IS NULL OR id = :id"), {"id": share_id})


async def delete(conn: AsyncConnection, share_id: int) -> None:
    """Freigabe entfernen. Ihre Dateien bleiben auf dem Server; aus dem Index verschwinden sie (ON DELETE CASCADE)."""
    await conn.execute(text("DELETE FROM shares WHERE id = :id"), {"id": share_id})


async def test(target_: smb.SmbTarget, houses: list[tuple[int, str, str]]) -> dict:
    """Anmelden und die oberste Ebene lesen. Liefert ok, Meldung und die Ordner mit dem Haus, das zu ihnen passt."""
    try:
        async with asyncio.timeout(TEST_TIMEOUT_S):
            found = await asyncio.to_thread(smb.check, target_)
    except TimeoutError:
        return {"ok": False, "message": "Der Server antwortet nicht.", "folders": []}
    except smb.SmbError as exc:
        return {"ok": False, "message": str(exc), "folders": []}
    names = {house_id: name for house_id, name, _ in houses}
    folders = [{"folder": folder, "house": names.get(match.house_for_folder(folder, houses))}
               for folder in found["folders"]]
    version = f" · SMB {found['dialect']}" if found["dialect"] else ""
    count = len(found["folders"])
    return {"ok": True, "folders": folders,
            "message": f"Verbindung erfolgreich{version} · {count} Ordner und {found['files']} Dateien "
                       "auf der obersten Ebene"}


async def folders(conn: AsyncConnection) -> list:
    """Ordner der obersten Ebene aller Freigaben, die nach Häusern gegliedert sind, mit ihrer Zuordnung."""
    return (await conn.execute(text(
        "SELECT f.id, f.share_id, f.folder, f.house_id, f.manual, s.name AS share_name, h.name AS house_name, "
        "(SELECT count(*) FROM documents d WHERE d.share_id = f.share_id AND d.path LIKE "
        "replace(replace(replace(f.folder, '\\', '\\\\'), '%', '\\%'), '_', '\\_') || '/%') AS documents "
        "FROM share_folders f JOIN shares s ON s.id = f.share_id LEFT JOIN houses h ON h.id = f.house_id "
        "WHERE s.purpose = 'haeuser' ORDER BY s.name, lower(f.folder)"))).all()


async def assign_folder(conn: AsyncConnection, folder_id: int, house_id: int | None) -> None:
    """Ordner einem Haus zuordnen; seine Dateien, die nicht von Hand zugeordnet sind, gehen mit."""
    row = (await conn.execute(text(
        "UPDATE share_folders SET house_id = (SELECT id FROM houses WHERE id = :h), manual = true WHERE id = :id "
        "RETURNING share_id, folder, house_id"), {"id": folder_id, "h": house_id})).one_or_none()
    if row is None:
        return
    prefix = row.folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
    await conn.execute(text(
        "UPDATE documents SET house_id = :h, unit_id = NULL, assigned = CASE WHEN :h IS NULL THEN '' ELSE 'auto' END "
        "WHERE share_id = :s AND path LIKE :prefix AND assigned <> 'manual'"),
        {"h": row.house_id, "s": row.share_id, "prefix": prefix})
    # die Wohnungen ordnet der nächste Abgleich neu zu
    await conn.execute(text("UPDATE shares SET scan_requested = true WHERE id = :s"), {"s": row.share_id})


async def summary(conn: AsyncConnection):
    """Für die Seitenleiste: Zahl der Freigaben, wie viele verbunden sind, Dateien im Index."""
    return (await conn.execute(text(
        "SELECT (SELECT count(*) FROM shares) AS total, (SELECT count(*) FROM shares WHERE status = 'ok') AS ok, "
        "(SELECT count(*) FROM shares WHERE status = 'fehler') AS failed, "
        "(SELECT count(*) FROM documents) AS documents, "
        "(SELECT count(*) FROM documents WHERE state = 'pending') AS pending, "
        "(SELECT max(last_scan_at) FROM shares) AS last_scan"))).one()
