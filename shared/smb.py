"""Zugriff auf Windows- und NAS-Freigaben über SMB, ohne sie auf dem Server einzuhängen.

App und Indexer melden sich selbst mit den unter „Speicherorte“ hinterlegten Zugangsdaten an (smbprotocol, SMB 2/3,
NTLM). Dadurch braucht es weder Rechte zum Einhängen noch Zugangsdaten auf dem Server. Geschrieben wird nur in
Freigaben, die dafür freigegeben sind (erzeugte Abrechnungen, hochgeladene Dokumente).
"""

import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

CONNECT_TIMEOUT_S = 10
# So lange wartet eine Anfrage auf die Antwort des Servers. Die Bibliothek wartet von sich aus ohne Frist: Ein Server,
# der die Verbindung hält und nicht mehr antwortet, hielte sonst den Indexer und jede Anfrage dorthin für immer auf.
READ_TIMEOUT_S = 60
# SMB_ENCRYPT=true: nur verschlüsselte Verbindungen (SMB 3). App und Indexer setzen es beim Start aus den Einstellungen.
# Ohne das ist die Übertragung signiert, aber nicht verschlüsselt, solange der Server es nicht selbst verlangt.
REQUIRE_ENCRYPTION = False
# andere Programme dürfen die Datei gleichzeitig offen haben, auch zum Schreiben (z. B. Office)
SHARE_ACCESS = "rwd"


class SmbError(Exception):
    """Fehler beim Zugriff, mit einer Meldung für die Oberfläche."""


@dataclass(frozen=True)
class SmbTarget:
    server: str
    share: str
    path: str = ""  # Unterordner innerhalb der Freigabe, mit "/"
    username: str = ""
    password: str = field(default="", repr=False)  # nie in einer Meldung oder im Log
    domain: str = ""
    port: int = 445

    @classmethod
    def parse_location(cls, location: str) -> tuple[str, str, str]:
        r"""„\\server\freigabe\ordner“, „//server/freigabe/ordner“ oder „smb://server/freigabe“ -> (Server, Freigabe, Ordner)."""
        value = (location or "").strip().replace("\\", "/")
        value = re.sub(r"^smb:", "", value, flags=re.IGNORECASE)
        parts = [p for p in value.split("/") if p]
        if len(parts) < 2:
            raise SmbError(r"Bitte den Pfad als \\server\freigabe angeben (Unterordner sind erlaubt).")
        if any(p in (".", "..") for p in parts) or not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", parts[0]):
            raise SmbError("Der Pfad enthält ungültige Bestandteile.")
        return parts[0], parts[1], "/".join(parts[2:])

    @property
    def location(self) -> str:
        """Anzeige wie im Windows-Explorer."""
        tail = "\\".join(p for p in [self.share, *self.path.split("/")] if p)
        return f"\\\\{self.server}\\{tail}"

    def unc(self, relative: str = "") -> str:
        parts = [p for p in self.path.split("/") if p] + safe_parts(relative)
        return "\\\\" + "\\".join([self.server, self.share, *parts])

    def _auth(self) -> dict:
        user = f"{self.domain}\\{self.username}" if self.domain and self.username else self.username
        auth = {"username": user or None, "password": self.password or None, "port": self.port,
                "connection_timeout": CONNECT_TIMEOUT_S}
        return {**auth, "encrypt": True} if REQUIRE_ENCRYPTION else auth

def safe_parts(relative: str) -> list[str]:
    """Relativer Pfad mit "/" in Bestandteile; nichts darf aus der Freigabe herausführen."""
    parts = [p for p in (relative or "").replace("\\", "/").split("/") if p]
    if any(p in (".", "..") for p in parts) or posixpath.isabs(relative or ""):
        raise SmbError("Pfad führt aus der Freigabe heraus")
    return parts


