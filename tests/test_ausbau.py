"""Ausbau nach der Erstbefüllung: Stammdaten, Personen, Mietbestandteile, aufgeteilte Belege, offene Posten,
nacherfasste Abrechnungen, Schlüssel je Haus, neue Vorauszahlung."""

import json
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import unquote

import pytest
from sqlalchemy import text

from app import access, claims, hints, ledger, stammdaten
from indexer import service
from shared import match
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio
D = Decimal


def flash(response) -> tuple[str, str]:
    """Art und Text der Meldung, die eine Weiterleitung mitgibt."""
    found = json.loads(unquote(response.cookies["ic_flash"]))
    return found["kind"], found["text"]


async def house_with_units(client, units: int = 2) -> None:
    assert (await client.form("/haeuser/neu", {"name": "Testweg 1", "street": "Testweg 1", "zip": "01234",
                                               "city": "Teststadt"})).status_code == 303
    for index in range(1, units + 1):
        assert (await client.form("/haeuser/1/wohnungen/neu", {"label": f"WE {index}", "area": "50"})).status_code == 303


async def lease(client, unit: int, tenant: str, start: str, **more) -> None:
    response = await client.form(f"/wohnungen/{unit}/vertrag/neu", {
        "tenant": tenant, "persons": "2", "start_on": start, "rent_type": "standard", "notice_months": "3",
        "cold": "500", "nk": "100", "heat": "50", **more})
    assert response.status_code == 303, response.text[:300]


