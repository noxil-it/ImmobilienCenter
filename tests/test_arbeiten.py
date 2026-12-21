"""Arbeiten: Instandhaltungsübersicht und Tätigkeitsübersicht mit Stundensatz, Rechnung, Dokumenten und
Verzeichnissen."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app import access, audit, estate, works
from tests.conftest import add_user, make_client
from tests.test_ausbau import flash, house_with_units

pytestmark = pytest.mark.anyio

FILES = ("Testweg 1/Rechnungen/2025/Dach.pdf", "Testweg 1/Fotos/Dach vorher.jpg", "Testweg 1/Angebot Dach.pdf",
         "Gartenweg 4/Versicherung.pdf")


async def house(conn, name: str = "Testhaus") -> int:
    return await estate.save_house(conn, None, name=name, street=name, zip_code="04109", city="Leipzig",
                                   year_built=None, purchased_on=None, purchase_price=None, notes="")


async def unit(conn, house_id: int, label: str = "WE 1") -> int:
    return await estate.save_unit(conn, None, house_id=house_id, label=label, position="", area=D(50), rooms=None,
                                  features="", extras="", mea=None)


async def share_with_files(engine, house_id: int | None = 1) -> tuple[int, dict[str, int]]:
    """Ein Speicherort mit Dateien; der Ordner „Testweg 1“ gehört zum Haus."""
    async with engine.begin() as conn:
        share_id = (await conn.execute(text(
            "INSERT INTO shares (name, host, share) VALUES ('Verwaltung', 'server', 'immobilien') RETURNING id"))).scalar_one()
        ids = {}
        for path in FILES:
            name = path.rsplit("/", 1)[-1]
            ids[name] = (await conn.execute(text(
                "INSERT INTO documents (share_id, path, name, ext, state, house_id) VALUES (:s, :p, :n, :e, 'ok', :h) "
                "RETURNING id"), {"s": share_id, "p": path, "n": name, "e": name.rsplit(".", 1)[-1],
                                  "h": house_id if path.startswith("Testweg") else None})).scalar_one()
        if house_id is not None:
            await conn.execute(text("INSERT INTO share_folders (share_id, folder, house_id) VALUES (:s, 'Testweg 1', :h)"),
                               {"s": share_id, "h": house_id})
    return share_id, ids


# --- Logik -----------------------------------------------------------------------------------------------------------

def test_dauer_lesen():
    assert works.parse_hours("1,5") == D("1.50")
    assert works.parse_hours("1.5") == D("1.50")
    assert works.parse_hours("1:30") == D("1.50")
    assert works.parse_hours(" 0:45 ") == D("0.75")
    assert works.parse_hours("1:20") == D("1.33")
    assert works.parse_hours("2 Std.") == D("2.00")
    assert works.parse_hours("2,25 h") == D("2.25")
    assert works.parse_hours("12") == D("12.00")
    assert works.parse_hours("") is None and works.parse_hours(None) is None
    for wrong in ("1:75", "abc", "-1", "1:30:00", "eins", "99999"):
        with pytest.raises(estate.Invalid):
            works.parse_hours(wrong)


def test_betrag_und_anzeige_der_dauer():
    assert works.cost(external=False, hours=D("1.5"), rate=D("45")) == D("67.50")
    assert works.cost(external=False, hours=D("1.33"), rate=D("45")) == D("59.85")
    assert works.cost(external=False, hours=D("0.33"), rate=D("19.99")) == D("6.60")  # 6,5967 auf den Cent
    assert works.cost(external=False, hours=D("0.25"), rate=D("0.10")) == D("0.03")  # 0,025 rundet auf
    assert works.cost(external=False, hours=D("2"), rate=None) is None
    assert works.cost(external=False, hours=None, rate=D("45")) is None
    assert works.cost(external=True, amount=D("1250")) == D("1250.00")
    assert works.cost(external=True) is None
    assert [works.hours_text(value) for value in (D("1.50"), D("2.00"), D("1.33"), D("10"), D("0"), None)] == [
        "1,5", "2", "1,33", "10", "0", "–"]


def test_bezeichnungen_im_protokoll():
    assert audit.action("/instandhaltung") == "Arbeit eingetragen"
    assert audit.action("/instandhaltung/7") == "Arbeit geändert"
    assert audit.action("/instandhaltung/7/loeschen") == "Arbeit gelöscht"
    assert audit.action("/einstellungen/arbeiten") == "Stundensatz der Eigenleistung geändert"
    assert set(works.BOOK_AS) == set(works.KINDS) and set(works.BUILDING) < set(works.KINDS)


async def test_speichern_rechnet_und_prueft(engine):
    async with engine.begin() as conn:
        house_id = await house(conn)
        unit_id = await unit(conn, house_id)
        own = await works.save(conn, None, scope=access.ALL, house_id=None, unit_id=unit_id, done_on=date(2025, 3, 4), kind="wartung",
                               title="  Heizung   entlüftet ", note="alle Wohnungen", party="Robert",
                               hours=works.parse_hours("1:20"), rate=D("45"), amount=D("999"), invoice_id=None)
        row = await works.get(conn, own, scope=access.ALL)
        # die Wohnung bestimmt das Haus; was zur Fremdleistung gehört, bleibt leer
        assert (row.house_id, row.unit_id, row.title, row.hours, row.rate, row.amount, row.cost) == (
            house_id, unit_id, "Heizung entlüftet", D("1.33"), D("45.00"), None, D("59.85"))
        assert row.house_name == "Testhaus" and row.unit_label == "WE 1"
        firm = await works.save(conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 1), kind="reparatur",
                                title="Dachrinne", external=True, party="Dachdecker Franke", amount=D("1250"),
                                hours=D(3), rate=D(45))
        row = await works.get(conn, firm, scope=access.ALL)
        assert (row.external, row.hours, row.rate, row.amount, row.cost) == (True, None, None, D("1250.00"), D("1250.00"))
        open_end = await works.save(conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 2), kind="pflege",
                                    title="Hof gekehrt")
        assert (await works.get(conn, open_end, scope=access.ALL)).cost is None  # ohne Dauer und Satz keine Kosten
        # ändern: aus der Fremd- wird eine Eigenleistung
        await works.save(conn, firm, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 1), kind="reparatur", title="Dachrinne",
                         external=False, hours=D("0.33"), rate=D("19.99"))
        assert (await works.get(conn, firm, scope=access.ALL)).cost == D("6.60")
        for wrong in ({"kind": "unbekannt"}, {"title": "   "}, {"done_on": None}, {"house_id": 99},
                      {"house_id": None}, {"unit_id": 99}, {"hours": D(-1)}, {"rate": D(-1)},
                      {"external": True, "amount": D(-5)}, {"external": True, "invoice_id": 99}):
            with pytest.raises(estate.Invalid):
                await works.save(conn, None, scope=access.ALL, **{"house_id": house_id, "done_on": date(2025, 1, 1), "kind": "wartung",
                                                "title": "X", **wrong})
        with pytest.raises(estate.Invalid):
            await works.save(conn, 999, scope=access.ALL, house_id=house_id, done_on=date(2025, 1, 1), kind="wartung", title="X")


async def test_filter_und_summen(engine):
    async with engine.begin() as conn:
        first, second = await house(conn, "Lindenstraße 12"), await house(conn, "Gartenweg 4")
        flat = await unit(conn, first)
        entries = (
            (first, None, date(2024, 11, 9), "wartung", "Dachrinnen gereinigt", "", False, "Robert", "2,5", "40", None),
            (first, flat, date(2025, 2, 20), "reparatur", "Silikonfugen im Bad", "Dusche", False, "Robert", "1:30", "45", None),
            (first, None, date(2025, 5, 17), "instandhaltung", "Treppenhaus gestrichen", "", True, "Malerbetrieb Roth", None, None, "1290"),
            (second, None, date(2025, 3, 3), "verwaltung", "Belege sortiert", "", False, "Robert", "4", "45", None),
            (second, None, date(2025, 4, 11), "modernisierung", "Heizung auf Brennwert", "", True, "Heizungsbau Mertens", None, None, "28500,50"),
            (second, None, date(2025, 9, 1), "pflege", "Rasen gemäht", "", False, "Robert", None, None, None),
        )
        for house_id, unit_id, on, kind, title, note, external, party, hours, rate, amount in entries:
            await works.save(conn, None, scope=access.ALL, house_id=house_id, unit_id=unit_id, done_on=on, kind=kind, title=title,
                             note=note, external=external, party=party, hours=works.parse_hours(hours),
                             rate=D(rate) if rate else None, amount=D(amount.replace(",", ".")) if amount else None)

        async def titles(**where) -> list[str]:
            rows, count = await works.listing(conn, scope=access.ALL, **where)
            assert count == len(rows)
            return [row.title for row in rows]

        # der jüngste zuerst
        assert await titles() == ["Rasen gemäht", "Treppenhaus gestrichen", "Heizung auf Brennwert", "Belege sortiert",
                                  "Silikonfugen im Bad", "Dachrinnen gereinigt"]
        assert await titles(house_id=first) == ["Treppenhaus gestrichen", "Silikonfugen im Bad", "Dachrinnen gereinigt"]
        assert await titles(unit_id=flat) == ["Silikonfugen im Bad"]
        assert await titles(year=2024) == ["Dachrinnen gereinigt"]
        assert await titles(since=date(2025, 3, 3), until=date(2025, 4, 11)) == ["Heizung auf Brennwert", "Belege sortiert"]
        assert await titles(until=date(2025, 2, 20)) == ["Silikonfugen im Bad", "Dachrinnen gereinigt"]
        assert await titles(kinds="wartung") == ["Dachrinnen gereinigt"]
        assert "Belege sortiert" not in await titles(kinds=works.BUILDING) and len(await titles(kinds=works.BUILDING)) == 5
        assert await titles(external=True) == ["Treppenhaus gestrichen", "Heizung auf Brennwert"]
        assert len(await titles(external=False)) == 4
        assert await titles(query="mertens") == ["Heizung auf Brennwert"]  # „wer“
        assert await titles(query="dusche") == ["Silikonfugen im Bad"]  # Notiz
        assert await titles(query="DACH") == ["Dachrinnen gereinigt"]
        assert await titles(house_id=second, year=2025, external=False, query="robert") == ["Rasen gemäht", "Belege sortiert"]
        rows, count = await works.listing(conn, scope=access.ALL, limit=2, offset=2)
        assert count == 6 and [row.title for row in rows] == ["Heizung auf Brennwert", "Belege sortiert"]

        total = await works.summary(conn, scope=access.ALL)
        assert (total.n, total.n_own, total.n_external, total.missing) == (6, 4, 2, 2)
        assert total.hours == D("8.00")  # 2,5 + 1,5 + 4
        assert total.own == D("347.50")  # 100,00 + 67,50 + 180,00
        assert total.external == D("29790.50") and total.total == D("30138.00")
        part = await works.summary(conn, scope=access.ALL, house_id=first, year=2025)
        assert (part.n, part.hours, part.own, part.external) == (2, D("1.50"), D("67.50"), D("1290.00"))
        empty = await works.summary(conn, scope=access.ALL, year=1999)
        assert (empty.n, empty.hours, empty.own, empty.external, empty.total) == (0, 0, 0, 0, 0)
        assert await works.years(conn, scope=access.ALL) == sorted({2024, 2025, date.today().year}, reverse=True)
        recent, count = await works.recent(conn, second, scope=access.ALL)
        assert count == 2 and [row.title for row in recent] == ["Rasen gemäht", "Heizung auf Brennwert"]


async def test_stundensatz_steht_am_eintrag(engine):
    async with engine.begin() as conn:
        house_id = await house(conn)
        assert await works.default_rate(conn) is None
        await works.save_default_rate(conn, D("45"))
        assert await works.default_rate(conn) == D("45.00")
        work_id = await works.save(conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 1, 10), kind="pflege",
                                   title="Schnee geräumt", hours=D(2), rate=await works.default_rate(conn))
        await works.save_default_rate(conn, D("52.5"))
        assert await works.default_rate(conn) == D("52.50")
        row = await works.get(conn, work_id, scope=access.ALL)
        assert (row.rate, row.cost) == (D("45.00"), D("90.00"))  # die neue Vorgabe ändert alte Einträge nicht
        await works.save_default_rate(conn, None)
        assert await works.default_rate(conn) is None
        with pytest.raises(estate.Invalid):
            await works.save_default_rate(conn, D(-1))


async def test_buchen_dokumente_und_ordner_ohne_oberflaeche(engine):
    share_id, ids = await share_with_files(engine, house_id=None)
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        own = await works.save(conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 1, 1), kind="pflege", title="Hof", hours=D(1))
        with pytest.raises(estate.Invalid, match="Fremdleistung"):
            await works.book(conn, own, scope=access.ALL)
        with pytest.raises(estate.Invalid, match="Fremdleistung"):
            await works.set_invoice(conn, own, ids["Dach.pdf"], scope=access.ALL)
        firm = await works.save(
            conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 1), kind="wartung", title="Wartung Heizung",
            external=True, party="Heizungsbau Mertens", document_ids=[ids["Angebot Dach.pdf"], ids["Dach.pdf"], 9999],
            folders=[(str(share_id), "Testweg 1/Rechnungen/"), (str(share_id), "Testweg 1/Rechnungen"), ("ablage", "Testweg 1")])
        with pytest.raises(estate.Invalid, match="Rechnungsbetrag"):
            await works.book(conn, firm, scope=access.ALL)
        documents, folders = await works.attachments(conn, [own, firm], scope=access.ALL)
        assert [row.name for row in documents[firm]] == ["Angebot Dach.pdf", "Dach.pdf"] and own not in documents
        assert [(f["root"], f["folder"], f["name"], f["label"]) for f in folders[firm]] == [
            (str(share_id), "Testweg 1/Rechnungen", "Rechnungen", "Verwaltung / Testweg 1 / Rechnungen"),
            ("ablage", "Testweg 1", "Testweg 1", "Ablage der Anwendung / Testweg 1")]
        for wrong in ([("77", "Testweg 1")], [(str(share_id), "")], [(str(share_id), "a/../b")]):
            with pytest.raises(estate.Invalid):
                await works.set_folders(conn, firm, wrong, scope=access.ALL)
        # buchen: Wartung zählt als Instandhaltung; die Rechnung kommt später und wird der Beleg der Buchung
        await works.save(conn, firm, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 1), kind="wartung", title="Wartung Heizung",
                         external=True, party="Heizungsbau Mertens", amount=D("312.4"))
        booking_id = await works.book(conn, firm, None, scope=access.ALL)
        booking = (await conn.execute(text("SELECT * FROM bookings WHERE id = :b"), {"b": booking_id})).one()
        assert (booking.category, booking.amount, booking.label, booking.party, booking.booked_on, booking.house_id,
                booking.document_id) == ("instandhaltung", D("-312.40"), "Wartung Heizung", "Heizungsbau Mertens",
                                         date(2025, 6, 1), house_id, None)
        with pytest.raises(estate.Invalid, match="schon gebucht"):
            await works.book(conn, firm, scope=access.ALL)
        # ohne document_ids und folders bleibt die Zuordnung, wie sie ist
        assert len((await works.attachments(conn, [firm], scope=access.ALL))[0][firm]) == 2
        await works.set_invoice(conn, firm, ids["Dach.pdf"], scope=access.ALL)
        assert (await conn.execute(text("SELECT document_id FROM bookings WHERE id = :b"), {"b": booking_id})).scalar_one() == ids["Dach.pdf"]
        await works.set_documents(conn, firm, [ids["Dach.pdf"], ids["Dach vorher.jpg"]], scope=access.ALL)
        # die Rechnung steht am Eintrag und nicht noch einmal bei den weiteren Dokumenten
        assert [row.name for row in (await works.attachments(conn, [firm], scope=access.ALL))[0][firm]] == ["Dach vorher.jpg"]
        await works.remove_document(conn, firm, ids["Dach vorher.jpg"])
        await works.set_folders(conn, firm, [], scope=access.ALL)
        assert await works.attachments(conn, [firm], scope=access.ALL) == ({}, {})
        # löschen: Buchung und Dokument bleiben
        await works.delete(conn, firm)
        assert await works.get(conn, firm, scope=access.ALL) is None
        assert (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one() == 1
        assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == len(FILES)


async def test_ordner_zur_auswahl_bevorzugt_die_des_hauses(engine):
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        other = await house(conn, "Gartenweg 4")
    share_id, _ = await share_with_files(engine, house_id)
    async with engine.begin() as conn:
        found = await works.folder_choices(conn, house_id, scope=access.ALL)
        assert [f["folder"] for f in found["folders"]] == [
            "Testweg 1", "Testweg 1/Fotos", "Testweg 1/Rechnungen", "Testweg 1/Rechnungen/2025"]
        assert found["more"] and found["folders"][2] == {
            "root": str(share_id), "folder": "Testweg 1/Rechnungen", "name": "Rechnungen", "label": "Testweg 1 / Rechnungen"}
        everything = await works.folder_choices(conn, house_id, scope=access.ALL, everything=True)
        assert [f["folder"] for f in everything["folders"]] == [
            "Testweg 1", "Testweg 1/Fotos", "Testweg 1/Rechnungen", "Testweg 1/Rechnungen/2025", "Gartenweg 4"]
        # ein Haus ohne eigenen Ordner: gleich alle
        fallback = await works.folder_choices(conn, other, scope=access.ALL)
        assert len(fallback["folders"]) == 5 and not fallback["more"]


# --- Seiten ----------------------------------------------------------------------------------------------------------

async def test_eigenleistung_anlegen_aendern_loeschen(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        async with engine.begin() as conn:
            await works.save_default_rate(conn, D("42.5"))
        page = (await client.get("/instandhaltung/neu?wohnung=2")).text
        assert 'name="rate" value="42,50"' in page and 'value="u:2" selected' in page and "Arbeit eintragen" in page
        assert f'name="done_on" type="date" value="{date.today().isoformat()}"' in page
        created = await client.form("/instandhaltung", {
            "target": "u:2", "done_on": "2025-03-04", "kind": "wartung", "title": "Heizkörper entlüftet",
            "note": "alle Räume", "party": "Robert", "hours": "1:30", "rate": "40", "external": "", "back": "/instandhaltung"})
        assert created.status_code == 303 and created.headers["location"] == "/instandhaltung"
        assert flash(created) == ("ok", "Die Arbeit ist gespeichert.")
        async with engine.connect() as conn:
            row = await works.get(conn, 1, scope=access.ALL)
            assert (row.house_id, row.unit_id, row.kind, row.external, row.party, row.hours, row.rate, row.cost,
                    row.amount, row.booking_id) == (1, 2, "wartung", False, "Robert", D("1.50"), D("40.00"), D("60.00"),
                                                    None, None)
            logged = (await conn.execute(text("SELECT action, details FROM audit_log ORDER BY id DESC LIMIT 1"))).one()
        assert logged.action == "Arbeit eingetragen" and "title=Heizkörper entlüftet" in logged.details
        assert "csrf" not in logged.details
        listed = (await client.get("/instandhaltung")).text
        for expected in ("04.03.2025", "Testweg 1 · WE 2", "Heizkörper entlüftet", "alle Räume", "Wartung", "Robert",
                         "Eigenleistung", "60,00", "1,5 Std.", "/instandhaltung/1/bearbeiten", "1 Eintrag"):
            assert expected in listed, expected
        times = (await client.get("/taetigkeiten")).text
        for expected in ("Heizkörper entlüftet", "1,5 Std.", "40,00", "60,00", "Stunden × Stundensatz", "1 in Eigenleistung"):
            assert expected in times, expected
        # ändern: das Formular zeigt die Werte, der Satz des Eintrags bleibt trotz anderer Vorgabe
        edit = (await client.get("/instandhaltung/1/bearbeiten")).text
        for expected in ("Arbeit ändern", 'name="hours" value="1,5"', 'name="rate" value="40,00"',
                         'value="Heizkörper entlüftet"', 'value="wartung" selected', "/instandhaltung/1/loeschen"):
            assert expected in edit, expected
        changed = await client.form("/instandhaltung/1", {
            "target": "h:1", "done_on": "2025-03-05", "kind": "reparatur", "title": "Heizkörper getauscht",
            "party": "Robert", "hours": "2,25", "rate": "40", "back": "/taetigkeiten?jahr=2025"})
        assert changed.status_code == 303 and changed.headers["location"] == "/taetigkeiten?jahr=2025"
        async with engine.connect() as conn:
            row = await works.get(conn, 1, scope=access.ALL)
        assert (row.unit_id, row.done_on, row.kind, row.title, row.cost) == (None, date(2025, 3, 5), "reparatur",
                                                                              "Heizkörper getauscht", D("90.00"))
        # unlesbare oder fehlende Angaben: das Formular kommt mit der Meldung und den Eingaben zurück
        wrong = await client.form("/instandhaltung/1", {"target": "h:1", "done_on": "2025-03-05", "kind": "reparatur",
                                                        "title": "Heizkörper", "hours": "1:75", "rate": "40"})
        assert wrong.status_code == 422 and "Dauer in Stunden" in wrong.text and 'name="hours" value="1:75"' in wrong.text
        missing = await client.form("/instandhaltung", {"target": "", "done_on": "2025-03-05", "kind": "pflege", "title": "Hof"})
        assert missing.status_code == 422 and "Haus oder eine Wohnung" in missing.text
        broken = await client.form("/instandhaltung", {"target": "h:1", "done_on": "morgen", "kind": "pflege", "title": "Hof"})
        assert broken.status_code == 422 and "Eingaben prüfen" in broken.text
        assert (await client.get("/instandhaltung/77/bearbeiten")).status_code == 404
        assert (await client.form("/instandhaltung/77", {"target": "h:1", "title": "X"})).status_code == 404
        # eine Art, die nicht ums Gebäude geht, steht nur bei den Tätigkeiten: dorthin geht es nach dem Speichern
        office = await client.form("/instandhaltung", {"target": "h:1", "done_on": "2025-04-01", "kind": "verwaltung",
                                                       "title": "Belege sortiert", "hours": "4", "rate": "40",
                                                       "back": "/instandhaltung?haus=1"})
        assert office.headers["location"] == "/taetigkeiten"
        assert "Belege sortiert" not in (await client.get("/instandhaltung")).text
        both = (await client.get("/taetigkeiten")).text
        assert "Belege sortiert" in both and "6,25" in both and "250,00" in both  # Stunden und Eigenleistung gesamt
        assert "Belege sortiert" not in (await client.get("/taetigkeiten?q=heizk")).text
        assert "Nichts gefunden." in (await client.get("/instandhaltung?jahr=2019")).text
        # löschen
        gone = await client.form("/instandhaltung/1/loeschen", {"back": "/taetigkeiten"})
        assert gone.status_code == 303 and flash(gone) == ("ok", "Der Eintrag ist gelöscht.")
        async with engine.connect() as conn:
            assert await works.get(conn, 1, scope=access.ALL) is None
            logged = (await conn.execute(text("SELECT action, details FROM audit_log ORDER BY id DESC LIMIT 1"))).one()
        assert logged.action == "Arbeit gelöscht" and "Heizkörper getauscht" in logged.details


async def test_fremdleistung_mit_rechnung_und_buchung(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        fields = {"csrf_token": client.csrf, "target": "u:1", "done_on": "2025-06-12", "kind": "reparatur",
                  "title": "Dachrinne erneuert", "party": "Dachdecker Franke", "external": "1", "amount": "1.250,00",
                  "hours": "3", "rate": "45", "back": "/taetigkeiten"}
        # buchen ohne Betrag geht nicht, und es bleibt nichts zurück
        nothing = await client.post("/instandhaltung", data={**fields, "amount": "", "book": "1"},
                                    files={"invoice_file": ("Rechnung.pdf", b"%PDF-1.4 leer", "application/pdf")})
        assert nothing.status_code == 422 and "Zum Buchen bitte den Rechnungsbetrag angeben." in nothing.text
        assert 'name="book" value="1" checked' in nothing.text and not list((tmp_path / "uploads").iterdir())
        created = await client.post(
            "/instandhaltung", data={**fields, "book": "1"},
            files=[("invoice_file", ("2025-06-10 Rechnung Dachrinne.pdf", b"%PDF-1.4 Rechnung", "application/pdf")),
                   ("files", ("Dach vorher.jpg", b"\xff\xd8\xff Foto", "image/jpeg")),
                   ("files", ("Abnahmeprotokoll.txt", b"abgenommen", "text/plain"))])
        assert created.status_code == 303 and created.headers["location"] == "/taetigkeiten"
        assert flash(created) == ("ok", "Die Arbeit ist gespeichert und als Ausgabe gebucht.")
        async with engine.connect() as conn:
            row = await works.get(conn, 1, scope=access.ALL)
            stored = {r.name: r for r in await conn.execute(text("SELECT * FROM documents ORDER BY id"))}
            booking = (await conn.execute(text("SELECT * FROM bookings WHERE category <> 'miete'"))).one()
            more, _ = await works.attachments(conn, [1], scope=access.ALL)
            logged = (await conn.execute(text("SELECT action, details FROM audit_log ORDER BY id DESC LIMIT 1"))).one()
        invoice = stored["2025-06-10 Rechnung Dachrinne.pdf"]
        assert (row.external, row.amount, row.cost, row.hours, row.rate, row.party) == (
            True, D("1250.00"), D("1250.00"), None, None, "Dachdecker Franke")
        assert row.invoice_id == invoice.id and row.invoice_name == invoice.name and row.booking_id == booking.id
        # die Rechnung liegt in der Ablage, beim Haus und der Wohnung, als Rechnung
        assert (invoice.share_id, invoice.house_id, invoice.unit_id, invoice.category, invoice.doc_date) == (
            None, 1, 1, "rechnung", date(2025, 6, 10))
        assert stored["Dach vorher.jpg"].category == "foto" and stored["Dach vorher.jpg"].house_id == 1
        assert sorted(d.name for d in more[1]) == ["Abnahmeprotokoll.txt", "Dach vorher.jpg"]
        assert len(list((tmp_path / "uploads").iterdir())) == 3
        # die Ausgabe: Art nach der Art der Arbeit, Rechnung als Beleg
        assert (booking.category, booking.amount, booking.booked_on, booking.house_id, booking.unit_id, booking.label,
                booking.party, booking.document_id) == ("reparatur", D("-1250.00"), date(2025, 6, 12), 1, 1,
                                                        "Dachrinne erneuert", "Dachdecker Franke", invoice.id)
        assert logged.action == "Arbeit eingetragen" and "datei=2025-06-10 Rechnung Dachrinne.pdf" in logged.details
        assert "Dachrinne erneuert" in (await client.get("/buchungen")).text
        times = (await client.get("/taetigkeiten")).text
        for expected in ("Fremdleistung", f'href="/dokumente?d={invoice.id}"', "1.250,00", "gebucht", "Dachdecker Franke",
                         "1 Eintrag"):
            assert expected in times, expected
        assert "Rechnung fehlt" not in times
        listed = (await client.get("/instandhaltung")).text
        for expected in ("2025-06-10 Rechnung Dachrinne.pdf", "Dach vorher.jpg", "Abnahmeprotokoll.txt", "1.250,00"):
            assert expected in listed, expected
        assert (await client.get(f"/dokumente/{invoice.id}/datei")).content == b"%PDF-1.4 Rechnung"
        # das Formular zeigt die Buchung als Verweis statt des Hakens und kennt Rechnung und Dokumente
        edit = (await client.get("/instandhaltung/1/bearbeiten")).text
        assert f"/buchungen/{booking.id}/bearbeiten" in edit and 'name="book"' not in edit
        assert "2025-06-10 Rechnung Dachrinne.pdf" in edit and "Abnahmeprotokoll.txt" in edit
        assert f'name="invoice_id" value="{invoice.id}"' in edit and 'name="amount" value="1.250,00"' in edit
        # ein zweites Mal speichern bucht nicht noch einmal; die Rechnung lässt sich lösen
        again = await client.form("/instandhaltung/1", {**fields, "book": "1", "invoice_id": "", "amount": "1300"})
        assert again.status_code == 303 and flash(again) == ("ok", "Die Arbeit ist gespeichert.")
        async with engine.connect() as conn:
            row = await works.get(conn, 1, scope=access.ALL)
            assert (row.invoice_id, row.amount, row.booking_id) == (None, D("1300.00"), booking.id)
            assert (await conn.execute(text("SELECT count(*) FROM bookings WHERE category <> 'miete'"))).scalar_one() == 1
            # ohne das Feld document_ids sind auch die weiteren Dokumente gelöst
            assert await works.attachments(conn, [1], scope=access.ALL) == ({}, {})
        times = (await client.get("/taetigkeiten")).text
        assert "Rechnung fehlt" in times and "1 ohne Rechnung" in times
        assert "Rechnung fehlt" in (await client.get("/instandhaltung")).text
        # eine vorhandene Rechnung wählen statt hochladen
        chosen = await client.form("/instandhaltung/1", {**fields, "invoice_id": str(invoice.id)})
        assert chosen.status_code == 303
        async with engine.connect() as conn:
            assert (await works.get(conn, 1, scope=access.ALL)).invoice_id == invoice.id
        # eine zu große Datei wird abgelehnt
    async with make_client(engine, tmp_path, upload_max_mb=1) as client:
        await client.login("verwaltung")
        big = await client.post("/instandhaltung", data={**fields, "csrf_token": client.csrf},
                                files={"invoice_file": ("Riesig.pdf", b"x" * ((1 << 20) + 1), "application/pdf")})
        assert big.status_code == 422 and "größer als 1 MB" in big.text
        # löschen: die Buchung und die Rechnung bleiben
        assert (await client.form("/instandhaltung/1/loeschen")).status_code == 303
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM works"))).scalar_one() == 0
            assert (await conn.execute(text("SELECT count(*) FROM bookings WHERE category <> 'miete'"))).scalar_one() == 1
            assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 3


async def test_dokumente_und_verzeichnisse_zuordnen_und_loesen(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        share_id, ids = await share_with_files(engine)
        # die Auswahl: Dokumente des Hauses, seine Ordner zuerst
        choice = (await client.get("/instandhaltung/auswahl?haus=1")).json()
        assert {"Dach.pdf", "Angebot Dach.pdf", "Dach vorher.jpg"} <= {d["name"] for d in choice["documents"]}
        assert all(set(d) == {"id", "name", "label"} for d in choice["documents"])
        assert [f["folder"] for f in choice["folders"]] == ["Testweg 1", "Testweg 1/Fotos", "Testweg 1/Rechnungen",
                                                           "Testweg 1/Rechnungen/2025"]
        assert choice["more"] is True
        everything = (await client.get("/instandhaltung/auswahl?haus=1&alle=1")).json()
        assert "Gartenweg 4" in [f["folder"] for f in everything["folders"]]
        assert (await client.get("/instandhaltung/auswahl")).json() == {"documents": [], "folders": [], "more": False}
        fields = {"target": "h:1", "done_on": "2025-05-02", "kind": "instandhaltung", "title": "Dach neu eingedeckt",
                  "party": "Dachdecker Franke", "external": "1", "amount": "8400"}
        created = await client.form("/instandhaltung", {
            **fields, "invoice_id": str(ids["Dach.pdf"]), "document_ids": [str(ids["Angebot Dach.pdf"]), str(ids["Dach vorher.jpg"])],
            "folders": [f"{share_id}:Testweg 1/Rechnungen/2025", f"{share_id}:Testweg 1/Fotos"]})
        assert created.status_code == 303, created.text[:400]
        listed = (await client.get("/instandhaltung")).text
        for expected in ("Dach.pdf", "Angebot Dach.pdf", "Dach vorher.jpg", f'href="/dokumente?d={ids["Angebot Dach.pdf"]}"',
                         f'href="/dokumente?ort={share_id}&amp;pfad=Testweg+1%2FRechnungen%2F2025"',
                         f'href="/dokumente?ort={share_id}&amp;pfad=Testweg+1%2FFotos"', "Ordner: Verwaltung / Testweg 1 / Fotos"):
            assert expected in listed, expected
        # der Verweis führt in die Ordneransicht der Dokumente
        folder = (await client.get(f"/dokumente?ort={share_id}&pfad=Testweg 1/Rechnungen/2025")).text
        assert "Dach.pdf" in folder and "Angebot Dach.pdf" not in folder
        edit = (await client.get("/instandhaltung/1/bearbeiten")).text
        assert "Testweg 1 / Rechnungen / 2025" in edit and "Angebot Dach.pdf" in edit
        # lösen: was nicht mehr mitkommt, ist nicht mehr zugeordnet; ein Ordner kommt dazu
        changed = await client.form("/instandhaltung/1", {
            **fields, "invoice_id": str(ids["Dach.pdf"]), "document_ids": [str(ids["Dach vorher.jpg"])],
            "folders": [f"{share_id}:Testweg 1/Fotos", f"{share_id}:Testweg 1"]})
        assert changed.status_code == 303
        async with engine.connect() as conn:
            documents, folders = await works.attachments(conn, [1], scope=access.ALL)
        assert [d.name for d in documents[1]] == ["Dach vorher.jpg"]
        assert [f["folder"] for f in folders[1]] == ["Testweg 1", "Testweg 1/Fotos"]
        listed = (await client.get("/instandhaltung")).text
        assert "Angebot Dach.pdf" not in listed and "Rechnungen%2F2025" not in listed
        # ein Speicherort, den es nicht gibt: Meldung, die Eingaben bleiben stehen
        wrong = await client.form("/instandhaltung/1", {**fields, "document_ids": [str(ids["Dach vorher.jpg"])],
                                                        "folders": ["99:Irgendwo"]})
        assert wrong.status_code == 422 and "Speicherort" in wrong.text and "Dach vorher.jpg" in wrong.text
        async with engine.connect() as conn:
            assert len((await works.attachments(conn, [1], scope=access.ALL))[1][1]) == 2  # nichts verändert
        # alles lösen; Dokumente und Dateien bleiben
        assert (await client.form("/instandhaltung/1", fields)).status_code == 303
        async with engine.connect() as conn:
            assert await works.attachments(conn, [1], scope=access.ALL) == ({}, {})
            assert (await works.get(conn, 1, scope=access.ALL)).invoice_id is None
            assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == len(FILES)
        # ein gelöschtes Dokument nimmt seine Zuordnung mit, der Eintrag bleibt
        assert (await client.form("/instandhaltung/1", {**fields, "invoice_id": str(ids["Dach.pdf"]),
                                                        "document_ids": [str(ids["Dach vorher.jpg"])]})).status_code == 303
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM documents WHERE id = ANY(:ids)"),
                               {"ids": [ids["Dach.pdf"], ids["Dach vorher.jpg"]]})
            row = await works.get(conn, 1, scope=access.ALL)
            assert row.invoice_id is None and await works.attachments(conn, [1], scope=access.ALL) == ({}, {})
        assert "Rechnung fehlt" in (await client.get("/instandhaltung")).text


async def test_csv_der_taetigkeiten(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        for data in ({"target": "u:1", "done_on": "2025-02-03", "kind": "pflege", "title": "Hecke; geschnitten",
                      "note": "mit Leiter", "party": "Robert", "hours": "3:30", "rate": "45"},
                     {"target": "h:1", "done_on": "2025-07-08", "kind": "wartung", "title": "Wartung Heizung",
                      "party": "Heizungsbau Mertens", "external": "1", "amount": "312,40", "book": "1"},
                     {"target": "h:1", "done_on": "2024-07-08", "kind": "wartung", "title": "Wartung Heizung 2024",
                      "party": "Heizungsbau Mertens", "external": "1", "amount": "298"}):
            assert (await client.form("/instandhaltung", data)).status_code == 303
        export = await client.get("/taetigkeiten/export?jahr=2025")
        assert export.status_code == 200 and export.headers["content-type"].startswith("text/csv")
        assert "T%C3%A4tigkeiten.csv" in export.headers["content-disposition"]
        lines = export.content.decode("utf-8-sig").split("\r\n")
        assert lines[0] == ("Datum;Haus;Wohnung;Art;Was;Notiz;Leistung;Wer;Stunden;Stundensatz;Betrag;Rechnung;Gebucht")
        assert lines[1] == "08.07.2025;Testweg 1;;Wartung;Wartung Heizung;;Fremdleistung;Heizungsbau Mertens;;;312,40;;ja"
        assert lines[2] == '03.02.2025;Testweg 1;WE 1;Pflege;"Hecke; geschnitten";mit Leiter;Eigenleistung;Robert;3,50;45,00;157,50;;'
        assert lines[3:] == [""]
        only = (await client.get("/taetigkeiten/export?leistung=eigen&q=hecke")).content.decode("utf-8-sig")
        assert only.count("\r\n") == 2 and "Hecke" in only
        assert (await client.get("/taetigkeiten/export")).content.decode("utf-8-sig").count("\r\n") == 4
        # der Umschalter nimmt Haus, Jahr und Suche mit; der Filter der Ansicht bleibt
        page = (await client.get("/taetigkeiten?haus=1&jahr=2025&leistung=fremd&q=wartung")).text
        assert 'href="/instandhaltung?haus=1&amp;jahr=2025&amp;q=wartung"' in page
        assert "/taetigkeiten/export?haus=1&amp;jahr=2025&amp;leistung=fremd&amp;q=wartung" in page
        assert "Wartung Heizung" in page and "Hecke" not in page and "Wartung Heizung 2024" not in page
        assert 'aria-current="page">Tätigkeiten</a>' in page


async def test_leserolle_liest_nur(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    await add_user(engine, "lesen", "leser")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        assert (await client.form("/instandhaltung", {"target": "h:1", "done_on": "2025-02-03", "kind": "pflege",
                                                      "title": "Hecke geschnitten", "hours": "2", "rate": "45"})).status_code == 303
        assert "Ändern" in (await client.get("/instandhaltung")).text
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        for url in ("/instandhaltung", "/taetigkeiten"):
            page = await client.get(url)
            assert page.status_code == 200 and "Hecke geschnitten" in page.text
            assert "Ändern" not in page.text and "/instandhaltung/neu" not in page.text
        assert (await client.get("/taetigkeiten/export")).status_code == 200
        house_page = (await client.get("/haeuser/1")).text
        assert "Hecke geschnitten" in house_page and "/instandhaltung/neu" not in house_page
        for url in ("/instandhaltung/neu", "/instandhaltung/1/bearbeiten", "/instandhaltung/auswahl?haus=1"):
            assert (await client.get(url)).status_code == 403, url
        data = {"target": "h:1", "done_on": "2025-02-04", "kind": "pflege", "title": "Darf nicht"}
        assert (await client.form("/instandhaltung", data)).status_code == 403
        assert (await client.form("/instandhaltung/1", data)).status_code == 403
        assert (await client.form("/instandhaltung/1/loeschen")).status_code == 403
        assert (await client.form("/einstellungen/arbeiten", {"rate": "99"})).status_code == 403
        # ohne Token geht auch mit Rolle nichts
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert (await client.post("/instandhaltung", data=data)).status_code == 403
        assert (await client.post("/instandhaltung/1/loeschen")).status_code == 403
        assert (await client.form("/einstellungen/arbeiten", {"rate": "99"})).status_code == 403  # nur der Admin
    async with engine.connect() as conn:
        rows, count = await works.listing(conn, scope=access.ALL)
        assert count == 1 and rows[0].title == "Hecke geschnitten"
        assert await works.default_rate(conn) is None


async def test_kachel_auf_der_hausseite(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        await house_with_units(client)
        empty = (await client.get("/haeuser/1")).text
        assert 'id="instandhaltung"' in empty and "Noch nichts eingetragen." in empty and "alle 0" in empty
        assert "/instandhaltung/neu?haus=1" in empty
        async with engine.begin() as conn:
            other = await house(conn, "Anderes Haus")
            for index in range(1, 7):
                await works.save(conn, None, scope=access.ALL, house_id=1, unit_id=2 if index == 6 else None, done_on=date(2025, index, 10),
                                 kind="wartung", title=f"Arbeit Nummer {index}", party="Robert", hours=D(index), rate=D(40))
            await works.save(conn, None, scope=access.ALL, house_id=1, done_on=date(2025, 12, 1), kind="verwaltung", title="Büroarbeit")
            await works.save(conn, None, scope=access.ALL, house_id=other, done_on=date(2025, 12, 2), kind="wartung", title="Fremdes Haus")
        page = (await client.get("/haeuser/1")).text
        # die letzten fünf Arbeiten am Gebäude dieses Hauses, die jüngste zuerst
        shown = [index for index in range(1, 7) if f"Arbeit Nummer {index}" in page]
        assert shown == [2, 3, 4, 5, 6] and page.index("Arbeit Nummer 6") < page.index("Arbeit Nummer 2")
        assert "Büroarbeit" not in page and "Fremdes Haus" not in page
        assert 'href="/instandhaltung?haus=1">alle 6</a>' in page and "240,00" in page and "Wartung · WE 2 · Robert" in page
        filtered = (await client.get("/instandhaltung?haus=1")).text
        assert "Arbeit Nummer 1" in filtered and "Fremdes Haus" not in filtered and "6 Einträge" in filtered
        assert (await client.get("/wohnungen/2")).status_code == 200


async def test_stundensatz_in_den_einstellungen(engine, tmp_path):
    await add_user(engine, "chefin", "admin")
    async with make_client(engine, tmp_path) as client:
        await client.login("chefin")
        await house_with_units(client)
        page = (await client.get("/einstellungen")).text
        assert "Stundensatz Eigenleistung in €" in page and 'name="rate" value=""' in page
        saved = await client.form("/einstellungen/arbeiten", {"rate": "47,5"})
        assert saved.status_code == 303 and flash(saved) == ("ok", "Der Stundensatz ist gespeichert.")
        assert 'name="rate" value="47,50"' in (await client.get("/einstellungen")).text
        assert 'name="rate" value="47,50"' in (await client.get("/instandhaltung/neu")).text
        assert (await client.form("/instandhaltung", {"target": "h:1", "done_on": "2025-02-03", "kind": "pflege",
                                                      "title": "Hecke", "hours": "2", "rate": "47,50"})).status_code == 303
        assert flash(await client.form("/einstellungen/arbeiten", {"rate": "viel"}))[0] == "error"
        assert (await client.form("/einstellungen/arbeiten", {"rate": "55"})).status_code == 303
        async with engine.connect() as conn:
            assert (await works.get(conn, 1, scope=access.ALL)).cost == D("95.00")
            assert await works.default_rate(conn) == D("55.00")
            assert (await conn.execute(text(
                "SELECT action FROM audit_log ORDER BY id DESC LIMIT 1"))).scalar_one() == "Stundensatz der Eigenleistung geändert"
        assert (await client.form("/einstellungen/arbeiten", {"rate": ""})).status_code == 303
        assert 'name="rate" value=""' in (await client.get("/instandhaltung/neu")).text
        # Navigation: Eintrag in der Seitenleiste und im Menü „Neu“
        page = (await client.get("/instandhaltung")).text
        assert 'href="/instandhaltung" aria-current="page"' in page and 'href="/instandhaltung/neu">' in page
        assert 'aria-current="page"' in (await client.get("/taetigkeiten")).text.split('href="/instandhaltung"', 1)[1][:40]


async def test_seite_einer_arbeit_zeigt_die_unterlagen(engine, tmp_path):
    share_id, ids = await share_with_files(engine, house_id=None)
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        await conn.execute(text("UPDATE documents SET house_id = :h"), {"h": house_id})
        work_id = await works.save(
            conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 6, 1), kind="reparatur", title="Dach abgedichtet",
            note="erste Zeile\nzweite Zeile", external=True, party="Dachdecker Roth", amount=D("480.50"),
            invoice_id=ids["Dach.pdf"], document_ids=[ids["Dach vorher.jpg"]], folders=[(str(share_id), "Testweg 1/Fotos")])
        plain = await works.save(conn, None, scope=access.ALL, house_id=house_id, done_on=date(2025, 7, 1), kind="verwaltung",
                                 title="Ablage sortiert", hours=D(2), rate=D(40))
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        await client.login("leserin")
        # beide Übersichten und die Hausseite führen auf die Seite der Arbeit
        for path in ("/instandhaltung", "/taetigkeiten", f"/haeuser/{house_id}"):
            assert f'href="/instandhaltung/{work_id}?zurueck=' in (await client.get(path)).text, path
        assert "3 Unterlagen" in (await client.get("/taetigkeiten")).text
        page = (await client.get(f"/instandhaltung/{work_id}?zurueck=/taetigkeiten")).text
        assert "Dach abgedichtet" in page and "Dachdecker Roth" in page and "480,50" in page and "zweite Zeile" in page
        # die Dateien selbst, die Rechnung zuerst, und das Verzeichnis
        assert page.index(f'href="/dokumente/{ids["Dach.pdf"]}/datei"') < page.index(
            f'href="/dokumente/{ids["Dach vorher.jpg"]}/datei"')
        assert "Testweg 1 / Fotos" in page and '<a class="link" href="/taetigkeiten">Tätigkeiten</a>' in page
        assert "/bearbeiten" not in page  # Leser ändern nichts
        bare = (await client.get(f"/instandhaltung/{plain}")).text
        assert "Keine Dokumente hinterlegt." in bare and "80,00" in bare and "Verzeichnisse" not in bare
        assert (await client.get("/instandhaltung/9999")).status_code == 404
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = (await client.get(f"/instandhaltung/{work_id}")).text
        assert f'href="/instandhaltung/{work_id}/bearbeiten?zurueck=/instandhaltung/{work_id}"' in page
        # aus dem Formular der Seite gelöscht: zurück in die Übersicht, nicht auf die Seite, die es nicht mehr gibt
        response = await client.form(f"/instandhaltung/{work_id}/loeschen", {"back": f"/instandhaltung/{work_id}"})
        assert response.status_code == 303 and response.headers["location"] == "/instandhaltung"