def describe(exc: Exception) -> str:
    """Fehler von smbprotocol in eine verständliche Meldung übersetzen."""
    if isinstance(exc, SmbError):
        return str(exc)
    text = f"{type(exc).__name__}: {exc}"
    checks = [
        (("STATUS_LOGON_FAILURE", "STATUS_ACCOUNT_", "STATUS_WRONG_PASSWORD", "SpnegoError", "authentication"),
         "Anmeldung abgelehnt: Benutzer oder Kennwort stimmen nicht."),
        (("STATUS_BAD_NETWORK_NAME",), "Diese Freigabe gibt es auf dem Server nicht."),
        (("STATUS_OBJECT_NAME_NOT_FOUND", "STATUS_OBJECT_PATH_NOT_FOUND", "No such file"),
         "Den Ordner oder die Datei gibt es nicht."),
        (("STATUS_ACCESS_DENIED", "Permission denied"), "Kein Zugriff: Dem Konto fehlt hier das Recht."),
        (("Failed to connect", "timed out", "Connection refused", "Name or service not known", "No route to host",
          "Temporary failure in name resolution"), "Der Server ist nicht erreichbar."),
        (("Connection timeout of",), "Der Server antwortet nicht."),
        (("encryption",), "Der Server bietet keine verschlüsselte Verbindung (SMB_ENCRYPT)."),
    ]
    for needles, message in checks:
        if any(n.lower() in text.lower() for n in needles):
            return message
    return f"Zugriff fehlgeschlagen ({type(exc).__name__})."


def _client():
    import smbclient

    _limit_waiting()
    return smbclient


def _limit_waiting() -> None:
    """Jeder Anfrage an den Server eine Frist geben (READ_TIMEOUT_S). smbprotocol wartet ohne Angabe ohne Ende, und
    smbclient reicht keine Frist durch; deshalb bekommt Connection.receive hier eine Vorgabe. Nach der Frist kommt
    eine SMBException („Connection timeout of …“), die describe() übersetzt."""
    import functools

    from smbprotocol.connection import Connection

    if getattr(Connection.receive, "ic_deadline", False):
        return
    original = Connection.receive

    @functools.wraps(original)
    def receive(self, request, wait=True, timeout=None, resolve_symlinks=True):
        return original(self, request, wait=wait, timeout=READ_TIMEOUT_S if timeout is None else timeout,
                        resolve_symlinks=resolve_symlinks)

    receive.ic_deadline = True
    Connection.receive = receive


@dataclass(frozen=True)
class RemoteFile:
    path: str  # relativ zum Ordner der Freigabe, mit "/"
    size_bytes: int
    mtime: datetime


def access_denied(exc: Exception) -> bool:
    """Der Server hat den Zugriff auf genau diesen Ordner oder diese Datei verweigert (nicht: Anmeldung, Netz)."""
    return isinstance(exc, PermissionError) or "STATUS_ACCESS_DENIED" in f"{type(exc).__name__}: {exc}"


REPARSE_POINT, MOUNT_POINT = 0x400, 0xA0000003  # FILE_ATTRIBUTE_REPARSE_POINT, IO_REPARSE_TAG_MOUNT_POINT


def is_junction(entry) -> bool:
    """Ordner-Verknüpfung (Junction, eingehängtes Laufwerk): Sie zeigt an eine andere Stelle des Servers, auch
    außerhalb der Freigabe. Der Server folgt ihr selbst, deshalb sieht sie wie ein gewöhnlicher Ordner aus; zu
    erkennen ist sie nur an ihrer Markierung (bei Verzeichniseinträgen steht sie im Feld ea_size)."""
    info = getattr(entry, "smb_info", None)
    try:
        return bool(info.file_attributes & REPARSE_POINT) and info.ea_size == MOUNT_POINT
    except (AttributeError, TypeError):
        return False


def walk(target: SmbTarget, excluded_dirs: frozenset[str], only: tuple[str, ...] = (),
         accept=lambda name: True, progress=None, denied: list[str] | None = None) -> tuple[list[RemoteFile], int]:
    """Alle Dateien, die accept(name) annimmt, und die Zahl der übrigen. Versteckte Ordner, Verknüpfungen und
    excluded_dirs werden nicht betreten. progress(n) bekommt nach jedem Ordner die Zahl der bisher gefundenen.

    denied: Mit einer Liste beendet ein Unterordner, den das Konto nicht lesen darf, den Durchlauf nicht mehr. Sein
    Pfad kommt in die Liste, und es geht mit den übrigen weiter. Der oberste Ordner muss immer lesbar sein."""
    smb = _client()
    auth = target._auth()
    files: list[RemoteFile] = []
    skipped = 0
    stack = [list(safe_parts(prefix)) for prefix in only] if only else [[]]
    while stack:
        parts = stack.pop()
        try:
            entries = sorted(smb.scandir(target.unc("/".join(parts)), **auth), key=lambda e: e.name)
        except Exception as exc:
            if parts and denied is not None and access_denied(exc):
                denied.append("/".join(parts))
                continue
            raise
        subdirs = []
        for entry in entries:
            if entry.is_symlink() or is_junction(entry):
                continue
            if entry.is_dir():
                if not entry.name.startswith(".") and entry.name not in excluded_dirs:
                    subdirs.append([*parts, entry.name])
                continue
            if not accept(entry.name):
                skipped += 1
                continue
            info = entry.stat()
            files.append(RemoteFile("/".join([*parts, entry.name]), info.st_size,
                                    datetime.fromtimestamp(info.st_mtime, UTC).replace(microsecond=0)))
        stack.extend(reversed(subdirs))
        if progress is not None:
            progress(len(files))
    files.sort(key=lambda f: f.path)
    return files, skipped


