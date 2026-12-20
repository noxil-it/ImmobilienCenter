"""Import von Buchungen: eigene Liste und Kontoauszug lesen, Vorschläge, Vorschau und Übernahme."""

from datetime import date
from decimal import Decimal as D
from html.parser import HTMLParser

import pytest
from sqlalchemy import text

from app import access, estate, fmt, importer, ledger, rents
from tests.conftest import add_user, make_client
from tools import beispieldaten

pytestmark = pytest.mark.anyio
TODAY = date.today()
THIS = fmt.month_start(TODAY)

LISTE = (
    "Datum;Haus;Wohnung;Art;Bezeichnung;Empfänger/Zahler;Betrag;Kostenart;Abrechnungsjahr;Gutschrift\r\n"
    "12.01.2026;Testhaus;;Betriebskosten (umlagefähig);Bescheid;Stadtkasse;-412,60;{cost};2025;\r\n"
    "20.02.2026;Testhaus;;betriebskosten;Gutschrift Wasser;Stadtwerke;45,50;;;ja\r\n"
    "03.02.2026;Testhaus;WE 01;Reparatur;Wasserhahn;Sanitär Albrecht;185,00;;;\r\n")
SPARKASSE = (
    '"Auftragskonto";"Buchungstag";"Valutadatum";"Buchungstext";"Verwendungszweck";"Glaeubiger ID";"Mandatsreferenz";'
    '"Kundenreferenz (End-to-End)";"Sammlerreferenz";"Lastschrift Ursprungsbetrag";"Auslagenersatz Ruecklastschrift";'
    '"Beguenstigter/Zahlungspflichtiger";"Kontonummer/IBAN";"BIC (SWIFT-Code)";"Betrag";"Waehrung";"Info"\r\n')


def sparkasse(*rows: tuple[date, str, str, str]) -> str:
    """Kontoauszug im Format „CSV-CAMT“: (Tag, Zahlungsbeteiligter, Verwendungszweck, Betrag)."""
    return SPARKASSE + "".join(
        f'"DE00";"{on:%d.%m.%y}";"{on:%d.%m.%y}";"UEBERWEISUNG";"{purpose}";"";"";"";"";"";"";"{party}";'
        f'"DE12500105170648489890";"INGDDEFFXXX";"{amount}";"EUR";"Umsatz gebucht"\r\n'
        for on, party, purpose, amount in rows)


class Preview(HTMLParser):
    """Die Felder des Formulars der Übernahme, wie ein Browser sie absenden würde."""

    def __init__(self, html: str):
        super().__init__()
        self.fields: dict = {}
        self.inside = False
        self.select = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        found = dict(attrs)
        if tag == "form":
            self.inside = found.get("action") == "/buchungen/import"
        elif not self.inside:
            return
        elif tag == "input" and found.get("name"):
            if found.get("type") != "checkbox" or "checked" in found:
                self.fields[found["name"]] = found.get("value") or ""
        elif tag == "select":
            self.select = found.get("name")
            self.fields[self.select] = ""
        elif tag == "option" and self.select and "selected" in found:
            self.fields[self.select] = found.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None

    @property
    def picked(self) -> list[int]:
        return sorted(int(name[1:-5]) for name in self.fields if name.endswith("_pick"))


async def upload(client, data: str | bytes, name: str = "datei.csv"):
    if isinstance(data, str):
        data = data.encode("utf-8-sig")
    return await client.post("/buchungen/import/vorschau", data={"csrf_token": client.csrf},
                             files={"file": (name, data, "text/csv")})


async def house(conn) -> tuple[int, int, str]:
    """Ein Haus mit einer Wohnung; dazu der Name einer Kostenart."""
    house_id = await estate.save_house(conn, None, name="Testhaus", street="Testweg 1", zip_code="04109", city="Leipzig",
                                       year_built=None, purchased_on=None, purchase_price=None, notes="")
    unit_id = await estate.save_unit(conn, None, house_id=house_id, label="WE 1", position="EG", area=D(60), rooms=D(2),
                                     features="", extras="", mea=None)
    cost = (await conn.execute(text(
        "SELECT name FROM cost_types WHERE active AND allocable ORDER BY sort, name LIMIT 1"))).scalar_one()
    return house_id, unit_id, cost


