"""Zähler: Übersicht der Zählerstände je Haus, Sammelerfassung eines Stichtags, Import einer Tabelle, Verlauf,
Stammdaten und Wechsel eines Zählers, Vorgänger nachträglich zuweisen."""

import asyncio
import re
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request

from app import access, charts, docs, estate, fmt, importer, meters
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, csv_response, env, redirect, render

router = APIRouter(include_in_schema=False)
YEARS, YEARS_MAX = 5, 10
# Felder im Formular der Übernahme eines Imports: je Stand eines (s_…), bei zwei Ständen in einer Zelle noch eines für
# den Ausbaustand (a_…), dazu die des Formulars selbst; das Formular „Neu bewerten“ der Vorschau hat je Zeile der
# Datei höchstens eines
IMPORT_FIELDS = 2 * meters.IMPORT_MAX_CELLS + 20
_IMPORT_FIELD = re.compile(r"([sa])_(\d{1,18})_(\d{4}-\d{2}-\d{2})")
_IMPORT_CHOICE = re.compile(r"z_(-?\d{1,9})")
PICK_LIMIT = 150  # so viele Dokumente des Hauses stehen als Beleg eines Wechsels zur Wahl

env.filters.update({"stand": meters.stand, "stand_input": meters.plain})
env.globals.update({"meter_kinds": meters.KINDS, "meter_title": meters.title, "meter_name": meters.name})


async def _house(conn, scope: access.Scope, house_id: int | None):
    """Das Haus aus Adresse oder Formular; 404 auch, wenn der Benutzer es nicht hat."""
    house = await estate.house(conn, house_id) if house_id is not None and scope.allows(house_id) else None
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


def _ahead(years: list[int], lines: list) -> int | None:
    """Das Jahr der Prognose: das nach den Jahren der Übersicht, wenn sich für einen Zähler eine ergibt."""
    year = years[-1] + 1 if years else None
    return year if year and any(year in line.guess for line in lines) else None


def _signed_amount(value: Decimal, unit: str) -> str:
    """Zuwachs als Zahl mit Vorzeichen und Einheit: +1,25 m³, −130 kWh. Je größer die Zahl, desto weniger Stellen."""
    size = abs(value)
    digits = 0 if size >= 100 else 1 if size >= 10 else 2
    text = fmt.number(value, digits)
    if digits and "," in text:
        text = text.rstrip("0").rstrip(",")
    plus = "+" if value > 0 and text.strip("0,") else ""
    return f"{plus}{text} {unit}".strip()


RATE_TOLERANCE = Decimal("0.02")  # so weit dürfen Zuwachs und Unterschied der Stände auseinanderliegen


def _growth(line, span: list[int]) -> tuple[int, list[tuple[int, Decimal]]] | None:
    """Wie der Zähler seit einem Ausgangsjahr gestiegen ist: (Ausgangsjahr, [(Jahr, Zuwachs seit dessen Ende)]).
    Der Zuwachs ist die Summe der Jahresverbräuche – so stimmt er auch über einen Zählerwechsel hinweg, bei dem der
    Stand neu beginnt. Ausgangsjahr ist das Jahr vor der letzten lückenlosen Folge von Jahren mit Verbrauch; liegt es
    vor den Jahren der Übersicht, ist es deren erstes Jahr (dessen eigener Verbrauch zählt dann nicht mit)."""
    known = [year for year in span if line.used[year] is not None]
    if not known:
        return None
    run = [known[-1]]
    for year in reversed(known[:-1]):
        if year != run[0] - 1:
            break
        run.insert(0, year)
    base = run[0] - 1
    if base not in span:
        base, run = run[0], run[1:]
    total, steps = Decimal(0), []
    for year in run:
        total += line.used[year]
        steps.append((year, total))
    return (base, steps) if steps else None


