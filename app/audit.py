"""Änderungsprotokoll: wer wann was geändert hat.

Jede schreibende Anfrage (POST) eines angemeldeten Benutzers, die nicht abgelehnt wurde, ergibt eine Zeile in
`audit_log`: Zeitpunkt, Benutzer, lesbarer Vorgang, Pfad und die übermittelten Felder, gekürzt und ohne Kennwörter.
Anmelden und Abmelden stehen nicht darin.
"""

import json
import logging
import re
import time as clock
from datetime import date, datetime, time, timedelta
from urllib.parse import parse_qsl, unquote

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.logsetup import client_ip_var

log = logging.getLogger("ic.audit")

BODY_MAX = 64 << 10  # so viel vom Inhalt einer Anfrage wird für die Einzelheiten gemerkt
VALUE_MAX = 80
DETAILS_MAX = 1500
PATH_MAX = 300
PRUNE_EVERY = 24 * 3600  # Sekunden zwischen zwei Aufräumläufen
FLASH_COOKIE = b"ic_flash="  # Meldung nach einem Formular, siehe app.web.common.redirect
FALLBACK = "Änderung"

SKIP_PATHS = {"/anmelden", "/abmelden"}
# Felder, die nie ins Protokoll kommen: technische und alles, was nach einem Geheimnis klingt
SKIP_FIELDS = {"csrf_token", "login_token", "back", "zurueck"}
SECRET_PARTS = ("password", "passwort", "kennwort", "token", "secret")
# Formulare, deren Felder anders heißen und trotzdem nur Kennwörter enthalten (Kennwort ändern: current, new, repeat)
SECRET_PATH = re.compile(r"kennwort|passwor[dt]")
JSON_LISTS = {"items": "Positionen", "rows": "Zeilen", "values": "Werte", "ids": "Einträge"}


def _table(*entries: tuple[str, str]) -> tuple[tuple[re.Pattern, str], ...]:
    return tuple((re.compile(pattern), label) for pattern, label in entries)