async def count(engine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT count(*) FROM bookings"))).scalar_one()


# --- Lesen ohne Datenbank --------------------------------------------------------------------------------------------

def test_eigene_liste_mit_semikolon_und_mit_komma():
    kind, rows = importer.read(LISTE.format(cost="Grundsteuer").encode("utf-8-sig"))
    assert kind == "liste" and len(rows) == 3 and not any(row.error for row in rows)
    first, credit, repair = rows
    assert (first.booked_on, first.amount, first.category, first.credit) == (date(2026, 1, 12), D("412.60"),
                                                                              "betriebskosten", False)
    assert first.cost_year == 2025 and first.names == {"house": "Testhaus", "unit": "", "cost_type": "Grundsteuer"}
    assert first.signed == D("-412.60")  # eine Ausgabe, mit oder ohne Minus geschrieben
    assert credit.credit and credit.signed == D("45.50")
    assert (repair.category, repair.party, repair.names["unit"], repair.line) == ("reparatur", "Sanitär Albrecht", "WE 01", 4)
    # Komma als Trennzeichen, andere Reihenfolge, nur die Pflichtspalten, Kopf in beliebiger Schreibweise
    kind, rows = importer.read(b'betrag,ART,haus,DATUM\n"1.250,00",Sonstige Einnahme,Gartenweg 4,2026-03-01\n'
                               b"240.5,verwaltung,Gartenweg 4,01.03.2026\n-30,Sonstige Einnahme,Gartenweg 4,1.3.2026\n")
    assert kind == "liste" and [row.amount for row in rows] == [D("1250.00"), D("240.50"), D("30.00")]
    assert [row.category for row in rows] == ["sonstige_einnahme", "verwaltung", "sonstige_einnahme"]
    assert [row.signed for row in rows] == [D("1250.00"), D("-240.50"), D("-30.00")]  # Einnahme mit Minus: Rückzahlung
    assert all(row.booked_on == date(2026, 3, 1) and row.label == "" for row in rows)


def test_datei_aus_excel_mit_umlauten():
    data = ("Datum;Haus;Art;Betrag;Bezeichnung\r\n05.03.2026;Lindenstraße 12;Sonstige Ausgabe (nicht umlagefähig);"
            "19,90;Müllgebühr für Gäste\r\n").encode("cp1252")
    kind, rows = importer.read(data)
    assert kind == "liste" and rows[0].names["house"] == "Lindenstraße 12"
    assert (rows[0].label, rows[0].category, rows[0].error) == ("Müllgebühr für Gäste", "sonstige_ausgabe", "")


def test_unlesbare_dateien():
    with pytest.raises(importer.Unreadable, match="„Betrag“"):
        importer.read(b"Datum;Haus;Art\n01.03.2026;Testhaus;Reparatur\n")
    with pytest.raises(importer.Unreadable, match="„Haus“ und „Betrag“"):
        importer.read(b"Datum,Art,Bezeichnung\n01.03.2026,Reparatur,Hahn\n")
    for data in (b"", b"PK\x03\x04\x00\x00irgendwas", b"Name;Ort\nErika;Leipzig\n", b"Datum;Haus;Art;Betrag\n"):
        with pytest.raises(importer.Unreadable):
            importer.read(data)
    with pytest.raises(importer.Unreadable, match="2 MB"):
        importer.read(b"Datum;Haus;Art;Betrag\n" + b"x" * (importer.MAX_BYTES + 1))
    # einzelne Zellen, die nicht passen, sind kein Grund, die Datei abzulehnen: Die Zeile zeigt den Fehler
    _, rows = importer.read(b"Datum;Haus;Art;Betrag\n31.02.2026;Testhaus;Reparatur;12\n01.03.2026;Testhaus;Zauberei;x\n")
    assert "Datum" in rows[0].error and "Art „Zauberei“ unbekannt" in rows[1].error and "Betrag" in rows[1].error


def test_mehr_als_500_zeilen():
    head = "Datum;Haus;Art;Betrag\n"
    line = "01.03.2026;Testhaus;Reparatur;12,00\n"
    assert len(importer.read((head + line * importer.MAX_ROWS).encode())[1]) == importer.MAX_ROWS
    with pytest.raises(importer.Unreadable, match="501 Zeilen.*höchstens 500.*teilen"):
        importer.read((head + line * (importer.MAX_ROWS + 1)).encode())
    with pytest.raises(importer.Unreadable, match="höchstens 500"):
        importer.read(sparkasse(*[(date(2026, 3, 2), "Stadtwerke", "Abschlag", "-1,00")] * 501).encode())


def test_kontoauszug_mit_einer_betragsspalte():
    kind, rows = importer.read(sparkasse(
        (date(2026, 3, 2), "WINTER, CARLA", "Miete Maerz WE 1", "731,00"),
        (date(2026, 3, 5), "Stadtwerke Leipzig GmbH", "Abschlag Wasser 4711", "-1.240,00")).encode("cp1252"))
    assert kind == "konto" and len(rows) == 2
    rent, water = rows
    assert (rent.booked_on, rent.amount, rent.flow, rent.party) == (date(2026, 3, 2), D("731.00"), "in", "WINTER, CARLA")
    assert rent.text == "Miete Maerz WE 1" and rent.iban == "DE12500105170648489890" and rent.category == ""
    assert (water.amount, water.flow, water.signed, water.label) == (D("1240.00"), "out", D("-1240.00"),
                                                                    "Abschlag Wasser 4711")


def test_kontoauszug_mit_soll_und_haben():
    data = ("Kontoauszug;DE00 1234 5678\nZeitraum;01.03.2026 - 31.03.2026\n\n"
            "Buchungsdatum;Wertstellung;Auftraggeber/Empfänger;Verwendungszweck;Soll;Haben\n"
            "03.03.2026;03.03.2026;Musterbank Leipzig;Kontoführung März;14,90;\n"
            "04.03.2026;04.03.2026;Thea Lorenz;Miete;;690,00\n"
            ";;;Endsaldo;;\n")
    kind, rows = importer.read(data.encode())
    assert kind == "konto" and [(row.flow, row.amount) for row in rows] == [("out", D("14.90")), ("in", D("690.00"))]
    assert rows[0].party == "Musterbank Leipzig" and rows[0].line == 5 and rows[1].booked_on == date(2026, 3, 4)
    # Zahler und Empfänger in zwei Spalten, Tabulator als Trennzeichen, Vorzeichen hinter der Zahl
    kind, rows = importer.read("Buchungsdatum\tZahlungspflichtige*r\tZahlungsempfänger*in\tVerwendungszweck\tBetrag (€)\n"
                               "2026-03-03\tHausverwaltung\tGartenbau Wiese\tRasen\t120,00-\n"
                               "2026-03-04\tEmil Kraft\tHausverwaltung\tMiete\t610,00\n".encode())
    assert kind == "konto" and [(row.flow, row.party) for row in rows] == [("out", "Gartenbau Wiese"), ("in", "Emil Kraft")]


def test_namen_der_mieter():
    assert importer.name_keys("Anton und Greta Vogel") == [{"anton", "vogel"}, {"greta", "vogel"}]
    assert importer.name_keys("Winter, Carla") == [{"winter", "carla"}]
    assert importer.name_keys("Familie Okafor") == [{"okafor"}] and importer.name_keys("Familie Ott") == []


# --- Vorschläge und Stand --------------------------------------------------------------------------------------------

async def test_vorschlaege_im_kontoauszug(engine):
    async with engine.begin() as conn:
        await beispieldaten.fill(conn, TODAY)
    late = fmt.add_months(THIS, -2)  # diese Miete gilt in den Beispieldaten als nicht gezahlt
    async with engine.connect() as conn:
        last = (await conn.execute(text(
            "SELECT house_id, unit_id, category FROM bookings WHERE party = 'Heizungsbau Mertens' "
            "ORDER BY booked_on DESC, id DESC LIMIT 1"))).one()
        fee = (await conn.execute(text(
            "SELECT booked_on, house_id FROM bookings WHERE party = 'Musterbank Leipzig' "
            "ORDER BY booked_on DESC, id DESC LIMIT 1"))).one()
        units = {row.tenant: row for row in await conn.execute(text(
            "SELECT l.tenant, l.unit_id, u.house_id FROM leases l JOIN units u ON u.id = l.unit_id"))}
        kind, rows = importer.read(sparkasse(
            (TODAY, "WINTER, CARLA", "Miete", "731,00"),
            (late.replace(day=5), "Reimann, Lukas", "Miete verspaetet", "650,00"),
            (TODAY, "HEIZUNGSBAU MERTENS GMBH", "Rechnung 4711", "-318,00"),
            (TODAY, "Unbekannt GmbH", "Rechnung 1", "-99,00"),
            (fee.booked_on, "Musterbank Leipzig", "Entgelt", "-14,90"),
            (TODAY, "Paula Brandt", "Miete", "0,00")).encode())
        known = await importer.catalog(conn, scope=access.ALL)
        importer.suggest(rows, known)
        await importer.assess(conn, rows, known, scope=access.ALL)
    booked, open_rent, repeat, unknown, double, empty = rows
    carla, lukas = units["Carla Winter"], units["Lukas Reimann"]
    assert (booked.category, booked.unit_id, booked.rent_month, booked.state, booked.pick) == (
        "miete", carla.unit_id, THIS, "gebucht", False)  # die Anwendung hat die Miete schon von selbst gebucht
    assert (open_rent.category, open_rent.unit_id, open_rent.rent_month, open_rent.state, open_rent.pick) == (
        "miete", lukas.unit_id, late, "bereit", True)
    assert open_rent.note == "Mieter: Lukas Reimann" and open_rent.label.startswith("Miete ")
    assert (repeat.house_id, repeat.unit_id, repeat.category) == tuple(last) and (repeat.state, repeat.pick) == ("bereit", True)
    assert (unknown.category, unknown.house_id, unknown.state, unknown.pick) == ("", None, "offen", False)
    assert (double.category, double.house_id, double.state, double.pick) == ("verwaltung", fee.house_id, "vorhanden", False)
    assert empty.state == "fehler" and "Betrag" in empty.error and not empty.pick


async def test_eigene_liste_findet_haus_wohnung_und_kostenart(engine):
    async with engine.begin() as conn:
        house_id, unit_id, cost = await house(conn)
        cost_id = (await conn.execute(text("SELECT id FROM cost_types WHERE name = :n"), {"n": cost})).scalar_one()
        data = LISTE.format(cost=cost) + ("01.03.2026;Nirgendwo 1;;Reparatur;Tür;;10,00;;;\r\n"
                                          "01.03.2026;Testweg 1;WE 9;Reparatur;Tür;;10,00;;;\r\n"
                                          "01.03.2026;Testhaus;;Betriebskosten;Rätsel;;10,00;Zauberei;;\r\n")
        kind, rows = importer.read(data.encode("utf-8-sig"))
        known = await importer.catalog(conn, scope=access.ALL)
        importer.assign(rows, known)
        await importer.assess(conn, rows, known, scope=access.ALL)
        assert [(row.house_id, row.unit_id, row.state) for row in rows[:3]] == [
            (house_id, None, "bereit"), (house_id, None, "bereit"), (house_id, unit_id, "bereit")]  # „WE 01“ = „WE 1“
        assert rows[0].cost_type_id == cost_id and rows[0].cost_year == 2025
        assert [row.state for row in rows[3:]] == ["fehler"] * 3 and not any(row.pick for row in rows[3:])
        assert rows[3].error == "Haus „Nirgendwo 1“ unbekannt" and rows[4].error == "Wohnung „WE 9“ unbekannt"
        assert rows[4].house_id == house_id and rows[5].error == "Kostenart „Zauberei“ unbekannt"


# --- Seiten ----------------------------------------------------------------------------------------------------------

async def test_leser_hat_keinen_zugriff(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        assert (await client.get("/buchungen/import")).status_code == 303  # ohne Anmeldung
        await client.login("lesen")
        assert (await client.get("/buchungen/import")).status_code == 403
        assert (await client.get("/buchungen/import/muster.csv")).status_code == 403
        assert (await upload(client, LISTE)).status_code == 403
        assert (await client.form("/buchungen/import", {"r0_date": "2026-03-01", "r0_pick": "1"})).status_code == 403
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = await client.get("/buchungen/import")
        assert page.status_code == 200 and 'action="/buchungen/import/vorschau"' in page.text
        sample = await client.get("/buchungen/import/muster.csv")
        assert sample.status_code == 200 and sample.text.lstrip("\ufeff").startswith("Datum;Haus;Wohnung;Art;")
        kind, rows = importer.read(sample.content)  # das Muster ist selbst eine lesbare Liste
        assert kind == "liste" and len(rows) == 2 and not any(row.error for row in rows)
        assert (await client.post("/buchungen/import", data={"r0_date": "2026-03-01"})).status_code == 403  # ohne Token
        assert await count(engine) == 0


async def test_vorschau_lehnt_unlesbares_ab(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        many = await upload(client, "Datum;Haus;Art;Betrag\n" + "01.03.2026;Testhaus;Reparatur;12,00\n" * 501)
        assert many.status_code == 422 and "höchstens 500" in many.text and "Bitte die Datei teilen" in many.text
        missing = await upload(client, "Datum;Haus;Art\n01.03.2026;Testhaus;Reparatur\n")
        assert missing.status_code == 422 and "fehlt die Spalte „Betrag“" in missing.text
        assert 'action="/buchungen/import/vorschau"' in missing.text  # die Auswahl der Datei steht wieder da
        none = await client.post("/buchungen/import/vorschau", data={"csrf_token": client.csrf})
        assert none.status_code == 422 and "Bitte eine Datei wählen" in none.text


async def test_uebernahme_bucht_genau_die_angehakten_zeilen(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        house_id, unit_id, cost = await house(conn)
    extra = "".join(f"{day:02d}.03.2026;Testhaus;;Verwaltung;Porto {n};Post;{n},10;;;\r\n"
                    for n in range(1, 121) for day in [n % 28 + 1])
    data = LISTE.format(cost=cost) + "01.03.2026;Nirgendwo 1;;Reparatur;Tür;<b>Fremd</b>;10,00;;;\r\n" + extra
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = await upload(client, data, "liste 2026.csv")
        assert page.status_code == 200 and "Eigene Liste · liste 2026.csv · 124 Zeilen" in page.text
        assert "Haus „Nirgendwo 1“ unbekannt" in page.text and "&lt;b&gt;Fremd&lt;/b&gt;" in page.text
        assert await count(engine) == 0  # die Vorschau speichert nichts
        form = Preview(page.text)
        assert form.picked == [0, 1, 2, *range(4, 124)]  # alles außer der Zeile mit dem unbekannten Haus
        assert len(form.fields) > 1000  # mehr Felder, als Starlette ohne Weiteres liest
        assert form.fields["r2_target"] == f"u:{unit_id}" and form.fields["r0_target"] == f"h:{house_id}"
        fields = {name: value for name, value in form.fields.items()
                  if not name.endswith("_pick") or int(name[1:-5]) in (0, 1, 2, 4, 5, 123)}
        fields.update({"r4_label": "Porto geändert", "r5_category": "sonstige_ausgabe", "r3_target": f"h:{house_id}"})
        done = await client.form("/buchungen/import", fields)
        assert done.status_code == 303 and done.headers["location"] == "/buchungen"
        assert "6 Buchungen übernommen" in (await client.get("/buchungen")).text
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT booked_on, house_id, unit_id, category, amount, label, party, cost_year, c.name AS cost, created_by "
                "FROM bookings b LEFT JOIN cost_types c ON c.id = b.cost_type_id ORDER BY b.id"))).all()
        assert [(row.category, row.amount, row.label) for row in rows] == [
            ("betriebskosten", D("-412.60"), "Bescheid"), ("betriebskosten", D("45.50"), "Gutschrift Wasser"),
            ("reparatur", D("-185.00"), "Wasserhahn"), ("verwaltung", D("-1.10"), "Porto geändert"),
            ("sonstige_ausgabe", D("-2.10"), "Porto 2"), ("verwaltung", D("-120.10"), "Porto 120")]
        assert (rows[0].booked_on, rows[0].cost_year, rows[0].cost, rows[0].unit_id) == (date(2026, 1, 12), 2025, cost, None)
        assert rows[2].unit_id == unit_id and rows[2].party == "Sanitär Albrecht" and rows[1].cost_year is None
        assert all(row.house_id == house_id and row.created_by for row in rows)
        # dieselbe Datei noch einmal: Was schon gebucht ist, ist nicht mehr vorgewählt
        again = Preview((await upload(client, data)).text)
        assert again.picked == [*range(6, 123)] and "schon vorhanden" in (await upload(client, data)).text
        # der Export der Buchungen ist selbst eine Liste für den Import
        export = (await client.get("/buchungen/export")).content
        back = await upload(client, export, "Buchungen.csv")
        assert back.status_code == 200 and "Eigene Liste" in back.text
        # alles schon vorhanden; nur die Gutschrift (vierte Zeile) erkennt der Import nicht wieder, solange der
        # Export sie nicht kennzeichnet
        assert set(Preview(back.text).picked) <= {3} and back.text.count("schon vorhanden") >= 5


async def test_fehlerhafte_zeile_bucht_nichts(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    async with engine.begin() as conn:
        _, _, cost = await house(conn)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        form = Preview((await upload(client, LISTE.format(cost=cost))).text)
        assert form.picked == [0, 1, 2]
        failed = await client.form("/buchungen/import", {**form.fields, "r0_cost_year": "25"})
        assert failed.status_code == 422 and "Nichts gebucht: 1 Zeile hat einen Fehler." in failed.text
        assert "Bitte das Abrechnungsjahr vierstellig angeben." in failed.text and await count(engine) == 0
        shown = Preview(failed.text)  # die Vorschau steht wieder da, mit den Eingaben und den Haken
        assert shown.picked == [0, 1, 2] and shown.fields["r0_cost_year"] == "25" and shown.fields["r2_label"] == "Wasserhahn"
        gone = await client.form("/buchungen/import", {**form.fields, "r2_target": "u:999"})
        assert gone.status_code == 422 and "Diese Wohnung gibt es nicht." in gone.text and await count(engine) == 0
        nothing = await client.form("/buchungen/import", {name: value for name, value in form.fields.items()
                                                          if not name.endswith("_pick")})
        assert nothing.status_code == 422 and "Keine Zeile ist angehakt." in nothing.text
        assert (await client.form("/buchungen/import", {})).status_code == 303 and await count(engine) == 0
        assert (await client.form("/buchungen/import", shown.fields | {"r0_cost_year": "2025"})).status_code == 303
        assert await count(engine) == 3


async def test_miete_aus_dem_kontoauszug(engine, tmp_path):
    await add_user(engine, "verwaltung", "verwalter")
    before = fmt.add_months(THIS, -1)
    async with engine.begin() as conn:
        house_id, unit_id, _ = await house(conn)
        lease_id = await estate.save_lease(
            conn, None, unit_id=unit_id, tenant="Erika Beispiel", email="", phone="", persons=1,
            start_on=fmt.add_months(THIS, -3), end_on=None, deposit=None, deposit_note="", rent_type="standard",
            notice_months=3, notes="", cold=D(500), nk=D(120), heat=D(80))
        await rents.sync(conn)
        assert await rents.mark_unpaid(conn, lease_id, before, None) == "Erika Beispiel"
        await ledger.save(conn, None, scope=access.ALL, booked_on=fmt.add_months(THIS, -2).replace(day=9), house_id=house_id, unit_id=None,
                          category="betriebskosten", amount=D(80), label="Abschlag", party="Stadtwerke Leipzig")
    data = sparkasse((before.replace(day=3), "BEISPIEL, ERIKA", "Miete", "700,00"),
                     (THIS, "Erika Beispiel", "Miete", "700,00"),
                     (before.replace(day=9), "STADTWERKE LEIPZIG GMBH", "Abschlag 0815", "-80,00"),
                     (before.replace(day=11), "Stadtwerke Leipzig GmbH", "Guthaben Abrechnung", "31,20"),
                     (before.replace(day=12), "Finanzamt", "Steuer", "-55,00"))
    async with make_client(engine, tmp_path) as client:
        await client.login("verwaltung")
        page = await upload(client, data, "umsaetze.csv")
        assert page.status_code == 200 and "Kontoauszug · umsaetze.csv · 5 Zeilen" in page.text
        assert "schon gebucht" in page.text and "unvollständig" in page.text and "Mieter: Erika Beispiel" in page.text
        form = Preview(page.text)
        assert form.picked == [0, 2]  # die offene Miete und der Abschlag wie beim letzten Mal
        assert form.fields["r0_target"] == form.fields["r1_target"] == f"u:{unit_id}"
        assert (form.fields["r0_category"], form.fields["r2_category"], form.fields["r2_target"]) == (
            "miete", "betriebskosten", f"h:{house_id}")
        assert (form.fields["r3_category"], form.fields["r4_category"], form.fields["r4_target"]) == ("", "", "")
        # die schon gebuchte Miete trotzdem anhaken: Die Buchung lehnt sie ab, und nichts wird gebucht
        twice = await client.form("/buchungen/import", {**form.fields, "r1_pick": "1"})
        assert twice.status_code == 422 and "schon gebucht" in twice.text
        # das Guthaben des Versorgers zuordnen: Geld kommt bei einer Ausgabe-Art herein, also eine Gutschrift
        fields = {**form.fields, "r3_pick": "1", "r3_target": f"h:{house_id}", "r3_category": "betriebskosten"}
        assert (await client.form("/buchungen/import", fields)).status_code == 303
        async with engine.connect() as conn:
            rent = (await conn.execute(text(
                "SELECT amount, rent_cold, rent_nk, booked_on, auto, lease_id, party FROM bookings "
                "WHERE category = 'miete' AND rent_month = :m"), {"m": before})).one()
            assert (rent.amount, rent.rent_cold, rent.rent_nk, rent.auto, rent.lease_id) == (D(700), D(500), D(120), False,
                                                                                         lease_id)
            assert rent.booked_on == before.replace(day=3) and rent.party == "BEISPIEL, ERIKA"
            assert await rents.unpaid_count(conn, scope=access.ALL) == 0  # mit der Buchung gilt der Monat als gezahlt
            costs = (await conn.execute(text(
                "SELECT amount, label FROM bookings WHERE category = 'betriebskosten' AND booked_on >= :d ORDER BY booked_on"),
                {"d": before})).all()
            assert [tuple(row) for row in costs] == [(D("-80.00"), "Abschlag 0815"), (D("31.20"), "Guthaben Abrechnung")]
        # eine Abbuchung lässt sich nicht als Miete buchen
        wrong = await client.form("/buchungen/import", {
            name: value for name, value in form.fields.items() if not name.endswith("_pick")} | {
            "r4_pick": "1", "r4_target": f"u:{unit_id}", "r4_category": "miete"})
        assert wrong.status_code == 422 and "Eine Abbuchung kann keine Miete sein." in wrong.text
        # derselbe Auszug noch einmal: Nichts ist mehr vorgewählt
        assert Preview((await upload(client, data)).text).picked == []
