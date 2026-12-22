"""Mieterbereich aus Sicht der Verwaltung: Nachrichten der Mieter beantworten, Mitteilungen veröffentlichen, Zugänge
anlegen. Gehört zum Modul Objekt: Lesen genügt zum Ansehen, alles andere verlangt „bearbeiten“ am Haus."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import audit, estate, fmt, portal
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, local_target, redirect, render

router = APIRouter(include_in_schema=False)
HOME = "/mieterbereich"
TABS = (("nachrichten", HOME, "Nachrichten"), ("mitteilungen", f"{HOME}?tab=mitteilungen", "Mitteilungen"),
        ("zugaenge", f"{HOME}?tab=zugaenge", "Zugänge"))


@router.get("/mieterbereich")
async def page(request: Request, session: Reader, tab: str = "nachrichten", haus: OptInt = None, stand: str = "",
               mitteilung: OptInt = None, vertrag: OptInt = None):
    user, today = session.user, date.today()
    tab = tab if tab in {key for key, _, _ in TABS} else "nachrichten"
    scope = user.scope_of("objekt")
    async with request.app.state.engine.connect() as conn:
        houses = await estate.houses(conn, today, scope=scope)
        context: dict = {"tab": tab, "tabs": TABS, "houses": houses, "house_id": haus,
                         "counts": await portal.staff_counts(conn, scope=scope)}
        if tab == "nachrichten":
            closed = stand == "erledigt"
            # an wen sich schreiben lässt: Mietverhältnisse mit Zugang an Häusern, die der Benutzer bearbeitet
            reachable = [item for item in await portal.accounts(conn, today, scope=user.scope_of("objekt", write=True))
                         if item["users"]] if user.edits("objekt") else []
            context.update({"rows": await portal.inbox(conn, scope=scope, house_id=haus, closed=closed),
                            "closed": closed, "topics": portal.TOPICS, "reachable": reachable, "to": vertrag,
                            "subject_max": portal.SUBJECT_MAX, "body_max": portal.BODY_MAX})
        elif tab == "mitteilungen":
            editing = await portal.notice(conn, mitteilung) if mitteilung is not None else None
            context.update({"rows": await portal.notices(conn, scope=scope), "editing": editing,
                            "subject_max": portal.SUBJECT_MAX, "body_max": portal.BODY_MAX})
        else:
            context.update({"rows": await portal.accounts(conn, today, scope=scope, house_id=haus),
                            "min_length": request.app.state.settings.password_min_length})
    return await render(request, "portal.html", context, session=session, active="portal")


# --- Nachrichten ---------------------------------------------------------------------------------------------------------

@router.post("/mieterbereich/nachrichten", dependencies=[Depends(csrf_protect)])
async def thread_create(request: Request, session: Manager):
    """Die Verwaltung schreibt einem Mieter. Das Mietverhältnis kommt aus dem Formular: Es muss zu einem Haus
    gehören, das der Benutzer bearbeitet."""
    form = await request.form()
    try:
        lease_id = fmt.parse_int(str(form.get("lease_id") or ""))
        async with request.app.state.engine.begin() as conn:
            await portal.house_access(conn, session.user.scope_of("objekt", write=True), lease_id)
            thread_id = await portal.start_thread(
                conn, lease_id, subject=str(form.get("subject") or ""), topic=str(form.get("topic") or ""),
                body=str(form.get("body") or ""), user=session.user, from_tenant=False)
    except (Invalid, ValueError) as exc:
        return redirect(f"{HOME}#neu", error=str(exc))
    return redirect(f"{HOME}/nachrichten/{thread_id}", ok="Die Nachricht ist gesendet.")


@router.get("/mieterbereich/nachrichten/{thread_id}")
async def thread_page(request: Request, session: Reader, thread_id: int):
    user = session.user
    async with request.app.state.engine.begin() as conn:
        found = await portal.thread(conn, thread_id)
        if found is None:
            raise HTTPException(404, "Diese Nachricht gibt es nicht.")
        rows = await portal.messages(conn, thread_id)
        can = user.edits("objekt", found.house_id)
        if can:  # gelesen hat, wer auch antworten kann
            await portal.seen(conn, thread_id, by_tenant=False)
    return await render(request, "thread.html", {
        "thread": found, "rows": rows, "topics": portal.TOPICS, "base": f"{HOME}/nachrichten", "as_tenant": False,
        "can_reply": can, "body_max": portal.BODY_MAX}, session=session, active="portal")


@router.post("/mieterbereich/nachrichten/{thread_id}", dependencies=[Depends(csrf_protect)])
async def thread_reply(request: Request, session: Manager, thread_id: int):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            await portal.reply(conn, thread_id, str(form.get("body") or ""), session.user, from_tenant=False)
            if form.get("close"):
                await portal.set_closed(conn, thread_id, True)
    except Invalid as exc:
        return redirect(f"{HOME}/nachrichten/{thread_id}#antwort", error=str(exc))
    return redirect(f"{HOME}/nachrichten/{thread_id}", ok="Die Antwort ist gesendet.")


@router.post("/mieterbereich/nachrichten/{thread_id}/status", dependencies=[Depends(csrf_protect)])
async def thread_status(request: Request, session: Manager, thread_id: int):
    closed = bool((await request.form()).get("closed"))
    async with request.app.state.engine.begin() as conn:
        await portal.set_closed(conn, thread_id, closed)
    return redirect(f"{HOME}/nachrichten/{thread_id}",
                    ok="Das Anliegen ist erledigt." if closed else "Das Anliegen ist wieder offen.")


# --- Mitteilungen ----------------------------------------------------------------------------------------------------------

async def _save_notice(request: Request, session, notice_id: int | None):
    form = await request.form()
    back = f"{HOME}?tab=mitteilungen"
    try:
        house_id = fmt.parse_int(str(form.get("house_id") or ""))
        async with request.app.state.engine.begin() as conn:
            await portal.save_notice(
                conn, notice_id, scope=session.user.scope_of("objekt", write=True), house_id=house_id,
                title=str(form.get("title") or ""), body=str(form.get("body") or ""),
                important=bool(form.get("important")), published_on=fmt.parse_date(form.get("published_on")),
                expires_on=fmt.parse_date(form.get("expires_on")), user_id=session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect(back + (f"&mitteilung={notice_id}" if notice_id else "") + "#neu", error=str(exc))
    return redirect(back, ok="Die Mitteilung ist gespeichert." if notice_id else "Die Mitteilung ist veröffentlicht.")


@router.post("/mieterbereich/mitteilungen", dependencies=[Depends(csrf_protect)])
async def notice_create(request: Request, session: Manager):
    return await _save_notice(request, session, None)


@router.post("/mieterbereich/mitteilungen/{notice_id}", dependencies=[Depends(csrf_protect)])
async def notice_update(request: Request, session: Manager, notice_id: int):
    return await _save_notice(request, session, notice_id)


@router.post("/mieterbereich/mitteilungen/{notice_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def notice_delete(request: Request, session: Manager, notice_id: int):
    async with request.app.state.engine.begin() as conn:
        await portal.delete_notice(conn, notice_id)
    return redirect(f"{HOME}?tab=mitteilungen", ok="Die Mitteilung ist gelöscht.")


# --- Zugänge der Mieter ------------------------------------------------------------------------------------------------------

def _back(form) -> str:
    return local_target(str(form.get("zurueck") or ""), f"{HOME}?tab=zugaenge")


async def _lease_name(conn, lease_id: int) -> str:
    row = (await conn.execute(text(
        "SELECT l.tenant, u.label, h.name FROM leases l JOIN units u ON u.id = l.unit_id "
        "JOIN houses h ON h.id = u.house_id WHERE l.id = :l"), {"l": lease_id})).one_or_none()
    if row is None:
        raise HTTPException(404, "Diesen Mietvertrag gibt es nicht.")
    return f"{row.tenant} ({row.name} · {row.label})"


@router.post("/vertraege/{lease_id}/zugang", dependencies=[Depends(csrf_protect)])
async def account_create(request: Request, session: Manager, lease_id: int):
    """Zugang zum Mieter-Bereich für dieses Mietverhältnis anlegen."""
    form = await request.form()
    username = str(form.get("username") or "")
    try:
        async with request.app.state.engine.begin() as conn:
            who = await _lease_name(conn, lease_id)
            _, linked = await portal.account_create(
                conn, lease_id, scope=session.user.scope_of("objekt", write=True), username=username, display_name=str(form.get("display_name") or ""),
                password=str(form.get("password") or ""), settings=request.app.state.settings)
    except ValueError as exc:
        return redirect(_back(form), error=str(exc))
    request.state.audit_details = audit.field_details([("Mietverhältnis", who), ("Benutzername", username.strip().lower())])
    return redirect(_back(form), ok="Der vorhandene Zugang gilt jetzt auch für dieses Mietverhältnis." if linked else
                    "Der Zugang ist angelegt. Beim ersten Anmelden wählt der Mieter ein eigenes Kennwort.")


@router.post("/vertraege/{lease_id}/zugang/{user_id}", dependencies=[Depends(csrf_protect)])
async def account_update(request: Request, session: Manager, lease_id: int, user_id: int):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            who = await _lease_name(conn, lease_id)
            found = await portal.account(conn, lease_id, user_id)
            await portal.account_update(conn, lease_id, user_id, scope=session.user.scope_of("objekt", write=True),
                                        active=bool(form.get("active")),
                                        password=str(form.get("password") or ""),
                                        settings=request.app.state.settings)
    except ValueError as exc:
        return redirect(_back(form), error=str(exc))
    request.state.audit_details = audit.field_details(
        [("Mietverhältnis", who), ("Benutzername", found.username), ("Zugang", "aktiv" if form.get("active") else "gesperrt"),
         *([("Kennwort", "neu gesetzt")] if form.get("password") else [])])
    return redirect(_back(form), ok="Der Zugang ist gespeichert.")


@router.post("/vertraege/{lease_id}/zugang/{user_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def account_delete(request: Request, session: Manager, lease_id: int, user_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        who = await _lease_name(conn, lease_id)
        found = await portal.account(conn, lease_id, user_id)
        await portal.account_delete(conn, lease_id, user_id)
    request.state.audit_details = audit.field_details([("Mietverhältnis", who), ("Benutzername", found.username)])
    return redirect(_back(form), ok="Der Zugang ist gelöscht.")

