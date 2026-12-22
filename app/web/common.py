"""Gemeinsames für die serverseitig gerenderten Seiten: Vorlagen, Filter, Meldungen, Weiterleitungen."""

import json
import re
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, unquote, urlencode

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup
from pydantic import BeforeValidator

from app import access, docs, estate, fmt, hints, ledger, nk, portal, shares, works
from app.auth.deps import Forbidden, PasswordChangeRequired, current_session, require
from app.auth.service import ROLE_LABELS, ROLES, Session
from shared import match


def _blank_as(default):
    return BeforeValidator(lambda value: default if isinstance(value, str) and not value.strip() else value)


# Zahlen aus der Adresse (?haus=7). Ein leerer Wert (?haus=), wie ihn eine Auswahl mit „Alle Häuser“ beim Absenden
# schickt, zählt wie nicht angegeben statt als Fehler.
OptInt = Annotated[int | None, _blank_as(None)]


def _period_key(zeitraum: str = "12m", von: str = "", bis: str = "") -> str:
    """Der gewählte Zeitraum als Schlüssel für ledger.period. Die Felder Von und Bis des Umschalters gehen vor."""
    return f"{von.strip()}_{bis.strip()}" if von.strip() or bis.strip() else zeitraum


PeriodKey = Annotated[str, Depends(_period_key)]

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"
STATIC_VERSION = str(int(time.time()))  # hängt an den Asset-URLs, damit Browser nach einem Update neu laden
FLASH_COOKIE = "ic_flash"

templates = Jinja2Templates(directory=WEB_DIR / "templates")


def local_target(target: str | None, fallback: str = "/") -> str:
    """Ziel innerhalb der Anwendung, sonst fallback: für jede Adresse, die aus der Anfrage kommt und als Verweis
    oder Weiterleitung zurückgeht. Browser lesen einen Rückstrich wie einen Schrägstrich und streichen Tab und
    Zeilenumbruch aus Adressen."""
    target = target or ""
    if (target.startswith("/") and not target.startswith("//") and "\\" not in target
            and not any(ch < " " or ch == "\x7f" for ch in target)):
        return target
    return fallback


def _initials(name: str | None) -> str:
    parts = [part for part in (name or "").replace(",", " ").split() if part[:1].isalpha()]
    return "".join(part[0] for part in (parts[:1] + parts[-1:] if len(parts) > 1 else parts)).upper() or "?"


def _query(base: dict, **changes) -> str:
    """Adresszusatz aus den laufenden Filtern mit Änderungen; leere Werte fallen weg. Listen werden wiederholt."""
    merged = {**base, **changes}
    pairs = []
    for key, value in merged.items():
        if isinstance(value, (list, tuple, set)):
            pairs.extend((key, item) for item in value)
        elif value not in (None, "", False):
            pairs.append((key, value))
    return ("?" + urlencode(pairs)) if pairs else "?"


EXT_KIND = {"pdf": "PDF", "docx": "DOCX", "doc": "DOC", "xlsx": "XLSX", "xls": "XLS", "txt": "TXT", "csv": "CSV",
            "jpg": "JPG", "jpeg": "JPG", "png": "PNG", "tif": "TIF", "tiff": "TIF", "eml": "MAIL", "msg": "MAIL"}
DOC_STATES = {"pending": "wird gelesen", "ok": "durchsuchbar", "ocr": "Texterkennung", "skipped": "ohne Text",
              "error": "Fehler"}



def _input_number(value) -> str:
    """Zahl für ein Eingabefeld: zwei Stellen, ohne „,00“; eine dritte nur, wenn sie da ist (Zählerstände)."""
    if value is None:
        return ""
    number = fmt.dec(value)
    places = 2 if number == number.quantize(Decimal("0.01")) else 3
    return fmt.number(number, places).removesuffix(",00")


