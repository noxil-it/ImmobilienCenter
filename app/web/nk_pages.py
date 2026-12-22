"""Nebenkostenabrechnung: Liste, Assistent in vier Schritten, PDF je Mietverhältnis, Katalog der Kostenarten.

Modul nebenkosten. Die Zahlen der Abrechnung gehören dazu, auch wo sie aus Flächen, Mietzeiten und Vorauszahlungen
gerechnet sind. Aus anderen Modulen kommt nur mit deren Recht am Haus dazu: die Namen der Mieter, das Schreiben je
Mietverhältnis und der Abschluss (objekt), die Vorauszahlungen als Mietstand (objekt, bearbeiten), gebuchte Beträge
und ihre Übernahme (buchungen), Verbrauch aus Zählerständen (zaehler), die Auswahl vorhandener Dokumente und der
Ordner des Hauses auf dem Speicherort (dokumente). Belege an Positionen und die Schreiben am Ergebnis sind Verweise."""

import asyncio
import logging
from datetime import date
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import access, claims, docs, estate, fmt, meters, nk, nkpdf, shares, stammdaten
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


HIDDEN = "vermietet"  # steht statt des Namens, wenn der Benutzer das Modul Objekt an dem Haus nicht hat


async def _compute(conn, row, user) -> nk.Result:
    """Die Rechnung für die Anzeige: ohne das Modul Objekt am Haus ohne die Namen der Mieter."""
    result = await nk.compute(conn, row)
    if not user.can("objekt", row.house_id):
        for share in result.shares:
            if share.lease_id is not None:
                share.tenant = HIDDEN
    return result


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
        rows = await nk.statements(conn, scope=session.user.scope_of("nebenkosten"))
        houses, _ = await estate.choices(conn, today, scope=session.user.scope_of("nebenkosten", write=True),
                                         tenants=access.NONE)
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
            scope = session.user.scope_of("nebenkosten", write=True)
            await access.require(conn, scope, "house", house_id)
            if await estate.house(conn, house_id) is None:
                raise Invalid("Dieses Haus gibt es nicht.")
            manual = bool(form.get("manual"))
            statement_id = await nk.create(conn, scope=scope, house_id=house_id, start=fmt.parse_date(form.get("start")),
                                           end=fmt.parse_date(form.get("end")), user_id=session.user.id, manual=manual)
    except (Invalid, ValueError) as exc:
        return redirect("/nebenkosten", error=str(exc) if isinstance(exc, Invalid) else "Der Zeitraum ist nicht lesbar.")
    if manual:
        return redirect(f"/nebenkosten/{statement_id}")
    return redirect(f"/nebenkosten/{statement_id}?schritt=2", ok="Der Entwurf ist angelegt.")


# --- Katalog der Kostenarten -----------------------------------------------------------------------------------------

@router.get("/nebenkosten/kostenarten")
async def cost_types(request: Request, session: Reader, haus: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT c.*, (SELECT count(*) FROM nk_positions p WHERE p.cost_type_id = c.id) AS used "
            "FROM cost_types c ORDER BY c.sort, c.name, c.id"))).all()
        houses, _ = await estate.choices(conn, date.today(), scope=session.user.scope_of("nebenkosten"),
                                         tenants=access.NONE)
        house = next((item for item in houses if item.id == haus), None)
        keys = await nk.house_keys(conn, house.id) if house else {}
    return await render(request, "cost_types.html", {"cost_types": rows, "houses": houses, "house": house,
                                                     "house_keys": keys}, session=session, active="nk")


@router.post("/nebenkosten/kostenarten/haus/{house_id}", dependencies=[Depends(csrf_protect)])
async def house_keys_save(request: Request, session: Manager, house_id: int):
    """Umlageschlüssel je Kostenart für ein Haus, wo sie vom Katalog abweichen."""
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        if await estate.house(conn, house_id) is None:
            raise HTTPException(404, "Dieses Haus gibt es nicht.")
        for name, value in form.items():
            if name.startswith("k_") and fmt.digits(name[2:]) is not None:
                await nk.set_house_key(conn, house_id, fmt.digits(name[2:]), str(value))
    return redirect(f"/nebenkosten/kostenarten?haus={house_id}", ok="Die Schlüssel des Hauses sind gespeichert.")


@router.post("/nebenkosten/kostenarten", dependencies=[Depends(csrf_protect)])
async def cost_type_save(request: Request, session: Manager):
    access.unlimited(session.user.scope)  # der Katalog gilt für alle Häuser
    form = await request.form()
    name = str(form.get("name") or "").strip()[:120]
    key = str(form.get("dist_key") or "")
    cost_type_id = fmt.digits(form.get("id"))
    if not name or key not in nk.KEYS:
        return redirect("/nebenkosten/kostenarten", error="Bitte Bezeichnung und Umlageschlüssel angeben.")
    values = {"name": name, "key": key, "allocable": bool(form.get("allocable")), "active": bool(form.get("active")),
              "heating": bool(form.get("heating")), "id": cost_type_id}
    try:
        async with request.app.state.engine.begin() as conn:
            if cost_type_id is None:
                await conn.execute(text(
                    "INSERT INTO cost_types (name, dist_key, allocable, active, sort) VALUES (:name, :key, :allocable, "
                    "true, (SELECT coalesce(max(sort), 0) + 10 FROM cost_types))"), values)
            else:
                await conn.execute(text(
                    "UPDATE cost_types SET name = :name, dist_key = :key, allocable = :allocable, active = :active, "
                    "heating = :heating WHERE id = :id"), values)
    except IntegrityError:
        return redirect("/nebenkosten/kostenarten", error=f"Eine Kostenart „{name}“ gibt es schon.")
    return redirect("/nebenkosten/kostenarten", ok="Die Kostenart ist gespeichert.")