def _average(line, base: int, steps: list[tuple[int, Decimal]]) -> tuple[str, str]:
    """Der Durchschnitt je Jahr seit dem Ausgangsjahr: (Zuwachs als Zahl, Zuwachs des Stands in Prozent).
    Die Zahl ist der Zuwachs geteilt durch die Jahre – der mittlere Jahresverbrauch. Die Prozentzahl ist die
    gleichmäßige jährliche Rate vom ersten zum letzten Stand; sie hängt davon ab, wo der Zähler steht (ein neuer
    Zähler wächst in Prozent schneller), und entfällt, wenn die Stände nicht zum Zuwachs passen – nach einem
    Zählerwechsel beginnt der Stand neu."""
    last, total = steps[-1]
    years = last - base
    amount = _signed_amount(total / years, line.meter.unit)
    first_state, last_state = line.states.get(base), line.states.get(last)
    if not first_state or not last_state or first_state.value <= 0 or last_state.value <= 0:
        return amount, ""
    if abs((last_state.value - first_state.value) - total) > max(abs(total) * RATE_TOLERANCE, Decimal(1)):
        return amount, ""
    return amount, charts.signed_percent((float(last_state.value / first_state.value) ** (1 / years) - 1) * 100, 1)


ROW_TILES = 3  # so viele Diagramme stehen ungeteilt in einer Reihe
PLACE_SLOTS = 8  # so viele Wohnungen bekommen eine eigene Farbe (--ic-s1 … --ic-s8), weitere sind grau wie das Haus


def _stands(line, span: list[int]) -> tuple[list, set[int], set[int]]:
    """Die Stände des Zählers zum Ende der Jahre, die Stellen, an denen die Reihe neu ansetzt, und die Stellen, deren
    Stand geschätzt ist (line.guess). Die Reihe setzt neu an, wo der Unterschied der Stände nicht zum Verbrauch des
    Jahres passt – der Zähler wurde gewechselt, der Stand beginnt neu."""
    values, guessed = [], set()
    for index, year in enumerate(span):
        state, guess = line.states.get(year), line.guess.get(year)
        if state is None and guess is not None and guess.state is not None:
            guessed.add(index)
        values.append(state.value if state else guess.state if guess else None)
    breaks = set()
    for index in range(1, len(span)):
        used, guess = line.used.get(span[index]), line.guess.get(span[index])
        if used is None and guess is not None:
            used = guess.used
        if values[index] is None or values[index - 1] is None or used is None:
            continue
        if abs((values[index] - values[index - 1]) - used) > max(abs(used) * RATE_TOLERANCE, Decimal(1)):
            breaks.add(index)
    return values, breaks, guessed


