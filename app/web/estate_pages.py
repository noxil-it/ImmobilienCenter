"""Häuser, Wohnungen und Mietverträge.

Modul objekt. Die Seite eines Hauses und einer Wohnung sind zusammengesetzt: Zahlen und Listen aus Buchungen,
Instandhaltung, Dokumenten und Abrechnungen stehen nur mit dem jeweiligen Modul an diesem Haus da."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app import access, docs, estate, fmt, ledger, nk, rents, works
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Admin, Manager, OptInt, PeriodKey, Reader, csv_response, redirect, render

router = APIRouter(include_in_schema=False)
ZERO = Decimal(0)
UNIT_TABS = (("ueberblick", "Überblick"), ("vertrag", "Mietvertrag"), ("zahlungen", "Zahlungen"),
             ("nebenkosten", "Nebenkosten"), ("dokumente", "Dokumente"))
UNIT_TAB_MODULE = {"zahlungen": "buchungen", "nebenkosten": "nebenkosten", "dokumente": "dokumente"}


def _amount(form, name: str) -> Decimal | None:
    try:
        return fmt.parse_decimal(form.get(name))
    except ValueError:
        raise Invalid(f"„{form.get(name)}“ ist kein Betrag.") from None


# --- Häuser ----------------------------------------------------------------------------------------------------------

@router.get("/haeuser")
async def houses(request: Request, session: Reader, zeitraum: PeriodKey):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        money = session.user.scope_of("buchungen")  # Ergebnis je Haus: nur, wo er die Buchungen hat
        rows = await estate.houses(conn, today, scope=session.user.scope_of("objekt"))
        period = ledger.period(zeitraum, today, await ledger.earliest(conn, scope=money))
        per_house = await ledger.by_house(conn, period.start, period.end, scope=money)
    return await render(request, "houses.html", {
        "houses": [(house, per_house.get(house.id, ledger.Totals())) for house in rows], "period": period},
        session=session, active="houses")


def _house_form(row=None) -> dict:
    if row is None:
        return {}
    return {"name": row.name, "street": row.street, "zip": row.zip, "city": row.city,
            "year_built": row.year_built or "", "purchased_on": row.purchased_on.isoformat() if row.purchased_on else "",
            "purchase_price": fmt.number(row.purchase_price, 2) if row.purchase_price is not None else "",
            "notes": row.notes, **_extra_form(row, estate.HOUSE_EXTRA)}


def _extra_form(row, columns: dict) -> dict:
    """Weitere Spalten als Formularwerte."""
    values = {}
    for column, kind in columns.items():
        value = getattr(row, column)
        if kind == "date":
            values[column] = value.isoformat() if value else ""
        elif kind == "decimal":
            values[column] = fmt.number(value, 2) if value is not None else ""
        else:
            values[column] = value
    return values


def _extra_values(form, columns: dict) -> dict:
    """Weitere Spalten aus dem Formular; ValueError oder Invalid bei unlesbarer Zahl oder unlesbarem Datum."""
    values = {}
    for column, kind in columns.items():
        if kind == "date":
            values[column] = fmt.parse_date(form.get(column))
        elif kind == "decimal":
            values[column] = _amount(form, column)
        else:
            values[column] = str(form.get(column) or "")
    return values


@router.get("/haeuser/neu")
async def house_new(request: Request, session: Manager):
    access.unlimited(session.user.scope)  # ein neues Haus legt an, wer alle Häuser hat
    return await render(request, "house_form.html", {"house": None, "f": {}}, session=session, active="houses")


@router.get("/haeuser/{house_id}/bearbeiten")
async def house_edit(request: Request, session: Manager, house_id: int):
    async with request.app.state.engine.connect() as conn:
        row = await estate.house(conn, house_id)
    if row is None:
        raise HTTPException(404, "Dieses Haus gibt es nicht.")
    return await render(request, "house_form.html", {"house": row, "f": _house_form(row)}, session=session,
                        active="houses")


async def _house_save(request: Request, session, house_id: int | None):
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            row = await estate.house(conn, house_id) if house_id else None
            if house_id and row is None:
                raise HTTPException(404, "Dieses Haus gibt es nicht.")
            saved = await estate.save_house(
                conn, house_id, name=str(form.get("name") or ""), street=str(form.get("street") or ""),
                zip_code=str(form.get("zip") or ""), city=str(form.get("city") or ""),
                year_built=fmt.parse_int(form.get("year_built")), purchased_on=fmt.parse_date(form.get("purchased_on")),
                purchase_price=_amount(form, "purchase_price"), notes=str(form.get("notes") or ""),
                extra=_extra_values(form, estate.HOUSE_EXTRA))
    except (Invalid, ValueError) as exc:
        message = str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen (Zahl oder Datum nicht lesbar)."
        return await render(request, "house_form.html", {"house": row if house_id else None, "f": dict(form),
                                                         "error": message}, session=session, active="houses",
                            status_code=422)
    return redirect(f"/haeuser/{saved}", ok="Das Haus ist gespeichert.")


@router.post("/haeuser/neu", dependencies=[Depends(csrf_protect)])
async def house_create(request: Request, session: Manager):
    access.unlimited(session.user.scope)
    return await _house_save(request, session, None)


@router.post("/haeuser/{house_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def house_update(request: Request, session: Manager, house_id: int):
    return await _house_save(request, session, house_id)


@router.post("/haeuser/{house_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def house_delete(request: Request, session: Admin, house_id: int):
    """Löscht das Haus mit Wohnungen, Verträgen, Buchungen und Abrechnungen. Dokumente bleiben, ohne Zuordnung."""
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("DELETE FROM houses WHERE id = :id"), {"id": house_id})
    return redirect("/haeuser", ok="Das Haus ist gelöscht.")


@router.get("/haeuser/{house_id}")
async def house_page(request: Request, session: Reader, house_id: int, zeitraum: PeriodKey,
                     eigentuemer: OptInt = None):
    today, user = date.today(), session.user
    scope = user.scope_of("objekt")
    # die Teile der Seite aus anderen Modulen: nur mit dem Modul an diesem Haus
    has = {module: user.can(module, house_id) for module in access.MODULES}
    money = user.scope_of("buchungen")
    async with request.app.state.engine.connect() as conn:
        rows = await estate.houses(conn, today, scope=scope)
        house = next((row for row in rows if row.id == house_id), None)
        if house is None:
            raise HTTPException(404, "Dieses Haus gibt es nicht.")
        first = await ledger.earliest(conn, house_id, scope=money)
        period = ledger.period(zeitraum, today, first)
        totals = await ledger.totals(conn, period.start, period.end, scope=money, house_id=house_id)
        before = (await ledger.totals(conn, *period.before, scope=money, house_id=house_id)
                  if period.before else None)
        units = await estate.units(conn, today, scope=scope, house_id=house_id)
        raises = await estate.last_raises(conn, [unit.lease_id for unit in units if unit.occupied], today)
        per_unit = await ledger.by_unit(conn, house_id, period.start, period.end) if has["buchungen"] else {}
        # jedes Jahr seit dem ersten mit Daten (bzw. seit „Auswertung ab“)
        by_year = await ledger.by_year(conn, scope=money, house_id=house_id, first=first.year if first else None,
                                       last=today.year) if has["buchungen"] else []
        nk_scopes = {"scope": user.scope_of("nebenkosten"), "money": money}
        nk_years = await nk.by_year(conn, house_id, **nk_scopes)
        cost_years, cost_rows = await nk.by_cost_type(conn, house_id, **nk_scopes)
        bookings, booking_count, _ = await ledger.listing(conn, scope=money, house_id=house_id, limit=8,
                                                          tenants=session.user.scope_of("objekt"))
        expenses = await ledger.largest_expenses(conn, period.start, period.end, scope=money, house_id=house_id,
                                                 limit=4)
        documents = (await conn.execute(text("SELECT count(*) FROM documents WHERE house_id = :h"),
                                        {"h": house_id})).scalar_one() if has["dokumente"] else 0
        folders = (await conn.execute(text(
            "SELECT f.folder, s.name FROM share_folders f JOIN shares s ON s.id = f.share_id WHERE f.house_id = :h "
            "ORDER BY s.name, f.folder, f.id"), {"h": house_id})).all() if has["dokumente"] else []
        owners = await estate.owners(conn, house_id)
        recent_works, work_count = await works.recent(conn, house_id, scope=user.scope_of("instandhaltung"))
    return await render(request, "house.html", {
        "house": house, "period": period, "totals": totals, "before": before, "has": has,
        "change": {key: ledger.change(getattr(totals, key), getattr(before, key)) if before else None
                  for key in ("income", "expenses", "result")},
        "units": [(unit, per_unit.get(unit.id, ledger.Totals())) for unit in units], "shared": per_unit.get(None),
        "raises": raises,
        "nk_years": nk_years, "cost_years": cost_years, "cost_rows": cost_rows,
        "cost_totals": [sum((amounts[i] or ZERO for _, amounts in cost_rows), ZERO) for i in range(len(cost_years))],
        "by_year": list(reversed(by_year)), "bookings": bookings, "booking_count": booking_count,
        "expenses": expenses, "documents": documents, "folders": folders, "owners": owners, "today": today,
        "works": recent_works, "work_count": work_count,
        "edit_owner": next((owner for owner in owners if owner.id == eigentuemer), None),
    }, session=session, active="houses")


@router.post("/haeuser/{house_id}/eigentuemer", dependencies=[Depends(csrf_protect)])
async def owner_save(request: Request, session: Manager, house_id: int):
    """Eigentümer oder Vermieter eines Zeitraums anlegen oder ändern (Feld id)."""
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            if await estate.house(conn, house_id) is None:
                raise HTTPException(404, "Dieses Haus gibt es nicht.")
            await estate.save_owner(
                conn, house_id, fmt.parse_int(form.get("id")), role=str(form.get("role") or "eigentum"),
                valid_from=fmt.parse_date(form.get("valid_from")), valid_to=fmt.parse_date(form.get("valid_to")),
                sender=bool(form.get("sender")), **{key: str(form.get(key) or "") for key in estate.OWNER_TEXT})
    except (Invalid, ValueError) as exc:
        return redirect(f"/haeuser/{house_id}#eigentuemer",
                        error=str(exc) if isinstance(exc, Invalid) else "Das Datum ist nicht lesbar.")
    return redirect(f"/haeuser/{house_id}#eigentuemer", ok="Gespeichert.")


@router.post("/haeuser/{house_id}/eigentuemer/{owner_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def owner_delete(request: Request, session: Manager, house_id: int, owner_id: int):
    async with request.app.state.engine.begin() as conn:
        await estate.delete_owner(conn, house_id, owner_id)
    return redirect(f"/haeuser/{house_id}#eigentuemer", ok="Der Eintrag ist gelöscht.")


# --- Wohnungen -------------------------------------------------------------------------------------------------------

@router.get("/wohnungen")
async def units(request: Request, session: Reader, q: str = "", haus: OptInt = None, stand: str = ""):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        houses_ = await estate.houses(conn, today, scope=session.user.scope_of("objekt"))
        rows = await estate.units(conn, today, scope=session.user.scope_of("objekt"), house_id=haus, query=q)
        raises = await estate.last_raises(conn, [row.lease_id for row in rows if row.occupied], today)
    if stand == "leer":
        rows = [row for row in rows if not row.occupied]
    elif stand == "vermietet":
        rows = [row for row in rows if row.occupied]
    return await render(request, "units.html", {
        "units": rows, "houses": houses_, "filters": {"q": q.strip(), "haus": haus, "stand": stand}, "raises": raises,
        "cold": sum((row.cold or ZERO for row in rows if row.occupied), ZERO),
        "area": sum((row.area for row in rows), ZERO)}, session=session, active="units")


def _unit_form(row) -> dict:
    return {"label": row.label, "position": row.position, "area": fmt.number(row.area, 2),
            "rooms": fmt.number(row.rooms, 1).removesuffix(",0") if row.rooms is not None else "",
            "features": row.features, "extras": row.extras, "kind": row.kind, "parent_id": row.parent_id,
            "area_alloc": fmt.number(row.area_alloc, 2) if row.area_alloc is not None else "",
            "mea": fmt.number(row.mea, 3).rstrip("0").rstrip(",") if row.mea is not None else ""}


async def _siblings(conn, house_id: int, unit_id: int | None) -> list:
    """Die anderen Objekte des Hauses, als Hauptobjekt wählbar."""
    return (await conn.execute(text(
        "SELECT id, label FROM units WHERE house_id = :h AND id IS DISTINCT FROM :u AND parent_id IS NULL "
        "ORDER BY sort, label, id"), {"h": house_id, "u": unit_id})).all()


@router.get("/haeuser/{house_id}/wohnungen/neu")
async def unit_new(request: Request, session: Manager, house_id: int):
    async with request.app.state.engine.connect() as conn:
        house = await estate.house(conn, house_id)
        siblings = await _siblings(conn, house_id, None)
    if house is None:
        raise HTTPException(404, "Dieses Haus gibt es nicht.")
    return await render(request, "unit_form.html", {"house": house, "unit": None, "f": {"kind": "wohnung"},
                                                    "siblings": siblings}, session=session, active="units")


@router.get("/wohnungen/{unit_id}/bearbeiten")
async def unit_edit(request: Request, session: Manager, unit_id: int):
    async with request.app.state.engine.connect() as conn:
        unit = await estate.unit(conn, unit_id, date.today())
        house = await estate.house(conn, unit.house_id) if unit else None
        siblings = await _siblings(conn, unit.house_id, unit_id) if unit else []
    if unit is None:
        raise HTTPException(404, "Diese Wohnung gibt es nicht.")
    return await render(request, "unit_form.html", {"house": house, "unit": unit, "f": _unit_form(unit),
                                                    "siblings": siblings}, session=session, active="units")


async def _unit_save(request: Request, session, house_id: int, unit_id: int | None):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        house = await estate.house(conn, house_id)
        unit = await estate.unit(conn, unit_id, date.today()) if unit_id else None
        if house is None or (unit_id and unit is None):
            raise HTTPException(404, "Diese Wohnung gibt es nicht.")
        try:
            area = _amount(form, "area")
            if area is None:
                raise Invalid("Bitte die Wohnfläche angeben.")
            saved = await estate.save_unit(
                conn, unit_id, house_id=house_id, label=str(form.get("label") or ""),
                position=str(form.get("position") or ""), area=area, rooms=_amount(form, "rooms"),
                features=str(form.get("features") or ""), extras=str(form.get("extras") or ""), mea=_amount(form, "mea"),
                kind=str(form.get("kind") or "wohnung"), parent_id=fmt.parse_int(form.get("parent_id")),
                area_alloc=_amount(form, "area_alloc"))
        except (Invalid, ValueError) as exc:
            return await render(request, "unit_form.html", {
                "house": house, "unit": unit, "f": dict(form), "siblings": await _siblings(conn, house_id, unit_id),
                "error": str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen."},
                session=session, active="units", status_code=422)
    return redirect(f"/wohnungen/{saved}", ok="Die Wohnung ist gespeichert.")


@router.post("/haeuser/{house_id}/wohnungen/neu", dependencies=[Depends(csrf_protect)])
async def unit_create(request: Request, session: Manager, house_id: int):
    return await _unit_save(request, session, house_id, None)


@router.post("/wohnungen/{unit_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def unit_update(request: Request, session: Manager, unit_id: int):
    async with request.app.state.engine.connect() as conn:
        house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :id"), {"id": unit_id})).scalar_one_or_none()
    if house_id is None:
        raise HTTPException(404, "Diese Wohnung gibt es nicht.")
    return await _unit_save(request, session, house_id, unit_id)


@router.post("/wohnungen/{unit_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def unit_delete(request: Request, session: Admin, unit_id: int):
    async with request.app.state.engine.begin() as conn:
        house_id = (await conn.execute(text("DELETE FROM units WHERE id = :id RETURNING house_id"),
                                       {"id": unit_id})).scalar_one_or_none()
    return redirect(f"/haeuser/{house_id}" if house_id else "/wohnungen", ok="Die Wohnung ist gelöscht.")


@router.get("/wohnungen/{unit_id}")
async def unit_page(request: Request, session: Reader, unit_id: int, zeitraum: PeriodKey, tab: str = "ueberblick"):
    today, user = date.today(), session.user
    async with request.app.state.engine.connect() as conn:
        unit = await estate.unit(conn, unit_id, today)
        if unit is None:
            raise HTTPException(404, "Diese Wohnung gibt es nicht.")
        # die Bereiche und Teile aus anderen Modulen: nur mit dem Modul an diesem Haus
        has = {module: user.can(module, unit.house_id) for module in access.MODULES}
        tabs = tuple((key, label) for key, label in UNIT_TABS if has[UNIT_TAB_MODULE.get(key, "objekt")])
        if tab not in dict(tabs):
            tab = "ueberblick"
        scope = user.scope_of("buchungen")
        leases = await estate.leases(conn, unit_id)
        terms = await estate.terms(conn, [lease.id for lease in leases])
        first = await ledger.earliest(conn, unit.house_id, scope=scope)
        period = ledger.period(zeitraum, today, first)  # geht über alle Bereiche mit, gilt für Überblick und Zahlungen
        start, end = period.start, period.end
        rented = [lease for lease in leases if not lease.start_unknown]  # Mieten gibt es nur für diese
        context: dict = {"unit": unit, "tab": tab, "tabs": tabs, "leases": leases, "terms": terms,
                         "period": period, "has": has}
        if tab == "vertrag":
            ids = [lease.id for lease in leases]
            params: dict = {"ids": ids}
            # ein vorhandenes Schreiben zum Mietstand wählen: Modul Dokumente
            documents = (await docs.for_unit(conn, unit_id, limit=200))[0] if has["dokumente"] else []
            context.update({
                "tenants": await estate.tenants(conn, ids), "unit_documents": documents,
                "occupancy": {lease_id: await estate.occupancy(conn, lease_id) for lease_id in ids},
                "term_documents": {row.id: row.name for row in await conn.execute(text(
                    "SELECT d.id, d.name FROM documents d JOIN lease_terms t ON t.document_id = d.id "
                    f"WHERE t.lease_id = ANY(:ids) AND {user.scope_of('objekt').where('d.house_id', params)}"),
                    params)},
                "increase": {lease.id: estate.increase_from(terms[lease.id]) for lease in leases
                             if lease.rent_type == "standard" and not lease.start_unknown
                             and (lease.end_on is None or lease.end_on >= today)}})
        if tab == "ueberblick":
            totals = await ledger.totals(conn, start, end, scope=scope, unit_id=unit_id)
            by_year = await ledger.by_year(conn, scope=scope, unit_id=unit_id, first=first.year if first else None,
                                           last=today.year)
            bookings, booking_count, _ = await ledger.listing(conn, scope=scope, unit_id=unit_id, limit=7,
                                                              tenants=session.user.scope_of("objekt"))
            documents, document_count = await docs.for_unit(conn, unit_id, limit=5) if has["dokumente"] else ([], 0)
            paid = due = 0  # über alle Verträge der Wohnung, die in den Zeitraum fallen
            for item in rented if has["buchungen"] else ():
                if item.start_on <= end and (item.end_on is None or item.end_on >= start):
                    counted = await ledger.rent_months(conn, item.id, start, end)
                    paid, due = paid + counted[0], due + counted[1]
            context.update({"totals": totals, "by_year": list(reversed(by_year)), "bookings": bookings,
                            "booking_count": booking_count, "documents": documents, "document_count": document_count,
                            "paid": paid, "due": due, "timeline": _timeline(unit, terms.get(unit.lease_id, []), today)})
        elif tab == "zahlungen":
            # ein gewähltes Jahr und eine Zeitspanne grenzen auch die Liste ein; sonst stehen alle Buchungen da
            chosen = (start, end) if period.bounded else (None, None)
            bookings, booking_count, total = await ledger.listing(conn, scope=scope, unit_id=unit_id, limit=300,
                                                                  since=chosen[0], until=chosen[1],
                                                                  tenants=session.user.scope_of("objekt"))
            months = []
            if rented and period.key != "gesamt":
                ids = {"ids": [item.id for item in rented], "s": fmt.month_start(start), "e": end}
                booked = {row.rent_month: row for row in await conn.execute(text(
                    "SELECT rent_month, rent_credit + rent_deposit AS offsets FROM bookings WHERE category = 'miete' "
                    "AND lease_id = ANY(:ids) AND rent_month BETWEEN :s AND :e"), ids)}
                unpaid = {row.month for row in await conn.execute(text(
                    "SELECT month FROM rent_unpaid WHERE lease_id = ANY(:ids) AND month BETWEEN :s AND :e"), ids)}
                for month in fmt.months_in(start, min(end, fmt.month_end(today))):
                    running = [item for item in rented if item.start_on <= fmt.month_end(month)
                               and (item.end_on is None or item.end_on >= month)]
                    # teilweise: gebucht ist, was beglichen wurde, der Rest ist offen
                    state = (("part" if month in unpaid else "paid") if month in booked else
                             ("open" if month in unpaid else "none"))
                    # noch nicht gebucht, weil der Buchungstag (Zahltag) noch kommt
                    due = [day for day in (rents.due_on(month, item.pay_day, item.start_on, item.end_on,
                                                        item.pay_day_from)
                                           for item in running) if day > today] if state == "none" else []
                    months.append({"month": month, "state": state if running or month in booked else "none",
                                   "offset": bool(month in booked and booked[month].offsets),
                                   "due": min(due) if due else None})
                months = months if any(item["state"] != "none" for item in months) else []
            context.update({"bookings": bookings, "booking_count": booking_count, "total": total, "months": months})
        elif tab == "nebenkosten":
            context["results"] = (await conn.execute(text(
                "SELECT r.*, s.period_start, s.period_end, s.status, s.id AS statement_id FROM nk_results r "
                "JOIN nk_statements s ON s.id = r.statement_id WHERE r.unit_id = :u ORDER BY s.period_end DESC, r.id"),
                {"u": unit_id})).all()
        elif tab == "dokumente":
            documents, document_count = await docs.for_unit(conn, unit_id, limit=200)
            context.update({"documents": documents, "document_count": document_count})
    return await render(request, "unit.html", context, session=session, active="units")


def _timeline(unit, terms: list, today: date) -> dict | None:
    """Mietdauer als Strecke: vom Mietbeginn bis heute (oder zum Mietende), darauf die Anpassungen der Miete."""
    if not unit.lease_id or unit.start_on > today:
        return None
    end = min(unit.end_on, today) if unit.end_on else today
    span = max((end - unit.start_on).days, 1)
    marks = [{"pos": round((term.valid_from - unit.start_on).days / span * 100, 1), "on": term.valid_from,
              "cold": term.cold} for term in terms[1:] if unit.start_on < term.valid_from <= end]
    return {"start": unit.start_on, "end": end, "marks": marks, "open": unit.end_on is None or unit.end_on > today}


@router.get("/wohnungen/{unit_id}/ergebnis.csv")
async def unit_result_csv(request: Request, session: Reader, unit_id: int):
    async with request.app.state.engine.connect() as conn:
        unit = await estate.unit(conn, unit_id, date.today())
        if unit is None:
            raise HTTPException(404, "Diese Wohnung gibt es nicht.")
        rows = await ledger.by_year(conn, scope=session.user.scope_of("buchungen"), unit_id=unit_id,
                                    last=date.today().year)
    return csv_response(
        f"Ergebnis {unit.house_name} {unit.label}.csv",
        ["Jahr", "Kaltmiete", "Sonstige Einnahmen", "Instandhaltung", "Modernisierung", "Reparaturen",
         "Verwaltung und nicht umlagefähig", "Ergebnis"],
        [[year, *(fmt.number(value, 2) for value in (t.cold, t.other, t.instandhaltung, t.modernisierung, t.reparatur,
                                                     t.verwaltung, t.result))] for year, t in rows])


# --- Mietverträge ----------------------------------------------------------------------------------------------------

def _lease_form(row) -> dict:
    return {"tenant": row.tenant, "email": row.email, "phone": row.phone, "persons": row.persons,
            # Vormieter ohne Beginn: intern steht das Ende als Beginn, im Formular bleibt das Feld leer
            "start_on": "" if row.start_unknown and row.start_on == row.end_on else row.start_on.isoformat(),
            "end_on": row.end_on.isoformat() if row.end_on else "",
            "deposit": fmt.number(row.deposit, 2) if row.deposit is not None else "", "deposit_note": row.deposit_note,
            "rent_type": row.rent_type, "notice_months": row.notice_months, "notes": row.notes,
            "pay_day": row.pay_day, "start_unknown": row.start_unknown, **_extra_form(row, estate.LEASE_EXTRA)}


def _month(raw) -> date | None:
    """Monat „gültig ab“: „06.2026“, „6/2026“, „2026-06“ oder ein Datum -> Monatserster. Leer: None."""
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        return fmt.month_start(fmt.parse_date(value))
    except ValueError:
        pass
    if value.isascii() and value.isdigit() and len(value) in (5, 6):  # ohne Trennzeichen: 062026
        value = f"{value[:-4]}.{value[-4:]}"
    for sep in (".", "/", "-"):
        if sep in value:
            first, second = value.split(sep, 1)
            month, year = (second, first) if len(first) == 4 else (first, second)
            if len(year) != 4:  # „06.26“ wäre das Jahr 26 und gälte damit für alle Monate
                break
            return fmt.checked_date(date(int(year), int(month), 1))
    raise ValueError(value)


@router.get("/wohnungen/{unit_id}/vertrag/neu")
async def lease_new(request: Request, session: Manager, unit_id: int):
    async with request.app.state.engine.connect() as conn:
        unit = await estate.unit(conn, unit_id, date.today())
    if unit is None:
        raise HTTPException(404, "Diese Wohnung gibt es nicht.")
    return await render(request, "lease_form.html", {"unit": unit, "lease": None,
                                                     "f": {"persons": 1, "notice_months": 3, "rent_type": "standard",
                                                           "pay_day": 1}},
                        session=session, active="units")


@router.get("/vertraege/{lease_id}/bearbeiten")
async def lease_edit(request: Request, session: Manager, lease_id: int):
    async with request.app.state.engine.connect() as conn:
        lease = await estate.lease(conn, lease_id)
        unit = await estate.unit(conn, lease.unit_id, date.today()) if lease else None
    if lease is None:
        raise HTTPException(404, "Diesen Vertrag gibt es nicht.")
    return await render(request, "lease_form.html", {"unit": unit, "lease": lease, "f": _lease_form(lease)},
                        session=session, active="units")


async def _lease_save(request: Request, session, unit_id: int, lease_id: int | None):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        unit = await estate.unit(conn, unit_id, date.today())
        lease = await estate.lease(conn, lease_id) if lease_id else None
        if unit is None or (lease_id and lease is None):
            raise HTTPException(404, "Diesen Vertrag gibt es nicht.")
        try:
            await estate.save_lease(
                conn, lease_id, unit_id=unit_id, tenant=str(form.get("tenant") or ""), email=str(form.get("email") or ""),
                phone=str(form.get("phone") or ""), persons=fmt.parse_int(form.get("persons"), default=1),
                start_on=fmt.parse_date(form.get("start_on")), end_on=fmt.parse_date(form.get("end_on")),
                deposit=_amount(form, "deposit"), deposit_note=str(form.get("deposit_note") or ""),
                rent_type=str(form.get("rent_type") or "standard"),
                notice_months=fmt.parse_int(form.get("notice_months"), default=3), notes=str(form.get("notes") or ""),
                cold=_amount(form, "cold"), nk=_amount(form, "nk"), heat=_amount(form, "heat"),
                start_unknown=bool(form.get("start_unknown")), extra=_extra_values(form, estate.LEASE_EXTRA),
                pay_day=fmt.parse_int(form.get("pay_day")), pay_day_from=_month(form.get("pay_day_from")))
        except (Invalid, ValueError) as exc:
            message = str(exc) if isinstance(exc, Invalid) else "Bitte die Eingaben prüfen (Zahl oder Datum nicht lesbar)."
            return await render(request, "lease_form.html", {"unit": unit, "lease": lease, "f": dict(form),
                                                             "error": message}, session=session, active="units",
                                status_code=422)
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Der Mietvertrag ist gespeichert.")


@router.post("/wohnungen/{unit_id}/vertrag/neu", dependencies=[Depends(csrf_protect)])
async def lease_create(request: Request, session: Manager, unit_id: int):
    return await _lease_save(request, session, unit_id, None)


async def _lease_unit(request: Request, lease_id: int) -> int:
    async with request.app.state.engine.connect() as conn:
        unit_id = (await conn.execute(text("SELECT unit_id FROM leases WHERE id = :id"), {"id": lease_id})).scalar_one_or_none()
    if unit_id is None:
        raise HTTPException(404, "Diesen Vertrag gibt es nicht.")
    return unit_id


@router.post("/vertraege/{lease_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def lease_update(request: Request, session: Manager, lease_id: int):
    return await _lease_save(request, session, await _lease_unit(request, lease_id), lease_id)


@router.post("/vertraege/{lease_id}/miete", dependencies=[Depends(csrf_protect)])
async def lease_terms(request: Request, session: Manager, lease_id: int):
    """Mietanpassung: Miete ab einem Datum festlegen."""
    unit_id = await _lease_unit(request, lease_id)
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            # ein vorhandenes Dokument als Schreiben: Modul Dokumente
            await access.require_document(conn, session.user.scope_of("objekt", write=True),
                                          fmt.parse_int(form.get("document_id")))
            await estate.set_terms(conn, lease_id, valid_from=fmt.parse_date(form.get("valid_from")),
                                   cold=_amount(form, "cold"), nk=_amount(form, "nk"), heat=_amount(form, "heat"),
                                   note=str(form.get("note") or ""), extra=_amount(form, "extra"),
                                   extra_label=str(form.get("extra_label") or ""),
                                   document_id=fmt.parse_int(form.get("document_id")))
    except (Invalid, ValueError) as exc:
        return redirect(f"/wohnungen/{unit_id}?tab=vertrag",
                        error=str(exc) if isinstance(exc, Invalid) else "Das Datum ist nicht lesbar.")
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Die Miete ist angepasst.")


@router.post("/vertraege/{lease_id}/miete/{terms_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def lease_terms_delete(request: Request, session: Manager, lease_id: int, terms_id: int):
    unit_id = await _lease_unit(request, lease_id)
    async with request.app.state.engine.begin() as conn:
        await estate.delete_terms(conn, lease_id, terms_id)
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Die Anpassung ist zurückgenommen.")


@router.post("/vertraege/{lease_id}/haushalt", dependencies=[Depends(csrf_protect)])
async def lease_occupancy(request: Request, session: Manager, lease_id: int):
    """Personenzahl ab einem Datum festlegen; mit „loeschen“ einen Eintrag zurücknehmen."""
    unit_id = await _lease_unit(request, lease_id)
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            if form.get("loeschen"):
                await estate.delete_occupancy(conn, lease_id, fmt.parse_date(form.get("loeschen")))
            else:
                await estate.set_occupancy(conn, lease_id, fmt.parse_date(form.get("valid_from")),
                                           fmt.parse_int(form.get("persons")))
    except (Invalid, ValueError) as exc:
        return redirect(f"/wohnungen/{unit_id}?tab=vertrag",
                        error=str(exc) if isinstance(exc, Invalid) else "Bitte Datum und Zahl prüfen.")
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Die Personenzahl ist gespeichert.")


@router.post("/vertraege/{lease_id}/personen", dependencies=[Depends(csrf_protect)])
async def lease_tenant(request: Request, session: Manager, lease_id: int):
    """Person des Mietverhältnisses anlegen oder ändern (Feld id); mit „loeschen“ entfernen."""
    unit_id = await _lease_unit(request, lease_id)
    form = await request.form()
    try:
        async with request.app.state.engine.begin() as conn:
            if form.get("loeschen"):
                await estate.delete_tenant(conn, lease_id, fmt.parse_int(form.get("loeschen")))
            else:
                await estate.save_tenant(
                    conn, lease_id, fmt.parse_int(form.get("id")), name=str(form.get("name") or ""),
                    born_on=fmt.parse_date(form.get("born_on")), phone=str(form.get("phone") or ""),
                    email=str(form.get("email") or ""), party=bool(form.get("party")), note=str(form.get("note") or ""))
    except (Invalid, ValueError) as exc:
        return redirect(f"/wohnungen/{unit_id}?tab=vertrag",
                        error=str(exc) if isinstance(exc, Invalid) else "Das Datum ist nicht lesbar.")
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Gespeichert.")


@router.post("/vertraege/{lease_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def lease_delete(request: Request, session: Admin, lease_id: int):
    """Vertrag löschen (falsch angelegt). Ein beendetes Mietverhältnis bekommt stattdessen ein Mietende."""
    unit_id = await _lease_unit(request, lease_id)
    async with request.app.state.engine.begin() as conn:
        await estate.delete_lease(conn, lease_id)
    return redirect(f"/wohnungen/{unit_id}?tab=vertrag", ok="Der Vertrag ist gelöscht.")
