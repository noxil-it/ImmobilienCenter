"""Nebenkostenabrechnung: Liste, Assistent in vier Schritten, PDF je Mietverhältnis, Katalog der Kostenarten."""

import asyncio
import logging
from datetime import date
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import docs, estate, fmt, nk, nkpdf, shares, stammdaten
from app.auth.deps import csrf_protect
from app.estate import Invalid
from app.web.common import Manager, OptInt, Reader, redirect, render
from shared import smb

router = APIRouter(include_in_schema=False)
log = logging.getLogger("ic.nk")
STEPS = ((1, "Zeitraum & Objekt"), (2, "Kosten erfassen"), (3, "Verteilung prüfen"), (4, "Vorschau & Abschluss"))


async def _statement(conn, statement_id: int):
    row = await nk.statement(conn, statement_id)
    if row is None:
        raise HTTPException(404, "Diese Abrechnung gibt es nicht.")
    return row


def _preview(result: nk.Result, positions: list) -> dict:
    """Vorschau je Wohnung für die Seite und für die Antwort beim Speichern der Positionen."""
    rows = result.unit_rows()
    total = sum((fmt.dec(p.amount) for p in positions if p.allocable), Decimal(0))
    other = sum((fmt.dec(p.amount) for p in positions if not p.allocable), Decimal(0))
    return {
        "rows": [{"label": row["label"], "tenants": ", ".join(row["tenants"]) or "Leerstand",
                  "costs": fmt.eur2(row["costs"]), "advances": fmt.eur2(row["advances"]),
                  "balance": fmt.signed(row["balance"]), "credit": row["balance"] >= 0,
                  "vacant": not row["tenants"]} for row in rows],
        "total": fmt.eur2(total), "other": fmt.eur2(other), "vacancy": fmt.eur2(result.vacancy),
        "has_vacancy": result.vacancy != 0, "warnings": result.warnings,
        "sum_costs": fmt.eur2(sum((row["costs"] for row in rows), Decimal(0))),
        "sum_advances": fmt.eur2(sum((row["advances"] for row in rows), Decimal(0))),
        "sum_balance": fmt.signed(sum((row["balance"] for row in rows), Decimal(0))),
    }


@router.get("/nebenkosten")
async def statements(request: Request, session: Reader, haus: OptInt = None, jahr: OptInt = None):
    today = date.today()
    async with request.app.state.engine.connect() as conn:
        rows = await nk.statements(conn)
        houses = await estate.houses(conn, today)
    year = jahr if jahr and 1990 <= jahr <= today.year + 1 else today.year - 1
    return await render(request, "nk_list.html", {
        "statements": [(row, nk.deadline(row.period_end)) for row in rows], "houses": houses,
        "f": {"house_id": haus or "", "start": date(year, 1, 1).isoformat(), "end": date(year, 12, 31).isoformat()},
    }, session=session, active="nk")


@router.post("/nebenkosten", dependencies=[Depends(csrf_protect)])
async def statement_create(request: Request, session: Manager):
    form = await request.form()
    try:
        house_id = fmt.parse_int(form.get("house_id"))
        if house_id is None:
            raise Invalid("Bitte ein Haus wählen.")
        async with request.app.state.engine.begin() as conn:
            if await estate.house(conn, house_id) is None:
                raise Invalid("Dieses Haus gibt es nicht.")
            statement_id = await nk.create(conn, house_id=house_id, start=fmt.parse_date(form.get("start")),
                                           end=fmt.parse_date(form.get("end")), user_id=session.user.id)
    except (Invalid, ValueError) as exc:
        return redirect("/nebenkosten", error=str(exc) if isinstance(exc, Invalid) else "Der Zeitraum ist nicht lesbar.")
    return redirect(f"/nebenkosten/{statement_id}?schritt=2", ok="Der Entwurf ist angelegt.")


# --- Katalog der Kostenarten -----------------------------------------------------------------------------------------

@router.get("/nebenkosten/kostenarten")
async def cost_types(request: Request, session: Reader):
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT c.*, (SELECT count(*) FROM nk_positions p WHERE p.cost_type_id = c.id) AS used "
            "FROM cost_types c ORDER BY c.sort, c.name"))).all()
    return await render(request, "cost_types.html", {"cost_types": rows}, session=session, active="nk")