@router.post("/nebenkosten/kostenarten/{cost_type_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def cost_type_delete(request: Request, session: Manager, cost_type_id: int):
    access.unlimited(session.user.scope)
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("DELETE FROM cost_types WHERE id = :id"), {"id": cost_type_id})
    return redirect("/nebenkosten/kostenarten", ok="Die Kostenart ist gelöscht.")


# --- Assistent -------------------------------------------------------------------------------------------------------

@router.get("/nebenkosten/{statement_id}")
async def wizard(request: Request, session: Reader, statement_id: int, schritt: OptInt = None):
    async with request.app.state.engine.connect() as conn:
        row = await _statement(conn, statement_id)
        closed = row.status == "abgeschlossen"
        if row.manual:
            return await _manual_page(request, session, conn, row)
        step = 4 if closed else (schritt if schritt in (1, 2, 3, 4) else row.step)
        user = session.user
        can = user.edits("nebenkosten", row.house_id)
        positions = await nk.positions(conn, statement_id, scope=user.scope_of("nebenkosten", write=can))
        result = await _compute(conn, row, user)
        context: dict = {"statement": row, "step": step, "steps": STEPS, "closed": closed, "positions": positions,
                         "can": can, "names": user.can("objekt", row.house_id),
                         "result": result, "preview": _preview(result, positions), "deadline": nk.deadline(row.period_end),
                         "missing": sum(1 for p in positions if p.amount and p.document_id is None)}
        if step == 2:
            # was gebucht ist, gehört zu den Buchungen
            ledger_too = user.can("buchungen", row.house_id)
            booked = await nk.booked(conn, row.house_id, row.period_start, row.period_end) if ledger_too else {}
            # Katalog mit dem Schlüssel des Hauses; ohne das, was über die Heizkostenabrechnung verteilt wird
            catalog = (await conn.execute(text(
                "SELECT c.id, c.name, coalesce(k.dist_key, c.dist_key) AS dist_key, c.allocable FROM cost_types c "
                "LEFT JOIN house_cost_keys k ON k.cost_type_id = c.id AND k.house_id = :h "
                "WHERE c.active AND NOT c.heating ORDER BY c.sort, c.name, c.id"), {"h": row.house_id})).all()
            context["heating"] = (await nk.booked_heating(conn, row.house_id, row.period_start, row.period_end)
                                  if ledger_too else [])
            context["items"] = [{
                "id": p.id, "name": p.name, "key": p.dist_key, "amount": fmt.number(p.amount, 2) if p.amount else "",
                # ein Beleg, den der Benutzer nicht sehen darf, steht nicht in der Zeile; nk.save_positions behält ihn
                "allocable": p.allocable, "document_id": p.document_id if p.document_name is not None else None,
                "document_name": p.document_name or "",
                "cost_type_id": p.cost_type_id,
                "booked": fmt.number(booked[p.cost_type_id]["total"], 2) if p.cost_type_id in booked else "",
            } for p in positions]
            used = {p.cost_type_id for p in positions}
            context["catalog"] = [{"id": c.id, "name": c.name, "key": c.dist_key, "allocable": c.allocable}
                                  for c in catalog if c.id not in used]
            context["has_booked"] = bool(booked)
        if step == 3:
            units = (await conn.execute(text(
                "SELECT id, label, area, mea FROM units WHERE house_id = :h ORDER BY sort, label, id"),
                {"h": row.house_id})).all()
            values = {(v.position_id, v.unit_id): v.value for v in await conn.execute(text(
                "SELECT v.position_id, v.unit_id, v.value FROM nk_values v JOIN nk_positions p ON p.id = v.position_id "
                "WHERE p.statement_id = :s"), {"s": statement_id})}
            only: dict[int, set] = {}
            for item in await conn.execute(text(
                    "SELECT pu.position_id, pu.unit_id FROM nk_position_units pu JOIN nk_positions p "
                    "ON p.id = pu.position_id WHERE p.statement_id = :s"), {"s": statement_id}):
                only.setdefault(item.position_id, set()).add(item.unit_id)
            lease_values = {(v.position_id, v.lease_id): v.value for v in await conn.execute(text(
                "SELECT v.position_id, v.lease_id, v.value FROM nk_lease_values v JOIN nk_positions p "
                "ON p.id = v.position_id WHERE p.statement_id = :s"), {"s": statement_id})}
            vacancy_values = {(v.position_id, v.unit_id): v.value for v in await conn.execute(text(
                "SELECT v.position_id, v.unit_id, v.value FROM nk_vacancy_values v JOIN nk_positions p "
                "ON p.id = v.position_id WHERE p.statement_id = :s"), {"s": statement_id})}
            # Wohnungen mit Mieterwechsel oder Leerstand im Zeitraum: dort lässt sich der Wert je Mieter eintragen
            changes: dict[int, list] = {}
            for share in result.shares:
                changes.setdefault(share.unit_id, []).append(share)
            context.update({"units": units, "values": values, "only": only, "lease_values": lease_values,
                            "changes": {unit_id: [s for s in own if s.lease_id] for unit_id, own in changes.items()
                                        if len(own) > 1},
                            # Leerstand neben einem Mietverhältnis: eigener Wert; jeder Leerstand: eigene Personenzahl
                            "vacant": {unit_id: [s for s in own if not s.lease_id] for unit_id, own in changes.items()
                                       if len(own) > 1 and any(not s.lease_id for s in own)},
                            "vacant_units": [unit for unit in units
                                             if any(not s.lease_id for s in changes.get(unit.id, []))],
                            "vacancy_values": vacancy_values, "vacancy": await nk.vacancy(conn, statement_id),
                            "meter_scales": nk.METER_SCALES,
                            "unit_deducts": {key: f"{nk._amount(item.amount)}{' %' if item.percent else ''}"
                                             for key, item in (await nk.unit_deducts(conn, statement_id)).items()},
                            "per_unit": [p for p in positions if p.dist_key in nk.PER_UNIT_KEYS and p.allocable],
                            "shared": [p for p in positions if p.dist_key not in nk.PER_UNIT_KEYS and p.allocable
                                       and p.amount],
                            "meter_kinds": _meter_kinds()})
        if step == 4:
            context["results"] = (await conn.execute(text(
                "SELECT r.*, u.label AS unit_label FROM nk_results r JOIN units u ON u.id = r.unit_id "
                "WHERE r.statement_id = :s ORDER BY u.sort, u.label, r.id"), {"s": statement_id})).all() if closed else []
            # der Ordner auf dem Speicherort gehört zu den Dokumenten, der laufende Mietstand zum Objekt
            context["store_target"] = (await _store_target(conn, row.house_id)
                                       if user.can("dokumente", row.house_id) else None)
            terms = await estate.terms(conn, [s.lease_id for s in result.tenants]) if context["names"] else {}
            when = row.advance_from or date.today()
            context["advance_now"] = {lease_id: nk.advance_now(items, when) for lease_id, items in terms.items()}
    return await render(request, "nk.html", context, session=session, active="nk")


