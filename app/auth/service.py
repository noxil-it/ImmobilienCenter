"""Benutzer, Kennwörter und Sitzungen.

Kennwörter werden mit Argon2id gespeichert. Der Sitzungs-Cookie enthält einen Zufallswert; in der
Datenbank steht nur dessen SHA-256, ein Abzug der Tabelle reicht also nicht zum Anmelden.
"""

import asyncio
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.access import ALL, MODULES, Scope
from app.config import Settings

log = logging.getLogger("ic.auth")

# Stufe am Konto, aufsteigend: jede darf, was die vorherige darf.
# leser: alles ansehen · verwalter: Daten pflegen, abrechnen · admin: dazu Benutzer, Speicherorte, Einstellungen
ROLES = ("leser", "verwalter", "admin")
# Mieter: keine Stufe dieser Reihe. Das Konto öffnet nur den Mieter-Bereich (/mein) und dort nur, was zu seinen
# Mietverhältnissen gehört (user_leases, app/portal.py); has() ist für jede Stufe falsch, alle Rechte sind leer.
TENANT = "mieter"
ROLE_LABELS = {"leser": "Nur lesen", "verwalter": "Verwalter", "admin": "Administrator", TENANT: "Mieter"}
# SQL-Bedingung für eine Zeile `u` aus users: Sie ist der letzte aktive Administrator.
LAST_ADMIN_SQL = ("(u.role = 'admin' AND u.active AND NOT EXISTS (SELECT 1 FROM users o WHERE o.role = 'admin' "
                  "AND o.active AND o.id <> u.id))")
LAST_ADMIN_MESSAGE = "Es muss immer mindestens einen aktiven Administrator geben."

USERNAME_MAX = 64
PASSWORD_MAX = 200

_hasher = PasswordHasher()
# Gleicher Aufwand, wenn es den Benutzer nicht gibt: sonst verrät die Antwortzeit gültige Namen
_DUMMY_HASH = _hasher.hash("kein-benutzer")


ANYWHERE = object()  # User.can ohne Haus: an irgendeinem


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str
    role: str
    must_change_password: bool = False
    theme: str = ""  # gewählter Farbmodus: system, light, dark; leer: noch nichts gewählt (gilt wie system)
    houses: frozenset[int] | None = None  # None: alle Häuser; sonst die mit irgendeinem Recht (leer: keins)
    # Modul -> (Häuser mit „lesen“, Häuser mit „bearbeiten“); None: alle Häuser, alles nach Rolle. Admin: immer None.
    # „bearbeiten“ ist bei der Rolle Leser immer leer: Die Rolle bleibt die Obergrenze.
    rights: dict[str, tuple[frozenset[int], frozenset[int]]] | None = None

    def has(self, role: str) -> bool:
        return self.role in ROLES and ROLES.index(self.role) >= ROLES.index(role)

    @property
    def tenant(self) -> bool:
        """Konto eines Mieters: nur der Mieter-Bereich."""
        return self.role == TENANT

    @property
    def scope(self) -> Scope:
        """Die Häuser, an denen der Benutzer irgendein Recht hat: für ihre Namen als Beschriftung. Was ein Modul
        zeigt oder ändert, hängt an scope_of."""
        return Scope(self.houses, None if self.rights is None else self.rights["dokumente"][0])

    def scope_of(self, module: str, write: bool = False) -> Scope:
        """Die Häuser, an denen der Benutzer dieses Modul liest oder (write) bearbeitet, als Geltungsbereich für
        Listen und Schreibfunktionen."""
        if self.rights is None:
            return ALL
        return Scope(self.rights[module][1 if write else 0], self.rights["dokumente"][0])

    def can(self, module: str, house_id=ANYWHERE, write: bool = False) -> bool:
        """Hat der Benutzer das Modul an diesem Haus (ohne Angabe: an irgendeinem)? write: mit „bearbeiten“; das
        verlangt auch bei allen Häusern die Rolle Verwalter."""
        if write and not self.has("verwalter"):
            return False
        if self.rights is None:
            return True
        houses = self.rights[module][1 if write else 0]
        return bool(houses) if house_id is ANYWHERE else house_id in houses

    def edits(self, module: str, house_id=ANYWHERE) -> bool:
        """Darf der Benutzer in diesem Modul an diesem Haus (ohne Angabe: an irgendeinem) ändern?"""
        return self.can(module, house_id, write=True)

    @property
    def limited(self) -> bool:
        """Auf einzelne Häuser beschränkt (Vorlagen blenden dann aus, was allen Häusern gilt)."""
        return self.rights is not None