@router.post("/nebenkosten/kostenarten", dependencies=[Depends(csrf_protect)])
async def cost_type_save(request: Request, session: Manager):
    form = await request.form()
    name = str(form.get("name") or "").strip()[:120]
    key = str(form.get("dist_key") or "")
    cost_type_id = fmt.parse_int(form.get("id")) if str(form.get("id") or "").isdigit() else None
    if not name or key not in nk.KEYS:
        return redirect("/nebenkosten/kostenarten", error="Bitte Bezeichnung und Umlageschlüssel angeben.")
    values = {"name": name, "key": key, "allocable": bool(form.get("allocable")), "active": bool(form.get("active")),
              "id": cost_type_id}
    try:
        async with request.app.state.engine.begin() as conn:
            if cost_type_id is None:
                await conn.execute(text(
                    "INSERT INTO cost_types (name, dist_key, allocable, active, sort) VALUES (:name, :key, :allocable, "
                    "true, (SELECT coalesce(max(sort), 0) + 10 FROM cost_types))"), values)
            else:
                await conn.execute(text(
                    "UPDATE cost_types SET name = :name, dist_key = :key, allocable = :allocable, active = :active "
                    "WHERE id = :id"), values)
    except IntegrityError:
        return redirect("/nebenkosten/kostenarten", error=f"Eine Kostenart „{name}“ gibt es schon.")
    return redirect("/nebenkosten/kostenarten", ok="Die Kostenart ist gespeichert.")


@router.post("/nebenkosten/kostenarten/{cost_type_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def cost_type_delete(request: Request, session: Manager, cost_type_id: int):
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("DELETE FROM cost_types WHERE id = :id"), {"id": cost_type_id})
    return redirect("/nebenkosten/kostenarten", ok="Die Kostenart ist gelöscht.")


# --- Assistent -------------------------------------------------------------------------------------------------------

@router.get("/nebenkosten/{statement_id}")
async def wizard(request: Request, session: Reader, statement_id: int, schritt: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        row = await _statement(conn, statement_id)
        closed = row.status == "abgeschlossen"
        step = 4 if closed else (schritt if schritt in (1, 2, 3, 4) else row.step)
        positions = await nk.positions(conn, statement_id)
        result = await nk.compute(conn, row)
        context: dict = {"statement": row, "step": step, "steps": STEPS, "closed": closed, "positions": positions,
                         "result": result, "preview": _preview(result, positions), "deadline": nk.deadline(row.period_end),
                         "missing": sum(1 for p in positions if p.amount and p.document_id is None)}
        if step == 2:
            booked = await nk.booked(conn, row.house_id, row.period_start, row.period_end)
            catalog = (await conn.execute(text(
                "SELECT id, name, dist_key, allocable FROM cost_types WHERE active ORDER BY sort, name"))).all()
            context["items"] = [{
                "id": p.id, "name": p.name, "key": p.dist_key, "amount": fmt.number(p.amount, 2) if p.amount else "",
                "allocable": p.allocable, "document_id": p.document_id, "document_name": p.document_name or "",
                "cost_type_id": p.cost_type_id,
                "booked": fmt.number(booked[p.cost_type_id]["total"], 2) if p.cost_type_id in booked else "",
            } for p in positions]
            used = {p.cost_type_id for p in positions}
            context["catalog"] = [{"id": c.id, "name": c.name, "key": c.dist_key, "allocable": c.allocable}
                                  for c in catalog if c.id not in used]
            context["has_booked"] = bool(booked)
        if step == 3:
            units = (await conn.execute(text(
                "SELECT id, label, area, mea FROM units WHERE house_id = :h ORDER BY sort, label"),
                {"h": row.house_id})).all()
            values = {(v.position_id, v.unit_id): v.value for v in await conn.execute(text(
                "SELECT v.position_id, v.unit_id, v.value FROM nk_values v JOIN nk_positions p ON p.id = v.position_id "
                "WHERE p.statement_id = :s"), {"s": statement_id})}
            context.update({"units": units, "values": values,
                            "per_unit": [p for p in positions if p.dist_key in nk.PER_UNIT_KEYS and p.allocable]})
        if step == 4:
            context["results"] = (await conn.execute(text(
                "SELECT r.*, u.label AS unit_label FROM nk_results r JOIN units u ON u.id = r.unit_id "
                "WHERE r.statement_id = :s ORDER BY u.sort, u.label, r.id"), {"s": statement_id})).all() if closed else []
            context["store_target"] = await _store_target(conn, row.house_id)
    return await render(request, "nk.html", context, session=session, active="nk")


@router.post("/nebenkosten/{statement_id}/positionen", dependencies=[Depends(csrf_protect)])
async def positions_save(request: Request, session: Manager, statement_id: int):
    """Positionen des Entwurfs speichern (die Seite schickt sie nach jeder Änderung) und die Vorschau neu rechnen."""
    try:
        payload = await request.json()
        items = payload["items"]
        if not isinstance(items, list) or len(items) > 200 or not all(isinstance(item, dict) for item in items):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"detail": "Die Angaben sind nicht lesbar."}, status_code=400)
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return JSONResponse({"detail": "Die Abrechnung ist abgeschlossen."}, status_code=409)
        await nk.save_positions(conn, statement_id, items)
        await conn.execute(text("UPDATE nk_statements SET step = greatest(step, 2) WHERE id = :id"), {"id": statement_id})
        positions = await nk.positions(conn, statement_id)
        result = await nk.compute(conn, row)
    return JSONResponse({"ids": [item.get("id") for item in items if str(item.get("name") or "").strip()],
                         "preview": _preview(result, positions),
                         "missing": sum(1 for p in positions if p.amount and p.document_id is None)})


