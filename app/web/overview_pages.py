"""Übersicht, Statistiken, Fristen und der Schnellzugriff."""

from datetime import date
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import charts, docs, estate, fmt, hints, ledger
from app.auth.deps import csrf_protect
from app.web.common import Manager, OptInt, Reader, csv_response, redirect, render

router = APIRouter(include_in_schema=False)
ZERO = Decimal(0)
CHART_YEARS = 3
CHART_GROUPS = 12


async def _trend(conn, period: ledger.Period, *, house_id=None, unit_id=None) -> dict:
    """Einnahmen und Ausgaben über den Zeitraum: je Monat, bei mehr als zwei Jahren je Jahr."""
    months = fmt.months_in(period.start, period.end)
    if len(months) <= 24:
        rows = await ledger.by_month(conn, period.start, period.end, house_id=house_id, unit_id=unit_id)
        long = len(months) > 12
        groups = [(fmt.MONTHS_SHORT[month.month - 1] + (f" {month:%y}" if long and month.month == 1 else ""),
                   fmt.month_name(month), [totals.income, totals.expenses]) for month, totals in rows]
        unit = "Monat"
    else:
        rows = await ledger.by_year(conn, house_id=house_id, unit_id=unit_id, first=period.start.year, last=period.end.year)
        groups = [(str(year), str(year), [totals.income, totals.expenses]) for year, totals in rows]
        unit = "Jahr"
    return {**charts.bars(groups, ["Einnahmen", "Ausgaben"]), "unit": unit}


@router.get("/")
async def overview(request: Request, session: Reader, zeitraum: str = "12m"):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        period = ledger.period(zeitraum, today, await ledger.earliest(conn))
        now = await ledger.totals(conn, period.start, period.end)
        before = await ledger.totals(conn, *period.before) if period.before else None
        counts = await estate.counts(conn, today)
        houses = await estate.houses(conn, today)
        per_house = await ledger.by_house(conn, period.start, period.end)
        trend = await _trend(conn, period)
        notes = await hints.items(conn, today)
    return await render(request, "overview.html", {
        "period": period, "now": now, "before": before, "counts": counts, "trend": trend,
        "change": {key: ledger.change(getattr(now, key), getattr(before, key)) if before else None
                  for key in ("income", "expenses", "result")},
        "houses": [(house, per_house.get(house.id, ledger.Totals())) for house in houses],
        "cold_due": sum((house.cold for house in houses), ZERO),
        "hints": notes[:6], "hint_count": len(notes),
    }, session=session, active="overview")


async def _stats(conn, today: date, zeitraum: str, haus: int | None, wohnung: int | None) -> dict:
    period = ledger.period(zeitraum, today, await ledger.earliest(conn))
    houses = await estate.houses(conn, today)
    unit = await estate.unit(conn, wohnung, today) if wohnung else None
    if unit is not None:
        haus = unit.house_id
    house = next((item for item in houses if item.id == haus), None)
    if house is None:
        haus = wohnung = unit = None
    scope = "wohnung" if unit else ("haus" if house else "gesamt")
    totals = await ledger.totals(conn, period.start, period.end, house_id=haus, unit_id=unit.id if unit else None)
    before = (await ledger.totals(conn, *period.before, house_id=haus, unit_id=unit.id if unit else None)
              if period.before else None)
    last_year = today.year
    years = list(range(last_year - CHART_YEARS + 1, last_year + 1))
    units = await estate.units(conn, today, house_id=haus) if house else []
    compare_chart = None
    rows: list[dict] = []
    if scope == "gesamt":
        area = sum((item.area for item in houses), ZERO)
        per_year = await ledger.by_house_year(conn, years[0], years[-1])
        per_house = await ledger.by_house(conn, period.start, period.end)
        compare_chart = charts.bars(
            [(item.name, item.name, [per_year.get((item.id, year), ledger.Totals()).result for year in years])
             for item in houses[:CHART_GROUPS]], [str(year) for year in years])
        for item in houses:
            sums = per_house.get(item.id, ledger.Totals())
            rows.append({"href": f"/statistiken?haus={item.id}&zeitraum={period.key}", "name": item.name,
                         "sub": f"{item.units} Wohnungen", "area": item.area, "totals": sums,
                         "per_area": sums.result / item.area if item.area else None,
                         "occupied": item.occupied, "units": item.units})
    elif scope == "haus":
        area = house.area
        per_unit = await ledger.by_unit(conn, haus, period.start, period.end)
        yearly = {year: await ledger.by_unit(conn, haus, date(year, 1, 1), date(year, 12, 31)) for year in years}
        compare_chart = charts.bars(
            [(item.label, item.label, [yearly[year].get(item.id, ledger.Totals()).result for year in years])
             for item in units[:CHART_GROUPS]], [str(year) for year in years])
        for item in units:
            sums = per_unit.get(item.id, ledger.Totals())
            rows.append({"href": f"/statistiken?wohnung={item.id}&zeitraum={period.key}", "name": item.label,
                         "sub": item.tenant if item.occupied else "Leerstand", "area": item.area, "totals": sums,
                         "per_area": sums.result / item.area if item.area else None,
                         "cold_area": item.cold / item.area if item.occupied and item.cold and item.area else None})
        shared = per_unit.get(None)
        if shared and (shared.income or shared.expenses):
            rows.append({"href": None, "name": "Ganzes Haus", "sub": "nicht einer Wohnung zugeordnet", "area": None,
                         "totals": shared, "per_area": None, "cold_area": None})
    else:
        area = unit.area
    by_year = await ledger.by_year(conn, house_id=haus, unit_id=unit.id if unit else None, last=today.year)
    by_year = by_year[-8:]
    costs = charts.shares([(label, totals.group(key)) for key, label in ledger.COST_GROUPS.items()])
    return {
        "period": period, "scope": scope, "houses": houses, "house": house, "unit": unit, "units": units,
        "totals": totals, "before": before, "area": area, "years": years, "compare_chart": compare_chart,
        "rows": rows, "by_year": by_year, "costs": costs,
        "trend": await _trend(conn, period, house_id=haus, unit_id=unit.id if unit else None),
        "per_area": totals.result / area if area else None,
        "change": {key: ledger.change(getattr(totals, key), getattr(before, key)) if before else None
                  for key in ("income", "expenses", "result")},
    }