def open_read(target: SmbTarget, relative: str):
    """Datei zum Lesen öffnen (Dateiobjekt, mit with verwenden)."""
    return _client().open_file(target.unc(relative), mode="rb", share_access=SHARE_ACCESS, **target._auth())


def is_file(target: SmbTarget, relative: str) -> bool:
    """Gibt es die Datei? Nur „nicht gefunden“ heißt nein; Verbindungs- und Anmeldefehler gehen an den Aufrufer."""
    import errno
    import stat

    try:
        return stat.S_ISREG(_client().stat(target.unc(relative), **target._auth()).st_mode)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise


def stat_file(target: SmbTarget, relative: str) -> tuple[int, datetime] | None:
    """Größe und Änderungsdatum der Datei, wie walk() sie liefert; None, wenn es sie nicht gibt."""
    import errno
    import stat

    try:
        info = _client().stat(target.unc(relative), **target._auth())
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        raise
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_size, datetime.fromtimestamp(info.st_mtime, UTC).replace(microsecond=0)


def iter_chunks(target: SmbTarget, relative: str, size: int = 1 << 20) -> Iterator[bytes]:
    with open_read(target, relative) as handle:
        while chunk := handle.read(size):
            yield chunk


def top_folders(target: SmbTarget) -> list[str]:
    """Namen der Ordner auf oberster Ebene (ohne versteckte und Verknüpfungen), sortiert."""
    entries = _client().scandir(target.unc(), **target._auth())
    return sorted((e.name for e in entries if e.is_dir() and not e.name.startswith(".")
                   and not e.is_symlink() and not is_junction(e)), key=str.lower)


def dialect(target: SmbTarget) -> str:
    """Ausgehandelte SMB-Version der bestehenden Verbindung zum Server, z. B. „3.1.1“; leer, wenn unbekannt."""
    try:
        # Die Bibliothek hält ihre Verbindungen in _pool; eine öffentliche Abfrage gibt es nicht.
        from smbclient import _pool
        from smbprotocol.connection import Dialects

        for key, connection in list(getattr(_pool, "_SMB_CONNECTIONS", {}).items()):
            if key.split(":")[0].lower() == target.server.lower():
                names = {Dialects.SMB_2_0_2: "2.0.2", Dialects.SMB_2_1_0: "2.1", Dialects.SMB_3_0_0: "3.0",
                         Dialects.SMB_3_0_2: "3.0.2", Dialects.SMB_3_1_1: "3.1.1"}
                return names.get(connection.dialect, "")
    except Exception:  # noqa: S110 - nur eine Zusatzangabe in der Meldung
        pass
    return ""


def check(target: SmbTarget) -> dict:
    """Verbindung prüfen: anmelden und den Ordner auflisten. Liefert Version und Ordner der obersten Ebene;
    SmbError mit einer Meldung für die Oberfläche bei Fehlern."""
    try:
        entries = list(_client().scandir(target.unc(), **target._auth()))
    except Exception as exc:
        raise SmbError(describe(exc)) from exc
    folders = sorted((e.name for e in entries if e.is_dir() and not e.name.startswith(".")), key=str.lower)
    return {"dialect": dialect(target), "folders": folders, "files": len(entries) - sum(1 for e in entries if e.is_dir())}


def write_file(target: SmbTarget, relative: str, data: bytes) -> None:
    """Datei anlegen oder ersetzen; fehlende Ordner auf dem Weg dorthin werden angelegt."""
    smb = _client()
    parts = safe_parts(relative)
    if not parts:
        raise SmbError("Kein Dateiname angegeben")
    if len(parts) > 1:
        smb.makedirs(target.unc("/".join(parts[:-1])), exist_ok=True, **target._auth())
    with smb.open_file(target.unc(relative), mode="wb", **target._auth()) as handle:
        handle.write(data)