@dataclass(frozen=True)
class Session:
    user: User
    csrf_token: str
    token_hash: str


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def password_problem(password: str, settings: Settings) -> str | None:
    if len(password) < settings.password_min_length:
        return f"Das Kennwort braucht mindestens {settings.password_min_length} Zeichen."
    if len(password) > PASSWORD_MAX:
        return f"Das Kennwort ist zu lang (höchstens {PASSWORD_MAX} Zeichen)."
    return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LoginThrottle:
    """Bremst das Raten von Kennwörtern, ohne dass sich ein Konto von außen aussperren lässt.

    - Name und Adresse zusammen: Nach max_failures Fehlversuchen ist dieser Name von dieser Adresse für einige Minuten
      gesperrt. Fehlversuche einer fremden Adresse sperren den Inhaber an seiner eigenen nicht.
    - Der Name über alle Adressen: Nach name_failures Fehlversuchen (verteiltes Raten) ist er gesperrt – außer von
      Adressen, von denen sich dieser Name vor kurzem richtig angemeldet hat.
    - Die Adresse: Von ihr kommen in einer Minute zu viele Fehlversuche (gleich, unter welchen Namen). Wer sich vor
      kurzem richtig angemeldet hat, kommt auch von einer gesperrten Adresse durch: Hinter einem Reverse-Proxy teilen
      sich viele Personen eine Adresse.

    Die Zähler liegen im Arbeitsspeicher des App-Prozesses.
    """

    MAX_NAMES = 10_000
    KNOWN_SECONDS = 12 * 3600

    def __init__(self, max_failures: int, lock_minutes: int, address_failures: int = 0, name_failures: int = 0):
        self.max_failures = max_failures
        self.lock_seconds = lock_minutes * 60
        self.address_failures = address_failures
        self.name_failures = name_failures
        self._failures: dict[tuple[str, str], tuple[int, float]] = {}  # (Name, Adresse) -> Anzahl, letzter Versuch
        self._names: dict[str, tuple[int, float]] = {}  # Name -> Anzahl über alle Adressen, letzter Versuch
        self._address: dict[str, tuple[int, float]] = {}
        self._address_locked: dict[str, float] = {}
        self._known: dict[str, float] = {}
        self._trusted: dict[tuple[str, str], float] = {}  # (Name, Adresse) -> letzte richtige Anmeldung

    def _count(self, counts: dict, key) -> int:
        """Fehlversuche zu diesem Schlüssel; nach der Sperrfrist ohne neuen Versuch beginnt die Zählung neu."""
        count, since = counts.get(key, (0, 0.0))
        if count and time.monotonic() - since >= self.lock_seconds:
            counts.pop(key, None)
            return 0
        return count

    def locked(self, username: str, address: str = "") -> bool:
        if self._count(self._failures, (username, address)) >= self.max_failures:
            return True
        if self.name_failures > 0 and self._count(self._names, username) >= self.name_failures:
            return time.monotonic() - self._trusted.get((username, address), -self.KNOWN_SECONDS) >= self.KNOWN_SECONDS
        return False

    def address_locked(self, address: str, username: str) -> bool:
        until = self._address_locked.get(address)
        if until is None:
            return False
        now = time.monotonic()
        if now >= until:
            del self._address_locked[address]
            return False
        return now - self._known.get(username, -self.KNOWN_SECONDS) >= self.KNOWN_SECONDS

    def _note(self, counts: dict, key, now: float) -> None:
        counts[key] = (self._count(counts, key) + 1, now)
        if len(counts) > self.MAX_NAMES:
            # Es gehen die ältesten Einträge, nicht alle: Sonst ließe sich eine Sperre mit einer Flut erfundener
            # Namen aufheben.
            fresh = {name: entry for name, entry in counts.items() if now - entry[1] < self.lock_seconds}
            newest = sorted(fresh.items(), key=lambda item: item[1][1], reverse=True)[: self.MAX_NAMES // 2]
            counts.clear()
            counts.update(newest)

    def failed(self, username: str, address: str = "") -> bool:
        """Fehlversuch zählen. Liefert True, wenn die Adresse damit gesperrt wurde."""
        now = time.monotonic()
        self._note(self._failures, (username, address), now)
        self._note(self._names, username, now)
        if not address or self.address_failures <= 0:
            return False
        tries, since = self._address.get(address, (0, now))
        if now - since >= 60:
            tries, since = 0, now
        tries += 1
        if tries < self.address_failures:
            self._address[address] = (tries, since)
            if len(self._address) > self.MAX_NAMES:
                self._address.clear()
            return False
        self._address.pop(address, None)
        if len(self._address_locked) >= self.MAX_NAMES:
            self._address_locked.clear()
        self._address_locked[address] = now + self.lock_seconds
        return True

    def succeeded(self, username: str, address: str = "") -> None:
        self._failures.pop((username, address), None)
        now = time.monotonic()
        for known, key in ((self._known, username), (self._trusted, (username, address))):
            if len(known) >= self.MAX_NAMES:
                known.clear()
            known[key] = now


# rights: NULL für alle Häuser (Administratoren immer), sonst je Zeile aus user_houses [Haus, Modul, bearbeiten]
_USER_COLUMNS = ("u.id, u.username, u.display_name, u.role, u.must_change_password, u.theme, "
                 "CASE WHEN u.role = 'admin' OR (u.all_houses AND u.role <> 'mieter') THEN NULL "
                 "ELSE (SELECT coalesce(json_agg(json_build_array(h.house_id, h.module, h.write)), '[]'::json) "
                 "FROM user_houses h WHERE h.user_id = u.id AND u.role <> 'mieter') END AS rights")


def rights_from(rows, role: str) -> dict[str, tuple[frozenset[int], frozenset[int]]]:
    """Zeilen [Haus, Modul, bearbeiten] -> Rechte je Modul. Die Rolle Leser bearbeitet nichts, gleich was dasteht."""
    read: dict[str, set[int]] = {module: set() for module in MODULES}
    edit: dict[str, set[int]] = {module: set() for module in MODULES}
    for house_id, module, write in rows:
        if module in read:
            read[module].add(house_id)
            if write and role != "leser":
                edit[module].add(house_id)
    return {module: (frozenset(read[module]), frozenset(edit[module])) for module in MODULES}


def user_from_row(row) -> User:
    # ein Mieter hat an keinem Haus ein Modul, gleich was in der Zeile steht
    rights = rights_from((), row.role) if row.role == TENANT else (
        None if row.rights is None else rights_from(row.rights, row.role))
    houses = None if rights is None else frozenset().union(*(read for read, _ in rights.values()))
    return User(row.id, row.username, row.display_name, row.role, row.must_change_password, row.theme or "",
                houses, rights)


async def authenticate(conn: AsyncConnection, username: str, password: str) -> User | None:
    row = (await conn.execute(
        text(f"SELECT {_USER_COLUMNS}, u.password_hash FROM users u WHERE u.username = :username AND u.active"),
        {"username": username.strip().lower()},
    )).one_or_none()
    # Argon2 rechnet absichtlich lange: in einem eigenen Faden, damit währenddessen andere Anfragen laufen
    if not await asyncio.to_thread(verify_password, row.password_hash if row else None, password):
        return None
    if _hasher.check_needs_rehash(row.password_hash):
        await conn.execute(text("UPDATE users SET password_hash = :h WHERE id = :id"),
                           {"h": await asyncio.to_thread(hash_password, password), "id": row.id})
    await conn.execute(text("UPDATE users SET last_login_at = now() WHERE id = :id"), {"id": row.id})
    return user_from_row(row)


async def create_session(conn: AsyncConnection, user_id: int, hours: int) -> str:
    """Legt eine Sitzung an und liefert den Wert für den Cookie."""
    token = secrets.token_urlsafe(32)
    await conn.execute(
        text("INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at) "
             "VALUES (:t, :u, :c, now() + make_interval(hours => :h))"),
        {"t": token_hash(token), "u": user_id, "c": secrets.token_urlsafe(32), "h": hours},
    )
    await conn.execute(text("DELETE FROM sessions WHERE expires_at < now()"))
    return token


async def load_session(conn: AsyncConnection, token: str) -> Session | None:
    """Die Sitzung zum Cookie. Sie endet session_hours nach der Anmeldung und verlängert sich nicht mit der Nutzung."""
    hashed = token_hash(token)
    row = (await conn.execute(
        text(f"SELECT {_USER_COLUMNS}, s.csrf_token, s.last_seen_at < now() - interval '5 minutes' AS stale "
             "FROM sessions s JOIN users u ON u.id = s.user_id "
             "WHERE s.token_hash = :t AND s.expires_at > now() AND u.active"),
        {"t": hashed},
    )).one_or_none()
    if row is None:
        return None
    if row.stale:  # nicht bei jeder Anfrage schreiben
        await conn.execute(text("UPDATE sessions SET last_seen_at = now() WHERE token_hash = :t"), {"t": hashed})
    return Session(user_from_row(row), row.csrf_token, hashed)


async def delete_session(conn: AsyncConnection, hashed: str) -> None:
    await conn.execute(text("DELETE FROM sessions WHERE token_hash = :t"), {"t": hashed})


async def delete_user_sessions(conn: AsyncConnection, user_id: int, keep: str | None = None) -> None:
    await conn.execute(text("DELETE FROM sessions WHERE user_id = :u AND token_hash IS DISTINCT FROM :keep"),
                       {"u": user_id, "keep": keep})


def username_problem(username: str) -> str | None:
    if not 2 <= len(username) <= USERNAME_MAX:
        return f"Der Benutzername braucht 2 bis {USERNAME_MAX} Zeichen."
    if not all(ch.isalnum() or ch in "._-@" for ch in username):
        return "Im Benutzernamen sind nur Buchstaben, Ziffern und . _ - @ erlaubt."
    return None


async def create_user(conn: AsyncConnection, *, username: str, display_name: str, email: str | None, role: str,
                      password: str, must_change_password: bool, settings: Settings) -> int:
    """Legt einen Benutzer an. Bei ungültigen Angaben ValueError mit einer Meldung für die Oberfläche."""
    username = username.strip().lower()
    problem = username_problem(username) or password_problem(password, settings)
    if role not in ROLES and role != TENANT:
        problem = problem or "Unbekannte Rolle."
    if problem:
        raise ValueError(problem)
    try:
        async with conn.begin_nested():
            return (await conn.execute(
                text("INSERT INTO users (username, display_name, email, role, password_hash, must_change_password) "
                     "VALUES (:username, :display_name, :email, :role, :hash, :must) RETURNING id"),
                {"username": username, "display_name": display_name.strip() or username,
                 "email": (email or "").strip() or None, "role": role,
                 "hash": await asyncio.to_thread(hash_password, password), "must": must_change_password},
            )).scalar_one()
    except IntegrityError:
        raise ValueError("Diesen Benutzernamen gibt es schon.") from None


async def set_password(conn: AsyncConnection, user_id: int, password: str, must_change_password: bool) -> None:
    await conn.execute(
        text("UPDATE users SET password_hash = :h, must_change_password = :must WHERE id = :id"),
        {"h": await asyncio.to_thread(hash_password, password), "must": must_change_password, "id": user_id},
    )


async def ensure_first_admin(engine: AsyncEngine, settings: Settings) -> bool:
    """Legt beim ersten Start den Administrator aus .env an. Liefert, ob es danach Benutzer gibt."""
    async with engine.begin() as conn:
        if (await conn.execute(text("SELECT count(*) FROM users"))).scalar_one():
            return True
        if not settings.admin_password:
            log.warning("Noch kein Benutzer angelegt: ADMIN_PASSWORD in .env setzen und die App neu starten")
            return False
        try:
            await create_user(conn, username=settings.admin_username, display_name="Administrator", email=None,
                              role="admin", password=settings.admin_password, must_change_password=True,
                              settings=settings)
        except ValueError as exc:
            log.error("Administrator aus .env nicht angelegt: %s", exc)
            return False
        log.info("Ersten Administrator angelegt", extra={"username": settings.admin_username.lower()})
        return True