async def test_stammdaten_haus_eigentuemer_und_absender_je_zeitraum(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        response = await client.form("/haeuser/neu", {
            "name": "Testweg 1", "purchased_on": "1982-05-01", "purchase_note": "180.000 DM", "stats_from": "2015-01-01",
            "land_register": "Blatt 12, Flur 3, Flurstück 45/6", "plot_area": "612,5", "tax_value": "210.000",
            "tax_base": "65,10", "tax_ref": "123/456/789", "energy_kind": "verbrauch", "energy_valid": "2027-03-31",
            "heating": "Gas-Zentralheizung"})
        assert response.status_code == 303
        page = (await client.get("/haeuser/1")).text
        for expected in ("Blatt 12, Flur 3", "612,5", "123/456/789", "Verbrauchsausweis", "31.03.2027",
                         "Gas-Zentralheizung", "180.000 DM"):
            assert expected in page, expected
        assert (await client.form("/haeuser/1/eigentuemer", {
            "name": "Hans Alt", "role": "eigentum", "valid_to": "2019-12-31", "street": "Altweg 1", "zip": "11111",
            "city": "Altstadt", "iban": "DE00 1111", "sender": "1"})).status_code == 303
        assert (await client.form("/haeuser/1/eigentuemer", {
            "name": "Erbengemeinschaft Alt", "role": "eigentum", "valid_from": "2020-01-01", "street": "Neuweg 2",
            "zip": "22222", "city": "Neustadt", "iban": "DE00 2222", "sender": "1"})).status_code == 303
        wrong = await client.form("/haeuser/1/eigentuemer", {"name": "X", "valid_from": "2021-01-01",
                                                              "valid_to": "2020-01-01"})
        assert flash(wrong) == ("error", "Das Ende liegt vor dem Beginn.")
        page = (await client.get("/haeuser/1?eigentuemer=1")).text
        assert "Hans Alt" in page and "Erbengemeinschaft Alt" in page and "Eintrag ändern" in page
        # „Gesamt“ beginnt mit „Auswertung ab“, nicht mit dem Kauf von 1982
    async with engine.connect() as conn:
        assert await ledger.earliest(conn, 1, scope=access.ALL) == date(2015, 1, 1)
        early = await stammdaten.sender(conn, 1, date(2019, 6, 1))
        late = await stammdaten.sender(conn, 1, date(2023, 6, 1))
        assert (early["name"], early["city"], early["iban"]) == ("Hans Alt", "Altstadt", "DE00 1111")
        assert (late["name"], late["city"], late["iban"]) == ("Erbengemeinschaft Alt", "Neustadt", "DE00 2222")
        assert (await stammdaten.sender(conn))["name"] == ""  # ohne Haus: die allgemeinen Stammdaten


async def test_wohnung_art_nebenobjekt_und_umlageflaeche(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        response = await client.form("/haeuser/1/wohnungen/neu", {"label": "Garage 1", "area": "15", "kind": "garage",
                                                                  "parent_id": "1"})
        assert response.status_code == 303
        assert (await client.form("/wohnungen/1/bearbeiten", {"label": "WE 1", "area": "100", "area_alloc": "110",
                                                               "kind": "wohnung"})).status_code == 303
        assert "Umlage 110" in (await client.get("/wohnungen/1")).text
        page = (await client.get("/wohnungen/2")).text
        assert "Garage" in page and "zu <a" in page
        assert "Garage" in (await client.get("/haeuser/1")).text
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT kind, parent_id FROM units WHERE id = 2"))).one()
        assert tuple(row) == ("garage", 1)


async def test_mietverhaeltnis_personen_haushalt_bestandteile_und_status(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    start = date(today.year - 2, 1, 1)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika und Max Beispiel", start.isoformat(), iban="DE12 3456", deposit="1500",
                    deposit_kind="sparbuch", deposit_received_on=start.isoformat(),
                    min_term_until=(today + timedelta(days=30)).isoformat())
        for name, party in (("Erika Beispiel", "1"), ("Max Beispiel", "1"), ("Lea Beispiel", "")):
            assert (await client.form("/vertraege/1/personen", {"name": name, "born_on": "1980-02-03",
                                                                 "party": party})).status_code == 303
        # Haushalt: 4 Personen ab Mietbeginn (Formular: 2), dann 3
        assert (await client.form("/vertraege/1/haushalt", {"valid_from": start.isoformat(), "persons": "4"})).status_code == 303
        later = date(today.year - 1, 7, 1)
        assert (await client.form("/vertraege/1/haushalt", {"valid_from": later.isoformat(), "persons": "3"})).status_code == 303
        early = await client.form("/vertraege/1/haushalt", {"valid_from": "1999-01-01", "persons": "3"})
        assert flash(early) == ("error", "Das Datum liegt vor dem Mietbeginn.")
        # Miete mit Garage als weiterem Bestandteil
        change = date(today.year - 1, 1, 1)
        assert (await client.form("/vertraege/1/miete", {
            "valid_from": change.isoformat(), "cold": "520", "nk": "100", "heat": "50", "extra": "45",
            "extra_label": "Garage", "note": "Mieterhöhung"})).status_code == 303
        page = (await client.get("/wohnungen/1?tab=vertrag")).text
        for expected in ("Erika Beispiel", "Vertragspartner", "im Haushalt", "geb. 03.02.1980", "45,00", "Garage",
                         "Sparbuch", "Kündigungsausschluss bis", "DE12 3456", "Mieterhöhung frühestens"):
            assert expected in page, expected
        assert (await client.form("/vertraege/1/haushalt", {"loeschen": later.isoformat()})).status_code == 303
        assert (await client.form("/vertraege/1/personen", {"loeschen": "3"})).status_code == 303
        # Kündigung und Rechtsstreit
        end = today + timedelta(days=60)
        assert (await client.form("/vertraege/1/bearbeiten", {
            "tenant": "Erika und Max Beispiel", "persons": "4", "start_on": start.isoformat(), "end_on": end.isoformat(),
            "rent_type": "standard", "notice_months": "3", "terminated_on": today.isoformat(),
            "terminated_by": "vermieter", "end_reason": "Eigenbedarf", "legal_ref": "AG Teststadt 3 C 12/26",
            "deposit": "1500", "min_term_until": (today + timedelta(days=30)).isoformat()})).status_code == 303
        page = (await client.get("/wohnungen/1?tab=vertrag")).text
        assert "gekündigt zum" in page and "Rechtsstreit" in page and "Eigenbedarf" in page
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT rent_month, amount, rent_cold FROM bookings WHERE category = 'miete' AND rent_month IN (:a, :b) "
            "ORDER BY rent_month"), {"a": date(today.year - 2, 6, 1), "b": date(today.year - 1, 6, 1)})).all()
        # der weitere Bestandteil zählt zur Kaltmiete
        assert [(row.amount, row.rent_cold) for row in rows] == [(D("650.00"), D("500.00")), (D("715.00"), D("565.00"))]
        assert (await conn.execute(text("SELECT persons FROM leases WHERE id = 1"))).scalar_one() == 4
        assert (await conn.execute(text("SELECT count(*) FROM tenants"))).scalar_one() == 2
        found = [hint.title for hint in await hints.items(conn, today, scope=access.ALL)]
        assert any(title.startswith("Kündigungsausschluss endet") for title in found)


