"""ImmobilienCenter: Start der Web-Anwendung."""

import asyncio
import logging
import mimetypes
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.exceptions import HTTPException

from app import access, rents
from app.audit import AuditMiddleware
from app.auth.deps import SESSION_COOKIE, Forbidden, NotAuthenticated, PasswordChangeRequired, current_session
from app.auth.service import LoginThrottle, ensure_first_admin
from app.bodylimit import BodyLimit, role_of
from app.config import Settings, get_settings
from app.logsetup import RequestContextMiddleware, setup_logging
from app.web.audit_pages import router as audit_router
from app.web.auth_pages import router as auth_router
from app.web.booking_pages import router as booking_router
from app.web.claim_pages import router as claim_router
from app.web.common import STATIC_DIR, STATIC_VERSION, render
from app.web.doc_pages import router as doc_router
from app.web.estate_pages import router as estate_router
from app.web.import_pages import router as import_router
from app.web.meter_pages import router as meter_router
from app.web.nk_pages import router as nk_router
from app.web.overview_pages import router as overview_router
from app.web.portal_pages import router as portal_router
from app.web.settings_pages import router as settings_router
from app.web.share_pages import router as share_router
from app.web.tenant_pages import router as tenant_router
from app.web.work_pages import router as work_router
from shared import smb
from shared.secretbox import SecretBox

mimetypes.add_type("font/woff2", ".woff2")  # fehlt in der Typliste von Python 3.12
mimetypes.add_type("application/manifest+json", ".webmanifest")
log = logging.getLogger("ic.app")
ENGINE_ARGS = {"options": "-c jit=off"}


def read_version() -> str:
    path = Path(__file__).resolve().parent.parent / "VERSION"
    return path.read_text(encoding="utf-8").strip() if path.exists() else "unbekannt"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    if getattr(app.state, "engine", None) is None:  # Tests setzen ihre eigene Verbindung
        app.state.engine = create_async_engine(settings.database_url, pool_pre_ping=True, connect_args=ENGINE_ARGS,
                                                hide_parameters=True)  # keine Inhalte in Fehlermeldungen und Logs
    app.state.has_users = await ensure_first_admin(app.state.engine, settings)
    rent_task = asyncio.create_task(_book_rents(app.state.engine))
    try:
        yield
    finally:
        rent_task.cancel()
        with suppress(asyncio.CancelledError):
            await rent_task
        await app.state.engine.dispose()


async def _book_rents(engine) -> None:
    """Die Mieten nach dem Start und danach stündlich angleichen: Am Monatsersten kommt so der neue Monat dazu."""
    while True:
        try:
            async with engine.begin() as conn:
                await rents.sync(conn)
        except Exception:  # noqa: BLE001 - der nächste Lauf holt es nach
            log.exception("Die Mieten ließen sich nicht buchen")
        await asyncio.sleep(3600)


# Skripte nur aus eigenen Dateien: kein Skript in der Seite, kein on…-Attribut, kein eval. Eingeschleuster Text wird
# so auch dann nicht ausgeführt, wenn eine Vorlage ihn einmal ungeschützt ausgibt. Dafür lädt base.html den CSP-Build
# von Alpine, und die Vorlagen halten sich an die Regeln über den Komponenten in app.js (tests/test_csp.py).
# style-src behält 'unsafe-inline': Diagramme und Balken setzen ihre Lage als style-Attribut.
CSP = "; ".join((
    "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:", "font-src 'self' data:", "connect-src 'self'", "frame-src 'self'", "object-src 'none'",
    "base-uri 'self'", "form-action 'self'",
))


SERVICE_WORKER = (STATIC_DIR / "js" / "sw.js").read_text(encoding="utf-8")
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}(:\d{1,5})?|\[[0-9A-Fa-f:.]{2,45}\](:\d{1,5})?")


def _forwarded_http(request: Request) -> bool:
    """Der Reverse-Proxy meldet, dass der Aufruf bei ihm über HTTP ankam (X-Forwarded-Proto: http).

    Gelesen wird die Kopfzeile selbst, nicht das von uvicorn übernommene Protokoll: Fehlt sie oder steht der Proxy
    nicht in FORWARDED_ALLOW_IPS, wird nicht umgeleitet. Eine Schleife aus Umleitungen kann so nicht entstehen, und
    wer die Kopfzeile fälscht, leitet nur sich selbst auf HTTPS um.
    """
    return request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "http"


