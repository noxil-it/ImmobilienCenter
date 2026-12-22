"""Bedienung auf dem Handy: Karten statt breiter Tabellen, „Neu“ in der Leiste unten, Beleg gleich im Formular der
Buchung, Symbol der App und die Seite „Keine Verbindung“."""

import json
import re
import struct
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from app import charts
from app.web import booking_pages, estate_pages
from app.web.common import STATIC_DIR, templates
from tests.conftest import add_user, make_client
from tests.test_arbeiten import house, unit
from tools import beispieldaten

pytestmark = pytest.mark.anyio


def test_viele_jahre_zweistellig_und_nicht_unter_jeder_saeule():
    labels, mode = charts.short_labels([str(year) for year in range(2012, 2027)])
    assert [label for label in labels if label] == ["12", "15", "18", "21", "24"] and mode == "tight"
    assert len(labels) == 15  # jede Säule behält ihren Platz, nur die Beschriftung fehlt


def test_monate_und_hausnamen_auf_schmalem_schirm():
    months = ["Jan", "Feb", "Mrz", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
    assert charts.short_labels(months) == ([month[0] for month in months], "")
    assert charts.short_labels(["2024", "2025", "2026"]) == (["2024", "2025", "2026"], "")
    short, mode = charts.short_labels(["Bahnhofstraße 12", "Am Markt 3", "Lindenallee 7a"])
    assert short == ["Bahnhofstr. 12", "Am Markt 3", "Lindenallee 7a"] and mode == "wrap"
    assert charts.short_labels(["Donaudampfschifffahrtsgasse 3"])[0] == ["Donaudamp. 3"]
    chart = charts.bars([("Bahnhofstraße 12", "Bahnhofstraße 12", [1]), ("Hof 1", "Hof 1", [2])], ["Ergebnis"])
    assert [group["short"] for group in chart["groups"]] == ["Bahnhofstr. 12", "Hof 1"] and chart["narrow"] == "wrap"


def test_monat_ohne_punkt():
    assert booking_pages._rent_month("122026") == date(2026, 12, 1)
    assert booking_pages._rent_month("32026") == date(2026, 3, 1)
    assert booking_pages._rent_month("03.2026") == booking_pages._rent_month("2026-03") == date(2026, 3, 1)
    assert estate_pages._month("062026") == estate_pages._month("06.2026") == date(2026, 6, 1)
    with pytest.raises(ValueError):
        booking_pages._rent_month("132026")


def test_telefonnummer_als_verweis():
    tel = templates.env.filters["tel"]
    assert tel("+49 (341) 12 34-56") == "+49341123456" and tel("0341 / 1234") == "03411234" and tel(None) == ""


def test_symbole_der_app():
    manifest = json.loads((STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    icons = {icon["src"]: icon for icon in manifest["icons"]}
    sizes = {"/static/img/icon-192.png": 192, "/static/img/icon-512.png": 512, "/static/img/icon-maskable-512.png": 512,
             "/static/img/icon-180.png": 180}
    assert icons["/static/img/icon-maskable-512.png"]["purpose"] == "maskable"
    for src, size in sizes.items():
        data = (STATIC_DIR / src.removeprefix("/static/")).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (size, size)
        if src in icons:
            assert icons[src]["sizes"] == f"{size}x{size}"
    base = (Path(templates.env.loader.searchpath[0]) / "base.html").read_text(encoding="utf-8")
    assert '<link rel="apple-touch-icon" href="/static/img/icon-180.png">' in base


async def test_keine_verbindung_ohne_anmeldung(engine, tmp_path):
    async with make_client(engine, tmp_path) as client:
        worker = await client.get("/sw.js")
        assert worker.status_code == 200 and worker.headers["content-type"].startswith("text/javascript")
        assert worker.headers["cache-control"] == "no-cache" and "__VERSION__" not in worker.text
        page = await client.get("/offline")
        assert page.status_code == 200 and "Keine Verbindung" in page.text and "Abmelden" not in page.text
        # was der Service Worker aufhebt, gibt es ohne Anmeldung und unter der Adresse, die die Seite nennt
        version = page.text.split("/static/css/app.css?v=", 1)[1].split('"', 1)[0]
        assert f'const VERSION = "{version}";' in worker.text and f"/static/js/theme.js?v={version}" in page.text
        for path in ("/static/css/app.css", "/static/js/theme.js", "/static/img/favicon.svg"):
            assert f'"{path}' in worker.text
        for path in ("/static/js/theme.js", "/static/img/favicon.svg", "/static/manifest.webmanifest"):
            assert (await client.get(path)).status_code == 200


async def test_seiten_fuer_das_handy(engine, tmp_path):
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, date.today())
        await conn.execute(text("UPDATE leases SET phone = '0341 / 12 34-5'"))
    await add_user(engine, "verwaltung", "verwalter")
    await add_user(engine, "lesen", "leser")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        for page in ("/", "/statistiken", "/haeuser/1", "/wohnungen/1"):
            body = (await client.get(page)).text
            # die Tabelle hinter einem Diagramm: unsichtbar ist der Rahmen, nicht die Tabelle (sonst wird die Seite breit)
            assert '<table class="sr-only"' not in body, page
            assert page not in ("/", "/statistiken") or re.search(r'<div class="sr-only">\s*<table', body), page
        home = (await client.get("/")).text
        assert 'class="tab-new"' in home and 'id="neu-menue"' in home and 'href="/buchungen/neu"' in home
        bookings = (await client.get("/buchungen")).text
        assert 'class="data-table cards" data-more="25"' in bookings and 'class="group-row"' in bookings
        assert 'class="btn btn-quiet filters-open"' in bookings
        for page in ("/instandhaltung", "/wohnungen", "/haeuser/1", "/wohnungen/3?tab=zahlungen"):
            assert 'class="data-table cards"' in (await client.get(page)).text, page
        unit_page = (await client.get("/wohnungen/3")).text
        assert '<a class="link" href="tel:034112345">0341 / 12 34-5</a>' in unit_page
        form = (await client.get("/buchungen/neu")).text
        assert 'enctype="multipart/form-data"' in form and 'capture="environment"' in form
        assert 'data-maske="monat"' in form
    async with make_client(engine, tmp_path) as client:  # wer nichts anlegen darf, behält dort die Suche
        await client.login("lesen")
        home = (await client.get("/")).text
        assert 'class="tab-new"' not in home and 'id="neu-menue"' not in home and "data-quick-open" in home


async def test_beleg_im_formular_der_buchung(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id = await house(conn, "Testweg 1")
        unit_id = await unit(conn, house_id)
    uploads = tmp_path / "uploads"
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        form = {"category": "reparatur", "booked_on": "2026-03-10", "target": f"u:{unit_id}", "amount": "120,50",
                "label": "Dichtung Bad"}
        photo = {"receipt_photo": ("image.jpg", b"\xff\xd8foto", "image/jpeg")}
        assert (await client.form("/buchungen/neu", form, files=photo)).status_code == 303
        async with engine.connect() as conn:
            row = (await conn.execute(text(
                "SELECT b.id, d.id AS document_id, d.name, d.house_id, d.unit_id, d.category, d.doc_date, d.uploaded_by "
                "FROM bookings b JOIN documents d ON d.id = b.document_id"))).one()
            logged = (await conn.execute(text(
                "SELECT details FROM audit_log WHERE path = '/buchungen/neu' ORDER BY id DESC LIMIT 1"))).scalar_one()
        # eine Aufnahme heißt nach Buchung und Tag, liegt am Haus der Buchung und ist ihr Beleg
        assert (row.name, row.house_id, row.unit_id) == ("Dichtung Bad 2026-03-10.jpg", house_id, unit_id)
        assert row.category == "rechnung" and row.doc_date == date(2026, 3, 10) and row.uploaded_by is not None
        assert [path.read_bytes() for path in uploads.iterdir()] == [b"\xff\xd8foto"]
        assert "label=Dichtung Bad" in logged and "datei=image.jpg" in logged and "csrf" not in logged
        # eine zweite Datei beim Ändern: Der Beleg bleibt, die neue kommt zu den weiteren Belegen
        edit = (await client.get(f"/buchungen/{row.id}/bearbeiten")).text
        assert "Weiterer Beleg" in edit and "Dichtung Bad 2026-03-10.jpg" in edit
        more = {"receipt": ("Rechnung Müller.pdf", b"%PDF-1.4 zwei", "application/pdf")}
        saved = await client.form(f"/buchungen/{row.id}/bearbeiten", {**form, "document_id": str(row.document_id)}, files=more)
        assert saved.status_code == 303
        async with engine.connect() as conn:
            names = (await conn.execute(text(
                "SELECT d.name FROM booking_documents x JOIN documents d ON d.id = x.document_id "
                "WHERE x.booking_id = :b"), {"b": row.id})).scalars().all()
            assert names == ["Rechnung Müller.pdf"]
            assert (await conn.execute(text("SELECT document_id FROM bookings WHERE id = :b"),
                                       {"b": row.id})).scalar_one() == row.document_id
        # scheitert die Buchung, bleibt auch keine Datei liegen
        wrong = await client.form("/buchungen/neu", {**form, "amount": ""}, files=photo)
        assert wrong.status_code == 422 and "Den Beleg bitte noch einmal wählen." in wrong.text
        assert len(list(uploads.iterdir())) == 2
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 2
            assert (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one() == 1
        # zu groß: abgelehnt, bevor etwas gespeichert ist
    async with make_client(engine, tmp_path, upload_max_mb=1) as client:
        await client.login("verwaltung")
        big = {"receipt": ("gross.pdf", b"x" * ((1 << 20) + 1), "application/pdf")}
        answer = await client.form("/buchungen/neu", form, files=big)
        assert answer.status_code == 422 and "größer als 1 MB" in answer.text
        assert len(list(uploads.iterdir())) == 2


async def test_beleg_nur_am_eigenen_haus(engine, tmp_path):
    """Wer Buchungen nur an einem Haus bearbeitet, legt seinen Beleg an diesem Haus ab und sieht ihn an der Buchung."""
    user_id = await add_user(engine, "teil", "verwalter")
    async with engine.begin() as conn:
        own = await house(conn, "Eigenes Haus")
        foreign = await house(conn, "Fremdes Haus")
        await conn.execute(text("UPDATE users SET all_houses = false WHERE id = :u"), {"u": user_id})
        await conn.execute(text("INSERT INTO user_houses (user_id, house_id, module, write) VALUES (:u, :h, 'buchungen', true)"),
                           {"u": user_id, "h": own})
    async with make_client(engine, tmp_path) as client:
        await client.login("teil")
        form = {"category": "reparatur", "booked_on": "2026-03-10", "amount": "10", "label": "Schloss"}
        file = {"receipt": ("Schloss.pdf", b"%PDF-1.4", "application/pdf")}
        assert (await client.form("/buchungen/neu", {**form, "target": f"h:{foreign}"}, files=file)).status_code == 404
        assert (await client.form("/buchungen/neu", {**form, "target": f"h:{own}"}, files=file)).status_code == 303
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT house_id, name FROM documents"))).all()
        assert [tuple(row) for row in rows] == [(own, "Schloss.pdf")]
        assert len(list((tmp_path / "uploads").iterdir())) == 1
        assert "Schloss.pdf" in (await client.get("/buchungen")).text
