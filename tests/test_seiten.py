"""Die Anwendung im Ganzen: Anmeldung, Rollen, alle Seiten mit den Beispieldaten, die wichtigsten Abläufe."""

import io
import re
from datetime import date

import pytest
from sqlalchemy import text

from app import access, docs
from tests.conftest import add_user, make_client
from tools import beispieldaten

pytestmark = pytest.mark.anyio


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


async def seeded(engine) -> None:
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, date.today())


async def test_ohne_anmeldung_geht_es_zur_anmeldung(engine, tmp_path):
    async with make_client(engine, tmp_path) as client:
        response = await client.get("/haeuser")
        assert response.status_code == 303 and response.headers["location"].startswith("/anmelden")
        assert (await client.get("/api/health")).json()["status"] == "ok"
        assert (await client.get("/anmelden")).status_code == 200


async def test_falsches_kennwort_und_rollen(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    async with make_client(engine, tmp_path) as client:
        assert (await client.login("lesen", "falsch-falsch")).status_code != 303
        assert (await client.login("lesen")).status_code == 303
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/speicherorte")).status_code == 403
        assert (await client.get("/haeuser/neu")).status_code == 403
        assert (await client.form("/haeuser/neu", {"name": "Testhaus"})).status_code == 403
        assert (await client.post("/haeuser/neu", data={"name": "Ohne Token"})).status_code == 403


async def test_erstes_kennwort_muss_geaendert_werden(engine, tmp_path):
    await add_user(engine, "neu", "verwalter", must_change=True)
    async with make_client(engine, tmp_path) as client:
        await client.login("neu")
        response = await client.get("/haeuser")
        assert response.status_code == 303 and response.headers["location"].startswith("/konto")


PAGES = ("/", "/?zeitraum=jahr", "/?zeitraum=5j", "/haeuser", "/haeuser/1", "/haeuser/1?zeitraum=jahr",
         "/haeuser/neu", "/haeuser/1/bearbeiten", "/haeuser/1/wohnungen/neu", "/wohnungen", "/wohnungen?stand=leer",
         "/wohnungen?q=winter", "/wohnungen/1", "/wohnungen/3?tab=vertrag", "/wohnungen/3?tab=zahlungen",
         "/wohnungen/3?tab=nebenkosten", "/wohnungen/3?tab=dokumente", "/wohnungen/1/bearbeiten",
         "/wohnungen/10/vertrag/neu", "/vertraege/1/bearbeiten", "/wohnungen/1/ergebnis.csv", "/buchungen",
         "/buchungen?haus=1&art=ausgaben&jahr=2025", "/buchungen?q=heizung&seite=2", "/buchungen/neu",
         "/buchungen/1/bearbeiten", "/buchungen/mieten", "/buchungen/export", "/nebenkosten", "/nebenkosten/kostenarten",
         "/nebenkosten/1", "/nebenkosten/1?schritt=2", "/nebenkosten/1?schritt=3", "/nebenkosten/1?schritt=4",
         "/nebenkosten/1/belege?q=a", "/dokumente", "/dokumente?q=mietvertrag", "/dokumente?ohne=1", "/statistiken",
         "/statistiken?haus=1", "/statistiken?haus=1&wohnung=3", "/statistiken?zeitraum=5j", "/statistiken/export",
         "/fristen", "/fristen?wohnung=3", "/fristen?bearbeiten=1", "/buchungen/mieten?vertrag=1", "/nebenkosten/1?schritt=1", "/haeuser?zeitraum=2020",
         "/wohnungen/3?zeitraum=2020", "/wohnungen/3?tab=zahlungen&zeitraum=gesamt", "/statistiken?wohnung=3&zeitraum=2020", "/buchungen/offen", "/buchungen/offen/export", "/buchungen/import",
         "/nebenkosten/kostenarten?haus=1", "/zaehler", "/zaehler?haus=1", "/zaehler/import", "/zaehler/import?haus=1",
         "/zaehler/import/muster.csv?haus=1", "/zaehler/1", "/einstellungen/protokoll", "/speicherorte", "/einstellungen", "/einstellungen?tab=benutzer", "/konto", "/schnellzugriff?q=lin",
         "/instandhaltung", "/instandhaltung?haus=1&art=wartung&q=heizung", "/instandhaltung?jahr=2020&seite=2",
         "/taetigkeiten", "/taetigkeiten?haus=1&leistung=fremd", "/taetigkeiten?leistung=eigen&q=hecke",
         "/taetigkeiten/export", "/instandhaltung/neu", "/instandhaltung/neu?haus=1", "/instandhaltung/neu?wohnung=3",
         "/instandhaltung/1", "/instandhaltung/9?zurueck=/taetigkeiten", "/instandhaltung/1/bearbeiten",
         "/instandhaltung/9/bearbeiten", "/instandhaltung/auswahl?haus=1",
         "/instandhaltung/auswahl?haus=1&alle=1", "/mieterbereich", "/mieterbereich?stand=erledigt&haus=1",
         "/mieterbereich?tab=mitteilungen", "/mieterbereich?tab=zugaenge", "/mieterbereich?tab=zugaenge&haus=1")


async def test_alle_seiten_mit_beispieldaten(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    await seeded(engine)
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        failed = []
        for page in PAGES:
            response = await client.get(page)
            if response.status_code != 200:
                failed.append((page, response.status_code))
        assert not failed
        overview = (await client.get("/")).text
        assert "Lindenstraße 12" in overview and "Gartenweg 4" in overview and "Am Markt 7" in overview


async def test_leere_anwendung_zeigt_alle_seiten(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        for page in ("/", "/haeuser", "/wohnungen", "/buchungen", "/buchungen/mieten", "/nebenkosten", "/dokumente",
                     "/statistiken", "/fristen", "/speicherorte", "/einstellungen", "/instandhaltung", "/taetigkeiten",
                     "/instandhaltung/neu"):
            assert (await client.get(page)).status_code == 200, page
        assert (await client.get("/haeuser/99")).status_code == 404


async def test_haus_wohnung_vertrag_buchung(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        response = await client.form("/haeuser/neu", {"name": "Testweg 1", "street": "Testweg 1", "zip": "01234",
                                                      "city": "Teststadt", "year_built": "1990"})
        assert response.status_code == 303 and response.headers["location"] == "/haeuser/1"
        response = await client.form("/haeuser/1/wohnungen/neu", {"label": "WE 1", "area": "61,5", "rooms": "2,5"})
        assert response.status_code == 303
        missing = await client.form("/wohnungen/1/vertrag/neu", {"tenant": "", "start_on": "2024-02-01"})
        assert missing.status_code == 422 and "Namen des Mieters" in missing.text
        response = await client.form("/wohnungen/1/vertrag/neu", {
            "tenant": "Erika Beispiel", "persons": "2", "start_on": "2024-02-01", "rent_type": "standard",
            "notice_months": "3", "deposit": "1.500", "cold": "500", "nk": "120", "heat": "80"})
        assert response.status_code == 303
        response = await client.form("/vertraege/1/miete", {"valid_from": "2025-02-01", "cold": "525", "nk": "130",
                                                             "heat": "80", "note": "Mieterhöhung"})
        assert response.status_code == 303
        page = (await client.get("/wohnungen/1?tab=vertrag")).text
        assert "Erika Beispiel" in page and "525,00" in page and "Mieterhöhung" in page

        response = await client.form("/buchungen/neu", {"category": "reparatur", "booked_on": "2025-03-10",
                                                        "target": "u:1", "amount": "250,50", "label": "Türschloss"})
        assert response.status_code == 303
        wrong = await client.form("/buchungen/neu", {"category": "reparatur", "booked_on": "2025-03-10",
                                                     "target": "u:1", "amount": ""})
        assert wrong.status_code == 422 and "Betrag" in wrong.text
    async with engine.connect() as conn:
        # die Mieten hat der Vertrag selbst gebucht, mit der Miete, die im Monat gilt
        rows = (await conn.execute(text(
            "SELECT category, amount, rent_cold, rent_nk, rent_heat FROM bookings WHERE category <> 'miete' "
            "OR rent_month IN ('2025-01-01', '2025-03-01') ORDER BY booked_on"))).all()
    assert [tuple(row) for row in rows] == [("miete", 700, 500, 120, 80), ("miete", 735, 525, 130, 80),
                                            ("reparatur", -250.5, None, None, None)]


async def test_nebenkosten_von_entwurf_bis_pdf(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    await seeded(engine)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        twice = await client.form("/nebenkosten", {"house_id": "1", "start": f"{date.today().year - 1}-01-01",
                                                   "end": f"{date.today().year - 1}-12-31"})
        assert twice.status_code == 303 and "schon eine Abrechnung" in (await client.get("/nebenkosten")).text
        assert (await client.form("/nebenkosten/1/uebernehmen")).status_code == 303
        async with engine.connect() as conn:
            positions = (await conn.execute(text(
                "SELECT id, name, dist_key, amount, allocable FROM nk_positions WHERE statement_id = 1 ORDER BY sort, id"))).all()
        assert sum(1 for p in positions if p.amount) >= 8
        # eine eigene Position dazu, eine entfernen: die Liste ersetzt den Bestand
        items = [{"id": p.id, "name": p.name, "key": p.dist_key, "amount": str(p.amount).replace(".", ","),
                  "allocable": p.allocable} for p in positions if p.amount]
        items.append({"id": None, "name": "Dachrinnenreinigung", "key": "einheiten", "amount": "360,00", "allocable": True})
        response = await client.post("/nebenkosten/1/positionen", json={"items": items},
                                     headers={"X-CSRF-Token": client.csrf})
        assert response.status_code == 200
        body = response.json()
        assert len(body["ids"]) == len(items) and body["preview"]["rows"]
        # Werte je Wohnung: Verbrauch für das Wasser, Beträge für die Heizung
        by_name = {item["name"]: position_id for item, position_id in zip(items, body["ids"], strict=True)}
        heating = next(p.amount for p in positions if p.name == "Heizung und Warmwasser")
        values = {"advance_mode": "soll", "weiter": "1"}
        for unit in range(1, 7):
            values[f"v_{by_name['Wasser und Abwasser']}_{unit}"] = str(20 + 5 * unit)
            values[f"v_{by_name['Heizung und Warmwasser']}_{unit}"] = str(round(heating / 6, 2)).replace(".", ",")
        values[f"u_{by_name['Wasser und Abwasser']}"] = "m³"
        assert (await client.form("/nebenkosten/1/werte", values)).status_code == 303
        # Datum der Abrechnung setzen, ohne abzuschließen
        saved = await client.form("/nebenkosten/1/abschliessen", {"opt_pdf": "1", "opt_receipts": "1",
                                                                  "issued_on": "2026-03-14", "nur_speichern": "1"})
        assert saved.status_code == 303 and "schritt=4" in saved.headers["location"]
        preview = (await client.get("/nebenkosten/1?schritt=4")).text
        assert 'value="2026-03-14"' in preview and "Abrechnung abschließen" in preview
        assert "Mira Petrović" in preview and "Jonas Sommer" in preview  # Mieterwechsel im Abrechnungsjahr
        lease = int(re.search(r"/nebenkosten/1/pdf/(\d+)", preview).group(1))
        pdf = await client.get(f"/nebenkosten/1/pdf/{lease}")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and len(pdf.content) > 3000
        printed = pdf_text(pdf.content)
        assert "14.03.2026" in printed and "Verbrauch (m³)" in printed

        response = await client.form("/nebenkosten/1/abschliessen", {"opt_pdf": "1", "opt_receipts": "1",
                                                                     "issued_on": "2026-03-14"})
        assert response.status_code == 303
        closed = (await client.get("/nebenkosten/1")).text
        assert "abgeschlossen" in closed
        async with engine.connect() as conn:
            results = (await conn.execute(text(
                "SELECT count(*), count(document_id), sum(costs) FROM nk_results WHERE statement_id = 1"))).one()
            total = (await conn.execute(text(
                "SELECT sum(amount) FROM nk_positions WHERE statement_id = 1 AND allocable"))).scalar_one()
            stored = (await conn.execute(text(
                "SELECT count(*) FROM documents WHERE category = 'abrechnung' AND share_id IS NULL"))).scalar_one()
        assert results[0] == 7 and results[1] == 7 and stored == 7  # sechs Wohnungen, eine mit Mieterwechsel
        assert total * 98 / 100 < results[2] < total  # den Rest trägt der Eigentümer: ein Monat Leerstand in WE 3
        assert len(list((tmp_path / "uploads").iterdir())) == 7
        assert (await client.get("/wohnungen/3?tab=nebenkosten")).status_code == 200
        assert (await client.form("/nebenkosten/1/oeffnen")).status_code == 303
        assert not list((tmp_path / "uploads").iterdir())


async def test_dokument_hochladen_zuordnen_finden(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    await seeded(engine)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        response = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf, "target": "u:3"},
                                     files={"files": ("2025-02-03 Rechnung Schlüsseldienst.txt",
                                                      "Rechnung für das Öffnen der Wohnungstür".encode(), "text/plain")})
        assert response.status_code == 303
        async with engine.begin() as conn:
            row = (await conn.execute(text("SELECT * FROM documents"))).one()
            assert (row.unit_id, row.house_id, row.category, row.doc_date, row.state) == (
                3, 1, "rechnung", date(2025, 2, 3), "pending")
            # was der Indexer täte: Text der Seite eintragen
            await conn.execute(text("INSERT INTO document_pages (document_id, page, body) VALUES (:d, 1, :c)"),
                               {"d": row.id, "c": "Rechnung für das Öffnen der Wohnungstür"})
            await conn.execute(text("UPDATE documents SET state = 'ok', pages = 1 WHERE id = :d"), {"d": row.id})
            found = await docs.search(conn, "wohnungstüren", scope=access.ALL)
        assert found["total"] == 1 and "<mark>" in str(docs.highlight(found["rows"][0].snippet))
        page = (await client.get(f"/dokumente?q=Wohnungstür&d={row.id}")).text
        assert "Schlüsseldienst" in page and "<mark>" in page
        assert (await client.get(f"/dokumente/{row.id}/datei")).content.decode() == "Rechnung für das Öffnen der Wohnungstür"
        response = await client.form(f"/dokumente/{row.id}/zuordnen", {"target": "h:2", "category": "sonstiges"})
        assert response.status_code == 303
        assert "Gartenweg 4" in (await client.get(f"/dokumente?d={row.id}")).text
        assert (await client.form(f"/dokumente/{row.id}/loeschen")).status_code == 303
        assert not list((tmp_path / "uploads").iterdir())


async def test_speicherort_anlegen_ohne_server(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        response = await client.form("/speicherorte", {
            "name": "Verwaltung", "host": "datei.example.invalid", "share": "immobilien", "subfolder": "Objekte",
            "username": "verwalter", "password": "streng-geheim", "purpose": "haeuser", "access": "rw",
            "fulltext": "1", "ocr": "1", "auto_assign": "1", "recursive": "1", "interval_min": "15"})
        assert response.status_code == 303
        page = (await client.get("/speicherorte")).text
        assert "Verwaltung" in page and "streng-geheim" not in page
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT * FROM shares"))).one()
        assert row.password_enc and "streng-geheim" not in row.password_enc and row.writable and row.scan_requested
        edit = (await client.get("/speicherorte?bearbeiten=1")).text
        assert "datei.example.invalid" in edit and "streng-geheim" not in edit
        assert (await client.form("/speicherorte/1/loeschen")).status_code == 303