async def _address(conn, lease_id: int) -> dict:
    """Empfänger und Anschrift für das Schreiben: die Vertragspartner; nach dem Auszug die neue Anschrift."""
    lease = (await conn.execute(text(
        "SELECT l.tenant, l.new_address, l.end_on, l.iban, l.bank, ARRAY(SELECT t.name FROM tenants t "
        "WHERE t.lease_id = l.id AND t.party ORDER BY t.sort, t.id) AS parties FROM leases l WHERE l.id = :id"),
        {"id": lease_id})).one()
    moved = bool(lease.new_address.strip()) and lease.end_on is not None and lease.end_on < date.today()
    return {"names": list(lease.parties) or [lease.tenant],
            "lines": [line.strip() for line in lease.new_address.replace(",", "\n").splitlines() if line.strip()]
            if moved else [], "iban": lease.iban, "bank": lease.bank}


def _meter_kinds() -> dict:
    """Arten von Zählern für „Verbrauch aus Zählerständen“."""
    return {key: entry[0] for key, entry in meters.KINDS.items()}


async def _manual_page(request: Request, session, conn, row):
    """Nacherfasste Abrechnung: je Mietverhältnis und Leerstand des Zeitraums Kosten, Abzüge, Vorauszahlungen und das
    verschickte Dokument. Stammt sie aus einem Entwurf, steht dessen Rechnung als Vorschlag in den Feldern."""
    user = session.user
    result = await _compute(conn, row, user)
    stored = (await conn.execute(text(
        "SELECT * FROM nk_results WHERE statement_id = :s ORDER BY id"), {"s": row.id})).all()
    # vorhandene Dokumente zur Wahl: Modul Dokumente; sonst steht das verknüpfte Schreiben als Verweis da
    picking = user.can("dokumente", row.house_id)
    documents = (await conn.execute(text(
        "SELECT d.id, d.name, d.unit_id FROM documents d WHERE d.house_id = :h AND d.category = 'abrechnung' "
        "ORDER BY coalesce(d.doc_date, d.mtime::date, d.added_at::date) DESC NULLS LAST, d.name, d.id LIMIT 400"),
        {"h": row.house_id})).all() if picking else []
    params: dict = {"s": row.id}
    linked = {item.id: item.name for item in await conn.execute(text(
        "SELECT d.id, d.name FROM nk_results r JOIN documents d ON d.id = r.document_id WHERE r.statement_id = :s "
        f"AND {user.scope_of('nebenkosten').where('d.house_id', params)}"), params)}
    rows = nk.manual_rows(result, stored)
    for item in rows:
        share = item["share"]
        item["proposal"] = ({"gross": share.gross, "credits": -share.credits, "advances": share.advances}
                            if not stored and share.lines else None)
    return await render(request, "nk_manual.html", {
        "statement": row, "closed": row.status == "abgeschlossen", "rows": rows, "documents": documents,
        "picking": picking, "linked": linked, "names": user.can("objekt", row.house_id),
        "edits": user.edits("nebenkosten", row.house_id),
        "can": user.edits("nebenkosten", row.house_id) and row.status != "abgeschlossen",
        "joined": {str(r.lease_id): True for r in stored if r.also_lease_id is not None},
        "merged": {r.also_lease_id for r in stored if r.also_lease_id is not None}}, session=session, active="nk")