env = templates.env
env.filters.update({
    "eur": fmt.eur, "eur2": fmt.eur2, "signed": fmt.signed, "percent": fmt.percent, "area": fmt.area, "num": fmt.number,
    "day": fmt.day, "month_year": fmt.month_year, "month_name": fmt.month_name, "ago": fmt.ago,
    "filesize": fmt.filesize, "initials": _initials, "highlight": docs.highlight,
    "ext": lambda value: EXT_KIND.get((value or "").lower(), (value or "?").upper()[:5]),
    # Telefonnummer für einen tel:-Verweis: nur Ziffern und ein führendes Plus („0171 / 23 45-6“ wird „017123456“)
    "tel": lambda value: ("+" if str(value or "").strip().startswith("+") else "")
    + "".join(c for c in str(value or "") if c.isascii() and c.isdigit()),
    "input_amount": lambda value: "" if value is None else fmt.number(value, 2),
    "input_number": lambda value: _input_number(value),
    "iso": lambda value: value.isoformat() if value else "",
    "hours": works.hours_text,
})
env.globals.update({
    "role_labels": ROLE_LABELS, "roles": ROLES, "duration": fmt.duration, "query": _query,
    "booking_categories": ledger.CATEGORIES,
    "income_categories": [key for key, entry in ledger.CATEGORIES.items() if entry[1]],
    "cost_groups": ledger.COST_GROUPS, "nk_keys": nk.KEYS,
    "nk_key_units": nk.KEY_UNITS, "doc_categories": match.CATEGORIES, "doc_category": match.CATEGORY_SINGULAR,
    "doc_states": DOC_STATES, "rent_types": estate.RENT_TYPES, "share_purposes": shares.PURPOSES,
    "share_intervals": shares.INTERVALS, "months_short": fmt.MONTHS_SHORT, "unit_kinds": estate.UNIT_KINDS,
    "owner_roles": estate.OWNER_ROLES, "terminated_by": estate.TERMINATED_BY, "deposit_kinds": estate.DEPOSIT_KINDS,
    "energy_kinds": estate.ENERGY_KINDS, "work_kinds": works.KINDS,
})


@pass_context
def _doc_href(context, document_id: int, house_id: int | None) -> str:
    """Verweis auf ein Dokument an einem Eintrag: mit dem Modul Dokumente am Haus des Dokuments (house_id) seine
    Einzelheiten auf der Dokumentenseite, sonst die Datei selbst."""
    user = context.get("user")
    if user is not None and user.can("dokumente", house_id):
        return f"/dokumente?d={document_id}"
    return f"/dokumente/{document_id}/datei"


@pass_context
def _place(context, house_id: int | None, unit_id: int | None = None, suffix: str = "") -> str:
    """Das Attribut href zur Seite der Wohnung (sonst des Hauses) für die Beschriftung eines Eintrags: nur mit dem
    Modul Objekt an diesem Haus, sonst leer – der Name bleibt dann ohne Verweis stehen."""
    user = context.get("user")
    if user is None or house_id is None or not user.can("objekt", house_id):
        return ""
    return Markup('href="{}{}"').format(f"/wohnungen/{unit_id}" if unit_id else f"/haeuser/{house_id}", suffix)


env.globals.update({"doc_href": _doc_href, "place": _place, "module_labels": access.MODULES})

# Seitenleiste: Gruppe -> (Schlüssel, Adresse, Beschriftung, mindestens diese Rolle, Modul). Einen Punkt mit Modul
# sieht, wer es an mindestens einem Haus hat.
NAV = (
    ("Verwaltung", (("overview", "/", "Übersicht", "leser", None), ("houses", "/haeuser", "Häuser", "leser", "objekt"),
                    ("units", "/wohnungen", "Wohnungen & Mieter", "leser", "objekt"),
                    ("portal", "/mieterbereich", "Mieterbereich", "leser", "objekt"),
                    ("meters", "/zaehler", "Zähler", "leser", "zaehler"),
                    ("bookings", "/buchungen", "Buchungen", "leser", "buchungen"),
                    ("works", "/instandhaltung", "Instandhaltung", "leser", "instandhaltung"),
                    ("nk", "/nebenkosten", "Nebenkosten", "leser", "nebenkosten"))),
    ("Daten", (("documents", "/dokumente", "Dokumente", "leser", "dokumente"),
               ("stats", "/statistiken", "Statistiken", "leser", "buchungen"),
               ("shares", "/speicherorte", "Speicherorte", "admin", None))),
    ("System", (("settings", "/einstellungen", "Einstellungen", "admin", None),)),
)