def _trends(years: list[int], lines: list, ahead: int | None = None) -> dict | None:
    """Die Zählerstände des Hauses im Verlauf über die Jahre der Übersicht – dieselben Zahlen wie in der Tabelle.
    Je Zählerart ein kleines Diagramm (tiles), die Zähler des Hauses getrennt von denen der Wohnungen: So teilen
    sich nur Zähler eine Achse, die sich vergleichen lassen – ein Hauptzähler drückt die Wohnungen nicht an den
    Boden, m³ und kWh stehen nie auf einer Achse. Die Farbe gehört zur Wohnung, in jedem Diagramm dieselbe; die
    Zähler des Hauses sind grau. rows: die Diagramme in Reihen, wie sie nebeneinander stehen.
    Die Jahre beginnen ein Jahr vor dem ersten, in dem sich für irgendeinen Zähler ein Verbrauch ergibt.
    ahead: das Jahr der Prognose, es steht als letztes auf der Achse. Geschätzte Stände sind gestrichelt verbunden;
    Durchschnitt und Zuwachs rechnen nur mit gemessenen."""
    known = [year for year in years if any(line.used[year] is not None for line in lines)]
    span = [year for year in years if known and year >= known[0] - 1]
    if len(span) < 2:
        return None
    axis = [*span, ahead] if ahead else span
    # die Farbe hängt an der Wohnung, nicht daran, welche ihrer Zähler gerade einen Verlauf haben
    slots: dict[int, int] = {}
    for line in lines:
        if line.meter.unit_id is not None and line.meter.unit_id not in slots:
            slots[line.meter.unit_id] = len(slots) + 1 if len(slots) < PLACE_SLOTS else 0
    series, groups, places, marks = [], {}, {}, set()
    for line in lines:
        values, breaks, guessed = _stands(line, axis)
        if sum(value is not None for value in values) < 2:
            continue
        marks |= guessed
        meter = line.meter
        grown = _growth(line, span)
        amount, rate = _average(line, *grown) if grown else ("", "")
        slot = slots.get(meter.unit_id, 0)
        item = {"key": meter.id, "meter": meter, "slot": slot, "name": meters.name(meter),
                # im Diagramm seiner Art nennt sich der Zähler nach dem Ort: „WE 2 · Küche“, im Haus „Hauptzähler“
                "short": " · ".join(part for part in ((meter.unit_label or ""), meter.label.strip()) if part)
                         or meters.KINDS[meter.kind][0],
                "amount": amount, "rate": rate,
                "total": f"{_signed_amount(grown[1][-1][1], meter.unit)} seit Ende {grown[0]}" if grown else "",
                "states": [(year, ("≈ " if index in guessed else "") + meters.stand(value))
                           for index, (year, value) in enumerate(zip(axis, values, strict=True))]}
        series.append(item)
        groups.setdefault((meter.unit_id is not None, meter.kind, meter.unit), []).append((item, values, breaks, guessed))
        places.setdefault(meter.unit_label or "Haus", slot)
    if not series:
        return None
    order = list(meters.KINDS)
    tiles = []
    for (flats, kind, unit), rows in sorted(groups.items(), key=lambda pair: (pair[0][0], order.index(pair[0][1]))):
        chart = charts.lines([str(year) for year in axis], [(item["key"], *rest) for item, *rest in rows], zero=False)
        by_id = {item["key"]: item for item, *_ in rows}
        for drawn in chart["series"]:
            drawn["slot"] = by_id[drawn["key"]]["slot"]
        chart["slots"] = sorted({drawn["slot"] for drawn in chart["series"]})
        tiles.append({"title": meters.KINDS[kind][0], "where": "Wohnungen" if flats else "Haus", "unit": unit,
                      "chart": chart, "items": [item for item, *_ in rows]})
    # bis zu drei Diagramme stehen in einer Reihe; mehr teilen sich auf: oben das Haus, darunter die Wohnungen
    if len(tiles) <= ROW_TILES:
        rows = [tiles]
    else:
        rows = [row for row in ([tile for tile in tiles if tile["where"] == "Haus"],
                                [tile for tile in tiles if tile["where"] != "Haus"]) if row]
    return {"rows": rows, "series": series, "first": span[0], "last": span[-1],
            "ahead": ahead if ahead and len(axis) - 1 in marks else None, "guessed": bool(marks),
            "places": [(slot, place) for place, slot in places.items()]}


@router.get("/zaehler")
async def meter_overview(request: Request, session: Reader, haus: OptInt = None, jahre: OptInt = None):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        houses = await meters.summary(conn, scope=session.user.scope_of("zaehler"))
        if haus is None and len(houses) == 1:
            haus = houses[0].id
        house = next((row for row in houses if row.id == haus), None)
        if haus is not None and house is None:
            raise HTTPException(404, "Dieses Haus gibt es nicht.")
        years, lines = await _table(conn, haus, jahre or YEARS, today) if house else ([], [])
    ahead = _ahead(years, lines)
    return await render(request, "meters.html", {
        "houses": houses, "house": house, "years": years, "lines": lines, "trend": _trends(years, lines, ahead),
        "ahead": ahead, "guessed": any(year in line.guess for line in lines for year in (*years, ahead)),
        "filters": {"haus": haus, "jahre": len(years) if len(years) != YEARS else None}},
        session=session, active="meters")