@router.post("/nebenkosten/{statement_id}/nacherfasst", dependencies=[Depends(csrf_protect)])
async def to_manual(request: Request, session: Manager, statement_id: int):
    """Einen Entwurf als nacherfasst führen: Seine Positionen bleiben (als Vorschlag und als Vorlage fürs Folgejahr),
    festgehalten wird das Ergebnis, wie es verschickt wurde."""
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf" or row.manual:
            return redirect(f"/nebenkosten/{statement_id}")
        await conn.execute(text(
            "UPDATE nk_statements SET manual = true, opt_pdf = false, opt_store = false WHERE id = :id"),
            {"id": statement_id})
    return redirect(f"/nebenkosten/{statement_id}", ok="Die Abrechnung wird jetzt nacherfasst.")


@router.post("/nebenkosten/{statement_id}/nacherfassen", dependencies=[Depends(csrf_protect)])
async def manual_save(request: Request, session: Manager, statement_id: int):
    """Das Ergebnis einer früher verschickten Abrechnung festhalten, ohne sie neu zu rechnen."""
    form = await request.form()
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if not row.manual:
            raise HTTPException(404, "Diese Abrechnung ist nicht nacherfasst.")
        result = await nk.compute(conn, row)
        items = nk.manual_rows(result, [])
        # ein Ergebnis für zwei Verträge nacheinander: Die Zeile des früheren entfällt
        joined = {item["key"]: item["previous"] for item in items
                  if item["previous"] is not None and form.get(f"join_{item['key']}")}
        skipped = {str(previous.lease_id) for previous in joined.values()}
        entries = []
        # ohne das Modul Dokumente hat das Formular keine Auswahl: Das verknüpfte Schreiben bleibt
        current = {(r.unit_id, r.lease_id): r.document_id for r in await conn.execute(text(
            "SELECT unit_id, lease_id, document_id FROM nk_results WHERE statement_id = :s ORDER BY id DESC"),
            {"s": statement_id})}
        try:
            issued = fmt.parse_date(form.get("issued_on"))
            for item in items:
                key, share = item["key"], item["share"]
                if key in skipped:
                    continue
                tenant = share.lease_id is not None
                gross = fmt.parse_decimal(form.get(f"costs_{key}"))
                advances = fmt.parse_decimal(form.get(f"advances_{key}")) if tenant else None
                if gross is None and advances is None:
                    continue
                entries.append(nk.ManualIn(
                    unit_id=share.unit_id, lease_id=share.lease_id, costs=gross or Decimal(0),
                    credits=fmt.parse_decimal(form.get(f"credits_{key}")) or Decimal(0),
                    surcharges=fmt.parse_decimal(form.get(f"surcharges_{key}")) or Decimal(0),
                    advances=advances or Decimal(0),
                    advance_new=fmt.parse_decimal(form.get(f"new_{key}")) if tenant else None,
                    issued_on=fmt.parse_date(form.get(f"date_{key}")),
                    document_id=(fmt.parse_int(form.get(f"doc_{key}")) if f"doc_{key}" in form
                                 else current.get((share.unit_id, share.lease_id))),
                    open=bool(form.get(f"open_{key}")),
                    also_lease_id=joined[key].lease_id if key in joined else None))
            if not entries:
                return redirect(f"/nebenkosten/{statement_id}",
                                error="Bitte für mindestens ein Mietverhältnis Beträge eintragen.")
            # ein neu gewähltes Dokument: Modul Dokumente
            await access.require_documents(conn, session.user.scope_of("nebenkosten", write=True), [
                entry.document_id for entry in entries
                if entry.document_id is not None and entry.document_id not in current.values()])
            claims_open = await nk.save_manual(conn, statement_id, entries, issued_on=issued)
        except ValueError:
            return redirect(f"/nebenkosten/{statement_id}", error="Bitte die Beträge und Daten prüfen.")
    note = f" {claims_open} {'Nachzahlung steht' if claims_open == 1 else 'Nachzahlungen stehen'} bei den offenen Posten."
    return redirect(f"/nebenkosten/{statement_id}", ok="Die Abrechnung ist festgehalten." + (note if claims_open else ""))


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
        scope = session.user.scope_of("nebenkosten", write=True)
        await nk.save_positions(conn, statement_id, items, scope=scope)
        await conn.execute(text("UPDATE nk_statements SET step = greatest(step, 2) WHERE id = :id"), {"id": statement_id})
        positions = await nk.positions(conn, statement_id, scope=scope)
        result = await _compute(conn, row, session.user)
    return JSONResponse({"ids": [item.get("id") for item in items if str(item.get("name") or "").strip()],
                         "preview": _preview(result, positions),
                         "missing": sum(1 for p in positions if p.amount and p.document_id is None)})