# Vorgänge mit eigenem Namen: ganzer Pfad -> Text. Was hier nicht steht, benennen NOUNS und ENDINGS.
ACTIONS = _table(
    (r"/mein/wohnung", "Mietverhältnis gewählt"),
    (r"/mein/zaehler/eigene", "Eigenen Zähler angelegt"),
    (r"/mein/zaehler/eigene/\d+", "Eigenen Zähler geändert"),
    (r"/mein/zaehler/eigene/\d+/loeschen", "Eigenen Zähler gelöscht"),
    (r"/mein/zaehler/eigene/\d+/ablesung", "Stand eines eigenen Zählers eingetragen"),
    (r"/mein/zaehler/eigene/\d+/ablesung/\d+/loeschen", "Stand eines eigenen Zählers gelöscht"),
    (r"/mein/zaehler/\d+/ablesung", "Zählerstand vom Mieter gemeldet"),
    (r"/mein/zaehler/\d+/ablesung/\d+/loeschen", "Meldung eines Zählerstands zurückgenommen"),
    (r"/mein/nachrichten", "Nachricht an die Verwaltung geschrieben"),
    (r"/mein/nachrichten/\d+", "Nachricht an die Verwaltung geschrieben"),
    (r"/mieterbereich/nachrichten", "Nachricht an einen Mieter geschrieben"),
    (r"/mieterbereich/nachrichten/\d+", "Einem Mieter geantwortet"),
    (r"/mieterbereich/nachrichten/\d+/status", "Anliegen eines Mieters erledigt oder wieder geöffnet"),
    (r"/mieterbereich/mitteilungen", "Mitteilung an Mieter veröffentlicht"),
    (r"/mieterbereich/mitteilungen/\d+", "Mitteilung an Mieter geändert"),
    (r"/mieterbereich/mitteilungen/\d+/loeschen", "Mitteilung an Mieter gelöscht"),
    (r"/vertraege/\d+/zugang", "Zugang für einen Mieter angelegt"),
    (r"/vertraege/\d+/zugang/\d+", "Zugang eines Mieters geändert"),
    (r"/vertraege/\d+/zugang/\d+/loeschen", "Zugang eines Mieters gelöscht"),
    (r"/konto/kennwort", "Kennwort geändert"),
    (r"/konto/farbmodus", "Farbmodus gewählt"),
    (r"/buchungen/mieten/nicht-gezahlt", "Miete als nicht gezahlt gekennzeichnet"),
    (r"/buchungen/mieten/gezahlt", "Miete wieder als gezahlt gebucht"),
    (r"/buchungen/mieten/zahlung", "Zahlung oder Verrechnung einer Miete erfasst"),
    (r"/buchungen/mieten/zeitraum", "Mieten eines Zeitraums gekennzeichnet"),
    (r"/buchungen/import(/.*)?/(vorschau|pruefen)", "Import von Buchungen geprüft"),
    (r"/buchungen/import(/.*)?", "Buchungen importiert"),
    (r"/buchungen/\d+/(teilen|aufteilen)", "Buchung aufgeteilt"),
    (r"/buchungen/\d+/belege", "Belege einer Buchung geändert"),
    (r"/fristen/\d+/bearbeiten", "Termin geändert"),
    (r"/buchungen/offen", "Forderung gespeichert"),
    (r"/buchungen/offen/miete", "Mahnstufe einer Miete gesetzt"),
    (r"/buchungen/offen/\d+/zahlung", "Zahlung auf eine Forderung erfasst"),
    (r"/buchungen/offen/\d+/ausbuchen", "Forderung ausgebucht"),
    (r"/buchungen/offen/\d+/loeschen", "Forderung gelöscht"),
    (r"/haeuser/\d+/eigentuemer", "Eigentümer gespeichert"),
    (r"/vertraege/\d+/haushalt", "Personenzahl des Haushalts geändert"),
    (r"/vertraege/\d+/personen", "Personen des Mietverhältnisses geändert"),
    (r"/zaehler/ablesung", "Zählerstände erfasst"),
    (r"/zaehler/import/vorschau", "Import von Zählerständen geprüft"),
    (r"/zaehler/import", "Zählerstände importiert"),
    (r"/zaehler/\d+/wechsel", "Zähler gewechselt"),
    (r"/zaehler/\d+/vorgaenger", "Zählerwechsel gespeichert"),
    (r"/zaehler/\d+/vorgaenger/loesen", "Verbindung zum Vorgänger gelöst"),
    (r"/zaehler/\d+/ablesung", "Zählerstand gespeichert"),
    (r"/zaehler/\d+/ablesung/\d+/loeschen", "Zählerstand gelöscht"),
    (r"/dokumente/hochladen", "Dokument hochgeladen"),
    (r"/dokumente/\d+/nicht-buchen", "Beleg als nicht zu buchen gekennzeichnet"),
    (r"/dokumente/\d+/neu-lesen", "Dokument neu gelesen"),
    (r"/vertraege/\d+/miete", "Mietanpassung gespeichert"),
    (r"/vertraege/\d+/miete/\d+/loeschen", "Mietanpassung gelöscht"),
    (r"/nebenkosten", "Abrechnung angelegt"),
    (r"/nebenkosten/\d+/nacherfasst", "Abrechnung auf Nacherfassen gestellt"),
    (r"/nebenkosten/kostenarten", "Kostenart gespeichert"),
    (r"/nebenkosten/kostenarten/haus/\d+", "Umlageschlüssel des Hauses gespeichert"),
    (r"/nebenkosten/\d+/nacherfassen", "Abrechnung nacherfasst"),
    (r"/nebenkosten/\d+/vorauszahlungen", "Neue Vorauszahlungen als Mietstand angelegt"),
    (r"/nebenkosten/\d+/positionen", "Positionen der Abrechnung gespeichert"),
    (r"/nebenkosten/\d+/uebernehmen", "Buchungen in die Abrechnung übernommen"),
    (r"/nebenkosten/\d+/werte", "Werte der Abrechnung gespeichert"),
    (r"/nebenkosten/\d+/abschliessen", "Abrechnung abgeschlossen"),
    (r"/nebenkosten/\d+/oeffnen", "Abrechnung wieder geöffnet"),
    (r"/fristen", "Frist angelegt"),
    (r"/instandhaltung/\d+/loeschen", "Arbeit gelöscht"),
    (r"/instandhaltung/\d+", "Arbeit geändert"),
    (r"/instandhaltung", "Arbeit eingetragen"),
    (r"/einstellungen/arbeiten", "Stundensatz der Eigenleistung geändert"),
    (r"/einstellungen/benutzer/\d+/haeuser", "Häuser eines Benutzers geändert"),
    (r"/einstellungen/stammdaten", "Stammdaten geändert"),
    (r"/speicherorte/test", "Speicherort geprüft"),
    (r"/speicherorte/ordner/\d+", "Ordner eines Speicherorts zugeordnet"),
    (r"/speicherorte/\d+/abgleich", "Abgleich eines Speicherorts angefordert"),
)