@router.get("/zaehler/export")
async def meter_export(request: Request, session: Reader, haus: int, jahre: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        house = await _house(conn, session.user.scope_of("zaehler"), haus)
        years, lines = await _table(conn, haus, jahre or YEARS, date.today())
    header = ["Wohnung", "Zähler", "Zählernummer", "Einheit"]
    for year in years:
        header += [f"Stand {year}", f"Verbrauch {year}"]
    rows = []
    for line in lines:  # nach einem Zählerwechsel eine Zeile für die ganze Reihe, mit Vermerk
        meter = line.meter
        row = [meter.unit_label or "Haus", meters.title(meter), meter.number, meter.unit]
        for year in years:
            state = line.states[year]
            row += [meters.plain(state.value) if state else "", meters.plain(line.used[year])]
        notes = [line.note, *(f"{year}: {gap}" for year, gap in line.gaps.items() if year in years)]
        rows.append([*row, fmt.day(line.last.read_on) if line.last else "",
                     meters.plain(line.last.value) if line.last else "",
                     fmt.day(meter.removed_on) if meter.removed_on else "", " · ".join(note for note in notes if note)])
    return csv_response(f"Zählerstände {house.name}.csv",
                        [*header, "Letzte Ablesung", "Letzter Stand", "Ausgebaut", "Vermerk"], rows)


# --- Sammelerfassung ------------------------------------------------------------------------------------------------

@router.get("/zaehler/ablesung")
async def sheet_page(request: Request, session: Manager, haus: OptInt = None, stichtag: str = ""):
    try:
        read_on = fmt.parse_date(stichtag) or date.today()
    except ValueError:
        read_on = date.today()
    async with request.app.state.engine.connect() as conn:
        house = await _house(conn, session.user.scope_of("zaehler", write=True), haus)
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
        house = await _house(conn, session.user.scope_of("zaehler", write=True), fmt.digits(raw_house))
        try:
            read_on = fmt.parse_date(form.get("read_on"))
        except ValueError as exc:
            error = str(exc)
        for key, raw in form.items():
            if key.startswith("v_") and fmt.digits(key[2:]) is not None and str(raw).strip():
                try:
                    values[int(key[2:])] = fmt.parse_decimal(raw)
                except ValueError as exc:
                    errors[int(key[2:])] = str(exc)
        await access.require_all(conn, session.user.scope_of("zaehler", write=True), "meter", values)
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
                "values": {int(key[2:]): str(raw) for key, raw in form.items()
                           if key.startswith("v_") and fmt.digits(key[2:]) is not None},
                "error": message}, session=session, active="meters", status_code=422)
    if not saved:
        return redirect(f"/zaehler/ablesung?haus={house.id}&stichtag={read_on.isoformat()}",
                        error="Es ist kein neuer Stand eingetragen.")
    return redirect(f"/zaehler?haus={house.id}",
                    ok=f"{'Ein Stand' if saved == 1 else f'{saved} Stände'} zum {fmt.day(read_on)} gespeichert.")


# --- Import einer Tabelle „Zähler × Datum“ --------------------------------------------------------------------------

async def wide_form(request: Request, _session: Manager) -> None:
    """Das Formular der Übernahme hat je Stand ein Feld, mehr als die 1000, die Starlette sonst liest. Diese
    Abhängigkeit läuft vor csrf_protect und liest es mit höherer Grenze; danach bekommen alle dasselbe Formular."""
    await request.form(max_fields=IMPORT_FIELDS)


def _count(number: int, one: str, many: str) -> str:
    return f"{fmt.number(number)} {one if number == 1 else many}"


async def _import_start(request: Request, session, conn, house_id: int | None, error: str = "", status_code: int = 200):
    houses = await meters.summary(conn, scope=session.user.scope_of("zaehler", write=True))
    if house_id is None and len(houses) == 1:
        house_id = houses[0].id
    return await render(request, "meter_import.html", {
        "houses": houses, "house": next((row for row in houses if row.id == house_id), None), "grid": None,
        "error": error, "max_mb": importer.MAX_BYTES >> 20, "max_cells": meters.IMPORT_MAX_CELLS},
        session=session, active="meters", status_code=status_code)


