"""Änderungsprotokoll: Jede angenommene schreibende Anfrage steht mit Benutzer, Vorgang und Feldern darin."""

from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app import audit, estate
from tests.conftest import PASSWORD, add_user, make_client

pytestmark = pytest.mark.anyio
NEW_PASSWORD = "Noch-geheimer-2027"


async def house(conn) -> int:
    return await estate.save_house(conn, None, name="Testhaus", street="Testweg 1", zip_code="04109", city="Leipzig",
                                   year_built=None, purchased_on=None, purchase_price=None, notes="")


async def log(engine) -> list:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT * FROM audit_log ORDER BY id"))).all()


def booking_form(house_id: int, **changes) -> dict:
    return {"category": "instandhaltung", "booked_on": "2026-03-02", "target": f"h:{house_id}", "amount": "120,50",
            "label": "Dachrinne gereinigt", "party": "Dachdecker Beispiel", **changes}


@pytest.mark.parametrize(("path", "label"), [
    ("/buchungen/neu", "Buchung angelegt"),
    ("/buchungen/7/bearbeiten", "Buchung geändert"),
    ("/buchungen/7/loeschen", "Buchung gelöscht"),
    ("/buchungen/mieten/nicht-gezahlt", "Miete als nicht gezahlt gekennzeichnet"),
    ("/buchungen/mieten/gezahlt", "Miete wieder als gezahlt gebucht"),
    ("/haeuser/neu", "Haus angelegt"),
    ("/haeuser/3/bearbeiten", "Haus geändert"),
    ("/haeuser/3/wohnungen/neu", "Wohnung angelegt"),
    ("/wohnungen/5/loeschen", "Wohnung gelöscht"),
    ("/wohnungen/5/vertrag/neu", "Mietvertrag angelegt"),
    ("/vertraege/9/bearbeiten", "Mietvertrag geändert"),
    ("/vertraege/9/miete", "Mietanpassung gespeichert"),
    ("/vertraege/9/miete/2/loeschen", "Mietanpassung gelöscht"),
    ("/nebenkosten", "Abrechnung angelegt"),
    ("/nebenkosten/4/abschliessen", "Abrechnung abgeschlossen"),
    ("/nebenkosten/4/oeffnen", "Abrechnung wieder geöffnet"),
    ("/nebenkosten/4/loeschen", "Abrechnung gelöscht"),
    ("/nebenkosten/kostenarten/8/loeschen", "Kostenart gelöscht"),
    ("/dokumente/12/zuordnen", "Dokument zugeordnet"),
    ("/dokumente/hochladen", "Dokument hochgeladen"),
    ("/fristen", "Frist angelegt"),
    ("/fristen/6/erledigt", "Frist erledigt"),
    ("/einstellungen/benutzer", "Benutzer angelegt"),
    ("/einstellungen/benutzer/2", "Benutzer geändert"),
    ("/einstellungen/benutzer/2/loeschen", "Benutzer gelöscht"),
    ("/speicherorte", "Speicherort angelegt"),
    ("/speicherorte/1", "Speicherort geändert"),
    ("/konto/kennwort", "Kennwort geändert"),
    # Routen, die es beim Schreiben dieser Tabelle noch nicht gab: Gegenstand und Endung reichen für einen Namen
    ("/zaehler", "Zähler angelegt"),
    ("/zaehler/3/staende", "Zählerstand gespeichert"),
    ("/zaehler/3/loeschen", "Zähler gelöscht"),
    ("/forderungen/neu", "Forderung angelegt"),
    ("/haeuser/3/eigentuemer", "Eigentümer gespeichert"),
    ("/haeuser/3/eigentuemer/4/loeschen", "Eigentümer gelöscht"),
    ("/buchungen/import", "Buchungen importiert"),
    ("/nebenkosten/4/irgendwas", "Abrechnung geändert"),
    ("/ganz/anders", "Änderung"),
])
def test_vorgang_aus_dem_pfad(path, label):
    assert audit.action(path) == label


def test_einzelheiten_ohne_geheimes_und_gekuerzt():
    form = "application/x-www-form-urlencoded"
    body = (b"csrf_token=abc&label=Dachrinne+%C3%BCber+Eck&password=geheim&neues_kennwort=x&api_token=y&back=%2Fa"
            b"&zurueck=%2Fb&login_token=z&leer=&tag=a&tag=b&lang=" + b"x" * 200)
    result = audit.details("/buchungen/neu", form, body, len(body))
    assert result == f"label=Dachrinne über Eck; tag=a, b; lang={'x' * 79}…"
    assert audit.details("/konto/kennwort", form, b"current=alt&new=neu", 19) == ""
    assert audit.details("/dokumente/hochladen", "multipart/form-data; boundary=x", b"", 5000) == "Datei-Upload"
    many = "&".join(f"feld{n}=wert{n}" for n in range(400)).encode()
    long = audit.details("/x", form, many, len(many))  # der Schluss nennt, wie viele Felder nicht mehr dastehen
    shown = long.count("=")
    assert len(long) <= audit.DETAILS_MAX and long.endswith(f"; … und {400 - shown} weitere Felder") and shown > 90
    cut = audit.details("/x", form, b"a=1&b=2&c=abgeschn", 90000)  # nur der Anfang wurde gemerkt
    assert cut == "a=1; b=2; …"
    items = b'{"items": [{"name": "Wasser", "amount": "12"}, {"name": "Strom"}], "step": 2, "password": "x"}'
    assert audit.details("/nebenkosten/4/positionen", "application/json", items, len(items)) == "2 Positionen; Felder: step"
    assert audit.details("/x", "application/json", b"kein json", 9) == "JSON"