# Abschnitt des Pfads -> Gegenstand. Es zählt der letzte passende Abschnitt: /haeuser/3/wohnungen/neu ist eine Wohnung.
NOUNS = _table(
    (r"haeuser|haus", "Haus"),
    (r"wohnungen|wohnung|einheiten", "Wohnung"),
    (r"vertraege|vertrag", "Mietvertrag"),
    (r"mieten|miete", "Miete"),
    (r"mieter", "Mieter"),
    (r"personen|belegung", "Personenzahl"),
    (r"eigentuemer", "Eigentümer"),
    (r"buchungen|buchung", "Buchung"),
    (r"forderungen|forderung|rueckstaende", "Forderung"),
    (r"mahnungen|mahnung", "Mahnung"),
    (r"zahlungen|zahlung", "Zahlung"),
    (r"kaution", "Kaution"),
    (r"dokumente|dokument", "Dokument"),
    (r"belege|beleg", "Beleg"),
    (r"nebenkosten|abrechnungen|abrechnung", "Abrechnung"),
    (r"kostenarten|kostenart", "Kostenart"),
    (r"positionen|position", "Position"),
    (r"schluessel|umlage", "Umlageschlüssel"),
    (r"werte", "Werte"),
    (r"zaehler", "Zähler"),
    (r"staende|stand|zaehlerstaende|ablesungen|ablesung", "Zählerstand"),
    (r"fristen|frist", "Frist"),
    (r"benutzer", "Benutzer"),
    (r"speicherorte|speicherort", "Speicherort"),
    (r"stammdaten", "Stammdaten"),
    (r"absender", "Absender"),
    (r"konto", "Konto"),
)

# letzter Abschnitt des Pfads -> was geschehen ist
ENDINGS = _table(
    (r"loeschen|entfernen", "gelöscht"),
    (r"neu|anlegen", "angelegt"),
    (r"bearbeiten|aendern", "geändert"),
    (r"speichern", "gespeichert"),
    (r"hochladen", "hochgeladen"),
    (r"import|importieren|einlesen", "importiert"),
    (r"zuordnen", "zugeordnet"),
    (r"uebernehmen", "übernommen"),
    (r"abschliessen", "abgeschlossen"),
    (r"oeffnen", "wieder geöffnet"),
    (r"erledigt|erledigen", "erledigt"),
    (r"nacherfassen", "nacherfasst"),
    (r"tauschen|wechseln", "getauscht"),
)


def _lookup(table, value: str) -> str | None:
    return next((label for pattern, label in table if pattern.fullmatch(value)), None)


def action(path: str) -> str:
    """Lesbare Bezeichnung eines Vorgangs aus dem Pfad: „Buchung angelegt“, „Haus geändert“. Unbekannt: „Änderung“."""
    path = path.rstrip("/")
    named = _lookup(ACTIONS, path)
    if named:
        return named
    parts = [part for part in path.split("/") if part]
    if not parts:
        return FALLBACK
    last = parts[-1]
    verb = _lookup(ENDINGS, last)
    noun = next((found for found in (_lookup(NOUNS, part) for part in reversed(parts if verb is None else parts[:-1]))
                 if found), None)
    if noun is None:
        return f"Eintrag {verb}" if verb else FALLBACK
    if verb is None:
        # /fristen legt an, /haeuser/3/eigentuemer speichert zu einem Haus, alles andere (/speicherorte/3) ändert
        below = any(part.isdigit() for part in parts[:-1])
        verb = "geändert" if _lookup(NOUNS, last) is None else ("gespeichert" if below else "angelegt")
    return f"{noun} {verb}"


