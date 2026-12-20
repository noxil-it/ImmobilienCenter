"""Buchungen: Einnahmen und Ausgaben erfassen, Mieten eines Monats buchen, Liste und Export."""

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import access, claims, docs, estate, fmt, ledger, rents
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, csv_response, local_target, page_window, redirect, render

router = APIRouter(include_in_schema=False)
SPLIT_ROWS = 4  # weitere Teile eines Belegs im Formular
PAGE = 100
FILTER_GROUPS = (("einnahmen", "Einnahmen"), ("ausgaben", "Ausgaben"))


def _filters(haus, wohnung, art, jahr, q) -> dict:
    return {"haus": haus, "wohnung": wohnung, "art": art, "jahr": jahr, "q": q.strip()}


@router.get("/buchungen")
async def bookings(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None, art: str = "",
                   jahr: OptInt = None, q: str = "", seite: int = 1, druck: str = ""):
    today = date.today()
    page, size, offset = page_window(seite, PAGE, druck)
    scope = session.user.scope
    async with request.app.state.engine.connect() as conn:
        rows, count, total = await ledger.listing(conn, scope=scope, house_id=haus, unit_id=wohnung, category=art,
                                                  year=jahr, query=q, limit=size, offset=offset)
        houses = await estate.houses(conn, today, scope=scope)
        years = await ledger.years(conn, scope=scope)
        month = fmt.month_start(today)
        unpaid = await rents.unpaid_count(conn, scope=scope)
        open_claims = (await claims.summary(conn, date.today(), scope=scope)).n
    return await render(request, "bookings.html", {
        "rows": rows, "count": count, "total": total, "houses": houses, "years": years, "page": page,
        "pages": max(1, -(-count // size)), "filters": _filters(haus, wohnung, art, jahr, q),
        "groups": FILTER_GROUPS, "month": month, "unpaid": unpaid, "open_claims": open_claims}, session=session, active="bookings")


@router.get("/buchungen/export")
async def bookings_export(request: Request, session: Reader, haus: OptInt = None, wohnung: OptInt = None,
                          art: str = "", jahr: OptInt = None, q: str = ""):
    async with request.app.state.engine.connect() as conn:
        rows, _, _ = await ledger.listing(conn, scope=session.user.scope, house_id=haus, unit_id=wohnung,
                                          category=art, year=jahr, query=q, limit=50000)
    return csv_response(
        "Buchungen.csv",
        ["Datum", "Haus", "Wohnung", "Art", "Bezeichnung", "Empfänger/Zahler", "Betrag", "Kaltmiete", "Nebenkosten",
         "Heizung", "Mietmonat", "Kostenart", "Abrechnungsjahr", "Beleg", "Gutschrift"],
        [[fmt.day(row.booked_on), row.house_name, row.unit_label, ledger.CATEGORIES[row.category][0], row.label,
          row.party, fmt.number(row.amount, 2), *(fmt.number(part, 2) if part is not None else "" for part in
                                                  (row.rent_cold, row.rent_nk, row.rent_heat)),
          f"{row.rent_month:%m.%Y}" if row.rent_month else "", row.cost_type,
          row.cost_year or (row.booked_on.year if row.category == "betriebskosten" else ""), row.document_name,
          # Vorzeichen gegen die Art: Gutschrift bei einer Ausgabe, Rückzahlung bei einer Einnahme
          "ja" if row.amount and (row.amount > 0) != ledger.CATEGORIES[row.category][1] else ""]
         for row in rows])


async def _form_context(conn, scope: access.Scope, today: date) -> dict:
    units = await estate.units(conn, today, scope=scope)
    houses = await estate.houses(conn, today, scope=scope)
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
        context = await _form_context(conn, session.user.scope, today)
        document = await docs.get(conn, beleg, scope=session.user.scope) if beleg else None
    if document is not None:
        values.update({"document_id": document.id, "label": document.name.rsplit(".", 1)[0],
                       "booked_on": (document.doc_date or today).isoformat(),
                       "target": f"u:{document.unit_id}" if document.unit_id else
                       (f"h:{document.house_id}" if document.house_id else values["target"])})
    return await render(request, "booking_form.html", {**context, "booking": None, "f": values, "document": document,
                                                       "back": local_target(zurueck, "/buchungen")},
                        session=session, active="bookings")


@router.get("/buchungen/mieten")
async def rents_page(request: Request, session: Reader, monat: str = "", vertrag: OptInt = None):
    today = date.today()
    try:
        month = date(int(monat[:4]), int(monat[5:7]), 1)
    except ValueError:
        month = fmt.month_start(today)
    scope, params = session.user.scope, {}
    async with request.app.state.engine.connect() as conn:
        rows = await rents.month(conn, month, today, scope=scope)
        others = [row for row in await rents.unpaid(conn, today, scope=scope) if row.month != month]
        leases = (await conn.execute(text(
            "SELECT l.id, l.tenant, l.start_on, l.end_on, u.label, h.name AS house_name FROM leases l "
            "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id WHERE NOT l.start_unknown "
            f"AND {scope.where('u.house_id', params)} "
            "ORDER BY h.name, u.sort, u.label, l.start_on DESC"), params)).all() if session.user.has("verwalter") else []
    count = {state: sum(1 for row in rows if row.state == state) for state in ("booked", "partial", "unpaid", "due")}
    return await render(request, "rents.html", {
        "month": month, "rows": rows, "others": others, "previous": fmt.add_months(month, -1),
        "following": fmt.add_months(month, 1), "count": count, "leases": leases, "lease_id": vertrag,
        "total": sum((row.amount for row in rows if row.booking_id), ledger.ZERO)},
        session=session, active="bookings")


def _rent_target(form) -> tuple[int, date, str]:
    """Vertrag, Monat und Rücksprung eines Formulars der Mieten."""
    month = fmt.parse_date(form.get("month"))
    lease_id = fmt.parse_int(form.get("lease"))
    if month is None or lease_id is None:
        raise ValueError("lease, month")
    return lease_id, month, local_target(str(form.get("back") or ""), f"/buchungen/mieten?monat={month:%Y-%m}")


async def _rent_mark(request: Request, session, paid: bool):
    form = await request.form()
    try:
        lease_id, month, back = _rent_target(form)
    except ValueError:
        return redirect("/buchungen/mieten", error="Die Angabe ist nicht lesbar.")
    async with request.app.state.engine.begin() as conn:
        await access.require(conn, session.user.scope, "lease", lease_id)
        if paid:
            await rents.mark_paid(conn, lease_id, month)
            return redirect(back, ok=f"Die Miete für {fmt.month_name(month)} ist wieder gebucht.")
        tenant = await rents.mark_unpaid(conn, lease_id, month, session.user.id)
    if tenant is None:
        return redirect(back, error="Für diesen Monat ist bei dem Vertrag keine Miete fällig.")
    return redirect(back, ok=f"Die Miete von {tenant} für {fmt.month_name(month)} gilt als nicht gezahlt.")


@router.post("/buchungen/mieten/nicht-gezahlt", dependencies=[Depends(csrf_protect)])
async def rent_unpaid(request: Request, session: Manager):
    return await _rent_mark(request, session, paid=False)


@router.post("/buchungen/mieten/gezahlt", dependencies=[Depends(csrf_protect)])
async def rent_paid(request: Request, session: Manager):
    return await _rent_mark(request, session, paid=True)


@router.post("/buchungen/mieten/zahlung", dependencies=[Depends(csrf_protect)])
async def rent_pay(request: Request, session: Manager):
    """Teilzahlung, weitere Zahlung oder Verrechnung mit Guthaben oder Kaution (Feld how)."""
    form = await request.form()
    try:
        lease_id, month, back = _rent_target(form)
    except ValueError:
        return redirect("/buchungen/mieten", error="Die Angabe ist nicht lesbar.")
    how = str(form.get("how") or "zahlung")
    try:
        async with request.app.state.engine.begin() as conn:
            await access.require(conn, session.user.scope, "lease", lease_id)
            amount, rest = await rents.pay(conn, lease_id, month, fmt.parse_decimal(form.get("amount")), how,
                                           user_id=session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc) if isinstance(exc, Invalid) else "Der Betrag ist nicht lesbar.")
    done = (f"{fmt.eur2(amount)} gezahlt" if how == "zahlung" else
            f"{fmt.eur2(amount)} mit {'Guthaben' if how == 'guthaben' else 'Kaution'} verrechnet")
    return redirect(back, ok=f"{fmt.month_name(month)}: {done}, offen bleiben {fmt.eur2(rest)}." if rest else
                    f"{fmt.month_name(month)}: {done}, die Miete ist beglichen.")


def _month(raw) -> date | None:
    """Monat eines Zeitraums: „03.2026“, „2026-03“ oder ein Datum."""
    try:
        return fmt.parse_date(raw)
    except ValueError:
        return _rent_month(raw)


@router.post("/buchungen/mieten/zeitraum", dependencies=[Depends(csrf_protect)])
async def rent_range(request: Request, session: Manager):
    """Die Mieten eines Vertrags von Monat bis Monat als nicht gezahlt kennzeichnen; mit „paid“ wieder zurücknehmen."""
    form = await request.form()
    lease_id = fmt.parse_int(form.get("lease")) if str(form.get("lease") or "").isdigit() else None
    back = f"/buchungen/mieten{f'?vertrag={lease_id}' if lease_id else ''}#zeitraum"
    try:
        if lease_id is None:
            raise Invalid("Bitte den Vertrag wählen.")
        first, last = _month(form.get("from")), _month(form.get("to"))
        async with request.app.state.engine.begin() as conn:
            await access.require(conn, session.user.scope, "lease", lease_id)
            if form.get("paid"):
                count = await rents.mark_paid_range(conn, lease_id, first, last)
                if not count:
                    raise Invalid("In diesem Zeitraum ist bei dem Vertrag keine Miete offen.")
                return redirect(back, ok="1 Monat ist wieder gebucht." if count == 1 else
                                f"{count} Monate sind wieder gebucht.")
            count, kept = await rents.mark_unpaid_range(conn, lease_id, first, last, session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc) if isinstance(exc, Invalid) else
                        "Bitte die Monate als MM.JJJJ angeben.")
    rest = "" if not kept else (" 1 von Hand gebuchter Monat bleibt." if kept == 1 else
                                f" {kept} von Hand gebuchte Monate bleiben.")
    if not count:
        return redirect(back, error="In diesem Zeitraum ist bei dem Vertrag keine Miete zu kennzeichnen." + rest)
    return redirect(back, ok=("1 Monat gilt als nicht gezahlt." if count == 1 else
                              f"{count} Monate gelten als nicht gezahlt.") + rest)


