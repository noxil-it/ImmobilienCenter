"""Zähler: Übersicht der Zählerstände je Haus, Sammelerfassung eines Stichtags, Verlauf und Stammdaten eines Zählers."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request

from app import estate, fmt, meters
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, csv_response, env, redirect, render

router = APIRouter(include_in_schema=False)
YEARS, YEARS_MAX = 5, 10

env.filters.update({"stand": meters.stand, "stand_input": meters.plain})
env.globals.update({"meter_kinds": meters.KINDS, "meter_title": meters.title})


async def _house(conn, house_id: int | None):
    house = await estate.house(conn, house_id) if house_id is not None else None
    if house is None:
        raise HTTPException(404, "Dieses Haus gibt es nicht.")
    return house


async def _meter(conn, meter_id: int):
    meter = await meters.get(conn, meter_id)
    if meter is None:
        raise HTTPException(404, "Diesen Zähler gibt es nicht.")
    return meter


async def _table(conn, house_id: int, count: int, today: date) -> tuple[list[int], list]:
    """Jahre und Zeilen der Übersicht: die letzten count Jahre bis zum Vorjahr; das laufende Jahr kommt dazu,
    sobald es für einen Zähler einen Stand zu seinem Ende gibt."""
    count = min(max(count, 1), YEARS_MAX)
    years = list(range(today.year - count, today.year + 1))
    lines = await meters.overview(conn, house_id, years)
    years = years[1:] if any(line.states[today.year] for line in lines) else years[:-1]
    return years, lines


@router.get("/zaehler")
async def meter_overview(request: Request, session: Reader, haus: OptInt = None, jahre: OptInt = None):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        houses = await meters.summary(conn)
        if haus is None and len(houses) == 1:
            haus = houses[0].id
        house = next((row for row in houses if row.id == haus), None)
        if haus is not None and house is None:
            raise HTTPException(404, "Dieses Haus gibt es nicht.")
        years, lines = await _table(conn, haus, jahre or YEARS, today) if house else ([], [])
    return await render(request, "meters.html", {
        "houses": houses, "house": house, "years": years, "lines": lines,
        "filters": {"haus": haus, "jahre": len(years) if len(years) != YEARS else None}},
        session=session, active="meters")


@router.get("/zaehler/export")
async def meter_export(request: Request, session: Reader, haus: int, jahre: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        house = await _house(conn, haus)
        years, lines = await _table(conn, haus, jahre or YEARS, date.today())
    header = ["Wohnung", "Zähler", "Zählernummer", "Einheit"]
    for year in years:
        header += [f"Stand {year}", f"Verbrauch {year}"]
    rows = []
    for line in lines:
        meter = line.meter
        row = [meter.unit_label or "Haus", meters.title(meter), meter.number, meter.unit]
        for year in years:
            state = line.states[year]
            row += [meters.plain(state.value) if state else "", meters.plain(line.used[year])]
        rows.append([*row, fmt.day(line.last.read_on) if line.last else "",
                     meters.plain(line.last.value) if line.last else "",
                     fmt.day(meter.removed_on) if meter.removed_on else ""])
    return csv_response(f"Zählerstände {house.name}.csv", [*header, "Letzte Ablesung", "Letzter Stand", "Ausgebaut"], rows)


# --- Sammelerfassung ------------------------------------------------------------------------------------------------

@router.get("/zaehler/ablesung")
async def sheet_page(request: Request, session: Manager, haus: OptInt = None, stichtag: str = ""):
    try:
        read_on = fmt.parse_date(stichtag) or date.today()
    except ValueError:
        read_on = date.today()
    async with request.app.state.engine.connect() as conn:
        house = await _house(conn, haus)
        entries = await meters.sheet(conn, house.id, read_on)
    return await render(request, "meter_sheet.html", {"house": house, "read_on": read_on, "entries": entries,
                                                      "values": {}, "errors": {}},
                        session=session, active="meters")


@router.post("/zaehler/ablesung", dependencies=[Depends(csrf_protect)])
async def sheet_save(request: Request, session: Manager):
    form = await request.form()
    raw_house = str(form.get("house") or "")
    read_on, error, errors, values, saved = None, "", {}, {}, 0
    async with request.app.state.engine.begin() as conn:
        house = await _house(conn, int(raw_house) if raw_house.isdigit() else None)
        try:
            read_on = fmt.parse_date(form.get("read_on"))
        except ValueError as exc:
            error = str(exc)
        for key, raw in form.items():
            if key.startswith("v_") and key[2:].isdigit() and str(raw).strip():
                try:
                    values[int(key[2:])] = fmt.parse_decimal(raw)
                except ValueError as exc:
                    errors[int(key[2:])] = str(exc)
        if not (error or errors):
            try:  # geprüft wird alles vor dem ersten Schreiben: nach einer Ablehnung ist nichts gespeichert
                saved = await meters.save_readings(conn, house.id, read_on, values, session.user.id)
            except meters.Rejected as exc:
                errors = exc.by_meter
            except Invalid as exc:
                error = str(exc)
        if error or errors:
            count = len(errors)
            message = error or f"{'Ein Stand passt' if count == 1 else f'{count} Stände passen'} nicht. Gespeichert ist nichts."
            entries = await meters.sheet(conn, house.id, read_on or date.today())
            return await render(request, "meter_sheet.html", {
                "house": house, "read_on": read_on or date.today(), "entries": entries, "errors": errors,
                "values": {int(key[2:]): str(raw) for key, raw in form.items() if key.startswith("v_") and key[2:].isdigit()},
                "error": message}, session=session, active="meters", status_code=422)
    if not saved:
        return redirect(f"/zaehler/ablesung?haus={house.id}&stichtag={read_on.isoformat()}",
                        error="Es ist kein neuer Stand eingetragen.")
    return redirect(f"/zaehler?haus={house.id}",
                    ok=f"{'Ein Stand' if saved == 1 else f'{saved} Stände'} zum {fmt.day(read_on)} gespeichert.")


# --- Zähler anlegen und ändern --------------------------------------------------------------------------------------

async def _form_context(conn, today: date) -> dict:
    units = await estate.units(conn, today)
    houses = await estate.houses(conn, today)
    return {"houses": houses, "units_by_house": {house.id: [unit for unit in units if unit.house_id == house.id]
                                                 for house in houses},
            "kind_units": {key: entry[1] for key, entry in meters.KINDS.items()}}


def _meter_form(meter) -> dict:
    return {"target": f"u:{meter.unit_id}" if meter.unit_id else f"h:{meter.house_id}", "kind": meter.kind,
            "label": meter.label, "number": meter.number, "unit": meter.unit, "note": meter.note,
            "installed_on": meter.installed_on.isoformat() if meter.installed_on else "",
            "removed_on": meter.removed_on.isoformat() if meter.removed_on else "",
            "calibrated_until": meter.calibrated_until.isoformat() if meter.calibrated_until else ""}


@router.get("/zaehler/neu")
async def meter_new(request: Request, session: Manager, haus: OptInt = None, wohnung: OptInt = None):
    values = {"target": f"u:{wohnung}" if wohnung else (f"h:{haus}" if haus else ""), "kind": "wasser_kalt",
              "unit": meters.KINDS["wasser_kalt"][1]}
    async with request.app.state.engine.connect() as conn:
        context = await _form_context(conn, date.today())
    return await render(request, "meter_form.html", {**context, "meter": None, "f": values,
                                                     "back": f"/zaehler?haus={haus}" if haus else "/zaehler"},
                        session=session, active="meters")


@router.get("/zaehler/{meter_id}/bearbeiten")
async def meter_edit(request: Request, session: Manager, meter_id: int):
    async with request.app.state.engine.connect() as conn:
        meter = await _meter(conn, meter_id)
        context = await _form_context(conn, date.today())
    return await render(request, "meter_form.html", {**context, "meter": meter, "f": _meter_form(meter),
                                                     "back": f"/zaehler/{meter.id}"},
                        session=session, active="meters")


async def _meter_save(request: Request, session, meter_id: int | None):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        meter = await _meter(conn, meter_id) if meter_id else None
        try:
            kind, _, number = str(form.get("target") or "").partition(":")
            target = fmt.parse_int(number) if kind in ("h", "u") else None
            saved = await meters.save(
                conn, meter_id, house_id=target if kind == "h" else None, unit_id=target if kind == "u" else None,
                kind=str(form.get("kind") or ""), label=str(form.get("label") or ""),
                number=str(form.get("number") or ""), unit=str(form.get("unit") or ""),
                installed_on=fmt.parse_date(form.get("installed_on")), removed_on=fmt.parse_date(form.get("removed_on")),
                calibrated_until=fmt.parse_date(form.get("calibrated_until")), note=str(form.get("note") or ""))
        except (Invalid, ValueError) as exc:
            context = await _form_context(conn, date.today())
            return await render(request, "meter_form.html", {
                **context, "meter": meter, "f": dict(form), "error": str(exc),
                "back": f"/zaehler/{meter.id}" if meter else "/zaehler"},
                session=session, active="meters", status_code=422)
        house_id = (await meters.get(conn, saved)).house_id
    if meter_id:
        return redirect(f"/zaehler/{saved}", ok="Der Zähler ist gespeichert.")
    return redirect(f"/zaehler?haus={house_id}", ok="Der Zähler ist angelegt.")


@router.post("/zaehler/neu", dependencies=[Depends(csrf_protect)])
async def meter_create(request: Request, session: Manager):
    return await _meter_save(request, session, None)


@router.post("/zaehler/{meter_id}/bearbeiten", dependencies=[Depends(csrf_protect)])
async def meter_update(request: Request, session: Manager, meter_id: int):
    return await _meter_save(request, session, meter_id)


@router.post("/zaehler/{meter_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def meter_delete(request: Request, session: Manager, meter_id: int):
    async with request.app.state.engine.begin() as conn:
        meter = await _meter(conn, meter_id)
        await meters.delete(conn, meter_id)
    return redirect(f"/zaehler?haus={meter.house_id}", ok="Der Zähler ist gelöscht.")


# --- Verlauf eines Zählers ------------------------------------------------------------------------------------------

async def _history(request: Request, session, conn, meter, *, values: dict | None = None, editing=None,
                   error: str = "", status_code: int = 200):
    rows = await meters.readings(conn, meter.id)
    if values is None:
        values = ({"reading": editing.id, "read_on": editing.read_on.isoformat(), "value": meters.plain(editing.value),
                   "note": editing.note} if editing else {"read_on": date.today().isoformat()})
    return await render(request, "meter.html", {"meter": meter, "rows": rows, "f": values, "error": error},
                        session=session, active="meters", status_code=status_code)


@router.get("/zaehler/{meter_id}")
async def meter_page(request: Request, session: Reader, meter_id: int, ablesung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        meter = await _meter(conn, meter_id)
        editing = await meters.reading(conn, ablesung) if ablesung and session.user.has("verwalter") else None
        if editing is not None and editing.meter_id != meter.id:
            editing = None
        return await _history(request, session, conn, meter, editing=editing)


@router.post("/zaehler/{meter_id}/ablesung", dependencies=[Depends(csrf_protect)])
async def reading_save(request: Request, session: Manager, meter_id: int):
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        meter = await _meter(conn, meter_id)
        try:
            await meters.save_reading(
                conn, meter_id, fmt.parse_date(form.get("read_on")), fmt.parse_decimal(form.get("value")),
                str(form.get("note") or ""), session.user.id, reading_id=fmt.parse_int(form.get("reading")))
        except (Invalid, ValueError) as exc:
            return await _history(request, session, conn, meter, values=dict(form), error=str(exc), status_code=422)
    return redirect(f"/zaehler/{meter_id}", ok="Die Ablesung ist gespeichert.")


@router.post("/zaehler/{meter_id}/ablesung/{reading_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def reading_delete(request: Request, session: Manager, meter_id: int, reading_id: int):
    async with request.app.state.engine.begin() as conn:
        await meters.delete_reading(conn, meter_id, reading_id)
    return redirect(f"/zaehler/{meter_id}", ok="Die Ablesung ist gelöscht.")
