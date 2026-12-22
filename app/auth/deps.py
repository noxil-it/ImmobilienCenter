"""Abhängigkeiten für Routen: angemeldeter Benutzer, Rolle, CSRF-Schutz."""

import hmac

from fastapi import Depends, Request

from app.auth.service import Session, User, load_session

SESSION_COOKIE = "ic_session"


class NotAuthenticated(Exception):
    """Keine gültige Sitzung."""


class Forbidden(Exception):
    """Angemeldet, aber ohne das nötige Recht (oder ohne gültiges CSRF-Token)."""

    def __init__(self, message: str = "Dafür fehlt Ihnen die Berechtigung."):
        super().__init__(message)
        self.message = message


class PasswordChangeRequired(Exception):
    """Der Benutzer muss zuerst sein Kennwort ändern."""


async def current_session(request: Request) -> Session:
    if getattr(request.state, "session", None) is not None:
        return request.state.session
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise NotAuthenticated
    async with request.app.state.engine.begin() as conn:
        session = await load_session(conn, token)
    if session is None:
        raise NotAuthenticated
    request.state.session = session
    return session


def require(role: str):
    """Abhängigkeit: Benutzer mit mindestens dieser Rolle (leser, verwalter, admin), dessen Kennwort nicht mehr
    geändert werden muss."""

    async def dependency(session: Session = Depends(current_session)) -> User:
        if session.user.must_change_password:
            raise PasswordChangeRequired
        if not session.user.has(role):
            raise Forbidden
        return session.user

    return dependency


async def csrf_protect(request: Request, session: Session = Depends(current_session)) -> None:
    """Schreibende Anfragen brauchen das Token der Sitzung: im Kopf X-CSRF-Token oder im Formularfeld csrf_token."""
    sent = request.headers.get("x-csrf-token")
    kind = request.headers.get("content-type", "").lower()
    if sent is None and kind.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
        sent = (await request.form()).get("csrf_token")
    if kind.startswith("multipart/form-data"):
        # Formular mit Dateien: Den Inhalt liest das Änderungsprotokoll nicht mit (app/audit.py). Es bekommt hier die
        # Textfelder und die Namen der Dateien; die Route liest dasselbe Formular danach ohne zweites Einlesen.
        request.state.audit_form = [(name, value if isinstance(value, str) else getattr(value, "filename", "") or "")
                                    for name, value in (await request.form()).multi_items()]
    if not isinstance(sent, str) or not hmac.compare_digest(sent, session.csrf_token):
        raise Forbidden("Die Anfrage konnte nicht geprüft werden. Bitte laden Sie die Seite neu.")