@router.get("/statistiken")
async def stats(request: Request, session: Reader, zeitraum: str = "12m", haus: OptInt = None, wohnung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        context = await _stats(conn, date.today(), zeitraum, haus, wohnung)
    return await render(request, "stats.html", context, session=session, active="stats")


@router.get("/statistiken/export")
async def stats_export(request: Request, session: Reader, zeitraum: str = "12m", haus: OptInt = None,
                       wohnung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        data = await _stats(conn, date.today(), zeitraum, haus, wohnung)
    head = ["Kaltmiete", "Sonstige Einnahmen", "Instandhaltung", "Modernisierung", "Reparaturen",
            "Verwaltung und nicht umlagefähig", "Ergebnis"]

    def cells(totals: ledger.Totals) -> list:
        return [fmt.number(value, 2) for value in (totals.cold, totals.other, totals.instandhaltung,
                                                   totals.modernisierung, totals.reparatur, totals.verwaltung,
                                                   totals.result)]

    if data["scope"] == "wohnung":
        rows = [[year, *cells(totals)] for year, totals in data["by_year"]]
        return csv_response(f"Ergebnis {data['unit'].house_name} {data['unit'].label}.csv", ["Jahr", *head], rows)
    rows = [[row["name"], fmt.number(row["area"], 2) if row["area"] else "", *cells(row["totals"])] for row in data["rows"]]
    name = data["house"].name if data["house"] else "alle Häuser"
    first = "Wohnung" if data["scope"] == "haus" else "Haus"
    return csv_response(f"Statistik {name} {data['period'].title}.csv", [first, "Fläche m²", *head], rows)


@router.get("/fristen")
async def reminders(request: Request, session: Reader, dokument: OptInt = None, wohnung: OptInt = None):
    """Hinweise und eigene Termine. dokument, wohnung: das Formular für einen neuen Termin ist damit vorbelegt."""
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        notes = await hints.items(conn, today)
        own = (await conn.execute(text(
            "SELECT r.*, h.name AS house_name, u.label AS unit_label, d.name AS document_name FROM reminders r "
            "LEFT JOIN houses h ON h.id = r.house_id LEFT JOIN units u ON u.id = r.unit_id "
            "LEFT JOIN documents d ON d.id = r.document_id ORDER BY (r.done_at IS NOT NULL), r.due_on LIMIT 200"))).all()
        houses = await estate.houses(conn, today)
        units = await estate.units(conn, today)
        document = (await conn.execute(text("SELECT id, name, house_id, unit_id FROM documents WHERE id = :id"),
                                       {"id": dokument})).one_or_none() if dokument else None
    unit_id = document.unit_id if document else wohnung
    house_id = document.house_id if document else None
    return await render(request, "reminders.html", {
        "hints": notes, "own": own, "houses": houses, "document": document,
        "units_by_house": {house.id: [unit for unit in units if unit.house_id == house.id] for house in houses},
        "target": f"u:{unit_id}" if unit_id else (f"h:{house_id}" if house_id else "")}, session=session,
        active="overview")


@router.post("/fristen", dependencies=[Depends(csrf_protect)])
async def reminder_create(request: Request, session: Manager):
    form = await request.form()
    title = str(form.get("title") or "").strip()[:160]
    due = fmt.parse_date(form.get("due_on"))
    if not title or due is None:
        return redirect("/fristen", error="Bitte Bezeichnung und Datum angeben.")
    repeat = fmt.parse_int(form.get("repeat_months"))
    async with request.app.state.engine.begin() as conn:
        kind, _, number = str(form.get("target") or "").partition(":")
        target = fmt.parse_int(number) if number.isdigit() else None
        unit_id = target if kind == "u" else None
        house_id = target if kind == "h" else fmt.parse_int(form.get("house_id"))
        if unit_id is not None:
            house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"),
                                           {"u": unit_id})).scalar_one_or_none()
        await conn.execute(text(
            "INSERT INTO reminders (title, due_on, house_id, unit_id, document_id, repeat_months, note) VALUES (:t, :d, "
            "(SELECT id FROM houses WHERE id = :h), (SELECT id FROM units WHERE id = :u), "
            "(SELECT id FROM documents WHERE id = :doc), :r, :n)"),
            {"t": title, "d": due, "h": house_id, "u": unit_id, "doc": fmt.parse_int(form.get("document_id")),
             "r": repeat if repeat and 0 < repeat <= 120 else None, "n": str(form.get("note") or "").strip()[:500]})
    return redirect("/fristen", ok="Der Termin ist eingetragen.")


