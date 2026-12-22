"""Grenzen für die Größe von Anfragen.

Ohne sie nähme die Anwendung beliebig große Anfragen an: Formulare und JSON liest sie ganz in den Arbeitsspeicher,
Uploads legt sie zuerst als temporäre Datei ab, und das, bevor die Anmeldung geprüft ist.

- Wer nicht angemeldet ist, schickt höchstens ANON_BYTES (reicht für die Anmeldung).
- Anfragen ohne Datei (Formular, JSON): bis REQUEST_MAX_MB.
- Anfragen mit Dateien (multipart): zusammen bis UPLOAD_REQUEST_MAX_MB; die einzelne Datei begrenzt UPLOAD_MAX_MB.
  Das gilt ab der Rolle Verwalter: Wer nur liest, lädt nichts hoch und bleibt bei REQUEST_MAX_MB. Die Rolle einer
  Route wird erst nach dem Lesen des Formulars geprüft (CSRF-Token), deshalb zählt hier die des Kontos.
- Mieter bleiben bei ANON_BYTES: Der Mieter-Bereich nimmt nur Ablesungen und Nachrichten an.

Gezählt wird, was wirklich ankommt, nicht nur die Angabe Content-Length. Abgelehnt wird mit 413.
"""

from fastapi import HTTPException
from starlette.requests import Request

from app.auth.deps import SESSION_COOKIE
from app.auth.service import load_session

ANON_BYTES = 1 << 20
TOO_LARGE = "Die Anfrage ist zu groß."


def limit_for(content_type: str, settings) -> int:
    if content_type.lower().startswith("multipart/"):
        return settings.upload_request_max_mb << 20
    return settings.request_max_mb << 20


async def role_of(request: Request) -> str:
    """Rolle des angemeldeten Kontos; leer: nicht angemeldet."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return ""
    async with request.app.state.engine.begin() as conn:
        session = await load_session(conn, token)
    return session.user.role if session is not None else ""


class BodyLimit:
    """Reines ASGI: zählt die ankommenden Bytes mit und bricht das Lesen ab, sobald eine Grenze überschritten ist."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        limit = limit_for(request.headers.get("content-type", ""), request.app.state.settings)
        small = request.app.state.settings.request_max_mb << 20
        declared = request.headers.get("content-length", "")
        received = int(declared) if declared.isdigit() else 0  # die Angabe gilt schon vor dem ersten Byte
        role: str | None = None

        async def check() -> None:
            nonlocal role
            if received > limit:
                raise HTTPException(413, f"Die Anfrage ist größer als {limit >> 20} MB")
            if received > ANON_BYTES:
                if role is None:
                    role = await role_of(request)
                if not role:
                    raise HTTPException(413, TOO_LARGE)
                if role == "mieter":  # Ablesungen und Nachrichten: mehr schickt der Mieter-Bereich nicht
                    raise HTTPException(413, TOO_LARGE)
                if role == "leser" and received > small:
                    raise HTTPException(413, f"Die Anfrage ist größer als {small >> 20} MB")

        counted = 0

        async def limited():
            nonlocal received, counted
            await check()
            message = await receive()
            if message["type"] == "http.request":
                counted += len(message.get("body") or b"")
                if counted > received:
                    received = counted
                    await check()
            return message

        await self.app(scope, limited, send)
