"""Speicherorte: SMB-Freigaben einbinden, prüfen, abgleichen und ihre Ordner Häusern zuordnen."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app import estate, fmt, shares
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Admin, OptInt, redirect, render
from shared import smb

router = APIRouter(include_in_schema=False)


@router.get("/speicherorte")
async def page(request: Request, session: Admin, bearbeiten: OptInt = None):
    state = request.app.state
    async with state.engine.connect() as conn:
        rows = await shares.listing(conn)
        folders = await shares.folders(conn)
        houses = await estate.houses(conn, date.today(), scope=session.user.scope)
        summary = await shares.summary(conn)
    editing = next((row for row in rows if row.id == bearbeiten), None)
    values = {"purpose": "haeuser", "access": "ro", "fulltext": True, "ocr": True, "auto_assign": True,
              "recursive": True, "interval_min": 15}
    if editing is not None:
        values = {"name": editing.name, "host": editing.host, "share": editing.share, "subfolder": editing.subfolder,
                  "domain": editing.domain, "username": editing.username, "purpose": editing.purpose,
                  "access": "rw" if editing.writable else "ro", "fulltext": editing.fulltext, "ocr": editing.ocr,
                  "auto_assign": editing.auto_assign, "recursive": editing.recursive,
                  "interval_min": editing.interval_min}
    return await render(request, "shares.html", {
        "shares": [(row, shares.location(row)) for row in rows], "folders": folders, "houses": houses,
        "summary": summary, "editing": editing, "f": values, "box_problem": state.box.problem,
        "ocr_available": state.settings.ocr_enabled}, session=session, active="shares")


@router.post("/speicherorte/test", dependencies=[Depends(csrf_protect)])
async def test(request: Request, session: Admin):
    """Verbindung mit den eingegebenen Werten prüfen, ohne zu speichern. Beim Ändern gilt ohne neues Kennwort das
    gespeicherte."""
    state = request.app.state
    form = await request.form()
    try:
        values = shares.parse_form(dict(form))
    except Invalid as exc:
        return JSONResponse({"ok": False, "message": str(exc), "folders": []})
    password = str(form.get("password") or "")
    share_id = int(form["id"]) if str(form.get("id") or "").isdigit() else None
    async with state.engine.connect() as conn:
        houses = [(row.id, row.name, row.street) for row in await estate.houses(conn, date.today(), scope=session.user.scope)]
        stored = await shares.get(conn, share_id) if share_id and not password else None
    if shares.password_needed(stored, values["host"]):
        return JSONResponse({"ok": False, "message": shares.NEW_HOST, "folders": []})
    try:
        if stored is not None:
            target = shares.target(stored, state.box)
            target = smb.SmbTarget(values["host"], values["share"], values["subfolder"], values["username"],
                                   target.password, values["domain"])
        else:
            target = smb.SmbTarget(values["host"], values["share"], values["subfolder"], values["username"], password,
                                   values["domain"])
    except smb.SmbError as exc:
        return JSONResponse({"ok": False, "message": str(exc), "folders": []})
    return JSONResponse(await shares.test(target, houses))


async def _save(request: Request, share_id: int | None):
    state = request.app.state
    form = await request.form()
    try:
        values = shares.parse_form(dict(form))
        async with state.engine.begin() as conn:
            if share_id is not None and await shares.get(conn, share_id) is None:
                raise HTTPException(404, "Diesen Speicherort gibt es nicht.")
            await shares.save(conn, state.box, share_id, values, str(form.get("password") or ""))
    except Invalid as exc:
        suffix = f"?bearbeiten={share_id}" if share_id else ""
        return redirect(f"/speicherorte{suffix}", error=str(exc))
    return redirect("/speicherorte", ok="Der Speicherort ist gespeichert. Der Abgleich beginnt gleich.")


@router.post("/speicherorte", dependencies=[Depends(csrf_protect)])
async def create(request: Request, session: Admin):
    return await _save(request, None)


@router.post("/speicherorte/ordner/{folder_id}", dependencies=[Depends(csrf_protect)])
async def assign_folder(request: Request, session: Admin, folder_id: int):
    form = await request.form()
    try:
        house_id = fmt.parse_int(form.get("house_id"))
    except ValueError:
        house_id = None
    async with request.app.state.engine.begin() as conn:
        await shares.assign_folder(conn, folder_id, house_id)
    return redirect("/speicherorte#ordner", ok="Der Ordner ist zugeordnet.")


@router.post("/speicherorte/{share_id}", dependencies=[Depends(csrf_protect)])
async def update(request: Request, session: Admin, share_id: int):
    return await _save(request, share_id)


@router.post("/speicherorte/{share_id}/abgleich", dependencies=[Depends(csrf_protect)])
async def rescan(request: Request, session: Admin, share_id: int):
    async with request.app.state.engine.begin() as conn:
        await shares.request_scan(conn, share_id)
    return redirect("/speicherorte", ok="Der Abgleich ist angefordert.")


@router.post("/speicherorte/{share_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def delete(request: Request, session: Admin, share_id: int):
    async with request.app.state.engine.begin() as conn:
        await shares.delete(conn, share_id)
    return redirect("/speicherorte", ok="Der Speicherort ist entfernt. Die Dateien auf dem Server bleiben unberührt.")