@router.post("/fristen/{reminder_id}/erledigt", dependencies=[Depends(csrf_protect)])
async def reminder_done(request: Request, session: Manager, reminder_id: int):
    """Erledigt. Ein wiederkehrender Termin rückt stattdessen um seinen Abstand weiter."""
    async with request.app.state.engine.begin() as conn:
        row = (await conn.execute(text("SELECT due_on, repeat_months FROM reminders WHERE id = :id"),
                                  {"id": reminder_id})).one_or_none()
        if row is None:
            return redirect("/fristen")
        if row.repeat_months:
            following = fmt.add_months(row.due_on, row.repeat_months)
            following = following.replace(day=min(row.due_on.day, fmt.month_end(following).day))
            await conn.execute(text("UPDATE reminders SET due_on = :d WHERE id = :id"), {"d": following, "id": reminder_id})
            return redirect("/fristen", ok=f"Erledigt. Nächster Termin: {fmt.day(following)}.")
        await conn.execute(text("UPDATE reminders SET done_at = now() WHERE id = :id"), {"id": reminder_id})
    return redirect("/fristen", ok="Der Termin ist erledigt.")


@router.post("/fristen/{reminder_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def reminder_delete(request: Request, session: Manager, reminder_id: int):
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("DELETE FROM reminders WHERE id = :id"), {"id": reminder_id})
    return redirect("/fristen", ok="Der Termin ist gelöscht.")


@router.get("/schnellzugriff")
async def quick(request: Request, session: Reader, q: str = ""):
    """Treffer für das Fenster des Schnellzugriffs: Häuser, Wohnungen und Mieter, Dokumente (Name und Volltext)."""
    query = q.strip()[:200]
    if len(query) < 2:
        return JSONResponse({"groups": []})
    like = f"%{query}%"
    groups = []
    async with request.app.state.engine.connect() as conn:
        found = (await conn.execute(text(
            "SELECT id, name, street, city FROM houses WHERE name ILIKE :q OR street ILIKE :q OR city ILIKE :q "
            "ORDER BY name LIMIT 5"), {"q": like})).all()
        if found:
            groups.append({"label": "Häuser", "items": [
                {"title": row.name, "sub": ", ".join(part for part in (row.street, row.city) if part and part != row.name),
                 "href": f"/haeuser/{row.id}"} for row in found]})
        found = [row for row in await estate.units(conn, date.today(), query=query)][:6]
        if found:
            groups.append({"label": "Wohnungen & Mieter", "items": [
                {"title": f"{row.tenant} · {row.label}" if row.tenant else row.label, "sub": row.house_name,
                 "href": f"/wohnungen/{row.id}"} for row in found]})
        result = await docs.search(conn, query, limit=6)
        if result["rows"]:
            groups.append({"label": f"Dokumente ({fmt.number(result['total'])})", "items": [
                {"title": row.name, "sub": " · ".join(part for part in (row.house_name, row.unit_label) if part),
                 "href": f"/dokumente?q={quote(query)}&d={row.id}"} for row in result["rows"]]})
    return JSONResponse({"groups": groups})