@router.post("/nebenkosten/{statement_id}/uebernehmen", dependencies=[Depends(csrf_protect)])
async def take_booked(request: Request, session: Manager, statement_id: int):
    """Beträge und Belege aus den Buchungen des Zeitraums in die Positionen übernehmen (Betriebskosten mit Kostenart)."""
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        booked = await nk.booked(conn, row.house_id, row.period_start, row.period_end)
        count = 0
        for position in await nk.positions(conn, statement_id):
            found = booked.get(position.cost_type_id)
            if found:
                await conn.execute(text(
                    "UPDATE nk_positions SET amount = :a, document_id = coalesce(:d, document_id) WHERE id = :id"),
                    {"a": found["total"], "d": found["document_id"], "id": position.id})
                count += 1
    return redirect(f"/nebenkosten/{statement_id}?schritt=2",
                    ok=f"{count} {'Position' if count == 1 else 'Positionen'} aus den Buchungen übernommen.")


@router.get("/nebenkosten/{statement_id}/belege")
async def receipts(request: Request, session: Reader, statement_id: int, q: str = ""):
    async with request.app.state.engine.connect() as conn:
        row = await _statement(conn, statement_id)
        found = await docs.pick_list(conn, row.house_id, q[:100])
    return JSONResponse({"items": [{"id": doc.id, "name": doc.name,
                                    "sub": " · ".join(part for part in (doc.unit_label, fmt.day(doc.doc_date) if doc.doc_date else "") if part)}
                                   for doc in found]})


@router.post("/nebenkosten/{statement_id}/werte", dependencies=[Depends(csrf_protect)])
async def values_save(request: Request, session: Manager, statement_id: int):
    """Schritt 3: Verbrauch oder Betrag je Wohnung, dazu die Art der Vorauszahlungen."""
    form = await request.form()
    values: dict[tuple[int, int], Decimal] = {}
    try:
        for name, raw in form.items():
            if name.startswith("v_"):
                _, position_id, unit_id = name.split("_")
                values[(int(position_id), int(unit_id))] = fmt.parse_decimal(str(raw), default=Decimal(0))
    except ValueError as exc:
        return redirect(f"/nebenkosten/{statement_id}?schritt=3", error=str(exc))
    mode = "ist" if form.get("advance_mode") == "ist" else "soll"
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        await nk.save_values(conn, statement_id, values)
        target = 4 if form.get("weiter") else 3
        await conn.execute(text(
            "UPDATE nk_statements SET advance_mode = :m, step = greatest(step, :step) WHERE id = :id"),
            {"m": mode, "step": target, "id": statement_id})
    return redirect(f"/nebenkosten/{statement_id}?schritt={target}", ok=None if form.get("weiter") else "Gespeichert.")


async def _store_target(conn, house_id: int):
    """Die schreibbare Freigabe mit einem Ordner für dieses Haus, in der Abrechnungen abgelegt werden können."""
    return (await conn.execute(text(
        "SELECT s.*, f.folder FROM share_folders f JOIN shares s ON s.id = f.share_id WHERE f.house_id = :h "
        "AND s.writable AND s.purpose = 'haeuser' ORDER BY s.id LIMIT 1"), {"h": house_id})).one_or_none()


async def _receipt_list(conn, row) -> list | None:
    return await nk.positions(conn, row.id) if row.opt_receipts else None


@router.get("/nebenkosten/{statement_id}/pdf/{lease_id}")
async def pdf(request: Request, session: Reader, statement_id: int, lease_id: int):
    """Die Abrechnung eines Mietverhältnisses als PDF, mit dem Stand von jetzt (Vorschau)."""
    async with request.app.state.engine.connect() as conn:
        row = await _statement(conn, statement_id)
        result = await nk.compute(conn, row)
        share = next((item for item in result.tenants if item.lease_id == lease_id), None)
        if share is None:
            raise HTTPException(404, "Dieses Mietverhältnis gehört nicht zur Abrechnung.")
        sender = await stammdaten.sender(conn)
        listing = await _receipt_list(conn, row)
    data = await asyncio.to_thread(nkpdf.render, row, share, result, sender, receipts=listing)
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(docs.safe_name(nkpdf.file_name(row, share)))}"})


