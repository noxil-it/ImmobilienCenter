"""Dokumente: Volltextsuche mit Filtern, Vorschau, Öffnen, Zuordnen und Hochladen.

Modul dokumente; nur Datei und Vorschaubild öffnet auch, wer das Dokument als Verweis an einem Eintrag sieht
(access.document_open). Aus anderen Modulen kommt nur mit deren Recht dazu: gebuchter Betrag, Buchungen zum Dokument,
„ohne Buchung“ und „Als Beleg buchen“ (buchungen), der Name des Mieters und die Zuordnung zu einem Mietverhältnis
(objekt), „Frist dazu“ (objekt, bearbeiten)."""

import asyncio
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import text

from app import access, docs, estate, fmt, shares
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, local_target, page_window, redirect, render
from shared import smb

router = APIRouter(include_in_schema=False)


def _filters(q, haus, art, jahr, ocr, ohne, sort, offen=False) -> dict:
    return {"q": q.strip(), "haus": haus, "art": [a for a in art if a in docs.CATEGORIES], "jahr": jahr,
            "ocr": "" if ocr else "0", "ohne": "1" if ohne else "", "offen": "1" if offen else "",
            "sort": sort if sort in docs.SORTS else ""}


@router.get("/dokumente")
async def documents(request: Request, session: Reader, q: str = "", haus: list[int] = Query(default=[]),
                    art: list[str] = Query(default=[]), jahr: list[int] = Query(default=[]), ocr: str = "1",
                    ohne: str = "", sort: str = "", seite: int = 1, d: OptInt = None, wohnung: OptInt = None,
                    ort: str = "", pfad: str = "", offen: str = "", druck: str = ""):
    """Ohne Suche und Filter die Ordner der Speicherorte zum Durchblättern, sonst die Treffer."""
    today = date.today()
    filters = _filters(q[:200], haus, art, jahr, ocr != "0", bool(ohne), sort, bool(offen))
    browsing = not (filters["q"].strip() or haus or filters["art"] or jahr or ohne or wohnung or offen)
    page, size, offset = page_window(seite, docs.FOLDER_PAGE if browsing else docs.PAGE_SIZE, druck)
    user = session.user
    browse, scope, ledger_scope, estate_scope = None, user.scope_of("dokumente"), user.scope_of("buchungen"), user.scope_of("objekt")
    offen = offen if user.can("buchungen") else ""
    async with request.app.state.engine.connect() as conn:
        selected = await docs.get(conn, d, scope=scope, tenants=estate_scope) if d else None
        if browsing:
            roots = await docs.roots(conn, scope=scope)
            root, folder = ort, pfad.strip("/")
            if root not in {entry["key"] for entry in roots}:
                if selected:  # Verweis auf ein Dokument: seinen Ordner zeigen
                    root, folder = docs.location(selected)
                else:
                    root, folder = (roots[0]["key"] if len(roots) == 1 else ""), ""
            nodes, below, rows, total = [], [], [], 0
            if root:
                nodes, below, folder = docs.tree(await docs.folders(conn, root, scope=scope), folder)
                rows, total = await docs.folder_files(conn, root, folder, scope=scope, offset=offset, limit=size,
                                                      bookings=ledger_scope)
            parts = folder.split("/") if folder else []
            browse = {"roots": roots, "root": root, "folder": folder, "nodes": nodes, "below": below,
                      "root_name": next((entry["name"] for entry in roots if entry["key"] == root), ""),
                      "crumbs": [(part, "/".join(parts[:index + 1])) for index, part in enumerate(parts)],
                      "nav": {"ort": root, "pfad": folder}}
            result = {"rows": rows, "total": total, "searched": False, "facets": {"category": {}, "house": {}, "year": {}}}
        else:
            result = await docs.search(conn, filters["q"], scope=scope, houses=haus, unit_id=wohnung,
                                       categories=filters["art"],
                                       years=jahr, ocr=ocr != "0", unassigned=bool(ohne), unbooked=bool(offen),
                                       sort=filters["sort"] or "relevanz", offset=offset, limit=size,
                                       bookings=ledger_scope)
            if selected is None and result["rows"] and not d:
                selected = await docs.get(conn, result["rows"][0].id, scope=scope, tenants=estate_scope)
        houses, _ = await estate.choices(conn, today, scope=scope, tenants=access.NONE)
        counts = await docs.counts(conn, scope=scope, bookings=ledger_scope)
        bookings = await docs.linked_bookings(conn, selected.id, scope=ledger_scope) if selected else []
        # Formulare (zuordnen, hochladen): die Häuser, an denen der Benutzer Dokumente bearbeitet
        targets, units = (await estate.choices(conn, today, scope=user.scope_of("dokumente", write=True),
                                               tenants=estate_scope) if user.edits("dokumente") else ([], []))
        # die Zuordnung zu einem Mietverhältnis nennt Mieter: Modul Objekt am Haus des Dokuments
        leases = (await conn.execute(text(
            "SELECT l.id, l.tenant, l.start_on, l.end_on, l.start_unknown, u.label FROM leases l "
            "JOIN units u ON u.id = l.unit_id WHERE u.house_id = :h ORDER BY u.sort, u.label, l.start_on DESC, l.id"),
            {"h": selected.house_id})).all() if (selected and selected.house_id and units
                                                 and user.can("objekt", selected.house_id)) else []
    if wohnung:
        filters["wohnung"] = wohnung
    return await render(request, "documents.html", {
        **result, "filters": filters, "browse": browse, "houses": houses, "counts": counts, "selected": selected,
        "selected_path": docs.display_path(selected) if selected else "", "bookings": bookings, "page": page,
        "pages": max(1, -(-result["total"] // size)),
        "targets": targets, "units_by_house": estate.by_house(targets, units),
        "years": sorted(result["facets"]["year"], reverse=True)[:8], "sorts": docs.SORTS,
        "upload_max_mb": request.app.state.settings.upload_max_mb, "leases": leases,
    }, session=session, active="documents")


async def _document(request: Request, document_id: int):
    """Das Dokument zur Datei. Ob der Benutzer es öffnen darf (Modul Dokumente oder ein Verweis), hat need() geprüft:
    access.document_open."""
    async with request.app.state.engine.connect() as conn:
        row = await docs.get(conn, document_id, scope=access.ALL)
        share = await shares.get(conn, row.share_id) if row is not None and row.share_id else None
    if row is None:
        raise HTTPException(404, "Dieses Dokument gibt es nicht.")
    return row, share


@router.get("/dokumente/{document_id}/datei")
async def document_file(request: Request, session: Reader, document_id: int, laden: str = ""):
    """Die Datei selbst: PDF, Bilder und Text zeigt der Browser, alles andere lädt er herunter."""
    row, share = await _document(request, document_id)
    state = request.app.state
    if row.share_id is None and not docs.local_path(state.settings.upload_dir, row).is_file():
        raise HTTPException(404, "Die Datei liegt nicht mehr in der Ablage.")
    if row.share_id is not None:
        try:
            exists = await asyncio.to_thread(smb.is_file, shares.target(share, state.box), row.path)
        except Exception as exc:  # noqa: BLE001 - Meldung für die Fehlerseite
            raise HTTPException(502, f"Der Speicherort antwortet nicht: {str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)}") from None
        if not exists:
            raise HTTPException(404, "Die Datei liegt nicht mehr auf der Freigabe. Der nächste Abgleich trägt sie aus.")
    media = docs.INLINE_TYPES.get(row.ext.lower())
    inline = media is not None and not laden
    headers = {"Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(row.name)}",
               "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "private, no-store",
               # eine Datei aus fremder Hand führt im Browser nichts aus
               "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                          "object-src 'self'; frame-ancestors 'self'; sandbox"}
    if inline and row.ext.lower() == "pdf":
        del headers["Content-Security-Policy"]  # die PDF-Anzeige des Browsers braucht ihre eigenen Mittel
    return StreamingResponse(docs.chunks(row, share, state.box, state.settings.upload_dir),
                             media_type=media if inline else "application/octet-stream", headers=headers)


@router.get("/dokumente/{document_id}/vorschau.jpg")
async def document_thumb(request: Request, session: Reader, document_id: int):
    async with request.app.state.engine.connect() as conn:  # ob er es öffnen darf, hat need() geprüft
        image = (await conn.execute(text("SELECT t.image FROM document_thumbs t WHERE t.document_id = :id"),
                                    {"id": document_id})).scalar_one_or_none()
    if image is None:
        raise HTTPException(404, "Keine Vorschau")
    return Response(bytes(image), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@router.post("/dokumente/{document_id}/zuordnen", dependencies=[Depends(csrf_protect)])
async def document_assign(request: Request, session: Manager, document_id: int):
    form = await request.form()
    back = local_target(str(form.get("back") or ""), "/dokumente")
    kind, _, number = str(form.get("target") or "").partition(":")
    try:
        value = fmt.parse_int(number)
        lease_id = fmt.parse_int(form.get("lease_id"))
        async with request.app.state.engine.begin() as conn:
            current = (await conn.execute(text("SELECT unit_id, lease_id FROM documents WHERE id = :id"),
                                          {"id": document_id})).one_or_none()
            # ein Mietverhältnis wählen: Modul Objekt. Ohne dieses Modul hat das Formular das Feld nicht: Die
            # Zuordnung bleibt, solange das Dokument bei seiner Wohnung bleibt
            if lease_id is not None and (current is None or lease_id != current.lease_id):
                await access.require(conn, session.user.scope_of("objekt"), "lease", lease_id)
            if ("lease_id" not in form and current is not None and current.lease_id is not None and kind == "u"
                    and value == current.unit_id):
                lease_id = current.lease_id
            await docs.assign(conn, document_id, scope=session.user.scope_of("dokumente", write=True),
                              house_id=value if kind == "h" else None,
                              unit_id=value if kind == "u" else None, category=str(form.get("category") or ""),
                              doc_date=fmt.parse_date(form.get("doc_date")), lease_id=lease_id)
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc) if isinstance(exc, Invalid) else "Das Datum ist nicht lesbar.")
    return redirect(back, ok="Das Dokument ist zugeordnet.")


@router.post("/dokumente/{document_id}/nicht-buchen", dependencies=[Depends(csrf_protect)])
async def document_no_booking(request: Request, session: Manager, document_id: int):
    """Beleg als geprüft und bewusst nicht gebucht kennzeichnen, mit Grund; oder das Kennzeichen zurücknehmen."""
    form = await request.form()
    back = local_target(str(form.get("back") or ""), "/dokumente")
    undo = bool(form.get("zuruecknehmen"))
    try:
        async with request.app.state.engine.begin() as conn:
            await docs.set_no_booking(conn, document_id, None if undo else str(form.get("reason") or ""),
                                      session.user.id)
    except Invalid as exc:
        return redirect(back, error=str(exc))
    return redirect(back, ok="Der Beleg ist wieder offen." if undo else "Der Beleg gilt als geprüft und wird nicht gebucht.")


@router.post("/dokumente/{document_id}/neu-lesen", dependencies=[Depends(csrf_protect)])
async def document_reindex(request: Request, session: Manager, document_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("UPDATE documents SET state = 'pending', error = '', tries = 0 WHERE id = :id"),
                           {"id": document_id})
    return redirect(local_target(str(form.get("back") or ""), "/dokumente"), ok="Das Dokument wird neu gelesen.")


@router.post("/dokumente/{document_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def document_delete(request: Request, session: Manager, document_id: int):
    state = request.app.state
    removed: list = []
    async with state.engine.begin() as conn:
        done = await docs.delete(conn, state.settings.upload_dir, document_id, removed=removed)
    docs.discard(removed)  # die Datei erst, wenn der Eintrag sicher gelöscht ist
    if not done:
        return redirect("/dokumente", error="Dateien auf einer Freigabe löscht die Anwendung nicht.")
    return redirect("/dokumente", ok="Das Dokument ist gelöscht.")


@router.post("/dokumente/hochladen", dependencies=[Depends(csrf_protect)])
async def document_upload(request: Request, session: Manager):
    state = request.app.state
    form = await request.form()
    back = local_target(str(form.get("back") or ""), "/dokumente")
    kind, _, number = str(form.get("target") or "").partition(":")
    value = fmt.digits(number)
    files = [item for item in form.getlist("files") if getattr(item, "filename", "")]
    if not files:
        return redirect(back, error="Bitte mindestens eine Datei wählen.")
    limit = state.settings.upload_max_mb << 20
    stored = 0
    written: list = []
    try:
        async with docs.undo_on_error(written), state.engine.begin() as conn:
            for upload in files:
                data = await upload.read(limit + 1)
                if len(data) > limit:
                    return redirect(back, error=f"„{upload.filename}“ ist größer als {state.settings.upload_max_mb} MB.")
                if not data:
                    continue
                await docs.store(conn, state.settings.upload_dir, scope=session.user.scope_of("dokumente", write=True),
                                 name=upload.filename,
                                 data=data, house_id=value if kind == "h" else None,
                                 unit_id=value if kind == "u" else None,
                                 category=str(form.get("category") or "") or None, user_id=session.user.id,
                                 written=written)
                stored += 1
    except Invalid as exc:  # wer nur einzelne Häuser hat, muss eins davon wählen
        return redirect(back, error=str(exc))
    return redirect(back, ok=f"{stored} {'Datei' if stored == 1 else 'Dateien'} hochgeladen. Der Text wird gleich gelesen.")