async def test_vormieter_ohne_mietbeginn_zaehlt_nicht(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        missing = await client.form("/wohnungen/1/vertrag/neu", {"tenant": "Vormieter Alt", "start_unknown": "1"})
        assert missing.status_code == 422 and "Mietende" in missing.text
        response = await client.form("/wohnungen/1/vertrag/neu", {
            "tenant": "Vormieter Alt", "start_unknown": "1", "end_on": "2019-03-31", "deposit": "900"})
        assert response.status_code == 303
        await lease(client, 1, "Nachmieter Neu", "2019-04-01")
        page = (await client.get("/wohnungen/1?tab=vertrag")).text
        assert "Beginn unbekannt" in page and "bis 31.03.2019" in page
    async with engine.connect() as conn:
        assert (await conn.execute(text(
            "SELECT count(*) FROM bookings b JOIN leases l ON l.id = b.lease_id WHERE l.start_unknown"))).scalar_one() == 0
        assert (await conn.execute(text("SELECT count(*) FROM bookings WHERE category = 'miete'"))).scalar_one() > 12


async def test_beleg_aufteilen_seite_und_weitere_belege(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        async with engine.begin() as conn:
            for name in ("Grundabgaben 2025.pdf", "Änderungsbescheid 2025.pdf"):
                await conn.execute(text(
                    "INSERT INTO documents (name, path, ext, house_id, category, state) VALUES (:n, :n, 'pdf', 1, "
                    "'bescheid', 'ok')"), {"n": name})
            types = [row.id for row in await conn.execute(text("SELECT id FROM cost_types ORDER BY sort LIMIT 3"))]
        response = await client.form("/buchungen/neu", {
            "category": "betriebskosten", "booked_on": "2025-02-15", "target": "h:1", "amount": "400",
            "label": "Grundabgaben", "party": "Stadt", "cost_type_id": str(types[0]), "document_id": "1",
            "document_page": "1",
            "part_category_1": "betriebskosten", "part_cost_type_1": str(types[1]), "part_amount_1": "250,50",
            "part_page_1": "2",
            "part_category_2": "betriebskosten", "part_cost_type_2": str(types[2]), "part_amount_2": "120",
            "part_label_2": "Straßenreinigung", "part_page_2": "2"})
        assert response.status_code == 303 and flash(response)[1] == "Der Beleg ist auf 3 Buchungen aufgeteilt."
        page = (await client.get("/buchungen/2/bearbeiten")).text
        assert "Weitere Buchungen aus diesem Beleg" in page and "Straßenreinigung" in page
        assert (await client.form("/buchungen/1/belege", {"document_id": "2", "page": "3"})).status_code == 303
        page = (await client.get("/buchungen/1/bearbeiten")).text
        assert "Änderungsbescheid 2025.pdf" in page and "S. 3" in page
        assert "Teil eines Belegs" in (await client.get("/buchungen")).text
        # beide Belege gelten als gebucht
        assert "0 Belege ohne Buchung" not in (await client.get("/dokumente?offen=1")).text
        assert (await client.form("/buchungen/1/belege", {"loeschen": "2"})).status_code == 303
        wrong = await client.form("/buchungen/neu", {
            "category": "reparatur", "booked_on": "2025-02-15", "target": "h:1", "amount": "10",
            "part_category_1": "miete", "part_amount_1": "5"})
        assert wrong.status_code == 422
        export = (await client.get("/buchungen/export")).text
        assert "Gutschrift" in export.splitlines()[0]
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT amount, split_of, document_id, document_page, label, party FROM bookings ORDER BY id"))).all()
        assert [tuple(row) for row in rows] == [
            (D("-400.00"), None, 1, 1, "Grundabgaben", "Stadt"), (D("-250.50"), 1, 1, 2, "Grundabgaben", "Stadt"),
            (D("-120.00"), 1, 1, 2, "Straßenreinigung", "Stadt")]
        assert (await conn.execute(text("SELECT count(*) FROM booking_documents"))).scalar_one() == 0


async def test_offene_posten_forderung_zahlung_ausbuchen_und_mahnstufe(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika Beispiel", date(today.year - 1, 1, 1).isoformat())
        month = date(today.year, today.month, 1)
        assert (await client.form("/buchungen/mieten/nicht-gezahlt", {"lease": "1", "month": month.isoformat()})).status_code == 303
        assert (await client.form("/buchungen/offen/miete", {"lease": "1", "month": month.isoformat(), "level": "2",
                                                              "note": "Mahnung per Post"})).status_code == 303
        missing = await client.form("/buchungen/offen", {"kind": "verfahren", "amount": "300"})
        assert flash(missing)[0] == "error" and "Haus" in flash(missing)[1]
        assert (await client.form("/buchungen/offen", {
            "kind": "verfahren", "lease_id": "1", "amount": "480,20", "due_on": (today - timedelta(days=5)).isoformat(),
            "level": "4", "reference": "AG Teststadt 3 C 12/26", "label": "Anwalts- und Gerichtskosten"})).status_code == 303
        assert (await client.form("/buchungen/offen", {"kind": "schaden", "target": "u:1", "debtor": "Früherer Mieter",
                                                        "amount": "200"})).status_code == 303
        page = (await client.get("/buchungen/offen")).text
        for expected in ("Erika Beispiel", "1. Mahnung", "Mahnung per Post", "Verfahrenskosten", "480,20",
                         "AG Teststadt 3 C 12/26", "gerichtlich", "Früherer Mieter"):
            assert expected in page, expected
        too_much = await client.form("/buchungen/offen/1/zahlung", {"amount": "500", "book": "1"})
        assert flash(too_much) == ("error", "Offen sind nur noch 480,20\xa0€.")
        assert (await client.form("/buchungen/offen/1/zahlung", {"amount": "180,20", "paid_on": today.isoformat(),
                                                                  "book": "1"})).status_code == 303
        assert (await client.form("/buchungen/offen/1/zahlung", {"amount": "300", "paid_on": today.isoformat()})).status_code == 303
        assert (await client.form("/buchungen/offen/2/ausbuchen", {})).status_code == 303
        page = (await client.get("/buchungen/offen")).text
        assert "Keine offene Forderung" in page and "ausgebucht" in page
        assert (await client.form("/buchungen/offen/2/ausbuchen", {"zurueck": "1"})).status_code == 303
        export = (await client.get("/buchungen/offen/export")).text
        assert "Früherer Mieter" in export and "1. Mahnung" in export
        assert "Offene Posten" in (await client.get("/buchungen")).text
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT paid, closed_on IS NOT NULL, written_off FROM claims ORDER BY id"))).all()
        assert [tuple(row) for row in rows] == [(D("480.20"), True, False), (D("0.00"), False, False)]
        booked = (await conn.execute(text(
            "SELECT amount, party FROM bookings WHERE category = 'sonstige_einnahme'"))).all()
        assert [tuple(row) for row in booked] == [(D("180.20"), "Erika Beispiel")]
        summary = await claims.summary(conn, today, scope=access.ALL)
        assert (summary.n, summary.rest) == (1, D("200.00"))
        assert any("Forderung offen" in hint.title for hint in await hints.items(conn, today, scope=access.ALL))


async def statement(client, year: int, **more) -> None:
    response = await client.form("/nebenkosten", {"house_id": "1", "start": f"{year}-01-01", "end": f"{year}-12-31",
                                                  **more})
    assert response.status_code == 303, response.text[:300]


async def test_abrechnung_auswahl_zwischenablesung_vorauszahlung_und_forderung(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 1
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01", end_on=f"{year}-06-30")
        await lease(client, 1, "Nora Neu", f"{year}-09-01")
        await lease(client, 2, "Bernd Bleibt", f"{year - 1}-01-01")
        await statement(client, year)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM nk_positions"))
            await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, name, dist_key, amount, allocable, sort) VALUES "
                "(1, 'Wasser', 'verbrauch', 600, true, 1), (1, 'Gartenpflege', 'einheiten', 240, true, 2), "
                "(1, 'Müll', 'personen', 365, true, 3)"))
            w, g, m = [row.id for row in await conn.execute(text("SELECT id FROM nk_positions ORDER BY sort"))]
        page = (await client.get("/nebenkosten/1?schritt=3")).text
        assert "Beteiligte Wohnungen" in page and "davon Anna Alt" in page and "Personen bei Leerstand" in page
        # Wasser: WE 1 gesamt 100, davon Anna 80 laut Zwischenablesung; Garten nur WE 2; Monate statt Tage
        response = await client.form("/nebenkosten/1/werte", {
            f"v_{w}_1": "100", f"v_{w}_2": "100", f"u_{w}": "m³", f"lv_{w}_1": "80",
            f"op_{g}": "1", f"o_{g}_2": "1", f"op_{m}": "1", f"o_{m}_1": "1", f"o_{m}_2": "1",
            "time_mode": "monate", "vacancy_persons": "1", "advance_mode": "soll", "weiter": "1"})
        assert response.status_code == 303, response.text[:300]
        page = (await client.get("/nebenkosten/1?schritt=4")).text
        assert "Neue Vorauszahlung ab" in page
        advance_from = date(year + 1, 7, 1)
        response = await client.form("/nebenkosten/1/abschliessen", {
            "opt_pdf": "1", "issued_on": f"{year + 1}-03-01", "advance_from": advance_from.isoformat(),
            "advance_pct": "10"})
        assert response.status_code == 303, response.text[:300]
        page = (await client.get("/nebenkosten/1")).text
        assert "Vorauszahlung neu" in page and "Vorauszahlungen übernehmen" in page
        assert (await client.form("/nebenkosten/1/vorauszahlungen", {})).status_code == 303
        assert "Nebenkosten-Nachzahlung" in (await client.get("/buchungen/offen")).text
    async with engine.connect() as conn:
        results = {row.tenant: row for row in await conn.execute(text("SELECT * FROM nk_results WHERE statement_id = 1"))}
        lines = {}
        from app import nk
        row = (await conn.execute(text(
            "SELECT s.*, h.name AS house_name, h.street, h.zip, h.city FROM nk_statements s JOIN houses h "
            "ON h.id = s.house_id WHERE s.id = 1"))).one()
        result = await nk.compute(conn, row)
        for share in result.shares:
            lines[share.tenant or "Leerstand"] = {line.name: line.amount for line in share.lines}
        # Wasser 600 € auf 200 m³: Anna 80 m³ = 240 €, der Rest der Wohnung (20 m³) nach Zeit auf Nora und Leerstand
        assert lines["Anna Alt"]["Wasser"] == D("240.00")
        assert lines["Bernd Bleibt"]["Wasser"] == D("300.00")
        assert lines["Nora Neu"]["Wasser"] + lines["Leerstand"]["Wasser"] == D("60.00")
        # Garten nur für WE 2
        assert lines["Bernd Bleibt"]["Gartenpflege"] == D("240.00") and "Gartenpflege" not in lines["Anna Alt"]
        # Müll nach Personenmonaten; der Leerstand (2 Monate) zählt als eine Person: 12 + 8 + 2 + 24 = 46
        assert lines["Leerstand"]["Müll"] == (D(365) * 2 / 46).quantize(D("0.01"))
        assert result.mode == "monate" and results["Anna Alt"].days == 181
        # neue Vorauszahlung: Kosten des ganzen Jahres + 10 %, auf volle Euro; als Mietstand angelegt
        bernd = results["Bernd Bleibt"]
        assert bernd.advance_new == (bernd.costs * D("1.1") / 12).quantize(D(1), rounding="ROUND_CEILING")
        term = (await conn.execute(text(
            "SELECT t.cold, t.nk + t.heat AS advance, t.note FROM lease_terms t JOIN leases l ON l.id = t.lease_id "
            "WHERE l.tenant = 'Bernd Bleibt' AND t.valid_from = :d"), {"d": advance_from})).one()
        assert term.cold == D("500.00") and term.advance == bernd.advance_new and str(year) in term.note
        # Nachzahlungen stehen als Forderung da
        owed = {r.debtor: r.amount for r in await conn.execute(text("SELECT debtor, amount FROM claims"))}
        assert owed == {tenant: -r.balance for tenant, r in results.items() if r.balance < 0}
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert (await client.form("/nebenkosten/1/oeffnen", {})).status_code == 303
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM claims"))).scalar_one() == 0


async def test_abrechnung_nacherfassen_und_schluessel_je_haus(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    year = date.today().year - 3
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 2)
        await lease(client, 1, "Anna Alt", f"{year - 1}-01-01")
        await lease(client, 2, "Bernd Bleibt", f"{year - 1}-01-01")
        response = await client.form("/nebenkosten", {"house_id": "1", "start": f"{year}-01-01",
                                                      "end": f"{year}-12-31", "manual": "1"})
        assert response.status_code == 303 and response.headers["location"] == "/nebenkosten/1"
        page = (await client.get("/nebenkosten/1")).text
        assert "Ergebnis wie verschickt" in page and "Anna Alt" in page
        empty = await client.form("/nebenkosten/1/nacherfassen", {})
        assert flash(empty)[0] == "error"
        assert (await client.form("/nebenkosten/1/nacherfassen", {
            "costs_1": "1.480,50", "advances_1": "1.200", "costs_2": "900", "advances_2": "1.000",
            "issued_on": f"{year + 1}-04-02"})).status_code == 303
        page = (await client.get("/nebenkosten/1")).text
        assert "Nachzahlung 280,50" in page and "Guthaben 100,00" in page and "festgehalten" in page
        assert "nacherfasst" in (await client.get("/nebenkosten")).text
        assert "1.480,50" in (await client.get("/wohnungen/1?tab=nebenkosten")).text
        assert (await client.form("/nebenkosten/1/oeffnen", {})).status_code == 303
        assert "Festhalten" in (await client.get("/nebenkosten/1")).text
        # Schlüssel je Haus und „über Heizkostenabrechnung“
        async with engine.connect() as conn:
            types = (await conn.execute(text("SELECT id, name, dist_key FROM cost_types ORDER BY sort LIMIT 2"))).all()
        other = "personen" if types[0].dist_key != "personen" else "einheiten"
        assert (await client.form("/nebenkosten/kostenarten/haus/1", {f"k_{types[0].id}": other,
                                                                       f"k_{types[1].id}": types[1].dist_key})).status_code == 303
        assert "Schlüssel je Haus" in (await client.get("/nebenkosten/kostenarten?haus=1")).text
        assert (await client.form("/nebenkosten/kostenarten", {
            "id": str(types[1].id), "name": types[1].name, "dist_key": types[1].dist_key, "allocable": "1", "active": "1",
            "heating": "1"})).status_code == 303
        await statement(client, year + 1)
    async with engine.connect() as conn:
        positions = {row.cost_type_id: row.dist_key for row in await conn.execute(text(
            "SELECT cost_type_id, dist_key FROM nk_positions WHERE statement_id = 2"))}
        assert positions[types[0].id] == other and types[1].id not in positions
        assert (await conn.execute(text("SELECT count(*) FROM house_cost_keys"))).scalar_one() == 1
        # nacherfasst: keine Forderung, das Ergebnis bleibt beim Wiederöffnen
        assert (await conn.execute(text("SELECT count(*) FROM nk_results WHERE statement_id = 1"))).scalar_one() == 2
        assert (await conn.execute(text("SELECT count(*) FROM claims"))).scalar_one() == 0


def test_mieter_im_pfad():
    tenants = [(1, "Carla Winter"), (2, "Emre Yilmaz"), (3, "Yilmaz, Selin"), (4, "Jonas und Pia Sommerfeld")]
    assert match.tenant_for_path("Mieter/Sommerfeld/Mietvertrag.pdf", tenants) == 4
    assert match.tenant_for_path("Abrechnung/NK 2020 Emre Yilmaz.pdf", tenants) == 2
    assert match.tenant_for_path("Mieter/Yilmaz/Schreiben.pdf", tenants) is None  # zwei mit diesem Nachnamen
    assert match.tenant_for_path("Fotos/Winter 2023/Dach.jpg", tenants) is None  # „Winter“ allein genügt nicht
    assert match.tenant_for_path("Mieter/Carla Winter/Kündigung.pdf", tenants) == 1
    assert match.tenant_for_path("Rechnungen/Sommerfeldstraße.pdf", tenants) is None
    leases = [(1, 10, "Carla Winter"), (2, 11, "Emre Yilmaz"), (5, 10, "Ole Petersen")]
    assert service.lease_for("WE 3/Petersen/Übergabe.pdf", leases, None) == (5, 10)
    assert service.lease_for("Petersen.pdf", leases, 11) == (None, 11)  # Pfad nennt eine andere Wohnung


async def test_dokument_am_mietverhaeltnis_und_frist_dazu(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    today = date.today()
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client, 1)
        await lease(client, 1, "Erika Beispiel", f"{today.year - 4}-01-01", end_on=f"{today.year - 1}-06-30",
                    deposit="900")
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO documents (name, path, ext, house_id, category, state) VALUES ('Kündigung.pdf', 'k.pdf', "
                "'pdf', 1, 'schriftverkehr', 'ok')"))
        assert "Mietverhältnis" in (await client.get("/dokumente?d=1")).text
        assert (await client.form("/dokumente/1/zuordnen", {"target": "h:1", "lease_id": "1",
                                                             "category": "schriftverkehr"})).status_code == 303
        assert "Erika Beispiel" in (await client.get("/wohnungen/1?tab=dokumente")).text
        page = (await client.get("/fristen?dokument=1")).text
        assert "Zum Dokument „Kündigung.pdf“" in page
        assert (await client.form("/fristen", {"title": "Räumungsfrist", "due_on": (today + timedelta(days=10)).isoformat(),
                                                "target": "u:1", "document_id": "1"})).status_code == 303
        page = (await client.get("/fristen")).text
        assert "Räumungsfrist" in page and "Kündigung.pdf" in page and "WE 1" in page
        assert (await client.form("/haeuser/1/bearbeiten", {
            "name": "Testweg 1", "energy_valid": (today + timedelta(days=20)).isoformat()})).status_code == 303
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT unit_id, lease_id FROM documents WHERE id = 1"))).one()
        assert tuple(row) == (1, 1)
        row = (await conn.execute(text("SELECT house_id, unit_id, document_id FROM reminders"))).one()
        assert tuple(row) == (1, 1, 1)
        found = {hint.title: hint for hint in await hints.items(conn, today, scope=access.ALL)}
        assert "Energieausweis · Testweg 1" in found and found["Energieausweis · Testweg 1"].level == "danger"
        assert "Kaution noch nicht abgerechnet · Erika Beispiel" in found