@router.post("/nebenkosten/{statement_id}/abschliessen", dependencies=[Depends(csrf_protect)])
async def finalize(request: Request, session: Manager, statement_id: int):
    """Abrechnung abschließen: Ergebnis je Mietverhältnis festhalten, PDFs erzeugen und als Dokumente der Wohnungen
    ablegen; auf Wunsch zusätzlich im Ordner des Hauses auf der Freigabe."""
    form = await request.form()
    state = request.app.state
    stored, failed = 0, ""
    async with state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        await conn.execute(text(
            "UPDATE nk_statements SET opt_pdf = :pdf, opt_receipts = :receipts, opt_store = :store WHERE id = :id"),
            {"pdf": bool(form.get("opt_pdf")), "receipts": bool(form.get("opt_receipts")),
             "store": bool(form.get("opt_store")), "id": statement_id})
        row = await _statement(conn, statement_id)
        result = await nk.compute(conn, row)
        if not result.tenants:
            return redirect(f"/nebenkosten/{statement_id}?schritt=4",
                            error="Im Zeitraum gibt es kein Mietverhältnis; es gibt nichts abzurechnen.")
        sender = await stammdaten.sender(conn)
        listing = await _receipt_list(conn, row)
        target = await _store_target(conn, row.house_id) if row.opt_store else None
        year = str(row.period_end.year)
        for share in result.tenants:
            document_id = None
            if row.opt_pdf:
                data = await asyncio.to_thread(nkpdf.render, row, share, result, sender, receipts=listing)
                name = nkpdf.file_name(row, share)
                document_id = await docs.store(conn, state.settings.upload_dir, name=name, data=data,
                                               house_id=row.house_id, unit_id=share.unit_id, category="abrechnung",
                                               doc_date=date.today(), user_id=session.user.id)
                if target is not None and not failed:
                    try:
                        await asyncio.to_thread(smb.write_file, shares.target(target, state.box),
                                                f"{target.folder}/Nebenkosten/{year}/{docs.safe_name(name)}", data)
                        stored += 1
                    except Exception as exc:  # noqa: BLE001 - die Abrechnung steht auch ohne die Kopie auf der Freigabe
                        failed = str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)
                        log.warning("Ablage auf der Freigabe fehlgeschlagen: %s", failed)
            await conn.execute(text(
                "INSERT INTO nk_results (statement_id, unit_id, lease_id, tenant, days, costs, advances, balance, "
                "document_id) VALUES (:s, :u, :l, :t, :days, :costs, :advances, :balance, :d)"),
                {"s": statement_id, "u": share.unit_id, "l": share.lease_id, "t": share.tenant, "days": share.days,
                 "costs": share.costs, "advances": share.advances, "balance": share.balance, "d": document_id})
        await conn.execute(text(
            "UPDATE nk_statements SET status = 'abgeschlossen', step = 4, finalized_at = now() WHERE id = :id"),
            {"id": statement_id})
        if stored:
            await shares.request_scan(conn, target.id)
    count = len(result.tenants)
    message = f"Die Abrechnung ist abgeschlossen: {count} {'Mietverhältnis' if count == 1 else 'Mietverhältnisse'}."
    if stored:
        message += f" {stored} PDF auf der Freigabe abgelegt."
    if failed:
        return redirect(f"/nebenkosten/{statement_id}", error=f"{message} Die Ablage auf der Freigabe ist fehlgeschlagen: {failed}")
    return redirect(f"/nebenkosten/{statement_id}", ok=message)


@router.post("/nebenkosten/{statement_id}/oeffnen", dependencies=[Depends(csrf_protect)])
async def reopen(request: Request, session: Manager, statement_id: int):
    """Abschluss zurücknehmen: Die erzeugten PDFs und das festgehaltene Ergebnis entfallen, der Entwurf bleibt."""
    state = request.app.state
    async with state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "abgeschlossen":
            return redirect(f"/nebenkosten/{statement_id}")
        generated = [r.document_id for r in await conn.execute(text(
            "SELECT document_id FROM nk_results WHERE statement_id = :s AND document_id IS NOT NULL"), {"s": statement_id})]
        await conn.execute(text("DELETE FROM nk_results WHERE statement_id = :s"), {"s": statement_id})
        for document_id in generated:
            await docs.delete(conn, state.settings.upload_dir, document_id)
        await conn.execute(text(
            "UPDATE nk_statements SET status = 'entwurf', finalized_at = NULL WHERE id = :id"), {"id": statement_id})
    return redirect(f"/nebenkosten/{statement_id}?schritt=2", ok="Die Abrechnung ist wieder ein Entwurf.")


@router.post("/nebenkosten/{statement_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def statement_delete(request: Request, session: Manager, statement_id: int):
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}", error="Abgeschlossene Abrechnungen bitte zuerst wieder öffnen.")
        await conn.execute(text("DELETE FROM nk_statements WHERE id = :id"), {"id": statement_id})
    return redirect("/nebenkosten", ok="Der Entwurf ist gelöscht.")