@router.get("/zaehler/import")
async def import_start(request: Request, session: Manager, haus: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        if haus is not None:
            await _house(conn, session.user.scope_of("zaehler", write=True), haus)
        return await _import_start(request, session, conn, haus)


@router.get("/zaehler/import/muster.csv")
async def import_sample(request: Request, session: Manager, haus: int):
    """Die Zähler des Hauses als Zeilen, die vorhandenen Stichtage als Spalten, mit den erfassten Ständen."""
    async with request.app.state.engine.connect() as conn:
        house = await _house(conn, session.user.scope_of("zaehler", write=True), haus)
        header, rows = await meters.import_sample(conn, haus)
    return csv_response(f"Zählerstände {house.name} Muster.csv", header, rows)


@router.post("/zaehler/import/vorschau", dependencies=[Depends(wide_form), Depends(csrf_protect)])
async def import_preview(request: Request, session: Manager):
    """Datei lesen und bewerten; gespeichert wird nichts. Aus der Vorschau kommt statt der Datei die gelesene
    Tabelle zurück (Feld table), mit den Zeilen, die von Hand einem Zähler zugeordnet sind (z_<Zeile>)."""
    form = await request.form()
    raw_house = str(form.get("house") or "")
    upload, stored = form.get("file"), form.get("table")
    async with request.app.state.engine.connect() as conn:
        if fmt.digits(raw_house) is None:
            return await _import_start(request, session, conn, None, "Bitte ein Haus wählen.", 422)
        house = await _house(conn, session.user.scope_of("zaehler", write=True), fmt.digits(raw_house))
        try:
            if getattr(upload, "filename", ""):
                # im eigenen Thread: Eine große Excel-Datei hielte sonst alle anderen Anfragen auf
                grid = await asyncio.to_thread(meters.import_read, await upload.read(importer.MAX_BYTES + 1))
                name = importer.clean(upload.filename, 100)
            elif isinstance(stored, str) and stored:
                grid, name = meters.import_load(stored), importer.clean(form.get("name"), 100)
            else:
                return await _import_start(request, session, conn, house.id, "Bitte eine Datei wählen.", 422)
        except importer.Unreadable as exc:
            return await _import_start(request, session, conn, house.id, str(exc), 422)
        chosen = {int(found[1]): int(raw) for key, raw in form.items()
                  if (found := _IMPORT_CHOICE.fullmatch(key)) and isinstance(raw, str) and re.fullmatch(r"\d{1,18}", raw)}
        await access.require_all(conn, session.user.scope_of("zaehler", write=True), "meter", chosen.values())
        await meters.import_check(conn, house.id, grid, chosen)
        counts = grid.counts()
        table = grid.dump()
        return await render(request, "meter_import.html", {
            "house": house, "grid": grid, "counts": counts, "states": meters.IMPORT_STATES,
            "name": name, "take": counts["neu"] + counts["geaendert"],
            "unknown": sum(1 for row in grid.rows if row.meter is None),
            "manual": sum(1 for row in grid.rows if row.manual), "chosen": chosen,
            # die Tabelle für „Neu bewerten“; ist sie dafür zu groß, bleibt es bei der Zuordnung aus der Datei
            "table": table if len(table) <= importer.MAX_BYTES else "",
            "choices": await meters.import_choices(conn, house.id),
            "refused": [(row, cell) for row in grid.rows if row.meter is not None
                        for cell in row.cells.values() if cell.state == "abgelehnt"]},
            session=session, active="meters")


@router.post("/zaehler/import", dependencies=[Depends(wide_form), Depends(csrf_protect)])
async def import_apply(request: Request, session: Manager):
    """Die Stände der Vorschau übernehmen, in einer Transaktion. Geprüft wird noch einmal gegen den Bestand."""
    form = await request.form()
    raw_house = str(form.get("house") or "")
    values, finals = {}, {}
    try:
        for key, raw in form.items():
            found = _IMPORT_FIELD.fullmatch(key)
            if found:
                target = values if found[1] == "s" else finals
                target[int(found[2]), date.fromisoformat(found[3])] = fmt.parse_decimal(str(raw))
    except ValueError:
        values = {}
    async with request.app.state.engine.begin() as conn:
        house = await _house(conn, session.user.scope_of("zaehler", write=True), fmt.digits(raw_house))
        back = f"/zaehler/import?haus={house.id}"
        await access.require_all(conn, session.user.scope_of("zaehler", write=True), "meter", [meter_id for meter_id, _ in (*values, *finals)])
        if not values or any(value is None for value in (*values.values(), *finals.values())):
            return redirect(back, error="Die Vorschau enthält keine neuen Stände. Bitte die Datei noch einmal wählen.")
        try:
            counts = await meters.import_save(conn, house.id, values, session.user.id, finals)
        except Invalid as exc:
            return redirect(back, error=str(exc))
    saved = counts["neu"] + counts["geaendert"]
    if not saved:
        return redirect(back, error="Kein Stand übernommen: Die Stände passen nicht mehr zum Bestand.")
    parts = [_count(saved, "Stand übernommen", "Stände übernommen")]
    if counts["geaendert"]:
        parts.append(f"{fmt.number(counts['geaendert'])} davon geändert")
    if counts["abgelehnt"]:
        parts.append(f"{fmt.number(counts['abgelehnt'])} abgelehnt")
    return redirect(f"/zaehler?haus={house.id}", ok=", ".join(parts) + ".")


# --- Zähler anlegen und ändern --------------------------------------------------------------------------------------

async def _form_context(conn, user, today: date) -> dict:
    houses, units = await estate.choices(conn, today, scope=user.scope_of("zaehler", write=True),
                                         tenants=user.scope_of("objekt"))
    return {"houses": houses, "units_by_house": estate.by_house(houses, units),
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
        context = await _form_context(conn, session.user, date.today())
    return await render(request, "meter_form.html", {**context, "meter": None, "f": values,
                                                     "back": f"/zaehler?haus={haus}" if haus else "/zaehler"},
                        session=session, active="meters")


@router.get("/zaehler/{meter_id}/bearbeiten")
async def meter_edit(request: Request, session: Manager, meter_id: int):
    async with request.app.state.engine.connect() as conn:
        meter = await _meter(conn, meter_id)
        context = await _form_context(conn, session.user, date.today())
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
                conn, meter_id, scope=session.user.scope_of("zaehler", write=True), house_id=target if kind == "h" else None, unit_id=target if kind == "u" else None,
                kind=str(form.get("kind") or ""), label=str(form.get("label") or ""),
                number=str(form.get("number") or ""), unit=str(form.get("unit") or ""),
                installed_on=fmt.parse_date(form.get("installed_on")), removed_on=fmt.parse_date(form.get("removed_on")),
                calibrated_until=fmt.parse_date(form.get("calibrated_until")), note=str(form.get("note") or ""))
        except (Invalid, ValueError) as exc:
            context = await _form_context(conn, session.user, date.today())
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
                   swap: dict | None = None, link: dict | None = None, error: str = "", status_code: int = 200):
    """Seite eines Zählers. values: Eingabe der Ablesung nach einem Fehler; swap: die des Zählerwechsels; link: die
    zum Vorgänger."""
    can = session.user.edits("zaehler", meter.house_id)
    scope = session.user.scope_of("zaehler", write=can)
    rows = await meters.readings(conn, meter.id, scope=scope)
    previous = await meters.get(conn, meter.replaces_id) if meter.replaces_id else None
    successor = await meters.get(conn, meter.replaced_by) if meter.replaced_by else None
    open_final, open_initial, open_before = await meters.swap_open(conn, meter)
    if values is None:
        # ein ausgebauter Zähler nimmt nur noch Stände bis zum Ausbau: Das Feld steht auf diesem Tag
        day = min(meter.removed_on, date.today()) if meter.removed_on else date.today()
        values = ({"reading": editing.id, "read_on": editing.read_on.isoformat(), "value": meters.plain(editing.value),
                   "note": editing.note} if editing else {"read_on": day.isoformat()})
    linking = link is not None
    if link is None:
        link = {"final": meters.plain(meter.swap_final), "initial": meters.plain(meter.swap_initial),
                "document_id": str(meter.swap_document_id or "")}
    return await render(request, "meter.html", {
        "meter": meter, "rows": rows, "f": values, "error": error, "open_final": open_final,
        "open_initial": open_initial, "open_before": open_before, "previous": previous, "successor": successor,
        "swap_document": await meters.swap_document(conn, meter, successor, scope=scope),
        "candidates": await meters.predecessors(conn, meter) if can and previous is None else [],
        # ein vorhandenes Dokument als Beleg wählen: Modul Dokumente
        "documents": await docs.pick_list(conn, meter.house_id, limit=PICK_LIMIT, scope=scope.documents) if can else [],
        "can": can,
        "v": link, "linking": linking,
        "w": swap if swap is not None else {"on": date.today().isoformat(), "initial": "0"}, "swapping": swap is not None},
        session=session, active="meters", status_code=status_code)


