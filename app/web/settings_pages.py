"""Einstellungen: Stammdaten der Verwaltung und Benutzer."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import audit, fmt, stammdaten, works
from app.auth.deps import csrf_protect
from app.auth.service import (
    LAST_ADMIN_MESSAGE,
    LAST_ADMIN_SQL,
    ROLES,
    create_user,
    delete_user_sessions,
    password_problem,
    set_password,
)
from app.web.common import Admin, redirect, render

router = APIRouter(include_in_schema=False)
TABS = (("stammdaten", "/einstellungen", "Stammdaten"), ("benutzer", "/einstellungen?tab=benutzer", "Benutzer"))


@router.get("/einstellungen")
async def page(request: Request, session: Admin, tab: str = "stammdaten"):
    tab = tab if tab in ("stammdaten", "benutzer") else "stammdaten"
    async with request.app.state.engine.connect() as conn:
        sender = await stammdaten.sender(conn)
        work_rate = await works.default_rate(conn)
        users = (await conn.execute(text(
            "SELECT u.id, u.username, u.display_name, u.email, u.role, u.active, u.last_login_at, u.all_houses, "
            "ARRAY(SELECT h.house_id FROM user_houses h WHERE h.user_id = u.id) AS houses "
            "FROM users u ORDER BY u.username"))).all()
        houses = (await conn.execute(text("SELECT id, name FROM houses ORDER BY name, id"))).all()
    return await render(request, "settings.html", {
        "tab": tab, "tabs": TABS, "sender": sender, "sender_fields": stammdaten.SENDER_FIELDS, "users": users,
        "work_rate": work_rate, "houses": houses,
        "min_length": request.app.state.settings.password_min_length}, session=session, active="settings")


@router.post("/einstellungen/stammdaten", dependencies=[Depends(csrf_protect)])
async def save_sender(request: Request, session: Admin):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        await stammdaten.save_sender(conn, dict(form))
    return redirect("/einstellungen", ok="Die Stammdaten sind gespeichert.")


@router.post("/einstellungen/arbeiten", dependencies=[Depends(csrf_protect)])
async def save_work_rate(request: Request, session: Admin):
    """Vorgabe für den Stundensatz der Eigenleistung; leer: keine. Vorhandene Einträge behalten ihren Satz."""
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            await works.save_default_rate(conn, fmt.parse_decimal(form.get("rate")))
    except ValueError as exc:
        return redirect("/einstellungen", error=str(exc))
    return redirect("/einstellungen", ok="Der Stundensatz ist gespeichert.")


@router.post("/einstellungen/benutzer", dependencies=[Depends(csrf_protect)])
async def user_create(request: Request, session: Admin):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            await create_user(conn, username=str(form.get("username") or ""),
                              display_name=str(form.get("display_name") or ""), email=str(form.get("email") or ""),
                              role=str(form.get("role") or "leser"), password=str(form.get("password") or ""),
                              must_change_password=True, settings=request.app.state.settings)
    except ValueError as exc:
        return redirect("/einstellungen?tab=benutzer", error=str(exc))
    return redirect("/einstellungen?tab=benutzer", ok="Der Benutzer ist angelegt. Beim ersten Anmelden wählt er ein eigenes Kennwort.")


@router.post("/einstellungen/benutzer/{user_id}", dependencies=[Depends(csrf_protect)])
async def user_update(request: Request, session: Admin, user_id: int):
    form = await request.form()
    role = str(form.get("role") or "")
    active = bool(form.get("active"))
    password = str(form.get("password") or "")
    if role not in ROLES:
        return redirect("/einstellungen?tab=benutzer", error="Unbekannte Rolle.")
    if password:
        problem = password_problem(password, request.app.state.settings)
        if problem:
            return redirect("/einstellungen?tab=benutzer", error=problem)
    async with request.app.state.engine.begin() as conn:
        if role != "admin" or not active:
            last = (await conn.execute(text(f"SELECT 1 FROM users u WHERE u.id = :id AND {LAST_ADMIN_SQL}"),
                                       {"id": user_id})).first()
            if last:
                return redirect("/einstellungen?tab=benutzer", error=LAST_ADMIN_MESSAGE)
        await conn.execute(text(
            "UPDATE users SET role = :role, active = :active, display_name = coalesce(nullif(:name, ''), display_name) "
            "WHERE id = :id"), {"role": role, "active": active, "name": str(form.get("display_name") or "").strip(),
                                "id": user_id})
        if password:
            await set_password(conn, user_id, password, True)
        if password or not active:
            await delete_user_sessions(conn, user_id, keep=session.token_hash if user_id == session.user.id else None)
    return redirect("/einstellungen?tab=benutzer", ok="Der Benutzer ist gespeichert.")


@router.post("/einstellungen/benutzer/{user_id}/haeuser", dependencies=[Depends(csrf_protect)])
async def user_houses(request: Request, session: Admin, user_id: int):
    """Auf welche Häuser der Benutzer zugreift: alle oder nur die angekreuzten (ohne Kreuz: keins). Die Kreuze
    bleiben auch bei „alle Häuser“ gespeichert. Für Administratoren ohne Wirkung, sie sehen immer alles."""
    form = await request.form()
    everything = bool(form.get("all_houses"))
    wanted = sorted({int(value) for value in form.getlist("house") if isinstance(value, str) and value.isdigit()})
    async with request.app.state.engine.begin() as conn:
        username = (await conn.execute(text("UPDATE users SET all_houses = :all WHERE id = :id RETURNING username"),
                                       {"all": everything, "id": user_id})).scalar_one_or_none()
        if username is None:
            raise HTTPException(404, "Diesen Benutzer gibt es nicht.")
        await conn.execute(text("DELETE FROM user_houses WHERE user_id = :id"), {"id": user_id})
        names = (await conn.execute(text(
            "WITH added AS (INSERT INTO user_houses (user_id, house_id) SELECT :id, h.id FROM houses h "
            "WHERE h.id = ANY(:houses) RETURNING house_id) "
            "SELECT h.name FROM houses h JOIN added a ON a.house_id = h.id ORDER BY h.name"),
            {"id": user_id, "houses": wanted})).scalars().all()
    request.state.audit_details = audit.field_details(
        [("Benutzer", username), ("Häuser", "alle" if everything else (", ".join(names) or "keins"))])
    return redirect("/einstellungen?tab=benutzer", ok="Die Häuser des Benutzers sind gespeichert.")


@router.post("/einstellungen/benutzer/{user_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def user_delete(request: Request, session: Admin, user_id: int):
    if user_id == session.user.id:
        return redirect("/einstellungen?tab=benutzer", error="Das eigene Konto lässt sich hier nicht löschen.")
    async with request.app.state.engine.begin() as conn:
        last = (await conn.execute(text(f"SELECT 1 FROM users u WHERE u.id = :id AND {LAST_ADMIN_SQL}"),
                                   {"id": user_id})).first()
        if last:
            return redirect("/einstellungen?tab=benutzer", error=LAST_ADMIN_MESSAGE)
        await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    return redirect("/einstellungen?tab=benutzer", ok="Der Benutzer ist gelöscht.")