async def test_buchung_steht_mit_benutzer_vorgang_und_feldern_im_protokoll(engine, tmp_path):
    user_id = await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id = await house(conn)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert await log(engine) == []  # die Anmeldung selbst steht nicht im Protokoll
        assert (await client.form("/buchungen/neu", booking_form(house_id))).status_code == 303
        row, = await log(engine)
        assert (row.user_id, row.username, row.action, row.path, row.status) == (
            user_id, "verwaltung", "Buchung angelegt", "/buchungen/neu", 303)
        assert "label=Dachrinne gereinigt" in row.details and "amount=120,50" in row.details
        assert f"target=h:{house_id}" in row.details and "party=Dachdecker Beispiel" in row.details
        assert "csrf" not in row.details and client.csrf not in row.details
        assert row.client  # Adresse des Aufrufers
        async with engine.connect() as conn:
            booking_id = (await conn.execute(text("SELECT id FROM bookings"))).scalar_one()
        assert (await client.form(f"/buchungen/{booking_id}/loeschen", {"back": "/buchungen"})).status_code == 303
        last = (await log(engine))[-1]
        assert (last.action, last.path, last.details) == ("Buchung gelöscht", f"/buchungen/{booking_id}/loeschen", "")
        await client.get("/buchungen")  # Lesen hinterlässt nichts
        assert len(await log(engine)) == 2