@router.get("/zaehler/{meter_id}")
async def meter_page(request: Request, session: Reader, meter_id: int, ablesung: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        meter = await _meter(conn, meter_id)
        editing = (await meters.reading(conn, ablesung)
                   if ablesung and session.user.edits("zaehler", meter.house_id) else None)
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


@router.post("/zaehler/{meter_id}/wechsel", dependencies=[Depends(csrf_protect)])
async def meter_replace(request: Request, session: Manager, meter_id: int):
    """Zählerwechsel: alten Zähler ausbauen, neuen mit Einbaustand anlegen; danach steht der neue da."""
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        meter = await _meter(conn, meter_id)
        try:
            await access.require_document(conn, session.user.scope_of("zaehler", write=True), fmt.parse_int(form.get("document_id")))
            new_id = await meters.replace(
                conn, meter_id, on=fmt.parse_date(form.get("on")), installed_on=fmt.parse_date(form.get("installed_on")),
                final=fmt.parse_decimal(form.get("final")), number=str(form.get("number") or ""),
                initial=fmt.parse_decimal(form.get("initial")),
                calibrated_until=fmt.parse_date(form.get("calibrated_until")), user_id=session.user.id,
                document_id=fmt.parse_int(form.get("document_id")))
        except (Invalid, ValueError) as exc:
            return await _history(request, session, conn, meter, swap=dict(form), error=str(exc), status_code=422)
    return redirect(f"/zaehler/{new_id}", ok="Der Zähler ist gewechselt.")


@router.post("/zaehler/{meter_id}/vorgaenger", dependencies=[Depends(csrf_protect)])
async def meter_link(request: Request, session: Manager, meter_id: int):
    """Vorgänger nachträglich zuweisen (Feld previous); hat der Zähler schon einen, die Angaben zum Wechsel
    speichern: Ausbau- und Einbaustand ohne Datum, Beleg."""
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        meter = await _meter(conn, meter_id)
        try:
            scope = session.user.scope_of("zaehler", write=True)
            # ein Beleg, den der Benutzer nicht sehen darf, steht nicht in seiner Auswahl: Er bleibt am Wechsel.
            # Ohne das Modul Dokumente hat das Formular keine Auswahl: Dann bleibt der Beleg, wie er ist
            current = meter.swap_document_id if meter.replaces_id else None
            document_id = (await access.kept_document(conn, scope, fmt.parse_int(form.get("document_id")), current)
                           if "document_id" in form else current)
            if meter.replaces_id is None:
                if scope.limited and fmt.parse_int(form.get("previous")) is not None:
                    await access.require(conn, scope, "meter", fmt.parse_int(form.get("previous")))
                await meters.link(conn, meter_id, fmt.parse_int(form.get("previous")), document_id=document_id)
            else:  # ein Stand, dessen Feld fehlt (der Tag ist bekannt), bleibt, wie er ist
                await meters.swap_save(
                    conn, meter_id, document_id=document_id,
                    final=fmt.parse_decimal(form.get("final")) if "final" in form else meter.swap_final,
                    initial=fmt.parse_decimal(form.get("initial")) if "initial" in form else meter.swap_initial)
        except (Invalid, ValueError) as exc:
            return await _history(request, session, conn, meter, link=dict(form), error=str(exc), status_code=422)
    return redirect(f"/zaehler/{meter_id}", ok="Der Zählerwechsel ist gespeichert." if meter.replaces_id
                    else "Der Vorgänger ist zugewiesen.")


@router.post("/zaehler/{meter_id}/vorgaenger/loesen", dependencies=[Depends(csrf_protect)])
async def meter_unlink(request: Request, session: Manager, meter_id: int):
    async with request.app.state.engine.begin() as conn:
        await _meter(conn, meter_id)
        try:
            await meters.unlink(conn, meter_id)
        except Invalid as exc:
            return redirect(f"/zaehler/{meter_id}", error=str(exc))
    return redirect(f"/zaehler/{meter_id}", ok="Die Verbindung zum Vorgänger ist gelöst.")


@router.post("/zaehler/{meter_id}/ablesung/{reading_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def reading_delete(request: Request, session: Manager, meter_id: int, reading_id: int):
    async with request.app.state.engine.begin() as conn:
        await meters.delete_reading(conn, meter_id, reading_id)
    return redirect(f"/zaehler/{meter_id}", ok="Die Ablesung ist gelöscht.")