def _booking_form(row) -> dict:
    return {"booked_on": row.booked_on.isoformat(), "category": row.category,
            "target": f"u:{row.unit_id}" if row.unit_id else f"h:{row.house_id}",
            "amount": fmt.number(abs(row.amount), 2), "label": row.label, "party": row.party,
            "cost_type_id": row.cost_type_id or "", "document_id": row.document_id or "",
            "cost_year": row.cost_year or "", "document_page": row.document_page or "",
            # Vorzeichen gegen die Art: Gutschrift bei einer Ausgabe, Rückzahlung bei einer Einnahme
            "credit": "1" if row.amount and (row.amount > 0) != ledger.CATEGORIES[row.category][1] else "",
            "rent_cold": fmt.number(row.rent_cold, 2) if row.rent_cold is not None else "",
            "rent_nk": fmt.number(row.rent_nk, 2) if row.rent_nk is not None else "",
            "rent_heat": fmt.number(row.rent_heat, 2) if row.rent_heat is not None else "",
            "rent_month": f"{row.rent_month:%m.%Y}" if row.rent_month else ""}


@router.get("/buchungen/{booking_id}/bearbeiten")
async def booking_edit(request: Request, session: Manager, booking_id: int, zurueck: str = ""):
    scope = session.user.scope
    async with request.app.state.engine.connect() as conn:
        row = await ledger.booking(conn, booking_id, scope=scope)
        if row is None:
            raise HTTPException(404, "Diese Buchung gibt es nicht.")
        context = await _form_context(conn, scope, date.today())
        document = await docs.get(conn, row.document_id, scope=scope) if row.document_id else None
        context.update({"parts": await ledger.parts(conn, row),
                        "more": await ledger.documents(conn, booking_id, scope=scope),
                        "pick": await docs.pick_list(conn, row.house_id, scope=scope, limit=150)})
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
    scope = session.user.scope
    async with request.app.state.engine.begin() as conn:
        existing = await ledger.booking(conn, booking_id, scope=scope) if booking_id else None
        if booking_id and existing is None:
            raise HTTPException(404, "Diese Buchung gibt es nicht.")
        try:
            parts = {name: fmt.parse_decimal(form.get(name)) for name in ("rent_cold", "rent_nk", "rent_heat")}
            common = {"scope": scope, "booked_on": fmt.parse_date(form.get("booked_on")), "house_id": house_id,
                      "unit_id": unit_id,
                      "party": str(form.get("party") or "")[:200], "user_id": session.user.id,
                      "document_id": None if form.get("document_remove") else fmt.parse_int(form.get("document_id")),
                      "cost_year": fmt.parse_int(form.get("cost_year"))}
            # alles oder nichts: scheitert ein Teil, bleibt auch die erste Buchung weg
            async with conn.begin_nested():
                saved = await ledger.save(
                    conn, booking_id, scope=scope, booked_on=fmt.parse_date(form.get("booked_on")), house_id=house_id,
                    unit_id=unit_id,
                    category=category, amount=fmt.parse_decimal(form.get("amount")),
                    label=str(form.get("label") or "")[:200],
                    party=str(form.get("party") or "")[:200], cost_type_id=fmt.parse_int(form.get("cost_type_id")),
                    document_id=None if form.get("document_remove") else fmt.parse_int(form.get("document_id")),
                    user_id=session.user.id,
                    rent_month=_rent_month(form.get("rent_month")) if category == "miete" else None,
                    credit=bool(form.get("credit")), cost_year=fmt.parse_int(form.get("cost_year")),
                    document_page=fmt.parse_int(form.get("document_page")), **(parts if category == "miete" else {}))
                # weitere Teile desselben Belegs: je Zeile eine eigene Buchung, an die erste gebunden
                head = (existing.split_of if existing else None) or saved
                added = 0
                for index in range(1, SPLIT_ROWS + 1):
                    amount = fmt.parse_decimal(form.get(f"part_amount_{index}"))
                    if amount is None or category == "miete":
                        continue
                    kind = str(form.get(f"part_category_{index}") or "")
                    if kind == "miete":
                        raise Invalid("Eine Miete lässt sich nicht als Teil eines Belegs buchen.")
                    await ledger.save(
                        conn, None, **common, category=kind, amount=amount,
                        label=str(form.get(f"part_label_{index}") or form.get("label") or "")[:200],
                        cost_type_id=fmt.parse_int(form.get(f"part_cost_type_{index}")),
                        document_page=fmt.parse_int(form.get(f"part_page_{index}")), split_of=head)
                    added += 1
        except (Invalid, ValueError) as exc:
            message = str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen (Betrag oder Datum nicht lesbar)."
            context = await _form_context(conn, scope, date.today())
            raw_document = str(form.get("document_id") or "")
            document_id = int(raw_document) if raw_document.isdigit() else None
            document = await docs.get(conn, document_id, scope=scope) if document_id else None
            if existing is not None:
                context.update({"parts": await ledger.parts(conn, existing),
                                "more": await ledger.documents(conn, existing.id, scope=scope),
                                "pick": await docs.pick_list(conn, existing.house_id, scope=scope, limit=150)})
            return await render(request, "booking_form.html", {**context, "booking": existing, "f": dict(form),
                                                               "document": document, "back": back, "error": message},
                                session=session, active="bookings", status_code=422)
    return redirect(back, ok="Die Buchung ist gespeichert." if not added else
                    f"Der Beleg ist auf {added + 1} Buchungen aufgeteilt.")