def _clean(value: str) -> str:
    """Ohne Nullzeichen und ohne halbe Zeichenpaare (aus JSON wie "\\ud800"): Beides nimmt die Datenbank nicht an, und
    eine Zeile, die sich nicht schreiben lässt, fehlte im Protokoll."""
    return " ".join(value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8").split())


def _secret(name: str) -> bool:
    lowered = name.lower()
    return lowered in SKIP_FIELDS or any(part in lowered for part in SECRET_PARTS)


def _cut(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def _fields(pairs, limit: int = DETAILS_MAX) -> str:
    """„name=wert; name=wert“. Passt nicht alles in limit, nennt der Schluss, wie viele Felder fehlen: Wer die
    eigentlichen Felder hinter Füllfeldern versteckt, hinterlässt wenigstens diese Zahl."""
    fields: dict[str, list[str]] = {}
    for name, value in pairs:
        name, value = _clean(name), _clean(value)
        if name and value and not _secret(name):
            fields.setdefault(_cut(name, VALUE_MAX), []).append(_cut(value, VALUE_MAX))
    parts = [f"{name}={', '.join(values)}" for name, values in fields.items()]
    shown: list[str] = []
    for index, part in enumerate(parts):
        rest = len(parts) - index
        tail = f"… und {rest} weitere Felder" if rest > 1 else ""
        if len("; ".join([*shown, part])) + (len(tail) + 2 if tail else 0) > limit and rest > 1:
            return "; ".join([*shown, tail])
        shown.append(part)
    return "; ".join(shown)


def field_details(pairs) -> str:
    """Felder (Name, Wert) als „name=wert; name=wert“, gekürzt, ohne leere, technische und geheime. Für Formulare mit
    Dateien, deren Inhalt die Middleware nicht mitliest: Die Seite legt das Ergebnis in request.state.audit_details."""
    return _cut(_fields(pairs), DETAILS_MAX)


def _form_details(body: bytes, complete: bool) -> str:
    pairs = parse_qsl(body.decode("utf-8", "replace"))  # leere Felder fallen weg
    if not complete and pairs:
        pairs.pop()  # das letzte Feld ist abgeschnitten
    result = _fields(pairs)
    return result if complete else f"{result}; …".removeprefix("; ")


def _json_details(body: bytes, complete: bool) -> str:
    """Nur eine Zusammenfassung: Zahl der Einträge und Namen der Felder, keine Inhalte."""
    try:
        if not complete:
            raise ValueError
        payload = json.loads(body)
    except ValueError:
        return "JSON"
    if isinstance(payload, list):
        return f"{len(payload)} Einträge"
    if not isinstance(payload, dict):
        return "JSON"
    lists = [f"{len(value)} {JSON_LISTS.get(key, _cut(_clean(str(key)), 40))}"
             for key, value in payload.items() if isinstance(value, list)]
    names = [_cut(_clean(str(key)), 40) for key, value in payload.items()
             if not isinstance(value, list) and not _secret(str(key))]
    return "; ".join([*lists, *([f"Felder: {', '.join(names)}"] if names else [])])


# Eigene Zähler eines Mieters gehören ihm: Das Protokoll hält fest, dass etwas eingetragen wurde, nicht was
PRIVATE_PATH = re.compile(r"/mein/zaehler/eigene(/.*)?")


def details(path: str, content_type: str, body: bytes, size: int, form=None) -> str:
    """Die übermittelten Felder als „name=wert; name=wert“, gekürzt, ohne Kennwörter und technische Felder. form: die
    Textfelder eines Formulars mit Dateien (multipart), wie sie csrf_protect gelesen hat – den Inhalt liest die
    Middleware dort nicht mit. Auch ein gewöhnliches Formular lässt sich so schicken; seine Felder stehen dann
    genauso im Protokoll."""
    kind = content_type.split(";")[0].strip().lower()
    if SECRET_PATH.search(path) or PRIVATE_PATH.fullmatch(path.rstrip("/")):
        return ""
    if kind == "multipart/form-data":
        fields = _fields(form or (), DETAILS_MAX - 20)
        return _cut("Datei-Upload" + (f"; {fields}" if fields else ""), DETAILS_MAX)
    complete = len(body) >= size
    if kind == "application/x-www-form-urlencoded":
        result = _form_details(body, complete)
    elif kind == "application/json" or kind.endswith("+json"):
        result = _json_details(body, complete)
    else:
        result = ""
    return _cut(result, DETAILS_MAX)


def _flash_error(headers) -> bool:
    """Die Antwort bringt eine Fehlermeldung mit (redirect(..., error=…)): Die Eingabe wurde nicht oder nicht ganz
    übernommen."""
    for name, value in headers:
        if name.lower() == b"set-cookie" and value.startswith(FLASH_COOKIE):
            raw = value[len(FLASH_COOKIE):].split(b";")[0].strip(b'"').decode("latin-1")
            try:
                return json.loads(unquote(raw)).get("kind") == "error"
            except (ValueError, AttributeError):
                return False
    return False


async def record(conn: AsyncConnection, *, user_id: int | None, username: str, path: str, status: int,
                 client: str = "", details: str = "", action_label: str | None = None) -> None:
    """Eine Zeile schreiben. Ein inzwischen gelöschtes Konto bleibt mit seinem Namen stehen."""
    await conn.execute(text(
        "INSERT INTO audit_log (user_id, username, action, path, status, client, details) VALUES "
        "((SELECT id FROM users WHERE id = :user_id), :username, :action, :path, :status, :client, :details)"),
        {"user_id": user_id, "username": username, "action": action_label or action(path),
         "path": _cut(path.replace("\x00", ""), PATH_MAX), "status": status, "client": client[:64],
         "details": details})


async def note(conn: AsyncConnection, what: str, details: str = "", *, username: str = "Skript") -> None:
    """Eintrag für einen Lauf ohne Oberfläche (Nachpflege per Skript, Import über die Funktionen der App): Die
    Zeilen des Protokolls entstehen sonst nur aus Web-Anfragen. Ein Eintrag je Lauf, mit Zahlen in details.

        await audit.note(conn, "Nachpflege Zähler", "18 Zähler, 168 Ablesungen", username="nachpflege")

    Von der Kommandozeile: python -m app.audit "Nachpflege Zähler" "18 Zähler, 168 Ablesungen"
    """
    what = _cut(_clean(what), 160)
    if not what:
        raise ValueError("Der Vorgang braucht eine Bezeichnung.")
    await record(conn, user_id=None, username=_cut(_clean(username), 80) or "Skript", path="", status=0,
                 details=_cut(_clean(details), DETAILS_MAX), action_label=what)


async def prune(conn: AsyncConnection, keep_days: int) -> int:
    """Zeilen löschen, die älter sind als keep_days Tage; 0 oder weniger: nichts löschen. Gibt ihre Zahl zurück."""
    if keep_days <= 0:
        return 0
    result = await conn.execute(text("DELETE FROM audit_log WHERE at < now() - make_interval(days => :days)"),
                                {"days": keep_days})
    return result.rowcount


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def listing(conn: AsyncConnection, *, user_id: int | None = None, query: str = "", day_from: date | None = None,
                  day_to: date | None = None, offset: int = 0, limit: int = 50) -> tuple[list, int]:
    """Zeilen nach Filter, neueste zuerst; dazu ihre Zahl über alle Seiten. Die Tage gelten in Ortszeit."""
    params: dict = {"limit": limit, "offset": offset}
    where = "true"
    if user_id is not None:
        where += " AND user_id = :user_id"
        params["user_id"] = user_id
    if query.strip():
        where += " AND (action ILIKE :q OR path ILIKE :q OR details ILIKE :q OR username ILIKE :q)"
        params["q"] = _like(query.strip())
    if day_from is not None:
        where += " AND at >= :at_from"
        params["at_from"] = datetime.combine(day_from, time.min).astimezone()
    if day_to is not None:
        where += " AND at < :at_to"
        params["at_to"] = datetime.combine(day_to + timedelta(days=1), time.min).astimezone()
    rows = (await conn.execute(text(
        "SELECT id, at, user_id, username, action, path, status, client, details FROM audit_log "
        f"WHERE {where} ORDER BY at DESC, id DESC LIMIT :limit OFFSET :offset"), params)).all()
    count = (await conn.execute(text(f"SELECT count(*) FROM audit_log WHERE {where}"), params)).scalar_one()
    return rows, count


async def users(conn: AsyncConnection) -> list:
    """Benutzer, die im Protokoll vorkommen (id, username), nach Namen. Gelöschte Konten findet die Suche."""
    return (await conn.execute(text(
        "SELECT user_id AS id, max(username) AS username FROM audit_log WHERE user_id IS NOT NULL "
        "GROUP BY user_id ORDER BY 2"))).all()


class AuditMiddleware:
    """Schreibt nach jeder angenommenen POST-Anfrage eines angemeldeten Benutzers eine Zeile ins Protokoll.

    Reines ASGI: Der Inhalt der Anfrage wird beim Durchreichen mitgelesen (höchstens BODY_MAX, Uploads gar nicht) und
    nicht verändert. Geschrieben wird nach der Antwort; ein Fehler dabei steht im Log und stört die Anfrage nicht.
    Die Middleware liegt innerhalb von RequestContextMiddleware, damit die Adresse des Aufrufers noch gesetzt ist.
    """

    def __init__(self, app):
        self.app = app
        self._pruned: float | None = None  # Zeitpunkt des letzten Aufräumens (monotone Uhr)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") in SKIP_PATHS:
            await self.app(scope, receive, send)
            return

        content_type = dict(scope["headers"]).get(b"content-type", b"").decode("latin-1")
        keep = not content_type.lower().startswith("multipart/")
        body = bytearray()
        size = 0
        status = 500
        rejected = False

        async def receive_and_note():
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body") or b""
                size += len(chunk)
                if keep and len(body) < BODY_MAX:
                    body.extend(chunk[:BODY_MAX - len(body)])
            return message

        async def send_and_note(message):
            nonlocal status, rejected
            if message["type"] == "http.response.start":
                status = message["status"]
                rejected = _flash_error(message.get("headers") or ())
            await send(message)

        await self.app(scope, receive_and_note, send_and_note)

        state = scope.get("state")
        session = state.get("session") if isinstance(state, dict) else getattr(state, "session", None)
        if status >= 400 or session is None:
            return
        # Formular mit Dateien: Die Seite hat die Felder selbst benannt (field_details)
        noted = state.get("audit_details") if isinstance(state, dict) else getattr(state, "audit_details", None)
        form = state.get("audit_form") if isinstance(state, dict) else getattr(state, "audit_form", None)
        try:
            path = scope["path"]
            label = action(path) + (" (mit Fehlermeldung)" if rejected else "")
            engine = scope["app"].state.engine
            row = {"user_id": session.user.id, "username": session.user.username, "path": path, "status": status,
                   "client": client_ip_var.get(), "action_label": label}
            try:
                found = (_cut(_clean(noted), DETAILS_MAX) if isinstance(noted, str) else
                         details(path, content_type, bytes(body), size, form))
                async with engine.begin() as conn:
                    await record(conn, **row, details=found)
            except Exception:  # noqa: BLE001 - die Zeile muss trotzdem entstehen: dann ohne Einzelheiten
                log.exception("Einzelheiten fürs Änderungsprotokoll nicht lesbar")
                async with engine.begin() as conn:
                    await record(conn, **row, details="Einzelheiten nicht lesbar")
            now = clock.monotonic()
            if self._pruned is None or now - self._pruned >= PRUNE_EVERY:
                self._pruned = now
                async with engine.begin() as conn:
                    await prune(conn, scope["app"].state.settings.audit_keep_days)
        except Exception:  # noqa: BLE001 - das Protokoll darf keine Anfrage stören
            log.exception("Das Änderungsprotokoll ließ sich nicht schreiben")


def main(argv: list[str]) -> int:
    """python -m app.audit "Vorgang" ["Einzelheiten"] [--benutzer NAME]: einen Lauf ohne Oberfläche festhalten."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.config import get_settings

    args, username = list(argv), "Skript"
    if "--benutzer" in args:
        at = args.index("--benutzer")
        username = args[at + 1] if at + 1 < len(args) else username
        del args[at:at + 2]
    if not 1 <= len(args) <= 2 or not args[0].strip():
        print('Aufruf: python -m app.audit "Vorgang" ["Einzelheiten"] [--benutzer NAME]')
        return 2

    async def write() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await note(conn, args[0], args[1] if len(args) > 1 else "", username=username)
        finally:
            await engine.dispose()

    asyncio.run(write())
    print("Eingetragen.")
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
