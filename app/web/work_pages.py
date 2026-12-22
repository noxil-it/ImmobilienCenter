"""Arbeiten: Instandhaltungsübersicht, Tätigkeitsübersicht und das gemeinsame Formular mit Rechnung, Dokumenten und
Verzeichnissen.

Modul instandhaltung. Rechnung und Dokumente einer Arbeit sind Verweise (Name und Datei); vorhandene Dokumente und
Verzeichnisse wählen verlangt das Modul dokumente am Haus, „als Ausgabe buchen“ und der Verweis auf die Buchung das
Modul buchungen mit „bearbeiten“."""

from datetime import date
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app import access, audit, docs, estate, fmt, ledger, works
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, _query, csv_response, local_target, page_window, redirect, render

router = APIRouter(include_in_schema=False)
BACK = "/instandhaltung"
ALL = "/taetigkeiten"
PAGE = 100
PICKS = 150  # so viele Dokumente des Hauses stehen zur Wahl
SOURCES = {"eigen": False, "fremd": True}


def _tabs(filters: dict) -> list[tuple[str, str, str]]:
    """Umschalter zwischen den beiden Ansichten; Haus, Wohnung, Jahr und Suche gehen mit."""
    common = _query({key: filters.get(key) for key in ("haus", "wohnung", "jahr", "q")}).rstrip("?")
    return [("instandhaltung", BACK + common, "Instandhaltung"), ("taetigkeiten", ALL + common, "Tätigkeiten")]


