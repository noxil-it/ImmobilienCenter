"""Übersicht, Statistiken, Fristen und der Schnellzugriff.

Übersicht, Fristen und Schnellzugriff sind zusammengesetzt (access.MIXED): Geldzahlen und Diagramm gehören zu den
Buchungen, die Abrechnungen in der Tabelle der Nebenkosten zu den Nebenkosten, „Vermietet“, Häuser, Wohnungen, Mieter und die eigenen Termine zum Objekt, Dokumente zu den Dokumenten,
jeder Hinweis zu seinem Modul (app/hints.py). Die Statistiken sind Modul buchungen; Fläche, Belegung und Mieter stehen
dort nur mit dem Modul Objekt am Haus."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import access, charts, docs, estate, fmt, hints, ledger, nk
from app.auth.deps import csrf_protect
from app.web.common import Manager, OptInt, PeriodKey, Reader, _query, csv_response, redirect, render

router = APIRouter(include_in_schema=False)
ZERO = Decimal(0)
CHART_YEARS = 3
CHART_GROUPS = 12
BOOKINGS = "/buchungen"  # dorthin führt ein Klick auf eine Säule


async def _trend(conn, own: access.Scope, period: ledger.Period, *, house_id=None, unit_id=None) -> dict:
    """Einnahmen und Ausgaben über den Zeitraum: je Monat, bei mehr als zwei Jahren je Jahr."""
    months = fmt.months_in(period.start, period.end)
    place = {"haus": house_id if not unit_id else None, "wohnung": unit_id}  # ein Klick öffnet die Buchungen dazu
    if len(months) <= 24:
        rows = await ledger.by_month(conn, period.start, period.end, scope=own, house_id=house_id, unit_id=unit_id)
        long = len(months) > 12
        groups = [(fmt.MONTHS_SHORT[month.month - 1] + (f" {month:%y}" if long and month.month == 1 else ""),
                   fmt.month_name(month), [totals.income, totals.expenses],
                   BOOKINGS + _query(place, jahr=month.year, monat=month.month)) for month, totals in rows]
        unit = "Monat"
    else:
        rows = await ledger.by_year(conn, scope=own, house_id=house_id, unit_id=unit_id, first=period.start.year,
                                    last=period.end.year, since=period.start, until=period.end)
        groups = [(str(year), str(year), [totals.income, totals.expenses], BOOKINGS + _query(place, jahr=year))
                  for year, totals in rows]
        unit = "Jahr"
    return {**charts.bars(groups, ["Einnahmen", "Ausgaben"]), "unit": unit}


def _label_only(row, **blank):
    """Ein Haus oder eine Wohnung als bloße Beschriftung: Was zum Modul Objekt gehört (blank), ist geleert."""
    return SimpleNamespace(**{**row._mapping, **blank})


@router.get("/")
async def overview(request: Request, session: Reader, zeitraum: PeriodKey):
    today, user = date.today(), session.user
    own, objects = user.scope_of("buchungen"), user.scope_of("objekt")  # Geld und Diagramm; Häuser und Belegung
    statements = user.scope_of("nebenkosten")
    async with request.app.state.engine.connect() as conn:
        period = ledger.period(zeitraum, today, await ledger.earliest(conn, scope=own))
        now = await ledger.totals(conn, period.start, period.end, scope=own)
        before = await ledger.totals(conn, *period.before, scope=own) if period.before else None
        counts = await estate.counts(conn, today, scope=objects)
        # die Tabelle der Häuser: jedes, an dem er Buchungen oder das Objekt hat; je Zeile nur, was dazugehört
        everything = [house if objects.allows(house.id)
                      else _label_only(house, units=0, occupied=0, cold=ZERO, zip="", city="")
                      for house in await estate.houses(conn, today, scope=user.scope)]
        houses = [house for house in everything if objects.allows(house.id) or own.allows(house.id)]
        costs = await nk.by_house(conn, period.start, period.end, scope=statements, money=own)
        per_house = await ledger.by_house(conn, period.start, period.end, scope=own)
        trend = await _trend(conn, own, period)
        notes = await hints.items(conn, today, scope=user.scope, of=user.scope_of)
        params: dict = {}
        any_house = (await conn.execute(text(
            f"SELECT EXISTS (SELECT 1 FROM houses h WHERE {user.scope.where('h.id', params)})"), params)).scalar_one()
    return await render(request, "overview.html", {
        "period": period, "now": now, "before": before, "counts": counts, "trend": trend, "any_house": any_house,
        "change": {key: ledger.change(getattr(now, key), getattr(before, key)) if before else None
                  for key in ("income", "expenses", "result")},
        "houses": [(house, per_house.get(house.id, ledger.Totals())) for house in houses],
        # Nebenkosten: jedes Haus, an dem er Buchungen oder Abrechnungen hat, sobald es zu einem davon etwas gibt
        "nk_total": nk.overall(list(costs.values())),
        "nk": [(house, costs.get(house.id, nk.Balance())) for house in everything
               if own.allows(house.id) or statements.allows(house.id)] if costs else [],
        "cold_due": sum((house.cold for house in houses), ZERO),
        "hints": notes[:6], "hint_count": len(notes),
    }, session=session, active="overview")


async def _stats(conn, user, today: date, zeitraum: str, haus: int | None, wohnung: int | None) -> dict:
    own, objects = user.scope_of("buchungen"), user.scope_of("objekt")
    # ohne das Modul Objekt am Haus bleiben Haus und Wohnung Beschriftung: keine Fläche, Belegung, Miete, kein Mieter
    houses = [item if objects.allows(item.id) else _label_only(item, area=ZERO, units=0, occupied=0, cold=ZERO)
              for item in await estate.houses(conn, today, scope=own)]
    unit = await estate.unit(conn, wohnung, today) if wohnung else None
    if unit is not None and not own.allows(unit.house_id):
        unit = None
    if unit is not None:
        haus = unit.house_id
        if not objects.allows(haus):
            unit = _label_only(unit, area=ZERO, tenant=None)
    house = next((item for item in houses if item.id == haus), None)
    if house is None:
        haus = wohnung = unit = None
    period = ledger.period(zeitraum, today, await ledger.earliest(conn, haus, scope=own))  # Jahre des gewählten Hauses
    scope = "wohnung" if unit else ("haus" if house else "gesamt")
    totals = await ledger.totals(conn, period.start, period.end, scope=own, house_id=haus,
                                 unit_id=unit.id if unit else None)
    before = (await ledger.totals(conn, *period.before, scope=own, house_id=haus, unit_id=unit.id if unit else None)
              if period.before else None)
    last_year = today.year
    years = list(range(last_year - CHART_YEARS + 1, last_year + 1))
    units = await estate.units(conn, today, scope=own, house_id=haus) if house else []
    if house and not objects.allows(haus):
        units = [_label_only(item, area=ZERO, tenant=None, occupied=False, cold=None) for item in units]
    named = bool(house) and objects.allows(haus)
    compare_chart = None
    rows: list[dict] = []
    if scope == "gesamt":
        area = sum((item.area for item in houses), ZERO)
        per_year = await ledger.by_house_year(conn, years[0], years[-1], scope=own)
        per_house = await ledger.by_house(conn, period.start, period.end, scope=own)
        compare_chart = charts.bars(
            [(item.name, item.name, [per_year.get((item.id, year), ledger.Totals()).result for year in years],
              f"{BOOKINGS}?haus={item.id}") for item in houses[:CHART_GROUPS]], [str(year) for year in years])
        for item in houses:
            sums = per_house.get(item.id, ledger.Totals())
            rows.append({"href": f"/statistiken?haus={item.id}&zeitraum={period.key}", "name": item.name,
                         "sub": f"{item.units} Wohnungen" if objects.allows(item.id) else "", "area": item.area,
                         "totals": sums,
                         "per_area": sums.result / item.area if item.area else None,
                         "occupied": item.occupied, "units": item.units, "named": objects.allows(item.id)})
    elif scope == "haus":
        area = house.area
        per_unit = await ledger.by_unit(conn, haus, period.start, period.end)
        yearly = {year: await ledger.by_unit(conn, haus, date(year, 1, 1), date(year, 12, 31)) for year in years}
        compare_chart = charts.bars(
            [(item.label, item.label, [yearly[year].get(item.id, ledger.Totals()).result for year in years],
              f"{BOOKINGS}?wohnung={item.id}") for item in units[:CHART_GROUPS]], [str(year) for year in years])
        for item in units:
            sums = per_unit.get(item.id, ledger.Totals())
            rows.append({"href": f"/statistiken?wohnung={item.id}&zeitraum={period.key}", "name": item.label,
                         "sub": (item.tenant if item.occupied else "Leerstand") if named else "", "area": item.area,
                         "totals": sums,
                         "per_area": sums.result / item.area if item.area else None,
                         "cold_area": item.cold / item.area if item.occupied and item.cold and item.area else None})
        shared = per_unit.get(None)
        if shared and (shared.income or shared.expenses):
            rows.append({"href": None, "name": "Ganzes Haus", "sub": "nicht einer Wohnung zugeordnet", "area": None,
                         "totals": shared, "per_area": None, "cold_area": None})
    else:
        area = unit.area
    by_year = await ledger.by_year(conn, scope=own, house_id=haus, unit_id=unit.id if unit else None, last=today.year)
    by_year = [row for row in by_year if row[0] >= period.years[-1]]  # jedes Jahr seit dem ersten der Auswertung
    costs = charts.shares([(label, totals.group(key)) for key, label in ledger.COST_GROUPS.items()])
    return {
        "period": period, "scope": scope, "houses": houses, "house": house, "unit": unit, "units": units,
        "totals": totals, "before": before, "area": area, "years": years, "compare_chart": compare_chart,
        "rows": rows, "by_year": by_year, "costs": costs,
        "trend": await _trend(conn, own, period, house_id=haus, unit_id=unit.id if unit else None),
        "per_area": totals.result / area if area else None,
        "change": {key: ledger.change(getattr(totals, key), getattr(before, key)) if before else None
                  for key in ("income", "expenses", "result")},
    }


@router.get("/statistiken")
async def stats(request: Request, session: Reader, zeitraum: PeriodKey, haus: OptInt = None, wohnung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        context = await _stats(conn, session.user, date.today(), zeitraum, haus, wohnung)
    return await render(request, "stats.html", context, session=session, active="stats")


@router.get("/statistiken/export")
async def stats_export(request: Request, session: Reader, zeitraum: PeriodKey, haus: OptInt = None,
                       wohnung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        data = await _stats(conn, session.user, date.today(), zeitraum, haus, wohnung)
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
async def reminders(request: Request, session: Reader, dokument: OptInt = None, wohnung: OptInt = None,
                    bearbeiten: OptInt = None):
    """Hinweise und eigene Termine. dokument, wohnung: das Formular für einen neuen Termin ist damit vorbelegt;
    bearbeiten: das Formular zeigt diesen Termin zum Ändern."""
    today, user, params = date.today(), session.user, {}
    scope = user.scope_of("objekt")  # die eigenen Termine gehören zum Objekt
    async with request.app.state.engine.connect() as conn:
        notes = await hints.items(conn, today, scope=user.scope, of=user.scope_of)
        # Termine der Häuser des Benutzers (die ohne Haus nur für alle Häuser); das Dokument ist ein Verweis
        own = (await conn.execute(text(
            "SELECT r.id, r.title, r.due_on, r.house_id, r.unit_id, r.repeat_months, r.note, r.done_at, "
            "d.id AS document_id, h.name AS house_name, u.label AS unit_label, d.name AS document_name, "
            "d.house_id AS document_house_id FROM reminders r "
            "LEFT JOIN houses h ON h.id = r.house_id LEFT JOIN units u ON u.id = r.unit_id "
            f"LEFT JOIN documents d ON d.id = r.document_id AND {scope.where('d.house_id', params)} "
            f"WHERE {scope.where('r.house_id', params)} "
            "ORDER BY (r.done_at IS NOT NULL), r.due_on, r.id LIMIT 200"), params)).all()
        write = user.scope_of("objekt", write=True)
        houses, units = (await estate.choices(conn, today, scope=write, tenants=write) if user.edits("objekt")
                         else ([], []))
        edit = next((row for row in own if row.id == bearbeiten and user.edits("objekt", row.house_id)), None)
        # ein neuer Termin zu einem Dokument: Modul Dokumente (dokument hat need() geprüft)
        params = {"id": dokument or (edit.document_id if edit else None)}
        document = (await conn.execute(text(
            "SELECT d.id, d.name, d.house_id, d.unit_id FROM documents d WHERE d.id = :id "
            f"AND {(user.scope_of('dokumente') if dokument else scope).where('d.house_id', params)}"),
            params)).one_or_none() if dokument or (edit and edit.document_id) else None
        # zum Verknüpfen: die Dokumente des Hauses, an dem der Termin hängt – mit dem Modul Dokumente dort
        choices = (await conn.execute(text(
            "SELECT d.id, d.name FROM documents d WHERE d.house_id = :h AND (CAST(:u AS bigint) IS NULL OR d.unit_id = :u "
            "OR d.unit_id IS NULL) ORDER BY coalesce(d.doc_date, d.mtime::date, d.added_at::date) DESC NULLS LAST, "
            "d.name, d.id LIMIT 400"), {"h": edit.house_id, "u": edit.unit_id})).all() \
            if edit and edit.house_id and user.can("dokumente", edit.house_id) else []
    if edit:
        unit_id, house_id = edit.unit_id, edit.house_id
    else:
        unit_id, house_id = (document.unit_id, document.house_id) if document else (wohnung, None)
    return await render(request, "reminders.html", {
        "hints": notes, "own": own, "houses": houses, "document": document, "edit": edit, "choices": choices,
        "units_by_house": estate.by_house(houses, units),
        "target": f"u:{unit_id}" if unit_id else (f"h:{house_id}" if house_id else "")}, session=session,
        active="overview")


async def _reminder_values(conn, scope: access.Scope, form, reminder_id: int | None = None) -> dict | None:
    """Die Angaben eines Termins aus dem Formular; None, wenn Bezeichnung oder Datum fehlen (oder wer nur einzelne
    Häuser hat, keins davon gewählt hat). Ein fremdes Haus, eine fremde Wohnung oder ein fremdes Dokument: 404."""
    title = str(form.get("title") or "").strip()[:160]
    try:
        due = fmt.parse_date(form.get("due_on"))
        repeat = fmt.parse_int(form.get("repeat_months"))
    except ValueError:
        return None
    if not title or due is None:
        return None
    kind, _, number = str(form.get("target") or "").partition(":")
    target = fmt.digits(number)
    unit_id = target if kind == "u" else None
    house_id = target if kind == "h" else None
    if unit_id is not None:
        house_id = (await conn.execute(text("SELECT house_id FROM units WHERE id = :u"),
                                       {"u": unit_id})).scalar_one_or_none()
    document_id = fmt.digits(form.get("document_id"))
    if scope.limited:
        if target is None:
            return None
        scope.check(house_id)
        current = (await conn.execute(text("SELECT document_id FROM reminders WHERE id = :id"),
                                      {"id": reminder_id})).scalar_one_or_none() if reminder_id else None
        document_id = await access.kept_document(conn, scope, document_id, current)
    return {"t": title, "d": due, "h": house_id, "u": unit_id, "doc": document_id,
            "r": repeat if repeat and 0 < repeat <= 120 else None, "n": str(form.get("note") or "").strip()[:500]}


def _reminder_error(session) -> str:
    return ("Bitte Bezeichnung, Datum und ein Haus oder eine Wohnung angeben." if session.user.limited
            else "Bitte Bezeichnung und Datum angeben.")


@router.post("/fristen", dependencies=[Depends(csrf_protect)])
async def reminder_create(request: Request, session: Manager):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        values = await _reminder_values(conn, session.user.scope_of("objekt", write=True), form)
        if values is None:
            return redirect("/fristen", error=_reminder_error(session))
        await conn.execute(text(
            "INSERT INTO reminders (title, due_on, house_id, unit_id, document_id, repeat_months, note) VALUES (:t, :d, "
            "(SELECT id FROM houses WHERE id = :h), (SELECT id FROM units WHERE id = :u), "
            "(SELECT id FROM documents WHERE id = :doc), :r, :n)"), values)
    return redirect("/fristen", ok="Der Termin ist eingetragen.")


@router.post("/fristen/{reminder_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def reminder_update(request: Request, session: Manager, reminder_id: int):
    """Einen bestehenden Termin ändern: Bezeichnung, Datum, Wiederholung, Notiz, Haus oder Wohnung, Dokument."""
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        values = await _reminder_values(conn, session.user.scope_of("objekt", write=True), form, reminder_id)
        if values is None:
            return redirect(f"/fristen?bearbeiten={reminder_id}#neu", error=_reminder_error(session))
        changed = await conn.execute(text(
            "UPDATE reminders SET title = :t, due_on = :d, house_id = (SELECT id FROM houses WHERE id = :h), "
            "unit_id = (SELECT id FROM units WHERE id = :u), document_id = (SELECT id FROM documents WHERE id = :doc), "
            "repeat_months = :r, note = :n WHERE id = :id"), {**values, "id": reminder_id})
        if not changed.rowcount:
            raise HTTPException(404, "Diesen Termin gibt es nicht.")
    return redirect("/fristen", ok="Der Termin ist geändert.")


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
    user = session.user
    groups, scope, params = [], user.scope_of("objekt"), {"q": like}  # Häuser, Wohnungen und Mieter: Modul Objekt
    library = user.scope_of("dokumente")
    async with request.app.state.engine.connect() as conn:
        found = (await conn.execute(text(
            "SELECT h.id, h.name, h.street, h.city FROM houses h WHERE (h.name ILIKE :q OR h.street ILIKE :q "
            f"OR h.city ILIKE :q) AND {scope.where('h.id', params)} ORDER BY h.name, h.id LIMIT 5"), params)).all()
        if found:
            groups.append({"label": "Häuser", "items": [
                {"title": row.name, "sub": ", ".join(part for part in (row.street, row.city) if part and part != row.name),
                 "href": f"/haeuser/{row.id}"} for row in found]})
        found = [row for row in await estate.units(conn, date.today(), scope=scope, query=query)][:6]
        if found:
            groups.append({"label": "Wohnungen & Mieter", "items": [
                {"title": f"{row.tenant} · {row.label}" if row.tenant else row.label, "sub": row.house_name,
                 "href": f"/wohnungen/{row.id}"} for row in found]})
        result = await docs.search(conn, query, scope=library, limit=6, bookings=user.scope_of("buchungen"))
        if result["rows"]:
            groups.append({"label": f"Dokumente ({fmt.number(result['total'])})", "items": [
                {"title": row.name, "sub": " · ".join(part for part in (row.house_name, row.unit_label) if part),
                 "href": f"/dokumente?q={quote(query)}&d={row.id}"} for row in result["rows"]]})
    return JSONResponse({"groups": groups})