@router.post("/buchungen/neu", dependencies=[Depends(csrf_protect)])
async def booking_create(request: Request, session: Manager):
    return await _booking_save(request, session, None)


@router.post("/buchungen/{booking_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def booking_update(request: Request, session: Manager, booking_id: int):
    return await _booking_save(request, session, booking_id)


@router.post("/buchungen/{booking_id}/belege", dependencies=[Depends(csrf_protect)])
async def booking_document(request: Request, session: Manager, booking_id: int):
    """Einen weiteren Beleg anhängen; mit „loeschen“ wieder lösen."""
    form = await request.form()
    back = f"/buchungen/{booking_id}/bearbeiten{_query_back(form)}"
    try:
        async with request.app.state.engine.begin() as conn:
            if form.get("loeschen"):
                await access.require_document(conn, session.user.scope, fmt.parse_int(form.get("loeschen")))
                await ledger.remove_document(conn, booking_id, fmt.parse_int(form.get("loeschen")))
            else:
                document_id = fmt.parse_int(form.get("document_id"))
                if document_id is None:
                    raise Invalid("Bitte einen Beleg wählen.")
                await access.require_document(conn, session.user.scope, document_id)
                await ledger.add_document(conn, booking_id, document_id, fmt.parse_int(form.get("page")))
    except (Invalid, ValueError) as exc:
        return redirect(back, error=str(exc) if isinstance(exc, Invalid) else "Die Seite ist keine Zahl.")
    return redirect(back, ok="Gespeichert.")


def _query_back(form) -> str:
    target = local_target(str(form.get("back") or ""), "")
    return f"?zurueck={quote(target, safe='/')}" if target else ""


@router.post("/buchungen/{booking_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def booking_delete(request: Request, session: Manager, booking_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        await ledger.delete(conn, booking_id, session.user.id)
    return redirect(local_target(str(form.get("back") or ""), "/buchungen"), ok="Die Buchung ist gelöscht.")