async def _list(request: Request, session, view: str, filters: dict, page: int, printing: str, **where):
    today = date.today()
    page, size, offset = page_window(page, PAGE, printing)
    scope = session.user.scope_of("instandhaltung")
    async with request.app.state.engine.connect() as conn:
        rows, count = await works.listing(conn, scope=scope, **where, limit=size, offset=offset)
        total = await works.summary(conn, scope=scope, **where)
        documents, folders = await works.attachments(conn, [row.id for row in rows], scope=scope)
        houses, _ = await estate.choices(conn, today, scope=scope, tenants=access.NONE)
        years = await works.years(conn, scope=scope)
    path = BACK if view == "instandhaltung" else ALL
    return await render(request, "works.html", {
        "view": view, "maintenance": view == "instandhaltung", "rows": rows, "count": count, "total": total, "documents": documents, "folders": folders,
        "houses": houses, "years": years, "filters": filters, "tabs": _tabs(filters), "page": page,
        "pages": max(1, -(-count // size)), "building": works.BUILDING,
        "here": path + _query(filters, seite=page if page > 1 else None).rstrip("?"),
        "filtered": any(filters.values())}, session=session, active="works")


@router.get("/instandhaltung")
async def maintenance(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None,
                      jahr: OptInt = None, art: str = "", q: str = "", seite: int = 1, druck: str = ""):
    """Wann wurde was gemacht: die Arbeiten rund ums Gebäude mit ihren Dokumenten und Verzeichnissen."""
    kind = art if art in works.BUILDING else ""
    filters = {"haus": haus, "wohnung": wohnung, "jahr": jahr, "art": kind, "q": q.strip()[:200]}
    return await _list(request, session, "instandhaltung", filters, seite, druck, house_id=haus, unit_id=wohnung, year=jahr,
                       kinds=kind or works.BUILDING, query=filters["q"])


@router.get("/taetigkeiten")
async def activities(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None,
                     jahr: OptInt = None, leistung: str = "", q: str = "", seite: int = 1, druck: str = ""):
    """Alle Einträge mit Dauer, Stundensatz und Betrag; bei Fremdleistungen die Rechnung."""
    source = leistung if leistung in SOURCES else ""
    filters = {"haus": haus, "wohnung": wohnung, "jahr": jahr, "leistung": source, "q": q.strip()[:200]}
    return await _list(request, session, "taetigkeiten", filters, seite, druck, house_id=haus, unit_id=wohnung, year=jahr,
                       external=SOURCES.get(source), query=filters["q"])


@router.get("/taetigkeiten/export")
async def activities_export(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None,
                            jahr: OptInt = None, leistung: str = "", q: str = ""):
    async with request.app.state.engine.connect() as conn:
        rows, _ = await works.listing(conn, scope=session.user.scope_of("instandhaltung"), house_id=haus,
                                      unit_id=wohnung, year=jahr,
                                      external=SOURCES.get(leistung), query=q, limit=50000)
    return csv_response(
        "Tätigkeiten.csv",
        ["Datum", "Haus", "Wohnung", "Art", "Was", "Notiz", "Leistung", "Wer", "Stunden", "Stundensatz", "Betrag",
         "Rechnung", "Gebucht"],
        [[fmt.day(row.done_on), row.house_name, row.unit_label or "", works.KINDS[row.kind], row.title, row.note,
          "Fremdleistung" if row.external else "Eigenleistung", row.party,
          fmt.number(row.hours, 2) if row.hours is not None else "",
          fmt.number(row.rate, 2) if row.rate is not None else "",
          fmt.number(row.cost, 2) if row.cost is not None else "", row.invoice_name or "",
          "ja" if row.booking_id else ""] for row in rows])


# --- Formular --------------------------------------------------------------------------------------------------------

def _target(form) -> tuple[int | None, int | None]:
    """„Objekt“ des Formulars: h:<Haus> oder u:<Wohnung>."""
    kind, _, number = str(form.get("target") or "").partition(":")
    value = fmt.parse_int(number)
    return (value, None) if kind == "h" else ((None, value) if kind == "u" else (None, None))


def _values(row) -> dict:
    return {"target": f"u:{row.unit_id}" if row.unit_id else f"h:{row.house_id}", "done_on": row.done_on.isoformat(),
            "kind": row.kind, "title": row.title, "note": row.note, "external": "1" if row.external else "",
            "party": row.party, "hours": works.hours_text(row.hours) if row.hours is not None else "",
            "rate": fmt.number(row.rate, 2) if row.rate is not None else "",
            "amount": fmt.number(row.amount, 2) if row.amount is not None else ""}


async def _form(request: Request, session, conn, *, work, values: dict, invoice, documents: list, folders: list[dict],
                back: str, error: str | None = None):
    """Das Formular. invoice: {id, name} oder None; documents: Zeilen mit id und name; folders: wie
    works.attachments sie liefert."""
    today, user = date.today(), session.user
    houses, units = await estate.choices(conn, today, scope=user.scope_of("instandhaltung", write=True),
                                         tenants=user.scope_of("objekt"))
    targets = {f"h:{house.id}": house.id for house in houses} | {f"u:{unit.id}": unit.house_id for unit in units}
    # die Buchung zur Arbeit: nur für den, der an dem Haus Buchungen bearbeitet
    booking = (await ledger.booking(conn, work.booking_id, scope=user.scope_of("buchungen", write=True))
               if work is not None and work.booking_id else None)
    state = {"target": str(values.get("target") or ""), "external": bool(values.get("external")),
             "invoice": invoice,
             "documents": [{"id": row.id, "name": row.name} for row in documents], "folders": folders,
             "houses": targets, "url": "/instandhaltung/auswahl",
             # Häuser, an denen vorhandene Dokumente und Ordner zur Wahl stehen bzw. sich die Arbeit buchen lässt
             "library": sorted(house.id for house in houses if user.can("dokumente", house.id)),
             "bookable": sorted(house.id for house in houses if user.edits("buchungen", house.id))}
    return await render(request, "work_form.html", {
        "houses": houses, "units_by_house": estate.by_house(houses, units),
        "work": work, "f": values, "state": state, "booking": booking, "back": back, "error": error,
        "upload_max_mb": request.app.state.settings.upload_max_mb},
        session=session, active="works", status_code=422 if error else 200)


@router.get("/instandhaltung/neu")
async def work_new(request: Request, session: Manager, haus: OptInt = None, wohnung: OptInt = None,
                   zurueck: str = ""):
    async with request.app.state.engine.connect() as conn:
        rate = await works.default_rate(conn)
        values = {"target": f"u:{wohnung}" if wohnung else (f"h:{haus}" if haus else ""),
                  "done_on": date.today().isoformat(), "kind": "instandhaltung", "external": "",
                  "rate": fmt.number(rate, 2) if rate is not None else ""}
        return await _form(request, session, conn, work=None, values=values, invoice=None, documents=[], folders=[],
                           back=local_target(zurueck, BACK))


@router.get("/instandhaltung/auswahl")
async def work_choices(request: Request, session: Manager, haus: OptInt = None, alle: str = ""):
    """Was sich einer Arbeit an diesem Haus zuordnen lässt: seine Dokumente und die Ordner der Speicherorte. Beides
    gehört zum Modul Dokumente; wer es an dem Haus nicht hat, bekommt nichts zur Wahl."""
    library = session.user.scope_of("dokumente")
    if haus is None or not library.allows(haus):
        return JSONResponse({"documents": [], "folders": [], "more": False})
    async with request.app.state.engine.connect() as conn:
        picks = await docs.pick_list(conn, haus, limit=PICKS, scope=library)
        chosen = await works.folder_choices(conn, haus, scope=library, everything=bool(alle))
    return JSONResponse({"documents": [
        {"id": row.id, "name": row.name, "label": " · ".join(part for part in (
            row.name, fmt.day(row.doc_date) if row.doc_date else "", row.unit_label or "") if part)}
        for row in picks], **chosen})


@router.get("/instandhaltung/{work_id}")
async def work_page(request: Request, session: Reader, work_id: int, zurueck: str = ""):
    """Eine Arbeit mit allem, was dazu abgelegt ist: Rechnung, Dokumente, Verzeichnisse."""
    scope = session.user.scope_of("instandhaltung")
    async with request.app.state.engine.connect() as conn:
        row = await works.get(conn, work_id, scope=scope)
        if row is None:
            raise HTTPException(404, "Diesen Eintrag gibt es nicht.")
        documents, folders = await works.attachments(conn, [work_id], scope=scope)
    back = local_target(zurueck, BACK if row.kind in works.BUILDING else ALL)
    return await render(request, "work.html", {
        "work": row, "documents": documents.get(work_id, []), "folders": folders.get(work_id, []), "back": back,
        "here": f"/instandhaltung/{work_id}" + _query({"zurueck": zurueck and back}).rstrip("?"),
        "back_label": {BACK: "Instandhaltung", ALL: "Tätigkeiten"}.get(urlsplit(back).path, "Zurück")},
        session=session, active="works")


@router.get("/instandhaltung/{work_id}/bearbeiten")
async def work_edit(request: Request, session: Manager, work_id: int, zurueck: str = ""):
    scope = session.user.scope_of("instandhaltung", write=True)
    async with request.app.state.engine.connect() as conn:
        row = await works.get(conn, work_id, scope=scope)
        if row is None:
            raise HTTPException(404, "Diesen Eintrag gibt es nicht.")
        documents, folders = await works.attachments(conn, [work_id], scope=scope)
        # eine Rechnung, die der Benutzer nicht sehen darf, steht nicht im Formular; works.save behält sie
        invoice = {"id": row.invoice_id, "name": row.invoice_name} if row.invoice_name is not None else None
        rate = await works.default_rate(conn)
        values = _values(row)
        if row.external and rate is not None:  # wird aus der Fremd- eine Eigenleistung, steht der Satz schon da
            values["rate"] = fmt.number(rate, 2)
        return await _form(request, session, conn, work=row, values=values, invoice=invoice,
                           documents=documents.get(work_id, []), folders=folders.get(work_id, []),
                           back=local_target(zurueck, BACK if row.kind in works.BUILDING else ALL))


def _numbers(values) -> list[int]:
    return list(dict.fromkeys(int(value) for value in values
                              if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 19))


async def _read(upload, limit_mb: int) -> bytes:
    data = await upload.read((limit_mb << 20) + 1)
    if len(data) > limit_mb << 20:
        raise Invalid(f"„{upload.filename}“ ist größer als {limit_mb} MB.")
    return data


async def _save(request: Request, session, work_id: int | None):
    state = request.app.state
    form = await request.form()
    back = local_target(str(form.get("back") or ""), BACK)
    external = bool(form.get("external"))
    kind = str(form.get("kind") or "")
    invoice_file = form.get("invoice_file") if external else None
    invoice_file = invoice_file if getattr(invoice_file, "filename", "") else None
    files = [item for item in form.getlist("files") if getattr(item, "filename", "")]
    document_ids = _numbers(form.getlist("document_ids"))
    folders = [tuple(value.split(":", 1)) for value in form.getlist("folders") if isinstance(value, str) and ":" in value]
    # das Protokoll liest Formulare mit Dateien nicht mit: die Felder hier benennen
    request.state.audit_details = audit.field_details(
        [(name, value) for name, value in form.multi_items() if isinstance(value, str)]
        + [("datei", item.filename) for item in ([invoice_file] if invoice_file else []) + files])
    booked, scope = False, session.user.scope_of("instandhaltung", write=True)
    written: list = []  # abgelegte Dateien: verschwinden wieder, wenn der Eintrag nicht gespeichert wird
    async with docs.undo_on_error(written), state.engine.begin() as conn:
        existing = await works.get(conn, work_id, scope=scope) if work_id else None
        if work_id and existing is None:
            raise HTTPException(404, "Diesen Eintrag gibt es nicht.")
        try:
            house_id, unit_id = _target(form)
            amount = fmt.parse_decimal(form.get("amount")) if external else None
            invoice_id = fmt.parse_int(form.get("invoice_id")) if external else None
            book = bool(form.get("book")) and external and (existing is None or existing.booking_id is None)
            if book and (amount is None or amount <= 0):
                raise Invalid("Zum Buchen bitte den Rechnungsbetrag angeben.")
            limit = state.settings.upload_max_mb
            # nur die Größe prüfen; gelesen wird jede Datei erst beim Ablegen, nicht alle zugleich in den Speicher
            for item in ([invoice_file] if invoice_file else []) + files:
                if (item.size or 0) > limit << 20:
                    raise Invalid(f"„{item.filename}“ ist größer als {limit} MB.")
            # alles oder nichts: scheitert ein Teil, bleibt auch der Eintrag, wie er war
            async with conn.begin_nested():
                saved = await works.save(
                    conn, work_id, scope=scope, house_id=house_id, unit_id=unit_id,
                    done_on=fmt.parse_date(form.get("done_on")),
                    kind=kind, title=str(form.get("title") or ""), note=str(form.get("note") or ""),
                    external=external, party=str(form.get("party") or ""),
                    hours=None if external else works.parse_hours(form.get("hours")),
                    rate=None if external else fmt.parse_decimal(form.get("rate")), amount=amount,
                    invoice_id=invoice_id, document_ids=document_ids, folders=folders, user_id=session.user.id)
                row = await works.get(conn, saved, scope=scope)
                ledger_scope = session.user.scope_of("buchungen", write=True)
                if book:  # eine Buchung anlegen: Modul Buchungen mit „bearbeiten“ an diesem Haus, sonst 404
                    ledger_scope.check(row.house_id)
                # ab hier scheitert nichts mehr an der Eingabe: Dateien in die Ablage, zum Haus des Eintrags
                invoice_data = await _read(invoice_file, limit) if invoice_file else b""
                if invoice_data:
                    await works.set_invoice(conn, saved, await docs.store(
                        conn, state.settings.upload_dir, scope=scope, name=invoice_file.filename, data=invoice_data,
                        house_id=row.house_id, unit_id=row.unit_id, category="rechnung", user_id=session.user.id,
                        written=written), scope=scope, linked=True)
                del invoice_data
                uploaded = []
                for item in files:
                    data = await _read(item, limit)
                    if data:
                        uploaded.append(await docs.store(
                            conn, state.settings.upload_dir, scope=scope, name=item.filename, data=data,
                            house_id=row.house_id, unit_id=row.unit_id, category=None, user_id=session.user.id,
                            written=written))
                    del data
                if uploaded:
                    await works.add_documents(conn, saved, uploaded, scope=scope, linked=True)
                if book:
                    await works.book(conn, saved, session.user.id, scope=ledger_scope)
                    booked = True
        except (Invalid, ValueError) as exc:
            docs.discard(written)  # der Eintrag ist zurückgenommen: seine Dateien auch
            message = str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen (Betrag oder Datum nicht lesbar)."
            roots = {root["key"]: root["name"] for root in await docs.roots(conn, scope=scope.documents)}
            # Namen nur von Dokumenten, die der Benutzer wählen durfte: was schon an der Arbeit hängt (zeigt der
            # Eintrag), sonst nur mit dem Modul Dokumente. Eine geratene Nummer nennt ihren Namen nicht.
            attached: set[int] = set()
            if existing is not None:
                linked, _ = await works.attachments(conn, [existing.id], scope=scope)
                attached = {row.id for row in linked.get(existing.id, [])} | {existing.invoice_id}

            async def named(numbers: list[int]) -> list:
                rows = [*await works.documents_by_id(conn, [n for n in numbers if n in attached], scope=scope),
                        *await works.documents_by_id(conn, [n for n in numbers if n not in attached],
                                                     scope=scope.documents)]
                return sorted(rows, key=lambda row: (row.name.lower(), row.id))

            invoice = await named(_numbers([str(form.get("invoice_id") or "")]))
            return await _form(
                request, session, conn, work=existing,
                values={name: value for name, value in form.items() if isinstance(value, str)},
                invoice={"id": invoice[0].id, "name": invoice[0].name} if invoice else None,
                documents=await named(document_ids),
                folders=[works.folder_entry(root, folder, roots.get(root) if len(roots) > 1 else None)
                         for root, folder in folders], back=back, error=message)
    if kind not in works.BUILDING and urlsplit(back).path == BACK:
        back = ALL  # die Instandhaltungsübersicht zeigt diese Art nicht
    return redirect(back, ok="Die Arbeit ist gespeichert und als Ausgabe gebucht." if booked else
                    "Die Arbeit ist gespeichert.")


@router.post("/instandhaltung", dependencies=[Depends(csrf_protect)])
async def work_create(request: Request, session: Manager):
    return await _save(request, session, None)


@router.post("/instandhaltung/{work_id}", dependencies=[Depends(csrf_protect)])
async def work_update(request: Request, session: Manager, work_id: int):
    return await _save(request, session, work_id)


@router.post("/instandhaltung/{work_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def work_delete(request: Request, session: Manager, work_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        row = await works.get(conn, work_id, scope=session.user.scope_of("instandhaltung", write=True))
        await works.delete(conn, work_id)
    request.state.audit_details = audit.field_details(
        [("eintrag", f"{fmt.day(row.done_on)} {row.title}"), ("haus", row.house_name)]) if row else ""
    back = local_target(str(form.get("back") or ""), BACK)
    if urlsplit(back).path == f"/instandhaltung/{work_id}":  # die Seite des Eintrags gibt es nicht mehr
        back = BACK if row is None or row.kind in works.BUILDING else ALL
    return redirect(back, ok="Der Eintrag ist gelöscht.")
