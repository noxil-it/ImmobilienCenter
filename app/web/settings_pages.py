"""Einstellungen: Stammdaten der Verwaltung und Benutzer."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import access, audit, fmt, stammdaten, works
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
LEVELS = {"": "–", "r": "lesen", "w": "bearbeiten"}  # Stufe eines Moduls an einem Haus


@router.get("/einstellungen")
async def page(request: Request, session: Admin, tab: str = "stammdaten"):
    tab = tab if tab in ("stammdaten", "benutzer") else "stammdaten"
    async with request.app.state.engine.connect() as conn:
        sender = await stammdaten.sender(conn)
        work_rate = await works.default_rate(conn)
        users = (await conn.execute(text(
            "SELECT u.id, u.username, u.display_name, u.email, u.role, u.active, u.last_login_at, u.all_houses, "
            "ARRAY(SELECT DISTINCT h.house_id FROM user_houses h WHERE h.user_id = u.id) AS houses "
            # Zugänge von Mietern stehen im Mieterbereich bei ihrem Mietverhältnis, nicht hier
            "FROM users u WHERE u.role <> 'mieter' ORDER BY u.username, u.id"))).all()
        houses = (await conn.execute(text("SELECT id, name FROM houses ORDER BY name, id"))).all()
        stored = (await conn.execute(text("SELECT user_id, house_id, module, write FROM user_houses"))).all()
    # Benutzer -> Haus -> Modul -> Stufe ("" kein Recht, "r" lesen, "w" bearbeiten); die Rolle Leser reicht bis "r"
    levels = {u.id: {str(h.id): dict.fromkeys(access.MODULES, "") for h in houses} for u in users}
    roles = {u.id: u.role for u in users}
    for row in stored:
        if row.user_id in levels and str(row.house_id) in levels[row.user_id]:
            levels[row.user_id][str(row.house_id)][row.module] = "w" if row.write and roles[row.user_id] != "leser" else "r"
    return await render(request, "settings.html", {
        "tab": tab, "tabs": TABS, "sender": sender, "sender_fields": stammdaten.SENDER_FIELDS, "users": users,
        "work_rate": work_rate, "houses": houses, "levels": levels, "level_labels": LEVELS,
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
                              role=_staff_role(form.get("role") or "leser"), password=str(form.get("password") or ""),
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
        changed = await conn.execute(text(
            "UPDATE users SET role = :role, active = :active, display_name = coalesce(nullif(:name, ''), display_name) "
            "WHERE id = :id AND role <> 'mieter'"),
            {"role": role, "active": active, "name": str(form.get("display_name") or "").strip(), "id": user_id})
        if not changed.rowcount:
            raise HTTPException(404, "Diesen Benutzer gibt es nicht.")
        if password:
            await set_password(conn, user_id, password, True)
        if password or not active:
            await delete_user_sessions(conn, user_id, keep=session.token_hash if user_id == session.user.id else None)
    return redirect("/einstellungen?tab=benutzer", ok="Der Benutzer ist gespeichert.")


@router.post("/einstellungen/benutzer/{user_id}/haeuser", dependencies=[Depends(csrf_protect)])
async def user_houses(request: Request, session: Admin, user_id: int):
    """Auf welche Häuser der Benutzer zugreift: alle oder je Haus und Modul eine Stufe (Felder r_<Haus>_<Modul>:
    „r“ lesen, „w“ bearbeiten, sonst kein Recht). Ein Haus ohne ein einziges Recht ist nicht zugewiesen. Bei der
    Rolle Leser wird aus „bearbeiten“ „lesen“. Die Stufen bleiben auch bei „alle Häuser“ gespeichert. Für
    Administratoren ohne Wirkung, sie sehen immer alles."""
    form = await request.form()
    everything = bool(form.get("all_houses"))
    wanted: dict[tuple[int, str], bool] = {}
    for key, value in form.multi_items():
        prefix, _, rest = key.partition("_")
        number, _, module = rest.partition("_")
        if prefix == "r" and fmt.digits(number) is not None and module in access.MODULES and value in ("r", "w"):
            wanted[int(number), module] = value == "w"
    async with request.app.state.engine.begin() as conn:
        found = (await conn.execute(text(
            "UPDATE users SET all_houses = :all WHERE id = :id AND role <> 'mieter' RETURNING username, role"),
            {"all": everything, "id": user_id})).one_or_none()
        if found is None:
            raise HTTPException(404, "Diesen Benutzer gibt es nicht.")
        await conn.execute(text("DELETE FROM user_houses WHERE user_id = :id"), {"id": user_id})
        names = dict((await conn.execute(text("SELECT id, name FROM houses WHERE id = ANY(:ids) ORDER BY name, id"),
                                         {"ids": sorted({house for house, _ in wanted})})).all())
        rows = [{"u": user_id, "h": house, "m": module, "w": write and found.role != "leser"}
                for (house, module), write in sorted(wanted.items()) if house in names]
        if rows:
            await conn.execute(text(
                "INSERT INTO user_houses (user_id, house_id, module, write) VALUES (:u, :h, :m, :w)"), rows)
    request.state.audit_details = audit.field_details(
        [("Benutzer", found.username),
         *(("Häuser", part) for part in (["alle"] if everything else (_rights_text(names, rows) or ["keins"])))])
    return redirect("/einstellungen?tab=benutzer", ok="Die Häuser des Benutzers sind gespeichert.")


def _staff_role(value) -> str:
    """Rolle aus dem Formular. Hier entstehen nur Konten der Verwaltung: Der Zugang eines Mieters gehört zu einem
    Mietverhältnis und wird dort angelegt (app/portal.py); alles Unbekannte lehnt create_user ab."""
    return str(value) if str(value) in ROLES else ""


def _rights_text(names: dict, rows: list[dict]) -> list[str]:
    """Für das Protokoll, je Haus: „Haus A (alles bearbeiten)“, „Haus B (Zähler lesen, Dokumente bearbeiten)“."""
    parts = []
    for house, name in names.items():
        own = {row["m"]: LEVELS["w" if row["w"] else "r"] for row in rows if row["h"] == house}
        if len(own) == len(access.MODULES) and len(set(own.values())) == 1:
            parts.append(f"{name} (alles {next(iter(own.values()))})")
        elif own:
            listed = ", ".join(f"{label} {own[key]}" for key, label in access.MODULES.items() if key in own)
            parts.append(f"{name} ({listed})")
    return parts


@router.post("/einstellungen/benutzer/{user_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def user_delete(request: Request, session: Admin, user_id: int):
    if user_id == session.user.id:
        return redirect("/einstellungen?tab=benutzer", error="Das eigene Konto lässt sich hier nicht löschen.")
    async with request.app.state.engine.begin() as conn:
        last = (await conn.execute(text(f"SELECT 1 FROM users u WHERE u.id = :id AND {LAST_ADMIN_SQL}"),
                                   {"id": user_id})).first()
        if last:
            return redirect("/einstellungen?tab=benutzer", error=LAST_ADMIN_MESSAGE)
        gone = await conn.execute(text("DELETE FROM users WHERE id = :id AND role <> 'mieter'"), {"id": user_id})
        if not gone.rowcount:  # auch die Zugänge der Mieter: Sie gehören zum Mieterbereich
            raise HTTPException(404, "Diesen Benutzer gibt es nicht.")
    return redirect("/einstellungen?tab=benutzer", ok="Der Benutzer ist gelöscht.")