# Seitenleiste eines Mieters: (Schlüssel, Adresse, Beschriftung). Mehr als den Mieter-Bereich gibt es für ihn nicht.
TENANT_NAV = (("Meine Wohnung", (("t-home", "/mein", "Übersicht"), ("t-nk", "/mein/abrechnungen", "Nebenkosten"),
                                 ("t-meters", "/mein/zaehler", "Zähler"), ("t-lease", "/mein/vertrag", "Vertrag & Miete"))),
              ("Kontakt", (("t-messages", "/mein/nachrichten", "Nachrichten"),
                           ("t-notices", "/mein/mitteilungen", "Mitteilungen"))))
# Symbol eines Punkts der Seitenleiste, wo es nicht wie der Schlüssel heißt
NAV_ICONS = {"t-home": "overview", "t-nk": "nk", "t-meters": "meters", "t-lease": "documents", "t-messages": "messages",
             "t-notices": "bell", "portal": "messages"}
LEASE_COOKIE = "ic_lease"  # das gewählte Mietverhältnis eines Zugangs, der zu mehreren gehört


# Druck (?druck=1): Listen, die sonst blättern, kommen vollständig aufs Papier, bis zu dieser Zeilenzahl
PRINT_ROWS = 5000


def page_window(page: int, size: int, printing) -> tuple[int, int, int]:
    """Seite, Zeilen je Seite und Anfang für eine blätternde Liste; beim Druck alles auf einer Seite."""
    if printing:
        return 1, PRINT_ROWS, 0
    page = min(max(1, page), 1_000_000)  # mehr Seiten gibt es nie; größere Zahlen fasst OFFSET nicht
    return page, size, (page - 1) * size


def need(role: str):
    """Abhängigkeit einer Seite: die Sitzung eines Kontos mit mindestens dieser Rolle. Wer auf einzelne Häuser
    beschränkt ist, braucht das Modul der Route an mindestens einem Haus (sonst 403), und die Nummern aus Pfad und
    Adresse (Haus, Wohnung, Buchung …) müssen zu einem Haus gehören, an dem er es hat (sonst 404). Seiten für
    Verwalter und alles außer GET verlangen „bearbeiten“ (app/access.py)."""

    async def dependency(request: Request, user=Depends(require(role))) -> Session:
        await access.check_request(request, user, write=role != "leser" or request.method not in ("GET", "HEAD"))
        return request.state.session

    dependency.house_check = role  # tests/test_haeuser_rechte.py: jede Route hängt hieran oder steht auf der Liste
    return dependency


@dataclass(frozen=True)
class TenantSession:
    """Die Sitzung eines Mieters mit dem Mietverhältnis, das er gerade ansieht (lease), und allen seines Zugangs."""

    session: Session
    lease: object
    leases: list

    @property
    def user(self):
        return self.session.user

    @property
    def csrf_token(self) -> str:
        return self.session.csrf_token


def need_tenant():
    """Abhängigkeit jeder Seite des Mieter-Bereichs: das Konto eines Mieters mit seinem Mietverhältnis. Alle anderen
    Konten bekommen 403, ein Zugang ohne Mietverhältnis ebenso. Jede Nummer im Pfad muss zum Mietverhältnis gehören
    (portal.check_paths), sonst 404."""

    async def dependency(request: Request, session: Session = Depends(current_session)) -> TenantSession:
        if session.user.must_change_password:
            raise PasswordChangeRequired
        if not session.user.tenant:
            raise Forbidden
        async with request.app.state.engine.connect() as conn:
            leases = await portal.leases(conn, session.user.id)
            if not leases:
                raise Forbidden("Zu Ihrem Zugang gehört kein Mietverhältnis. Bitte wenden Sie sich an Ihre Verwaltung.")
            chosen = request.cookies.get(LEASE_COOKIE, "")
            lease = next((item for item in leases if str(item.id) == chosen), leases[0])
            await portal.check_paths(conn, lease, request.path_params)
        request.state.tenant = TenantSession(session, lease, leases)
        return request.state.tenant

    dependency.house_check = "mieter"  # tests/test_haeuser_rechte.py: wie need(), mit eigener Prüfung der Nummern
    return dependency