@router.post("/nebenkosten/{statement_id}/uebernehmen", dependencies=[Depends(csrf_protect)])
async def take_booked(request: Request, session: Manager, statement_id: int):
    """Beträge und Belege aus den Buchungen des Zeitraums in die Positionen übernehmen (Betriebskosten mit Kostenart)."""
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        access.demand(session.user, "buchungen", row.house_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        booked = await nk.booked(conn, row.house_id, row.period_start, row.period_end)
        count = 0
        for position in await nk.positions(conn, statement_id, scope=access.ALL):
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
        # vorhandene Dokumente als Beleg: Modul Dokumente, sonst steht nichts zur Wahl
        found = await docs.pick_list(conn, row.house_id, q[:100], scope=session.user.scope_of("dokumente"))
    return JSONResponse({"items": [{"id": doc.id, "name": doc.name,
                                    "sub": " · ".join(part for part in (doc.unit_label, fmt.day(doc.doc_date) if doc.doc_date else "") if part)}
                                   for doc in found]})


@router.post("/nebenkosten/{statement_id}/werte", dependencies=[Depends(csrf_protect)])
async def values_save(request: Request, session: Manager, statement_id: int):
    """Schritt 3: Verbrauch oder Betrag je Wohnung, dazu die Art der Vorauszahlungen."""
    form = await request.form()
    values: dict[tuple[int, int], Decimal] = {}
    units: dict[int, str] = {}
    meter_kinds: dict[int, str] = {}
    only: dict[int, set[int]] = {}
    lease_values: dict[tuple[int, int], Decimal | None] = {}
    vacancy_values: dict[tuple[int, int], Decimal | None] = {}
    vacancy_persons: dict[int, int | None] = {}
    meter_scales: dict[int, str] = {}
    meter_deducts: dict[int, Decimal] = {}
    meter_totals: dict[int, Decimal | None] = {}
    deduct_after: dict[int, bool] = {}
    unit_deducts: dict[tuple[int, int], tuple | None] = {}
    try:
        for name, raw in form.items():
            if name.startswith("v_"):
                _, position_id, unit_id = name.split("_")
                values[(int(position_id), int(unit_id))] = fmt.parse_decimal(str(raw), default=Decimal(0))
            elif name.startswith("u_"):
                units[int(name[2:])] = str(raw)
            elif name.startswith("mk_"):
                meter_kinds[int(name[3:])] = str(raw)
            elif name.startswith("op_"):  # diese Position stand in der Tabelle der beteiligten Wohnungen
                only.setdefault(int(name[3:]), set())
            elif name.startswith("o_"):
                _, position_id, unit_id = name.split("_")
                only.setdefault(int(position_id), set()).add(int(unit_id))
            elif name.startswith("lv_"):
                _, position_id, lease_id = name.split("_")
                lease_values[(int(position_id), int(lease_id))] = fmt.parse_decimal(str(raw))
            elif name.startswith("vv_"):
                _, position_id, unit_id = name.split("_")
                vacancy_values[(int(position_id), int(unit_id))] = fmt.parse_decimal(str(raw))
            elif name.startswith("vp_"):
                vacancy_persons[int(name[3:])] = fmt.parse_int(str(raw)) if str(raw).strip() else None
            elif name.startswith("ms_"):
                meter_scales[int(name[3:])] = str(raw)
            elif name.startswith("md_"):
                meter_deducts[int(name[3:])] = fmt.parse_decimal(str(raw), default=Decimal(0))
            elif name.startswith("mt_"):
                meter_totals[int(name[3:])] = fmt.parse_decimal(str(raw))
            elif name.startswith("mx_"):  # das Feld stand im Formular; der Haken selbst heißt ma_
                deduct_after[int(name[3:])] = bool(form.get(f"ma_{name[3:]}"))
            elif name.startswith("ud_"):
                _, position_id, unit_id = name.split("_")
                unit_deducts[(int(position_id), int(unit_id))] = nk.parse_deduct(raw)
    except ValueError as exc:
        return redirect(f"/nebenkosten/{statement_id}?schritt=3", error=str(exc))
    mode = "ist" if form.get("advance_mode") == "ist" else "soll"
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        await nk.save_values(conn, statement_id, values, units, meter_kinds=meter_kinds, only=only,
                             lease_values=lease_values, meter_scales=meter_scales, meter_deducts=meter_deducts,
                             meter_totals=meter_totals, deduct_after=deduct_after, vacancy_values=vacancy_values)
        await nk.save_vacancy(conn, statement_id, vacancy_persons)
        await nk.save_unit_deducts(conn, statement_id, unit_deducts)
        target = 4 if form.get("weiter") else 3
        try:
            vacancy = min(max(fmt.parse_int(form.get("vacancy_persons"), default=0), 0), 20)
        except ValueError:
            vacancy = 0
        await conn.execute(text(
            "UPDATE nk_statements SET advance_mode = :m, time_mode = :t, vacancy_persons = :v, "
            "step = greatest(step, :step) WHERE id = :id"),
            {"m": mode, "t": "monate" if form.get("time_mode") == "monate" else "tage", "v": vacancy, "step": target,
             "id": statement_id})
        message = None if form.get("weiter") else "Gespeichert."
        if form.get("zaehler"):
            access.demand(session.user, "zaehler", row.house_id)
            message = await _from_meters(conn, row)
            target = 3
    return redirect(f"/nebenkosten/{statement_id}?schritt={target}", ok=message)


async def _from_meters(conn, row) -> str:
    """Verbrauch der Positionen, denen eine Art von Zähler zugeordnet ist, aus den Zählerständen eintragen; bei
    Mieterwechsel auch den Verbrauch je Mietverhältnis, wenn es eine Ablesung zum Wechsel gibt. Ist die Position
    auf „Hauptzähler“ gestellt, werden die Werte der Wohnungen im selben Verhältnis auf dessen Verbrauch (abzüglich
    des Abzugs) gebracht; statt des Hauptzählers gilt die Gesamtmenge von Hand, wenn eine vorgegeben ist. Der Abzug
    je Wohnung wirkt davor oder, wenn so gewählt, erst danach."""
    result = await nk.compute(conn, row)
    lease_units = {share.lease_id: share.unit_id for share in result.tenants}
    filled, notes, scaled, reduced = 0, [], [], []
    deducts = await nk.unit_deducts(conn, row.id)
    labels = {share.unit_id: share.unit_label for share in result.shares}
    for position in await nk.positions(conn, row.id, scope=access.ALL):
        if position.dist_key != "verbrauch" or not position.meter_kind:
            continue
        found, missing = await meters.consumption(conn, row.house_id, position.meter_kind, row.period_start,
                                                  row.period_end)
        notes += missing
        by_unit = {unit_id: value for unit_id, value in found.items() if unit_id is not None}
        main = fmt.dec(position.meter_total) if position.meter_total is not None else found.get(None)
        scaling = bool(position.meter_scale and main is not None and sum(by_unit.values(), Decimal(0)) > 0)
        after = scaling and position.deduct_after
        # Abzug je Wohnung (Gartenwasser beim Abwasser): vom gemessenen Verbrauch vor einer Hochrechnung, oder
        # (after) erst vom hochgerechneten
        raw = dict(by_unit)
        for unit_id, value in raw.items():
            entry = deducts.get((position.id, unit_id))
            if entry is not None and not after:
                by_unit[unit_id] = nk.deducted(value, fmt.dec(entry.amount), entry.percent)
                reduced.append(f"{position.name}, {labels.get(unit_id, unit_id)}: {nk._amount(value)} − "
                               f"{nk._amount(entry.amount)}{' %' if entry.percent else ''} = {nk._amount(by_unit[unit_id])}")
        per_lease: dict[tuple[int, int], Decimal | None] = {}
        for share in result.tenants:
            if (share.start, share.end) == (row.period_start, row.period_end) or share.unit_id not in by_unit:
                continue
            part, lacking = await meters.consumption(conn, row.house_id, position.meter_kind, share.start, share.end,
                                                     tolerance_days=15)
            if share.unit_id in part and not any(share.unit_label in note for note in lacking):
                factor = by_unit[share.unit_id] / raw[share.unit_id] if raw[share.unit_id] else Decimal(1)
                per_lease[(position.id, share.lease_id)] = (part[share.unit_id] * factor).quantize(Decimal("0.001"))
        if not by_unit:
            continue
        total = sum(by_unit.values(), Decimal(0))
        unit = f" {position.unit}" if position.unit else ""
        before = raw  # wovon der Abzug je Wohnung abgeht
        if position.meter_scale and main is None:
            notes.append(f"{position.name}: kein Hauptzähler dieser Art am Haus, nicht hochgerechnet")
        elif scaling and total > 0:
            target = nk.scale_target(main, fmt.dec(position.meter_deduct), position.meter_scale)
            by_unit = nk.scale_to_main(by_unit, target, position.meter_scale)
            quantum = Decimal(1) if position.meter_scale == "ganz" else Decimal("0.001")
            per_lease = {key: (value * target / total).quantize(quantum) for key, value in per_lease.items()}
            source = "Gesamtmenge" if position.meter_total is not None else "Hauptzähler"
            scaled.append(f"{position.name}: {source} {nk._amount(main)}{unit}, Wohnungen {nk._amount(total)}{unit}, "
                          f"Differenz {nk._amount(main - total)}{unit}")
            if after:
                before = dict(by_unit)
                for unit_id, value in before.items():
                    entry = deducts.get((position.id, unit_id))
                    if entry is None:
                        continue
                    by_unit[unit_id] = nk.deducted(value, fmt.dec(entry.amount), entry.percent, quantum)
                    reduced.append(f"{position.name}, {labels.get(unit_id, unit_id)}: {nk._amount(value)} − "
                                   f"{nk._amount(entry.amount)}{' %' if entry.percent else ''} = "
                                   f"{nk._amount(by_unit[unit_id])}")
                per_lease = {key: (value * by_unit[lease_units[key[1]]] / before[lease_units[key[1]]]).quantize(quantum)
                             if before[lease_units[key[1]]] else value for key, value in per_lease.items()}
        await nk.save_values(conn, row.id, {(position.id, unit_id): value for unit_id, value in by_unit.items()},
                             lease_values=per_lease, measured={position.id: (main, total)})
        await nk.save_unit_deducts(conn, row.id, {}, measured={
            (position.id, unit_id): value for unit_id, value in before.items() if (position.id, unit_id) in deducts})
        filled += 1
    if not filled:
        return "Keine Zählerstände für den Zeitraum gefunden." + (f" {notes[0]}" if notes else "")
    text_ = f"Verbrauch für {filled} {'Position' if filled == 1 else 'Positionen'} aus den Zählerständen eingetragen."
    if reduced:
        text_ += f" Abzug: {'; '.join(reduced[:6])}{' …' if len(reduced) > 6 else ''}."
    if scaled:
        text_ += f" Hochgerechnet: {'; '.join(scaled)}."
    return text_ + (f" Ohne Stand: {'; '.join(notes[:3])}{' …' if len(notes) > 3 else ''}" if notes else "")


async def _store_target(conn, house_id: int):
    """Die schreibbare Freigabe mit einem Ordner für dieses Haus, in der Abrechnungen abgelegt werden können."""
    return (await conn.execute(text(
        "SELECT s.*, f.folder FROM share_folders f JOIN shares s ON s.id = f.share_id WHERE f.house_id = :h "
        "AND s.writable AND s.purpose = 'haeuser' ORDER BY s.id LIMIT 1"), {"h": house_id})).one_or_none()


async def _receipt_list(conn, row, scope) -> list | None:
    """Belegübersicht im Schreiben an den Mieter. Einen Beleg, den der Benutzer nicht sehen darf (ein Dokument eines
    fremden Hauses an einer Position), nennt auch das Schreiben nicht."""
    return await nk.positions(conn, row.id, scope=scope) if row.opt_receipts else None


@router.get("/nebenkosten/{statement_id}/pdf/{lease_id}")
async def pdf(request: Request, session: Reader, statement_id: int, lease_id: int):
    """Die Abrechnung eines Mietverhältnisses als PDF, mit dem Stand von jetzt (Vorschau)."""
    async with request.app.state.engine.connect() as conn:
        row = await _statement(conn, statement_id)
        access.demand(session.user, "objekt", row.house_id)  # Name und Anschrift des Mieters
        result = await nk.compute(conn, row)
        share = next((item for item in result.tenants if item.lease_id == lease_id), None)
        if share is None:
            raise HTTPException(404, "Dieses Mietverhältnis gehört nicht zur Abrechnung.")
        sender = await stammdaten.sender(conn, row.house_id, row.issued_on)
        share.address = await _address(conn, share.lease_id)
        listing = await _receipt_list(conn, row, session.user.scope_of("nebenkosten"))
    data = await asyncio.to_thread(nkpdf.render, row, share, result, sender, receipts=listing)
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(docs.safe_name(nkpdf.file_name(row, share)))}"})


