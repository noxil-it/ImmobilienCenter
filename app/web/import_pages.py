"""Buchungen importieren: Datei wählen, Vorschau, Übernahme. Die Vorschau speichert nichts."""

from datetime import date

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from app import estate, fmt, importer, ledger
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, csv_response, redirect, render

router = APIRouter(include_in_schema=False)
# Felder im Formular der Übernahme: je Zeile höchstens 18, dazu die des Formulars selbst
FORM_FIELDS = importer.MAX_ROWS * 20 + 20
SAMPLE_HEADER = ["Datum", "Haus", "Wohnung", "Art", "Bezeichnung", "Empfänger/Zahler", "Betrag", "Kaltmiete",
                 "Nebenkosten", "Heizung", "Mietmonat", "Kostenart", "Abrechnungsjahr", "Gutschrift"]


async def wide_form(request: Request, _session: Manager) -> None:
    """Das Formular der Übernahme hat mehr Felder als die 1000, die Starlette sonst liest. Diese Abhängigkeit läuft
    vor csrf_protect und liest es mit höherer Grenze; csrf_protect und die Route bekommen danach dasselbe Formular."""
    await request.form(max_fields=FORM_FIELDS)


async def _choices(conn, user, today: date) -> dict:
    """Was die Auswahlfelder der Vorschau brauchen: die Häuser, an denen der Benutzer Buchungen bearbeitet."""
    houses, units = await estate.choices(conn, today, scope=user.scope_of("buchungen", write=True),
                                         tenants=user.scope_of("objekt"))
    cost_types = (await conn.execute(text(
        "SELECT id, name FROM cost_types WHERE active AND allocable ORDER BY sort, name, id"))).all()
    return {"houses": houses, "units_by_house": estate.by_house(houses, units), "cost_types": cost_types}


async def _start(request: Request, session, error: str = "", status_code: int = 200):
    return await render(request, "import.html", {"rows": None, "error": error, "max_rows": importer.MAX_ROWS,
                                                 "max_mb": importer.MAX_BYTES >> 20},
                        session=session, active="bookings", status_code=status_code)


async def _preview(request: Request, session, conn, rows: list, kind: str, name: str, error: str = "",
                   status_code: int = 200):
    counts = {key: sum(1 for row in rows if row.state == key) for key in importer.STATES}
    return await render(request, "import.html", {
        **await _choices(conn, session.user, date.today()), "rows": rows, "kind": kind, "name": name, "error": error,
        "kinds": importer.KINDS, "states": importer.STATES, "counts": counts,
        "picked": sum(1 for row in rows if row.pick)}, session=session, active="bookings", status_code=status_code)


@router.get("/buchungen/import")
async def import_start(request: Request, session: Manager):
    return await _start(request, session)


@router.get("/buchungen/import/muster.csv")
async def import_sample(request: Request, session: Manager):
    """Kopfzeile und zwei Zeilen zum Ausfüllen; mit einem Haus und einer Wohnung aus dem Bestand, wenn es sie gibt."""
    scope, params = session.user.scope_of("buchungen", write=True), {}
    async with request.app.state.engine.connect() as conn:
        unit = (await conn.execute(text(
            "SELECT h.name AS house, u.label FROM units u JOIN houses h ON h.id = u.house_id "
            f"WHERE {scope.where('u.house_id', params)} ORDER BY h.name, u.sort, u.label, u.id LIMIT 1"), params)).one_or_none()
        house = unit.house if unit else (await conn.execute(text(
            f"SELECT h.name FROM houses h WHERE {scope.where('h.id', params)} ORDER BY h.name, h.id LIMIT 1"),
            params)).scalar_one_or_none()
        cost_type = (await conn.execute(text(
            "SELECT name FROM cost_types WHERE active AND allocable ORDER BY sort, name, id LIMIT 1"))).scalar_one_or_none()
    year = date.today().year
    house = house or "Musterstraße 1"
    return csv_response("Buchungen-Muster.csv", SAMPLE_HEADER, [
        [f"15.02.{year}", house, "", ledger.CATEGORIES["betriebskosten"][0], f"Bescheid {year - 1}", "Stadtkasse",
         "412,60", "", "", "", "", cost_type or "", year - 1, ""],
        [f"03.03.{year}", house, unit.label if unit else "WE 1", ledger.CATEGORIES["reparatur"][0],
         "Wasserhahn getauscht", "Sanitär Beispiel", "185,00", "", "", "", "", "", "", ""]])


@router.post("/buchungen/import/vorschau", dependencies=[Depends(csrf_protect)])
async def import_preview(request: Request, session: Manager):
    form = await request.form()
    upload = form.get("file")
    if not getattr(upload, "filename", ""):
        return await _start(request, session, "Bitte eine Datei wählen.", 422)
    data = await upload.read(importer.MAX_BYTES + 1)
    try:
        kind, rows = importer.read(data)
    except importer.Unreadable as exc:
        return await _start(request, session, str(exc), 422)
    async with request.app.state.engine.connect() as conn:
        scope = session.user.scope_of("buchungen", write=True)
        known = await importer.catalog(conn, scope=scope, tenants=session.user.scope_of("objekt"))
        if kind == "liste":
            importer.assign(rows, known)
        else:
            importer.suggest(rows, known)
        await importer.assess(conn, rows, known, scope=scope)
        return await _preview(request, session, conn, rows, kind, importer.clean(upload.filename, 100))


@router.post("/buchungen/import", dependencies=[Depends(wide_form), Depends(csrf_protect)])
async def import_apply(request: Request, session: Manager):
    """Die angehakten Zeilen buchen, alle oder keine: Passt eine nicht, steht die Vorschau wieder da."""
    form = await request.form()
    rows = importer.from_form(form)
    if not rows:
        return redirect("/buchungen/import", error="Die Vorschau ist nicht mehr lesbar. Bitte die Datei noch einmal wählen.")
    kind = str(form.get("kind") or "")
    kind = kind if kind in importer.KINDS else "liste"
    picked = [row for row in rows if row.pick]
    failed = 0
    scope = session.user.scope_of("buchungen", write=True)
    async with request.app.state.engine.connect() as conn:
        known = await importer.catalog(conn, scope=scope, tenants=session.user.scope_of("objekt"))
        for row in picked:
            try:
                await importer.book(conn, row, known, session.user.id, scope=scope)
            except (Invalid, ValueError) as exc:
                row.error = str(exc) if isinstance(exc, Invalid) else "Betrag oder Datum nicht lesbar"
                failed += 1
        if picked and not failed:
            await conn.commit()
        else:
            await conn.rollback()
            await importer.assess(conn, rows, known, scope=scope, pick=False)
            if not picked:
                message = "Keine Zeile ist angehakt."
            else:
                message = (f"Nichts gebucht: {fmt.number(failed)} {'Zeile hat' if failed == 1 else 'Zeilen haben'} "
                           "einen Fehler.")
            return await _preview(request, session, conn, rows, kind, importer.clean(form.get("name") or "", 100),
                                  message, 422)
    count = len(picked)
    return redirect("/buchungen", ok=f"{fmt.number(count)} {'Buchung' if count == 1 else 'Buchungen'} übernommen")