Reader = Annotated[Session, Depends(need("leser"))]
Tenant = Annotated[TenantSession, Depends(need_tenant())]
Manager = Annotated[Session, Depends(need("verwalter"))]
Admin = Annotated[Session, Depends(need("admin"))]


async def render(request: Request, name: str, context: dict | None = None, *, session: Session | None = None,
                 active: str = "", status_code: int = 200) -> HTMLResponse:
    """Seite rendern. Eine wartende Meldung (siehe redirect) wird angezeigt und danach verworfen."""
    flash = None
    raw = request.cookies.get(FLASH_COOKIE)
    if raw:
        try:
            flash = json.loads(unquote(raw))
        except ValueError:
            flash = None
    nav_groups, counts = [], None
    if isinstance(session, TenantSession):
        session = session.session
    tenant = getattr(request.state, "tenant", None) if session is not None and session.user.tenant else None
    if session is not None and session.user.tenant:
        # ein Mieter sieht nur seinen Bereich; die Zahlen gibt es, sobald sein Mietverhältnis feststeht
        nav_groups = [] if session.user.must_change_password else list(TENANT_NAV)
        if tenant is not None:
            try:
                async with request.app.state.engine.connect() as conn:
                    counts = await portal.tenant_counts(conn, tenant.lease, date.today())
            except Exception:  # noqa: BLE001 - die Seite steht auch ohne die Zahlen
                counts = None
    elif session is not None:
        for label, entries in NAV:
            shown = [(key, href, title) for key, href, title, role, module in entries
                     if session.user.has(role) and (module is None or session.user.can(module))]
            if shown:
                nav_groups.append((label, shown))
        try:
            async with request.app.state.engine.connect() as conn:
                counts = await hints.nav(conn, date.today(), scope=session.user.scope, of=session.user.scope_of)
        except Exception:  # noqa: BLE001 - die Seite (auch die Fehlerseite) steht auch ohne die Zahlen
            counts = None
    values = {
        "active": active, "v": STATIC_VERSION, "version": request.app.state.version if session else "",
        "flash": flash, "user": session.user if session else None,
        "csrf_token": session.csrf_token if session else "",
        "theme_pref": session.user.theme if session else "", "nav_groups": nav_groups, "nav": counts,
        "nav_icons": NAV_ICONS, "is_tenant": bool(session and session.user.tenant), "tenant": tenant,
        "today": date.today(),
        **(context or {}),
    }
    response = templates.TemplateResponse(request, name, values, status_code=status_code)
    if raw:
        response.delete_cookie(FLASH_COOKIE)
    return response


def redirect(url: str, *, ok: str | None = None, error: str | None = None) -> RedirectResponse:
    """Nach einem Formular zurück auf eine Seite (POST-Redirect-GET), optional mit einer Meldung."""
    response = RedirectResponse(url, status_code=303)
    if ok or error:
        value = quote(json.dumps({"kind": "ok" if ok else "error", "text": ok or error}))
        response.set_cookie(FLASH_COOKIE, value, max_age=60, httponly=True, samesite="lax")
    return response


_CSV_NUMBER = re.compile(r"[+-]?\d[\d.]*(,\d+)?")


def csv_text(value):
    """Eine Zelle für den Export. Excel und LibreOffice rechnen Zellen aus, die wie eine Formel beginnen; die Texte
    kommen aus Eingaben, Importen und Dateinamen. Ein Hochkomma davor macht daraus Text (app.importer.clean nimmt
    es beim Einlesen wieder ab). Zahlen mit Vorzeichen bleiben, wie sie sind."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") and not _CSV_NUMBER.fullmatch(value):
        return "'" + value
    return value


def csv_response(name: str, header: list[str], rows: list[list]):
    """Tabelle als CSV für Excel: Semikolon, deutsche Zahlen, UTF-8 mit Kennung. Jede Zelle geht durch csv_text."""
    import csv
    import io

    from fastapi.responses import Response

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if cell is None else csv_text(cell) for cell in row])
    return Response("\ufeff" + buffer.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
