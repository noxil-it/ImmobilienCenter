"""Offene Posten: Mietrückstände mit Mahnstufe und Forderungen gegen Mieter und frühere Mieter.

Modul buchungen. Den Namen des Mieters an einem Rückstand und die Auswahl eines Mietverhältnisses für eine Forderung
gibt es nur mit dem Modul objekt am Haus; sonst stehen Haus und Wohnung da, den Schuldner trägt der Benutzer ein."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import access, claims, estate, fmt
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, csv_response, redirect, render

router = APIRouter(include_in_schema=False)
BACK = "/buchungen/offen"


async def _context(conn, user, today: date, edit: int | None) -> dict:
    scope, write, estate_scope = user.scope_of("buchungen"), user.scope_of("buchungen", write=True), user.scope_of("objekt")
    houses, units = await estate.choices(conn, today, scope=write, tenants=estate_scope)
    params: dict = {}
    leases = (await conn.execute(text(
        "SELECT l.id, l.tenant, l.start_on, l.end_on, l.start_unknown, u.label, h.name AS house_name FROM leases l "
        f"JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id WHERE {write.where('u.house_id', params)} "
        f"AND {estate_scope.where('u.house_id', params)} "
        "ORDER BY h.name, u.sort, u.label, l.start_on DESC, l.id"), params)).all()
    arrears = await claims.rent_arrears(conn, today, scope=scope, tenants=estate_scope)
    return {"houses": houses, "leases": leases, "arrears": arrears,
            "arrears_total": sum((item["row"].rest for item in arrears), claims.ZERO),
            "units_by_house": estate.by_house(houses, units),
            "open": await claims.listing(conn, scope=scope, tenants=estate_scope),
            "closed": await claims.listing(conn, scope=scope, closed=True, limit=50, tenants=estate_scope),
            "summary": await claims.summary(conn, today, scope=scope), "kinds": claims.KINDS, "levels": claims.LEVELS,
            "edit": await claims.get(conn, edit, scope=scope, tenants=estate_scope) if edit else None}


@router.get("/buchungen/offen")
async def claims_page(request: Request, session: Reader, forderung: OptInt = None):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        context = await _context(conn, session.user, today, forderung)
    return await render(request, "claims.html", context, session=session, active="bookings")


@router.get("/buchungen/offen/export")
async def claims_export(request: Request, session: Reader):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        rows = await claims.listing(conn, scope=session.user.scope_of("buchungen"), limit=5000,
                                    tenants=session.user.scope_of("objekt"))
        arrears = await claims.rent_arrears(conn, today, scope=session.user.scope_of("buchungen"),
                                            tenants=session.user.scope_of("objekt"))
    lines = [[item["row"].house_name, item["row"].unit_label, item["row"].tenant, "Miete",
              fmt.month_name(item["row"].month), fmt.number(item["row"].total, 2), fmt.number(item["row"].paid, 2),
              fmt.number(item["row"].rest, 2), "", claims.LEVELS[item["level"]], "", item["note"]] for item in arrears]
    lines += [[row.house_name, row.unit_label or "", row.debtor, claims.KINDS[row.kind], row.label,
               fmt.number(row.amount, 2), fmt.number(row.paid, 2), fmt.number(row.rest, 2),
               fmt.day(row.due_on) if row.due_on else "", claims.LEVELS[row.level], row.reference, row.note]
              for row in rows]
    return csv_response(f"Offene Posten {today:%Y-%m-%d}.csv",
                        ["Haus", "Wohnung", "Schuldner", "Art", "Bezeichnung", "Betrag", "Gezahlt", "Offen", "Fällig",
                         "Stufe", "Aktenzeichen", "Notiz"], lines)


@router.post("/buchungen/offen", dependencies=[Depends(csrf_protect)])
async def claim_save(request: Request, session: Manager):
    """Forderung anlegen oder ändern (Feld id)."""
    form = await request.form()
    kind, _, number = str(form.get("target") or "").partition(":")
    try:
        claim_id = fmt.parse_int(form.get("id"))
        target = fmt.parse_int(number)
        scope, lease_id = session.user.scope_of("buchungen", write=True), fmt.parse_int(form.get("lease_id"))
        async with request.app.state.engine.begin() as conn:
            existing = await claims.get(conn, claim_id, scope=scope) if claim_id else None
            if claim_id and existing is None:
                raise HTTPException(404, "Diese Forderung gibt es nicht.")
            # ein Mietverhältnis wählen: Modul Objekt. Eines, das der Benutzer nicht sieht (und das sein Formular
            # deshalb nicht mitschickt), bleibt an der Forderung; den Schuldner liefert es ihm dann nicht
            estate_scope = session.user.scope_of("objekt")
            if lease_id is not None and (existing is None or lease_id != existing.lease_id):
                await access.require(conn, estate_scope, "lease", lease_id)
            kept = existing.lease_id if existing is not None else None
            # auch wenn das Formular dieselbe Nummer nennt: Der Name des Mieters füllt den Schuldner dann nicht auf
            debtor = str(form.get("debtor") or "")
            if kept is not None and lease_id in (None, kept) and not await access.visible(conn, estate_scope, "lease", kept):
                lease_id = kept
                # den Schuldner hat sein Formular nicht bekommen (claims._shown): Ohne Eingabe bleibt er, wie er ist
                debtor = debtor.strip() or existing.debtor
            await claims.save(
                conn, claim_id, scope=scope, house_id=target if kind == "h" else None,
                unit_id=target if kind == "u" else None, lease_id=lease_id, debtor=debtor,
                kind=str(form.get("kind") or ""), label=str(form.get("label") or ""),
                amount=fmt.parse_decimal(form.get("amount")), due_on=fmt.parse_date(form.get("due_on")),
                level=fmt.parse_int(form.get("level"), default=0), reference=str(form.get("reference") or ""),
                note=str(form.get("note") or ""), user_id=session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect(f"{BACK}#neu", error=str(exc) if isinstance(exc, Invalid) else "Bitte Betrag und Datum prüfen.")
    return redirect(BACK, ok="Die Forderung ist gespeichert.")


@router.post("/buchungen/offen/{claim_id}/zahlung", dependencies=[Depends(csrf_protect)])
async def claim_pay(request: Request, session: Manager, claim_id: int):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            rest = await claims.pay(conn, claim_id, fmt.parse_decimal(form.get("amount")),
                                    fmt.parse_date(form.get("paid_on")),
                                    scope=session.user.scope_of("buchungen", write=True),
                                    book=bool(form.get("book")),
                                    user_id=session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect(BACK, error=str(exc) if isinstance(exc, Invalid) else "Bitte Betrag und Datum prüfen.")
    return redirect(BACK, ok="Die Forderung ist bezahlt." if rest <= 0 else f"Zahlung erfasst, offen bleiben {fmt.eur2(rest)}.")


@router.post("/buchungen/offen/{claim_id}/ausbuchen", dependencies=[Depends(csrf_protect)])
async def claim_write_off(request: Request, session: Manager, claim_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        await claims.write_off(conn, claim_id, undo=bool(form.get("zurueck")))
    return redirect(BACK, ok="Die Forderung ist wieder offen." if form.get("zurueck") else "Die Forderung ist ausgebucht.")


@router.post("/buchungen/offen/{claim_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def claim_delete(request: Request, session: Manager, claim_id: int):
    async with request.app.state.engine.begin() as conn:
        await claims.delete(conn, claim_id)
    return redirect(BACK, ok="Die Forderung ist gelöscht.")


@router.post("/buchungen/offen/miete", dependencies=[Depends(csrf_protect)])
async def rent_level(request: Request, session: Manager):
    """Mahnstufe und Notiz einer nicht gezahlten Miete."""
    form = await request.form()
    try:
        month = fmt.parse_date(form.get("month"))
        lease_id = fmt.parse_int(form.get("lease"))
        if month is None or lease_id is None:
            raise Invalid("Die Angabe ist nicht lesbar.")
        async with request.app.state.engine.begin() as conn:
            await access.require(conn, session.user.scope_of("buchungen", write=True), "lease", lease_id)
            await claims.set_rent_level(conn, lease_id, month, fmt.parse_int(form.get("level"), default=0),
                                        str(form.get("note") or ""))
    except (Invalid, ValueError) as exc:
        return redirect(BACK, error=str(exc) if isinstance(exc, Invalid) else "Die Angabe ist nicht lesbar.")
    return redirect(BACK, ok="Gespeichert.")