def _https_url(request: Request) -> str:
    """Dieselbe Adresse über HTTPS. Der Name kommt vom Proxy (X-Forwarded-Host) oder aus der Anfrage."""
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.headers.get("host", "")
    if not _HOST.fullmatch(host):
        host = request.url.netloc
    if host.endswith(":80"):
        host = host[:-3]
    query = f"?{request.url.query}" if request.url.query else ""
    return f"https://{host}{request.url.path}{query}"


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "")


async def _session_for_page(request: Request):
    """Die Sitzung für eine Fehlerseite. Bei einer Adresse, die es nicht gibt, hat keine Route sie geladen: Ohne
    sie stünde die Fehlerseite ohne Navigation da, als wäre niemand angemeldet."""
    if getattr(request.state, "session", None) is None and request.cookies.get(SESSION_COOKIE):
        with suppress(Exception):
            await current_session(request)
    return getattr(request.state, "session", None)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(title="ImmobilienCenter", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.box = SecretBox(settings.settings_key)
    smb.REQUIRE_ENCRYPTION = settings.smb_encrypt
    app.state.version = read_version()
    app.state.engine = None
    app.state.has_users = True
    app.state.throttle = LoginThrottle(settings.login_max_failures, settings.login_lock_minutes,
                                       settings.login_address_failures, settings.login_name_failures)
    app.add_middleware(AuditMiddleware)  # Änderungsprotokoll; innen, damit Sitzung und Adresse des Aufrufers bekannt sind
    app.add_middleware(BodyLimit)  # Größe der Anfragen, noch vor dem Lesen des Inhalts
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(NotAuthenticated)
    async def not_authenticated(request: Request, exc: NotAuthenticated):
        if _wants_json(request):
            return JSONResponse({"detail": "Nicht angemeldet"}, status_code=401)
        target = request.url.path if request.method == "GET" else "/"
        if request.method == "GET" and request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(f"/anmelden?weiter={quote(target)}", status_code=303)

    @app.exception_handler(PasswordChangeRequired)
    async def password_change_required(request: Request, exc: PasswordChangeRequired):
        if _wants_json(request):
            return JSONResponse({"detail": "Bitte zuerst das Kennwort ändern"}, status_code=403)
        return RedirectResponse("/konto", status_code=303)

    @app.exception_handler(Forbidden)
    async def forbidden(request: Request, exc: Forbidden):
        if _wants_json(request):
            return JSONResponse({"detail": exc.message}, status_code=403)
        session = getattr(request.state, "session", None)
        if (session is not None and session.user.tenant and request.method == "GET"
                and not request.url.path.startswith(access.TENANT_AREA)):
            # ein Mieter auf einer Seite der Verwaltung (auch „/“ nach der Anmeldung): zurück in seinen Bereich
            return RedirectResponse(access.TENANT_AREA, status_code=303)
        return await render(request, "error.html", {"title": "Kein Zugriff", "message": exc.message},
                            session=getattr(request.state, "session", None), status_code=403)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if _wants_json(request):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        title = "Nicht gefunden" if exc.status_code == 404 else "Das hat nicht geklappt"
        message = {"Not Found": "Diese Seite gibt es nicht.",
                   "Method Not Allowed": "Diese Adresse lässt sich so nicht aufrufen."}.get(exc.detail, str(exc.detail))
        return await render(request, "error.html", {"title": title, "message": message},
                            session=await _session_for_page(request), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        """Ein Wert in der Adresse oder im Formular passt nicht (etwa ?haus=abc): Fehlerseite statt JSON."""
        message = "Die Anfrage enthält einen ungültigen oder unvollständigen Wert."
        if _wants_json(request):
            return JSONResponse({"detail": message}, status_code=422)
        return await render(request, "error.html", {"title": "Das hat nicht geklappt", "message": message},
                            session=await _session_for_page(request), status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        """Unerwarteter Fehler: Die Ursache steht mit der Request-ID im Log, die Seite bleibt freundlich."""
        log.error("Unerwarteter Fehler", extra={"path": request.url.path, "error_type": type(exc).__name__}, exc_info=exc)
        if _wants_json(request):
            return JSONResponse({"detail": "Interner Fehler"}, status_code=500)
        message = "Ein unerwarteter Fehler ist aufgetreten. Bitte versuchen Sie es noch einmal."
        try:
            return await render(request, "error.html", {"title": "Das hat nicht geklappt", "message": message},
                                session=getattr(request.state, "session", None), status_code=500)
        except Exception:  # auch die Fehlerseite ließ sich nicht aufbauen
            return PlainTextResponse(message, status_code=500)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if settings.https and _forwarded_http(request):
            # Der Proxy hat den Aufruf über HTTP angenommen: auf dieselbe Adresse über HTTPS umleiten
            # nicht speichern: Der Name im Ziel kann aus einer Kopfzeile des Aufrufers stammen (X-Forwarded-Host);
            # ein Zwischenspeicher vor der Anwendung gäbe die Umleitung sonst an andere weiter
            response = RedirectResponse(_https_url(request), status_code=308, headers={"Cache-Control": "no-store"})
        else:
            response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        html = response.headers.get("content-type", "").startswith("text/html")
        if not request.url.path.startswith(("/static/", "/favicon.ico")):
            # Seiten, Exporte (CSV, PDF) und Antworten für die Oberfläche mit Daten der Häuser und Mieter: weder der
            # Browser noch ein Proxy hebt sie auf. Nach dem Abmelden zeigt „Zurück“ sie nicht mehr an. Wer es anders
            # braucht (Vorschaubilder), setzt die Kopfzeile selbst.
            response.headers.setdefault("Cache-Control", "no-store")
        if settings.csp_enabled and html:
            framed = "'self'" if response.headers["X-Frame-Options"].upper() == "SAMEORIGIN" else "'none'"
            response.headers.setdefault("Content-Security-Policy", f"{CSP}; frame-ancestors {framed}")
        if settings.https:
            # jedes Cookie nur über HTTPS, auch die Meldung nach einem Formular und das Löschen beim Abmelden
            response.raw_headers[:] = [
                (name, value + b"; Secure") if name == b"set-cookie" and b"; secure" not in value.lower()
                else (name, value) for name, value in response.raw_headers]
        if settings.https and settings.hsts_max_age > 0:  # Browser beachten das nur über HTTPS und unter einem Namen
            response.headers.setdefault("Strict-Transport-Security", f"max-age={settings.hsts_max_age}")
        return response

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(STATIC_DIR / "img" / "favicon.svg", media_type="image/svg+xml",
                            headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker():
        """Der Service Worker gilt für alles unter seinem Ort, deshalb liegt er nicht unter /static. Er hebt nur die
        Seite „Keine Verbindung“ und ihr Aussehen auf, keine Seite mit Daten."""
        return Response(SERVICE_WORKER.replace("__VERSION__", STATIC_VERSION), media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})

    @app.get("/offline", include_in_schema=False)
    async def offline(request: Request):
        """„Keine Verbindung“: für alle gleich und ohne Daten; der Service Worker zeigt sie, wenn das Netz fehlt."""
        return await render(request, "offline.html")

    @app.get("/api/health", include_in_schema=False)
    async def health(request: Request) -> JSONResponse:
        """Zustandsabfrage für Docker und Betreiber. Ohne Anmeldung erreichbar, deshalb ohne Einzelheiten; die
        Version nennt sie nur einer angemeldeten Sitzung."""
        try:
            async with app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        answer = {"status": "ok" if db_ok else "degraded", "db": db_ok}
        with suppress(Exception):
            if db_ok and await role_of(request):
                answer["version"] = app.state.version
        return JSONResponse(answer, status_code=200 if db_ok else 503)

    for router in (auth_router, overview_router, estate_router, import_router, claim_router, booking_router, nk_router, doc_router,
                   share_router, settings_router, audit_router, meter_router, work_router, portal_router,
                   tenant_router):
        app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