async def _save_output(conn, statement_id: int, form) -> None:
    """Schritt 4: die Haken der Ausgabe und das Datum der Abrechnung."""
    try:
        issued = fmt.parse_date(form.get("issued_on"))
    except ValueError:
        issued = None
    try:
        advance_from = fmt.parse_date(form.get("advance_from"))
        pct = fmt.parse_decimal(form.get("advance_pct")) or Decimal(0)
    except ValueError:
        advance_from, pct = None, Decimal(0)
    await conn.execute(text(
        "UPDATE nk_statements SET opt_pdf = :pdf, opt_receipts = :receipts, opt_store = :store, issued_on = :issued, "
        "advance_from = :advance_from, advance_pct = :pct WHERE id = :id"),
        {"pdf": bool(form.get("opt_pdf")), "receipts": bool(form.get("opt_receipts")),
         "store": bool(form.get("opt_store")), "issued": issued, "advance_from": advance_from,
         "pct": min(max(pct, Decimal(-50)), Decimal(100)), "id": statement_id})


@router.post("/nebenkosten/{statement_id}/abschliessen", dependencies=[Depends(csrf_protect)])
async def finalize(request: Request, session: Manager, statement_id: int):
    """Abrechnung abschließen: Ergebnis je Mietverhältnis festhalten, PDFs erzeugen und als Dokumente der Wohnungen
    ablegen; auf Wunsch zusätzlich im Ordner des Hauses auf der Freigabe."""
    form = await request.form()
    state = request.app.state
    stored, failed = 0, ""
    written: list = []
    async with docs.undo_on_error(written), state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}")
        await _save_output(conn, statement_id, form)
        if form.get("nur_speichern"):  # Datum und Haken merken (die Vorschau zeigt das Datum), noch nicht abschließen
            return redirect(f"/nebenkosten/{statement_id}?schritt=4", ok="Gespeichert.")
        row = await _statement(conn, statement_id)
        access.demand(session.user, "objekt", row.house_id)  # die Schreiben nennen Namen und Anschrift der Mieter
        scope = session.user.scope_of("nebenkosten", write=True)
        result = await nk.compute(conn, row)
        if not result.tenants:
            return redirect(f"/nebenkosten/{statement_id}?schritt=4",
                            error="Im Zeitraum gibt es kein Mietverhältnis; es gibt nichts abzurechnen.")
        sender = await stammdaten.sender(conn, row.house_id, row.issued_on)
        for share in result.tenants:
            share.address = await _address(conn, share.lease_id)
        listing = await _receipt_list(conn, row, scope)
        target = (await _store_target(conn, row.house_id)
                  if row.opt_store and session.user.can("dokumente", row.house_id) else None)
        year = str(row.period_end.year)
        for share in result.tenants:
            document_id = None
            if row.opt_pdf:
                data = await asyncio.to_thread(nkpdf.render, row, share, result, sender, receipts=listing)
                name = nkpdf.file_name(row, share)
                document_id = await docs.store(conn, state.settings.upload_dir, scope=scope,
                                               name=name, data=data,
                                               house_id=row.house_id, unit_id=share.unit_id, category="abrechnung",
                                               doc_date=row.issued_on or date.today(), user_id=session.user.id,
                                               written=written)
                if target is not None and not failed:
                    try:
                        await asyncio.to_thread(smb.write_file, shares.target(target, state.box),
                                                f"{target.folder}/Nebenkosten/{year}/{docs.safe_name(name)}", data)
                        stored += 1
                    except Exception as exc:  # noqa: BLE001 - die Abrechnung steht auch ohne die Kopie auf der Freigabe
                        failed = str(exc) if isinstance(exc, smb.SmbError) else smb.describe(exc)
                        log.warning("Ablage auf der Freigabe fehlgeschlagen: %s", failed)
            await conn.execute(text(
                "INSERT INTO nk_results (statement_id, unit_id, lease_id, tenant, days, costs, credits, advances, "
                "balance, document_id, advance_new) VALUES (:s, :u, :l, :t, :days, :costs, :credits, :advances, "
                ":balance, :d, :new)"),
                {"s": statement_id, "u": share.unit_id, "l": share.lease_id, "t": share.tenant, "days": share.days,
                 "costs": share.costs, "credits": -share.credits, "advances": share.advances,
                 "balance": share.balance if share.lease_id is not None else 0, "d": document_id,
                 "new": share.advance_new or None})
        await conn.execute(text(
            "UPDATE nk_statements SET status = 'abgeschlossen', step = 4, finalized_at = now() WHERE id = :id"),
            {"id": statement_id})
        owed = await claims.sync_statement(conn, statement_id)
        if stored:
            await shares.request_scan(conn, target.id)
    count = len(result.tenants)
    message = f"Die Abrechnung ist abgeschlossen: {count} {'Mietverhältnis' if count == 1 else 'Mietverhältnisse'}."
    if not row.opt_pdf:
        message += " Ohne PDFs."
    if stored:
        message += f" {stored} PDF auf der Freigabe abgelegt."
    if owed:
        message += f" {owed} {'Nachzahlung steht' if owed == 1 else 'Nachzahlungen stehen'} unter den offenen Posten."
    if failed:
        return redirect(f"/nebenkosten/{statement_id}", error=f"{message} Die Ablage auf der Freigabe ist fehlgeschlagen: {failed}")
    return redirect(f"/nebenkosten/{statement_id}", ok=message)


