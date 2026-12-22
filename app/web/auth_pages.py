"""Anmelden, Abmelden und das eigene Konto."""

import asyncio
import hmac
import logging
import re
import secrets

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from sqlalchemy import text

from app.access import TENANT_AREA
from app.auth.deps import SESSION_COOKIE, csrf_protect, current_session
from app.auth.service import (
    PASSWORD_MAX,
    USERNAME_MAX,
    Session,
    authenticate,
    create_session,
    delete_session,
    delete_user_sessions,
    password_problem,
    set_password,
    verify_password,
)
from app.logsetup import client_ip_var
from app.web.common import local_target, redirect, render

router = APIRouter(include_in_schema=False)
log = logging.getLogger("ic.auth")
LOGIN_CSRF_COOKIE = "ic_login"
LOGIN_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")
WRONG = "Benutzername oder Kennwort stimmen nicht."
LOCKED = "Zu viele Fehlversuche. Bitte versuchen Sie es in einigen Minuten noch einmal."


def _login_token(request: Request) -> str:
    """Das Token der Anmeldeseite aus dem Cookie, sonst ein neues. Ein Cookie, der nicht wie eines unserer Token
    aussieht, zählt nicht: Sein Wert steht in der Seite und darf nichts anderes sein als Buchstaben und Ziffern."""
    token = request.cookies.get(LOGIN_CSRF_COOKIE) or ""
    return token if LOGIN_TOKEN.fullmatch(token) else secrets.token_urlsafe(24)


def _same_token(cookie_token: str | None, sent: str) -> bool:
    return bool(cookie_token) and LOGIN_TOKEN.fullmatch(cookie_token) is not None \
        and hmac.compare_digest(cookie_token.encode(), sent.encode())


async def _login_page(request: Request, *, target: str, error: str | None = None, username: str = "",
                      status_code: int = 200):
    token = _login_token(request)
    response = await render(request, "login.html", {
        "login_token": token, "target": target, "error": error, "username": username,
        "has_users": request.app.state.has_users, "https": request.app.state.settings.https}, status_code=status_code)
    response.set_cookie(LOGIN_CSRF_COOKIE, token, max_age=3600, httponly=True, samesite="lax",
                        secure=request.app.state.settings.https)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/anmelden")
async def login_page(request: Request, weiter: str = "/"):
    target = local_target(weiter)
    if request.cookies.get(SESSION_COOKIE):
        try:
            await current_session(request)
            return redirect(target)
        except Exception:  # noqa: BLE001, S110 - abgelaufene Sitzung: Anmeldeseite zeigen
            pass
    return await _login_page(request, target=target)


@router.post("/anmelden")
async def login(request: Request, username: str = Form(""), password: str = Form(""), login_token: str = Form(""),
                weiter: str = Form("/")):
    state = request.app.state
    target = local_target(weiter)
    name = username.strip().lower()
    # Längere Namen und Kennwörter gibt es nicht. Sie werden gar nicht erst geprüft, und die Sperre merkt sich nur
    # den Anfang: Sonst ließe sich ihr Speicher ohne Anmeldung mit beliebig langen Namen füllen.
    possible = len(name) <= USERNAME_MAX and len(password) <= PASSWORD_MAX
    name, username = name[:USERNAME_MAX], username.strip()[:USERNAME_MAX]
    if not _same_token(request.cookies.get(LOGIN_CSRF_COOKIE), login_token):
        return await _login_page(request, target=target, username=username, status_code=400,
                                 error="Die Anmeldeseite war abgelaufen. Bitte noch einmal versuchen.")
    address = client_ip_var.get()
    if state.throttle.locked(name, address) or state.throttle.address_locked(address, name):
        return await _login_page(request, target=target, error=LOCKED, username=username, status_code=429)
    async with state.engine.begin() as conn:
        user = await authenticate(conn, name, password) if possible else None
        if user is None:
            state.throttle.failed(name, address)
            log.warning("Anmeldung fehlgeschlagen", extra={"username": name, "client": address})
            return await _login_page(request, target=target, error=WRONG, username=username, status_code=401)
        state.throttle.succeeded(name, address)
        token = await create_session(conn, user.id, state.settings.session_hours)
    log.info("Angemeldet", extra={"username": user.username})
    if user.tenant and not target.startswith(TENANT_AREA):
        target = TENANT_AREA  # ein Mieter landet in seinem Bereich, nie auf einer Seite der Verwaltung
    response = redirect("/konto" if user.must_change_password else target)
    response.set_cookie(SESSION_COOKIE, token, max_age=state.settings.session_hours * 3600, httponly=True,
                        samesite="lax", secure=state.settings.https)
    response.delete_cookie(LOGIN_CSRF_COOKIE)
    return response


@router.post("/abmelden", dependencies=[Depends(csrf_protect)])
async def logout(request: Request, session: Session = Depends(current_session)):
    async with request.app.state.engine.begin() as conn:
        await delete_session(conn, session.token_hash)
    response = redirect("/anmelden")
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("/konto")
async def account(request: Request, session: Session = Depends(current_session)):
    return await render(request, "account.html", {}, session=session, active="account")


@router.post("/konto/kennwort", dependencies=[Depends(csrf_protect)])
async def change_password(request: Request, session: Session = Depends(current_session), current: str = Form(""),
                          new: str = Form(""), repeat: str = Form("")):
    state = request.app.state
    async with state.engine.begin() as conn:
        stored = (await conn.execute(text("SELECT password_hash FROM users WHERE id = :id"),
                                     {"id": session.user.id})).scalar_one()
        if not await asyncio.to_thread(verify_password, stored, current):  # Argon2 rechnet lange: eigener Faden
            return redirect("/konto", error="Das bisherige Kennwort stimmt nicht.")
        problem = password_problem(new, state.settings)
        if new != repeat:
            problem = "Die beiden neuen Kennwörter stimmen nicht überein."
        elif new == current:
            problem = "Das neue Kennwort muss sich vom bisherigen unterscheiden."
        if problem:
            return redirect("/konto", error=problem)
        await set_password(conn, session.user.id, new, False)
        await delete_user_sessions(conn, session.user.id, keep=session.token_hash)
    return redirect(TENANT_AREA if session.user.tenant else "/", ok="Das Kennwort ist geändert.")


@router.post("/konto/farbmodus", dependencies=[Depends(csrf_protect)])
async def set_theme(request: Request, session: Session = Depends(current_session), theme: str = Form("")):
    if theme not in ("system", "light", "dark"):
        return Response(status_code=400)
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("UPDATE users SET theme = :t WHERE id = :id"), {"t": theme, "id": session.user.id})
    return Response(status_code=204)