async def test_abgelehnte_eingabe_steht_nicht_im_protokoll(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    await add_user(engine, "gast", "leser")
    async with engine.begin() as conn:
        house_id = await house(conn)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert (await client.form("/buchungen/neu", booking_form(house_id, amount=""))).status_code == 422
        assert (await client.post("/buchungen/neu", data=booking_form(house_id))).status_code == 403  # ohne CSRF-Token
        assert (await client.form("/buchungen/neu", booking_form(house_id, amount="1"))).status_code == 303
    async with make_client(engine, tmp_path) as client:
        await client.login("gast")
        assert (await client.form("/buchungen/neu", booking_form(house_id))).status_code == 403  # Rolle reicht nicht
    async with make_client(engine, tmp_path) as client:  # nicht angemeldet
        assert (await client.post("/buchungen/neu", data=booking_form(house_id))).status_code == 303
    rows = await log(engine)
    assert [(row.username, row.action) for row in rows] == [("verwaltung", "Buchung angelegt")]


async def test_kennwortwechsel_steht_ohne_kennwort_im_protokoll(engine, tmp_path):
    await add_user(engine, "chef", "admin")
    async with make_client(engine, tmp_path) as client:
        await client.login("chef")
        wrong = await client.form("/konto/kennwort", {"current": "falsch", "new": NEW_PASSWORD, "repeat": NEW_PASSWORD})
        assert wrong.status_code == 303
        changed = await client.form("/konto/kennwort", {"current": PASSWORD, "new": NEW_PASSWORD, "repeat": NEW_PASSWORD})
        assert changed.status_code == 303
        created = await client.form("/einstellungen/benutzer", {"username": "neu", "display_name": "Neu Hier",
                                                               "role": "leser", "password": NEW_PASSWORD})
        assert created.status_code == 303
        assert (await client.form("/abmelden")).status_code == 303
    rows = await log(engine)
    assert [row.action for row in rows] == ["Kennwort geändert (mit Fehlermeldung)", "Kennwort geändert",
                                            "Benutzer angelegt"]
    assert rows[0].details == rows[1].details == ""
    assert rows[2].details == "username=neu; display_name=Neu Hier; role=leser"
    assert not any(secret in f"{row.details}{row.path}" for row in rows for secret in (PASSWORD, NEW_PASSWORD, "falsch"))


async def test_seite_nur_fuer_administratoren(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    chef = await add_user(engine, "chef", "admin")
    async with engine.begin() as conn:
        house_id = await house(conn)
        await audit.record(conn, user_id=chef, username="chef", path="/haeuser/1/bearbeiten", status=303,
                           details="name=Altbau <b>Nord</b>")
        await audit.record(conn, user_id=None, username="ehemalig", path="/fristen", status=303, details="title=Zähler")
        await conn.execute(text("UPDATE audit_log SET at = now() - interval '40 days' WHERE username = 'ehemalig'"))
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        assert (await client.form("/buchungen/neu", booking_form(house_id))).status_code == 303
        assert (await client.get("/einstellungen/protokoll")).status_code == 403
        assert (await client.get("/einstellungen/protokoll/export")).status_code == 403
    async with make_client(engine, tmp_path) as client:
        await client.login("chef")
        assert 'href="/einstellungen/protokoll"' in (await client.get("/einstellungen")).text
        page = await client.get("/einstellungen/protokoll")
        assert page.status_code == 200
        for expected in ("Buchung angelegt", "Haus geändert", "Frist angelegt", "label=Dachrinne gereinigt",
                         "Altbau &lt;b&gt;Nord&lt;/b&gt;", "3 Einträge"):
            assert expected in page.text
        assert "<b>Nord</b>" not in page.text and "csrf_token=" not in page.text
        only = (await client.get(f"/einstellungen/protokoll?benutzer={chef}")).text
        assert "Haus geändert" in only and "Buchung angelegt" not in only and "Frist angelegt" not in only
        found = (await client.get("/einstellungen/protokoll?q=dachrinne&benutzer=")).text
        assert "Buchung angelegt" in found and "Haus geändert" not in found
        today = date.today()
        recent = (await client.get(f"/einstellungen/protokoll?von={today - timedelta(days=1)}&bis={today}")).text
        assert "Haus geändert" in recent and "Frist angelegt" not in recent
        old = (await client.get(f"/einstellungen/protokoll?bis={today - timedelta(days=30)}")).text
        assert "Frist angelegt" in old and "Haus geändert" not in old
        assert "Nichts gefunden." in (await client.get("/einstellungen/protokoll?q=gibt-es-nicht&von=unsinn")).text
        export = await client.get("/einstellungen/protokoll/export?q=ehemalig")
        assert export.headers["content-type"].startswith("text/csv")
        lines = export.text.lstrip("\ufeff").splitlines()
        assert lines[0] == "Zeitpunkt;Benutzer;Vorgang;Pfad;Status;Adresse;Einzelheiten" and len(lines) == 2
        assert lines[1].endswith(";ehemalig;Frist angelegt;/fristen;303;;title=Zähler")


async def test_blaettern(engine, tmp_path):
    chef = await add_user(engine, "chef", "admin")
    async with engine.begin() as conn:
        for number in range(1, 61):
            await audit.record(conn, user_id=chef, username="chef", path="/fristen", status=303,
                               details=f"title=Nummer{number:02d}")
        rows, count = await audit.listing(conn, limit=50)
        assert (len(rows), count, rows[0].details) == (50, 60, "title=Nummer60")
        rest, _ = await audit.listing(conn, offset=50, limit=50)
        assert [row.details for row in rest][-1] == "title=Nummer01" and len(rest) == 10
        assert [(row.id, row.username) for row in await audit.users(conn)] == [(chef, "chef")]
        assert (await audit.listing(conn, query="100%"))[1] == 0  # % und _ sind in der Suche keine Platzhalter
    async with make_client(engine, tmp_path) as client:
        await client.login("chef")
        first = (await client.get("/einstellungen/protokoll")).text
        assert "Seite 1 von 2" in first and "Nummer60" in first and "Nummer10<" not in first
        second = (await client.get("/einstellungen/protokoll?seite=2")).text
        assert "Seite 2 von 2" in second and "Nummer01" in second and "Nummer60" not in second


async def test_aufbewahrung(engine, tmp_path):
    chef = await add_user(engine, "chef", "admin")
    async with engine.begin() as conn:
        for days in (0, 100, 800):
            await audit.record(conn, user_id=chef, username="chef", path="/fristen", status=303, details=f"alt={days}")
            await conn.execute(text("UPDATE audit_log SET at = now() - make_interval(days => :d) WHERE details = :t"),
                               {"d": days, "t": f"alt={days}"})
        assert await audit.prune(conn, 0) == 0  # 0: nie löschen
        assert await audit.prune(conn, 730) == 1
        assert [row.details for row in (await audit.listing(conn))[0]] == ["alt=0", "alt=100"]
        assert await audit.prune(conn, 30) == 1
        await conn.execute(text("UPDATE audit_log SET at = now() - interval '60 days'"))
    # nach einem Schreibvorgang räumt die Anwendung selbst auf
    async with make_client(engine, tmp_path, audit_keep_days=30) as client:
        await client.login("chef")
        assert (await client.form("/fristen", {"title": "Zähler ablesen", "due_on": "2027-01-15"})).status_code == 303
    rows = await log(engine)
    assert [row.action for row in rows] == ["Frist angelegt"] and "title=Zähler ablesen" in rows[0].details