@router.post("/nebenkosten/{statement_id}/oeffnen", dependencies=[Depends(csrf_protect)])
async def reopen(request: Request, session: Manager, statement_id: int):
    """Abschluss zurücknehmen: Die erzeugten PDFs und das festgehaltene Ergebnis entfallen, der Entwurf bleibt."""
    state = request.app.state
    removed: list = []
    async with state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "abgeschlossen":
            return redirect(f"/nebenkosten/{statement_id}")
        if row.manual:  # die verknüpften Dokumente sind die Originale: nichts löschen, nur wieder änderbar machen
            await conn.execute(text("UPDATE nk_statements SET status = 'entwurf' WHERE id = :id"), {"id": statement_id})
            return redirect(f"/nebenkosten/{statement_id}")
        generated = [r.document_id for r in await conn.execute(text(
            "SELECT document_id FROM nk_results WHERE statement_id = :s AND document_id IS NOT NULL"), {"s": statement_id})]
        await conn.execute(text("DELETE FROM nk_results WHERE statement_id = :s"), {"s": statement_id})
        for document_id in generated:
            await docs.delete(conn, state.settings.upload_dir, document_id, removed=removed)
        await conn.execute(text(
            "UPDATE nk_statements SET status = 'entwurf', finalized_at = NULL WHERE id = :id"), {"id": statement_id})
        await claims.sync_statement(conn, statement_id)  # Nachzahlungen ohne Zahlung entfallen mit dem Abschluss
    docs.discard(removed)  # die Dateien erst, wenn die Einträge sicher gelöscht sind
    return redirect(f"/nebenkosten/{statement_id}?schritt=2", ok="Die Abrechnung ist wieder ein Entwurf.")


