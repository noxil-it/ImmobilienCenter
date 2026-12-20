"""Buchungen: Einnahmen und Ausgaben erfassen, Mieten eines Monats buchen, Liste und Export."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import docs, estate, fmt, ledger
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, csv_response, local_target, redirect, render

router = APIRouter(include_in_schema=False)
PAGE = 100
FILTER_GROUPS = (("einnahmen", "Einnahmen"), ("ausgaben", "Ausgaben"))


def _filters(haus, wohnung, art, jahr, q) -> dict:
    return {"haus": haus, "wohnung": wohnung, "art": art, "jahr": jahr, "q": q.strip()}


@router.get("/buchungen")
async def bookings(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None, art: str = "",
                   jahr: OptInt = None, q: str = "", seite: int = 1):
    today = date.today()
    page = max(1, seite)
    async with request.app.state.engine.connect() as conn:
        rows, count, total = await ledger.listing(conn, house_id=haus, unit_id=wohnung, category=art, year=jahr,
                                                  query=q, limit=PAGE, offset=(page - 1) * PAGE)
        houses = await estate.houses(conn, today)
        years = await ledger.years(conn)
        month = fmt.month_start(today)
        due = len(await ledger.rents_due(conn, month))
    return await render(request, "bookings.html", {
        "rows": rows, "count": count, "total": total, "houses": houses, "years": years, "page": page,
        "pages": max(1, -(-count // PAGE)), "filters": _filters(haus, wohnung, art, jahr, q),
        "groups": FILTER_GROUPS, "month": month, "due": due}, session=session, active="bookings")


@router.get("/buchungen/export")
async def bookings_export(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None,
                          art: str = "", jahr: OptInt = None, q: str = ""):
    async with request.app.state.engine.connect() as conn:
        rows, _, _ = await ledger.listing(conn, house_id=haus, unit_id=wohnung, category=art, year=jahr, query=q,
                                          limit=50000)
    return csv_response(
        "Buchungen.csv",
        ["Datum", "Haus", "Wohnung", "Art", "Bezeichnung", "Empfänger/Zahler", "Betrag", "Kaltmiete", "Nebenkosten",
         "Heizung", "Mietmonat", "Kostenart", "Beleg"],
        [[fmt.day(row.booked_on), row.house_name, row.unit_label, ledger.CATEGORIES[row.category][0], row.label,
          row.party, fmt.number(row.amount, 2), *(fmt.number(part, 2) if part is not None else "" for part in
                                                  (row.rent_cold, row.rent_nk, row.rent_heat)),
          f"{row.rent_month:%m.%Y}" if row.rent_month else "", row.cost_type, row.document_name] for row in rows])


async def _form_context(conn, today: date) -> dict:
    units = await estate.units(conn, today)
    houses = await estate.houses(conn, today)
    cost_types = (await conn.execute(text(
        "SELECT id, name FROM cost_types WHERE active AND allocable ORDER BY sort, name"))).all()
    return {"houses": houses, "units_by_house": {house.id: [unit for unit in units if unit.house_id == house.id]
                                                 for house in houses}, "cost_types": cost_types}


def _target(form) -> tuple[int | None, int | None]:
    """„Objekt“ des Formulars: h:<Haus> oder u:<Wohnung>."""
    kind, _, number = str(form.get("target") or "").partition(":")
    value = fmt.parse_int(number)
    return (value, None) if kind == "h" else ((None, value) if kind == "u" else (None, None))


@router.get("/buchungen/neu")
async def booking_new(request: Request, session: Manager, haus: OptInt = None, wohnung: OptInt = None, art: str = "",
                      beleg: OptInt = None, zurueck: str = ""):
    today = date.today()
    values: dict = {"booked_on": today.isoformat(), "category": art if art in ledger.CATEGORIES else "instandhaltung",
                    "target": f"u:{wohnung}" if wohnung else (f"h:{haus}" if haus else "")}
    async with request.app.state.engine.connect() as conn:
        context = await _form_context(conn, today)
        document = await docs.get(conn, beleg) if beleg else None
    if document is not None:
        values.update({"document_id": document.id, "label": document.name.rsplit(".", 1)[0],
                       "booked_on": (document.doc_date or today).isoformat(),
                       "target": f"u:{document.unit_id}" if document.unit_id else
                       (f"h:{document.house_id}" if document.house_id else values["target"])})
    return await render(request, "booking_form.html", {**context, "booking": None, "f": values, "document": document,
                                                       "back": local_target(zurueck, "/buchungen")},
                        session=session, active="bookings")


@router.get("/buchungen/mieten")
async def rents(request: Request, session: Reader, monat: str = ""):
    today = date.today()
    try:
        month = date(int(monat[:4]), int(monat[5:7]), 1)
    except ValueError:
        month = fmt.month_start(today)
    async with request.app.state.engine.connect() as conn:
        due = await ledger.rents_due(conn, month)
        booked = (await conn.execute(text(
            "SELECT b.id, b.booked_on, b.amount, b.party, u.label AS unit_label, h.name AS house_name FROM bookings b "
            "JOIN houses h ON h.id = b.house_id LEFT JOIN units u ON u.id = b.unit_id "
            "WHERE b.category = 'miete' AND b.rent_month = :m ORDER BY h.name, u.sort, u.label"), {"m": month})).all()
    return await render(request, "rents.html", {
        "month": month, "due": due, "booked": booked, "previous": fmt.add_months(month, -1),
        "following": fmt.add_months(month, 1),
        "total": sum((item["cold"] + item["nk"] + item["heat"] for item in due), ledger.ZERO)},
        session=session, active="bookings")


@router.post("/buchungen/mieten", dependencies=[Depends(csrf_protect)])
async def rents_book(request: Request, session: Manager):
    form = await request.form()
    month = fmt.parse_date(form.get("month"))
    if month is None:
        return redirect("/buchungen/mieten", error="Der Monat ist nicht lesbar.")
    only = {int(value) for value in form.getlist("lease") if str(value).isdigit()}
    async with request.app.state.engine.begin() as conn:
        if only:
            count = 0
            for item in await ledger.rents_due(conn, month):
                if item["lease_id"] in only:
                    await ledger.save(conn, None, booked_on=item["on"], house_id=item["house_id"],
                                      unit_id=item["unit_id"], category="miete", amount=None,
                                      label=f"Miete {fmt.MONTHS[month.month - 1]}", party=item["tenant"],
                                      user_id=session.user.id, rent_cold=item["cold"], rent_nk=item["nk"],
                                      rent_heat=item["heat"], rent_month=month)
                    count += 1
        else:
            count = await ledger.book_rents(conn, month, session.user.id)
    word = "Miete" if count == 1 else "Mieten"
    return redirect(f"/buchungen/mieten?monat={month:%Y-%m}", ok=f"{count} {word} für {fmt.month_name(month)} gebucht.")


def _booking_form(row) -> dict:
    return {"booked_on": row.booked_on.isoformat(), "category": row.category,
            "target": f"u:{row.unit_id}" if row.unit_id else f"h:{row.house_id}",
            "amount": fmt.number(abs(row.amount), 2), "label": row.label, "party": row.party,
            "cost_type_id": row.cost_type_id or "", "document_id": row.document_id or "",
            "rent_cold": fmt.number(row.rent_cold, 2) if row.rent_cold is not None else "",
            "rent_nk": fmt.number(row.rent_nk, 2) if row.rent_nk is not None else "",
            "rent_heat": fmt.number(row.rent_heat, 2) if row.rent_heat is not None else "",
            "rent_month": f"{row.rent_month:%m.%Y}" if row.rent_month else ""}


@router.get("/buchungen/{booking_id}/bearbeiten")
async def booking_edit(request: Request, session: Manager, booking_id: int, zurueck: str = ""):
    async with request.app.state.engine.connect() as conn:
        row = await ledger.booking(conn, booking_id)
        if row is None:
            raise HTTPException(404, "Diese Buchung gibt es nicht.")
        context = await _form_context(conn, date.today())
        document = await docs.get(conn, row.document_id) if row.document_id else None
    return await render(request, "booking_form.html", {**context, "booking": row, "f": _booking_form(row),
                                                       "document": document,
                                                       "back": local_target(zurueck, "/buchungen")},
                        session=session, active="bookings")


def _rent_month(raw) -> date | None:
    """„03.2026“, „3/2026“ oder „2026-03“ -> Monatserster."""
    value = str(raw or "").strip()
    if not value:
        return None
    for sep in (".", "/", "-"):
        if sep in value:
            first, second = value.split(sep, 1)
            month, year = (second, first) if len(first) == 4 else (first, second)
            return date(int(year), int(month), 1)
    raise ValueError(value)


async def _booking_save(request: Request, session, booking_id: int | None):
    form = await request.form()
    back = local_target(str(form.get("back") or ""), "/buchungen")
    house_id, unit_id = _target(form)
    category = str(form.get("category") or "")
    async with request.app.state.engine.begin() as conn:
        existing = await ledger.booking(conn, booking_id) if booking_id else None
        if booking_id and existing is None:
            raise HTTPException(404, "Diese Buchung gibt es nicht.")
        try:
            parts = {name: fmt.parse_decimal(form.get(name)) for name in ("rent_cold", "rent_nk", "rent_heat")}
            await ledger.save(
                conn, booking_id, booked_on=fmt.parse_date(form.get("booked_on")), house_id=house_id, unit_id=unit_id,
                category=category, amount=fmt.parse_decimal(form.get("amount")), label=str(form.get("label") or "")[:200],
                party=str(form.get("party") or "")[:200], cost_type_id=fmt.parse_int(form.get("cost_type_id")),
                document_id=None if form.get("document_remove") else fmt.parse_int(form.get("document_id")),
                user_id=session.user.id, rent_month=_rent_month(form.get("rent_month")) if category == "miete" else None,
                **(parts if category == "miete" else {}))
        except (Invalid, ValueError) as exc:
            message = str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen (Betrag oder Datum nicht lesbar)."
            context = await _form_context(conn, date.today())
            raw_document = str(form.get("document_id") or "")
            document_id = int(raw_document) if raw_document.isdigit() else None
            document = await docs.get(conn, document_id) if document_id else None
            return await render(request, "booking_form.html", {**context, "booking": existing, "f": dict(form),
                                                               "document": document, "back": back, "error": message},
                                session=session, active="bookings", status_code=422)
    return redirect(back, ok="Die Buchung ist gespeichert.")


@router.post("/buchungen/neu", dependencies=[Depends(csrf_protect)])
async def booking_create(request: Request, session: Manager):
    return await _booking_save(request, session, None)


@router.post("/buchungen/{booking_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def booking_update(request: Request, session: Manager, booking_id: int):
    return await _booking_save(request, session, booking_id)


@router.post("/buchungen/{booking_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def booking_delete(request: Request, session: Manager, booking_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        await ledger.delete(conn, booking_id)
    return redirect(local_target(str(form.get("back") or ""), "/buchungen"), ok="Die Buchung ist gelöscht.")
