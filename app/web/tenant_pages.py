"""Mieter-Bereich (/mein): Wohnung, Nebenkostenabrechnungen, Zähler, Nachrichten und Mitteilungen eines Mieters.

Jede Route hängt an `Tenant` (need_tenant in common.py): das Konto eines Mieters mit seinem Mietverhältnis; die
Nummern im Pfad sind dort schon an das Mietverhältnis gebunden. Gezeigt wird nur, was app/portal.py für dieses
Mietverhältnis liefert – keine Dokumente, keine Angaben anderer Mieter, keine Vermerke der Verwaltung."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import fmt, meters, nk, nkpdf, portal, stammdaten
from app.access import Denied
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import LEASE_COOKIE, Tenant, redirect, render

router = APIRouter(include_in_schema=False)
HOME = "/mein"
METERS = "/mein/zaehler"
THREADS = "/mein/nachrichten"


def _statement_rows(found: dict) -> dict:
    """Die Anteile je Kostenart, wie sie im Schreiben stehen: Gesamtkosten, Schlüssel, Bezugsgrößen, Betrag."""
    result = found["result"]

    def row(line: nk.Line) -> dict:
        direct = line.key == "direkt"
        unit = "" if direct else f" ({line.unit or nkpdf._key_unit(line.key, result)})"  # noqa: SLF001
        return {"name": line.name, "total": line.total, "key": nk.KEYS[line.key] + unit, "amount": line.amount,
                "base_total": "–" if direct else nkpdf._base(line.base_total, line.key),  # noqa: SLF001
                "base": "–" if direct else nkpdf._base(line.base, line.key)}  # noqa: SLF001

    share = found["share"]
    return {"costs": [row(line) for line in found["costs"]], "credits": [row(line) for line in found["credits"]],
            "time": nkpdf._time(share, result) if share else ""}  # noqa: SLF001


@router.get("/mein")
async def home(request: Request, tenant: Tenant):
    lease, today = tenant.lease, date.today()
    async with request.app.state.engine.connect() as conn:
        rent = portal.rent_at(await portal.terms(conn, lease.id), today)
        results = await portal.statements(conn, lease.id)
        counters = [*await portal.unit_meters(conn, lease, tenant.user.id, today),
                    *await portal.own_meters(conn, lease.id)]
        context = {
            "lease": lease, "rent": rent, "result": results[0] if results else None, "meters": counters,
            "running": portal.running(lease, today), "threads": await portal.threads(conn, lease.id, limit=4),
            "notices": await portal.notices_for(conn, lease, today, limit=3),
            "claims": await portal.open_claims(conn, lease.id),
            "sender": await stammdaten.sender(conn, lease.house_id, today)}
    return await render(request, "tenant_home.html", context, session=tenant, active="t-home")


@router.post("/mein/wohnung", dependencies=[Depends(csrf_protect)])
async def choose_lease(request: Request, tenant: Tenant):
    """Das Mietverhältnis wählen, wenn der Zugang zu mehreren gehört. Gemerkt wird nur eine Nummer aus seinen."""
    wanted = str((await request.form()).get("lease") or "")
    response = redirect(HOME)
    if any(str(item.id) == wanted for item in tenant.leases):
        response.set_cookie(LEASE_COOKIE, wanted, max_age=365 * 86400, httponly=True, samesite="lax")
    return response


# --- Vertrag und Miete -------------------------------------------------------------------------------------------------

@router.get("/mein/vertrag")
async def lease_page(request: Request, tenant: Tenant):
    lease, today = tenant.lease, date.today()
    async with request.app.state.engine.connect() as conn:
        terms = await portal.terms(conn, lease.id)
        persons = (await conn.execute(text(
            "SELECT name, party FROM tenants WHERE lease_id = :l ORDER BY sort, id"), {"l": lease.id})).all()
        context = {"lease": lease, "terms": list(reversed(terms)), "rent": portal.rent_at(terms, today),
                   "persons": persons, "claims": await portal.open_claims(conn, lease.id),
                   "running": portal.running(lease, today),
                   "sender": await stammdaten.sender(conn, lease.house_id, today)}
    return await render(request, "tenant_lease.html", context, session=tenant, active="t-lease")


# --- Nebenkostenabrechnungen -------------------------------------------------------------------------------------------

@router.get("/mein/abrechnungen")
async def statements(request: Request, tenant: Tenant):
    async with request.app.state.engine.connect() as conn:
        rows = await portal.statements(conn, tenant.lease.id)
        rent = portal.rent_at(await portal.terms(conn, tenant.lease.id), date.today())
    return await render(request, "tenant_statements.html", {"rows": rows, "rent": rent, "lease": tenant.lease},
                        session=tenant, active="t-nk")


@router.get("/mein/abrechnungen/{result_id}")
async def statement(request: Request, tenant: Tenant, result_id: int):
    async with request.app.state.engine.connect() as conn:
        found = await portal.statement(conn, tenant.lease, result_id)
    if found is None:
        raise Denied
    return await render(request, "tenant_statement.html", {**found, **_statement_rows(found), "lease": tenant.lease},
                        session=tenant, active="t-nk")


# --- Zähler -------------------------------------------------------------------------------------------------------------

@router.get("/mein/zaehler")
async def meter_list(request: Request, tenant: Tenant):
    lease, today = tenant.lease, date.today()
    async with request.app.state.engine.connect() as conn:
        context = {"unit_meters": await portal.unit_meters(conn, lease, tenant.user.id, today),
                   "own_meters": await portal.own_meters(conn, lease.id), "meter_kinds": meters.KINDS,
                   "running": portal.running(lease, today), "lease": lease}
    return await render(request, "tenant_meters.html", context, session=tenant, active="t-meters")


@router.post("/mein/zaehler/eigene", dependencies=[Depends(csrf_protect)])
async def own_meter_create(request: Request, tenant: Tenant):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            own_id = await portal.save_own_meter(
                conn, tenant.lease.id, None, kind=str(form.get("kind") or ""), label=str(form.get("label") or ""),
                number=str(form.get("number") or ""), unit=str(form.get("unit") or ""))
    except Invalid as exc:
        return redirect(METERS, error=str(exc))
    return redirect(f"{METERS}/eigene/{own_id}", ok="Der Zähler ist angelegt.")


@router.get("/mein/zaehler/eigene/{own_id}")
async def own_meter_page(request: Request, tenant: Tenant, own_id: int):
    async with request.app.state.engine.connect() as conn:
        found = await portal.own_meters(conn, tenant.lease.id, own_id)
    if not found:
        raise Denied
    return await render(request, "tenant_meter.html", {"meter": found[0], "meter_kinds": meters.KINDS,
                                                       "undo_days": portal.UNDO_DAYS, "back_days": portal.BACK_DAYS},
                        session=tenant, active="t-meters")


@router.post("/mein/zaehler/eigene/{own_id}", dependencies=[Depends(csrf_protect)])
async def own_meter_save(request: Request, tenant: Tenant, own_id: int):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            await portal.save_own_meter(
                conn, tenant.lease.id, own_id, kind=str(form.get("kind") or ""), label=str(form.get("label") or ""),
                number=str(form.get("number") or ""), unit=str(form.get("unit") or ""))
    except Invalid as exc:
        return redirect(f"{METERS}/eigene/{own_id}", error=str(exc))
    return redirect(f"{METERS}/eigene/{own_id}", ok="Der Zähler ist gespeichert.")


@router.post("/mein/zaehler/eigene/{own_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def own_meter_delete(request: Request, tenant: Tenant, own_id: int):
    async with request.app.state.engine.begin() as conn:
        await portal.delete_own_meter(conn, tenant.lease.id, own_id)
    return redirect(METERS, ok="Der Zähler ist gelöscht.")


@router.post("/mein/zaehler/eigene/{own_id}/ablesung", dependencies=[Depends(csrf_protect)])
async def own_reading_save(request: Request, tenant: Tenant, own_id: int):
    form = await request.form()
    back = METERS if form.get("zurueck") else f"{METERS}/eigene/{own_id}"
    try:
        async with request.app.state.engine.begin() as conn:
            await portal.add_own_reading(conn, tenant.lease.id, own_id, fmt.parse_date(form.get("read_on")),
                                         fmt.parse_decimal(form.get("value")), str(form.get("note") or ""),
                                         date.today())
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc))
    return redirect(back, ok="Der Stand ist eingetragen.")


@router.post("/mein/zaehler/eigene/{own_id}/ablesung/{reading_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def own_reading_delete(request: Request, tenant: Tenant, own_id: int, reading_id: int):
    async with request.app.state.engine.begin() as conn:
        await portal.delete_own_reading(conn, tenant.lease.id, own_id, reading_id)
    return redirect(f"{METERS}/eigene/{own_id}", ok="Der Stand ist gelöscht.")


@router.get("/mein/zaehler/{meter_id}")
async def meter_page(request: Request, tenant: Tenant, meter_id: int):
    lease, today = tenant.lease, date.today()
    async with request.app.state.engine.connect() as conn:
        found = await portal.unit_meters(conn, lease, tenant.user.id, today, meter_id)
    if not found:
        raise Denied
    return await render(request, "tenant_meter.html", {"meter": found[0], "meter_kinds": meters.KINDS,
                                                       "undo_days": portal.UNDO_DAYS, "back_days": portal.BACK_DAYS},
                        session=tenant, active="t-meters")


@router.post("/mein/zaehler/{meter_id}/ablesung", dependencies=[Depends(csrf_protect)])
async def reading_save(request: Request, tenant: Tenant, meter_id: int):
    form = await request.form()
    back = METERS if form.get("zurueck") else f"{METERS}/{meter_id}"
    try:
        async with request.app.state.engine.begin() as conn:
            await portal.add_reading(conn, tenant.lease, meter_id, fmt.parse_date(form.get("read_on")),
                                     fmt.parse_decimal(form.get("value")), str(form.get("note") or ""),
                                     tenant.user.id, date.today())
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc))
    return redirect(back, ok="Der Zählerstand ist gemeldet.")


@router.post("/mein/zaehler/{meter_id}/ablesung/{reading_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def reading_delete(request: Request, tenant: Tenant, meter_id: int, reading_id: int):
    async with request.app.state.engine.begin() as conn:
        gone = await portal.delete_reading(conn, meter_id, reading_id, tenant.user.id)
    if not gone:
        return redirect(f"{METERS}/{meter_id}", error="Dieser Stand lässt sich nicht mehr zurücknehmen.")
    return redirect(f"{METERS}/{meter_id}", ok="Die Meldung ist zurückgenommen.")


# --- Nachrichten und Mitteilungen ---------------------------------------------------------------------------------------

@router.get("/mein/nachrichten")
async def thread_list(request: Request, tenant: Tenant, thema: str = "", betreff: str = ""):
    async with request.app.state.engine.connect() as conn:
        rows = await portal.threads(conn, tenant.lease.id)
    return await render(request, "tenant_threads.html", {
        "rows": rows, "topics": portal.TOPICS, "topic": thema if thema in portal.TOPICS else "allgemein",
        "subject": betreff[:portal.SUBJECT_MAX], "subject_max": portal.SUBJECT_MAX, "body_max": portal.BODY_MAX},
        session=tenant, active="t-messages")


@router.post("/mein/nachrichten", dependencies=[Depends(csrf_protect)])
async def thread_create(request: Request, tenant: Tenant):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            thread_id = await portal.start_thread(
                conn, tenant.lease.id, subject=str(form.get("subject") or ""), topic=str(form.get("topic") or ""),
                body=str(form.get("body") or ""), user=tenant.user, from_tenant=True)
    except Invalid as exc:
        return redirect(f"{THREADS}#neu", error=str(exc))
    return redirect(f"{THREADS}/{thread_id}", ok="Die Nachricht ist gesendet.")


@router.get("/mein/nachrichten/{thread_id}")
async def thread_page(request: Request, tenant: Tenant, thread_id: int):
    async with request.app.state.engine.begin() as conn:
        found = await portal.thread(conn, thread_id)
        if found is None:
            raise HTTPException(404, "Diese Nachricht gibt es nicht.")
        rows = await portal.messages(conn, thread_id)
        await portal.seen(conn, thread_id, by_tenant=True)
    return await render(request, "thread.html", {
        "thread": found, "rows": rows, "topics": portal.TOPICS, "base": THREADS, "as_tenant": True, "can_reply": True,
        "body_max": portal.BODY_MAX}, session=tenant, active="t-messages")


@router.post("/mein/nachrichten/{thread_id}", dependencies=[Depends(csrf_protect)])
async def thread_reply(request: Request, tenant: Tenant, thread_id: int):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            await portal.reply(conn, thread_id, str(form.get("body") or ""), tenant.user, from_tenant=True)
    except Invalid as exc:
        return redirect(f"{THREADS}/{thread_id}#antwort", error=str(exc))
    return redirect(f"{THREADS}/{thread_id}", ok="Die Nachricht ist gesendet.")


@router.get("/mein/mitteilungen")
async def notice_list(request: Request, tenant: Tenant):
    """Die Mitteilungen der Verwaltung. Was hier zum ersten Mal steht, gilt danach als gelesen."""
    async with request.app.state.engine.begin() as conn:
        rows = await portal.notices_for(conn, tenant.lease, date.today())
        await portal.mark_read(conn, tenant.lease.id, [row.id for row in rows if row.unread])
    return await render(request, "tenant_notices.html", {"rows": rows}, session=tenant, active="t-notices")