@router.post("/nebenkosten/{statement_id}/vorauszahlungen", dependencies=[Depends(csrf_protect)])
async def advances_apply(request: Request, session: Manager, statement_id: int):
    """Die vorgeschlagenen Vorauszahlungen als Mietstand ab dem gewählten Datum anlegen (Kaltmiete bleibt)."""
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        access.demand(session.user, "objekt", row.house_id, write=True)  # legt Mietstände an
        if row.status != "abgeschlossen" or row.advance_from is None:
            return redirect(f"/nebenkosten/{statement_id}")
        count = 0
        for result in (await conn.execute(text(
                "SELECT r.lease_id, r.advance_new FROM nk_results r JOIN leases l ON l.id = r.lease_id "
                "WHERE r.statement_id = :s AND r.advance_new > 0 AND (l.end_on IS NULL OR l.end_on >= :d)"),
                {"s": statement_id, "d": row.advance_from})).all():
            now = await estate.terms_at(conn, result.lease_id, row.advance_from)
            if now is None:
                continue
            old = fmt.dec(now.nk) + fmt.dec(now.heat)
            if old == result.advance_new:
                continue
            # Heizung und Nebenkosten im bisherigen Verhältnis; ohne Heizkostenanteil alles unter Nebenkosten
            heat = fmt.cents(result.advance_new * fmt.dec(now.heat) / old) if old and now.heat else Decimal(0)
            await estate.set_terms(conn, result.lease_id, valid_from=row.advance_from, cold=now.cold,
                                   nk=result.advance_new - heat, heat=heat, extra=now.extra,
                                   extra_label=now.extra_label,
                                   note=f"Nebenkostenabrechnung {row.period_end.year}")
            count += 1
    return redirect(f"/nebenkosten/{statement_id}",
                    ok=f"{count} {'Mietstand' if count == 1 else 'Mietstände'} ab {fmt.day(row.advance_from)} angelegt.")


@router.post("/nebenkosten/{statement_id}/loeschen", dependencies=[Depends(csrf_protect)])
async def statement_delete(request: Request, session: Manager, statement_id: int):
    async with request.app.state.engine.begin() as conn:
        row = await _statement(conn, statement_id)
        if row.status != "entwurf":
            return redirect(f"/nebenkosten/{statement_id}", error="Abgeschlossene Abrechnungen bitte zuerst wieder öffnen.")
        await conn.execute(text("DELETE FROM nk_statements WHERE id = :id"), {"id": statement_id})
    return redirect("/nebenkosten", ok="Der Entwurf ist gelöscht.")
