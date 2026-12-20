"""Beispieldaten für die Entwicklung: drei Häuser mit Wohnungen, Mietern, Buchungen mehrerer Jahre und Dokumenten.

    python -m tools.beispieldaten daten            # füllt die Datenbank aus DATABASE_URL (nur, wenn sie leer ist)
    python -m tools.beispieldaten dateien <Ordner> # legt eine Übungsfreigabe an (Ordner je Haus, PDF, Scan, Word, Excel)

Alle Namen sind erfunden. Aufruf über compose.dev.yml, siehe docs/ENTWICKLUNG.md."""

import asyncio
import io
import random
import sys
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app import access, claims, estate, fmt, ledger, meters, nk, rents, stammdaten, works
from app.config import get_settings

# Haus -> (Straße, PLZ, Ort, Baujahr, gekauft, Kaufpreis, Wohnungen)
# Wohnung: (Bezeichnung, Lage, Fläche, Zimmer, Ausstattung, Zubehör, Mietverhältnisse)
# Mietverhältnis: (Mieter, Personen, Beginn (Jahre zurück, Monat), Ende (Jahre zurück, Monat) oder None, Kaltmiete je m²)
HOUSES = (
    ("Lindenstraße 12", "04105", "Leipzig", 1998, date(2016, 4, 1), 780000, (
        ("WE 1", "EG links", "58.4", "2", "Terrasse, Einbauküche", "Keller", (("Carla Winter", 1, (9, 3), None, "7.40"),)),
        ("WE 2", "EG rechts", "71.2", "3", "Terrasse", "Keller, Stellplatz", (("Familie Aydın", 4, (5, 8), None, "7.90"),)),
        ("WE 3", "1. OG links", "58.4", "2", "Balkon", "Keller", (
            ("Jonas Sommer", 1, (6, 1), (1, 6), "7.60"), ("Mira Petrović", 2, (1, 8), None, "8.90"))),
        ("WE 4", "1. OG rechts", "71.2", "3", "Balkon, Einbauküche", "Keller", (("Henrik und Paula Brandt", 2, (3, 5), None, "8.30"),)),
        ("WE 5", "2. OG links", "58.4", "2", "Balkon", "Keller", (("Thea Lorenz", 1, (2, 2), None, "8.70"),)),
        ("WE 6", "2. OG rechts", "84.0", "4", "Balkon, Gäste-WC", "Keller, Stellplatz", (("Familie Okafor", 3, (7, 10), None, "7.70"),)),
    )),
    ("Gartenweg 4", "04229", "Leipzig", 1974, date(2019, 9, 1), 420000, (
        ("WE 1", "EG", "64.0", "3", "Gartenanteil", "Keller", (("Ingrid Baumann", 1, (14, 5), None, "6.10"),)),
        ("WE 2", "1. OG", "64.0", "3", "Balkon", "Keller", (("Lukas Reimann", 2, (4, 11), None, "7.20"),)),
        ("WE 3", "2. OG", "64.0", "3", "Balkon, Bad modernisiert", "Keller", (
            ("Sofia Marini", 1, (5, 2), (2, 9), "6.80"), ("Emil Kraft", 1, (2, 11), None, "8.40"))),
        ("WE 4", "DG", "47.5", "2", "Dachschrägen", "", (("Nele Hartwig", 1, (3, 3), (0, 2), "7.50"),)),
    )),
    ("Am Markt 7", "04600", "Altenburg", 1912, date(2021, 1, 15), 310000, (
        ("Laden", "EG", "92.0", None, "Schaufenster", "Lager", (("Buchhandlung Seitenweise", 0, (4, 1), None, "9.50"),)),
        ("WE 1", "1. OG", "88.5", "3", "Stuck, Dielen", "Keller", (("Anton und Greta Vogel", 2, (4, 6), None, "6.20"),)),
        ("WE 2", "2. OG", "88.5", "3", "Dielen", "Keller", (("Familie Nowak", 4, (2, 4), None, "6.60"),)),
    )),
)
# Betriebskosten je Haus und Jahr: Kostenart -> (Empfänger, Betrag je m² und Jahr, Monate der Zahlung)
OPERATING = (
    ("Grundsteuer", "Stadtkasse", "3.10", (2, 5, 8, 11)),
    ("Wasser und Abwasser", "Stadtwerke", "7.80", (3, 6, 9, 12)),
    ("Müllabfuhr", "Stadtreinigung", "2.40", (2, 8)),
    ("Gebäudereinigung", "Reinigung Kühn", "3.00", tuple(range(1, 13))),
    ("Gartenpflege", "Gartenbau Wiese", "1.50", (4, 6, 9)),
    ("Allgemeinstrom", "Stadtwerke", "0.90", (1, 7)),
    ("Gebäudeversicherung", "Sächsische Versicherung", "2.80", (1,)),
    ("Schornsteinfeger", "Schornsteinfegermeister Kessler", "0.55", (5,)),
    ("Hauswart", "Hausmeisterdienst Lange", "3.60", tuple(range(1, 13))),
    ("Heizung und Warmwasser", "Stadtwerke", "13.50", tuple(range(1, 13))),
)
# Einzelne Ausgaben: (Haus, Wohnung oder None, Jahre zurück, Monat, Art, Betrag, Bezeichnung, Empfänger)
SINGLE = (
    (0, None, 3, 9, "instandhaltung", 1840, "Dachrinnen gereinigt und abgedichtet", "Dachdecker Franke"),
    (0, None, 2, 4, "instandhaltung", 4260, "Fassade Sockel ausgebessert und gestrichen", "Malerbetrieb Roth"),
    (0, "WE 3", 1, 7, "modernisierung", 9800, "Bad erneuert nach Auszug", "Sanitär Albrecht"),
    (0, "WE 3", 1, 7, "reparatur", 640, "Parkett geschliffen", "Bodenleger Thiel"),
    (0, "WE 6", 0, 2, "reparatur", 385, "Thermostatventile getauscht", "Heizungsbau Mertens"),
    (0, None, 0, 5, "instandhaltung", 1290, "Treppenhaus gestrichen", "Malerbetrieb Roth"),
    (0, "WE 1", 2, 11, "reparatur", 270, "Rollladen Terrasse repariert", "Fensterbau Jahn"),
    (1, None, 3, 6, "modernisierung", 28500, "Heizung auf Brennwert umgestellt", "Heizungsbau Mertens"),
    (1, "WE 3", 2, 10, "modernisierung", 11200, "Bad und Elektrik erneuert", "Sanitär Albrecht"),
    (1, None, 1, 3, "instandhaltung", 2150, "Kellerabgang abgedichtet", "Bau Lindner"),
    (1, "WE 1", 0, 4, "reparatur", 420, "Wasserhahn Küche und Spülkasten", "Sanitär Albrecht"),
    (1, "WE 4", 0, 3, "instandhaltung", 1650, "Wohnung nach Auszug gestrichen", "Malerbetrieb Roth"),
    (2, None, 3, 5, "modernisierung", 46800, "Dach neu gedeckt und gedämmt", "Dachdecker Franke"),
    (2, None, 2, 8, "instandhaltung", 3900, "Fenster Straßenseite überarbeitet", "Fensterbau Jahn"),
    (2, "Laden", 1, 2, "reparatur", 980, "Schaufensterscheibe ersetzt", "Glaserei Stein"),
    (2, "WE 2", 0, 6, "reparatur", 310, "Wohnungstür neu eingestellt, Schloss", "Schlüsseldienst Ebert"),
    (2, None, 1, 10, "instandhaltung", 5400, "Hausanschluss Abwasser saniert", "Bau Lindner"),
)


def _ago(today: date, years: int, month: int, day: int = 1) -> date:
    return date(today.year - years, month, day)


async def fill(conn: AsyncConnection, today: date) -> None:
    rnd = random.Random(7)
    await stammdaten.save_sender(conn, {
        "name": "Hausverwaltung Musterhof", "street": "Beispielallee 3", "zip": "04109", "city": "Leipzig",
        "phone": "0341 000000", "email": "verwaltung@example.org", "iban": "DE00 0000 0000 0000 0000 00",
        "bank": "Musterbank Leipzig"})
    cost_types = {row.name: row.id for row in await conn.execute(text("SELECT id, name FROM cost_types"))}
    first_year = today.year - 4
    house_ids, unit_ids = [], {}
    for index, (name, zip_code, city, built, bought, price, units) in enumerate(HOUSES):
        house_id = await estate.save_house(conn, None, name=name, street=name, zip_code=zip_code, city=city,
                                           year_built=built, purchased_on=bought, purchase_price=D(price), notes="")
        house_ids.append(house_id)
        area = sum(D(unit[2]) for unit in units)
        for label, position, size, rooms, features, extras, leases in units:
            unit_id = await estate.save_unit(conn, None, house_id=house_id, label=label, position=position,
                                             area=D(size), rooms=D(rooms) if rooms else None, features=features,
                                             extras=extras, mea=None)
            unit_ids[index, label] = unit_id
            for tenant, persons, start, end, per_area in leases:
                start_on = _ago(today, *start)
                end_on = fmt.month_end(_ago(today, *end)) if end else None
                cold = (D(size) * D(per_area)).quantize(D("1"))
                side = (D(size) * D("1.45")).quantize(D("1"))
                heat = (D(size) * D("1.15")).quantize(D("1"))
                lease_id = await estate.save_lease(
                    conn, None, unit_id=unit_id, tenant=tenant, email="", phone="", persons=max(persons, 1),
                    start_on=start_on, end_on=end_on, deposit=cold * 3, deposit_note="Sparbuch",
                    rent_type="staffel" if "Buchhandlung" in tenant else "standard", notice_months=3, notes="",
                    cold=cold, nk=side, heat=heat)
                # Mieterhöhungen: alle drei Jahre rund fünf Prozent, die Vorauszahlungen ziehen nach
                step = date(start_on.year + 3, start_on.month, 1)
                while step < today and (end_on is None or step < end_on):
                    cold = (cold * D("1.05")).quantize(D("1"))
                    side += 8
                    heat += 6
                    await estate.set_terms(conn, lease_id, valid_from=step, cold=cold, nk=side, heat=heat,
                                           note="Mieterhöhung nach § 558 BGB")
                    step = date(step.year + 3, step.month, 1)
        # Mieten bucht die Anwendung selbst (app/rents.py); eine gilt als nicht gezahlt und erscheint bei den Hinweisen
        for row in (await conn.execute(text(
                "SELECT l.id FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = :h "
                "AND l.tenant = 'Lukas Reimann'"), {"h": house_id})).all():
            await rents.mark_unpaid(conn, row.id, fmt.add_months(fmt.month_start(today), -2), None, today)
        # Betriebskosten und Verwaltung
        for year in range(first_year, today.year + 1):
            rise = D(1) + D("0.035") * (year - first_year)
            for name, party, per_area, months in OPERATING:
                if index == 2 and name in ("Gartenpflege", "Gebäudereinigung"):
                    continue
                part = (area * D(per_area) * rise / len(months)).quantize(D("0.01"))
                for m in months:
                    on = date(year, m, 12 + rnd.randint(0, 9))
                    if on > today:
                        continue
                    wobble = D(1) + D(rnd.randint(-6, 6)) / 100
                    await ledger.save(conn, None, scope=access.ALL, booked_on=on, house_id=house_id, unit_id=None,
                                      category="betriebskosten", amount=(part * wobble).quantize(D("0.01")),
                                      label=f"{name} {m:02d}/{year}" if len(months) > 4 else f"{name} {year}",
                                      party=party, cost_type_id=cost_types.get(name))
            for m in range(1, 13):
                if date(year, m, 28) <= today:
                    await ledger.save(conn, None, scope=access.ALL, booked_on=date(year, m, 28), house_id=house_id, unit_id=None,
                                      category="verwaltung", amount=D("14.90"), label="Kontoführung", party="Musterbank Leipzig")
            if date(year, 6, 20) <= today:
                await ledger.save(conn, None, scope=access.ALL, booked_on=date(year, 6, 20), house_id=house_id, unit_id=None,
                                  category="verwaltung", amount=D(380 + 40 * index), label=f"Steuerberatung Anlage V {year - 1}",
                                  party="Steuerkanzlei Berger")
            if date(year, 10, 5) <= today:
                await ledger.save(conn, None, scope=access.ALL, booked_on=date(year, 10, 5), house_id=house_id, unit_id=None,
                                  category="instandhaltung", amount=D(290 + 25 * (year - first_year)),
                                  label=f"Wartung Heizung {year}", party="Heizungsbau Mertens")
    for house, unit, years, month, category, amount, label, party in SINGLE:
        on = _ago(today, years, month, 17)
        if on > today:
            on = today - timedelta(days=20)
        await ledger.save(conn, None, scope=access.ALL, booked_on=on, house_id=house_ids[house],
                          unit_id=unit_ids[house, unit] if unit else None, category=category, amount=D(amount),
                          label=label, party=party)
    await ledger.save(conn, None, scope=access.ALL, booked_on=_ago(today, 1, 3, 9), house_id=house_ids[0], unit_id=None,
                      category="sonstige_einnahme", amount=D(1250), label="Erstattung Versicherung Leitungswasser",
                      party="Sächsische Versicherung")
    # Abrechnung des Vorjahres als Entwurf, dazu zwei eigene Termine
    await nk.create(conn, scope=access.ALL, house_id=house_ids[0], start=date(today.year - 1, 1, 1), end=date(today.year - 1, 12, 31),
                    user_id=None)
    await conn.execute(text(
        "INSERT INTO reminders (title, due_on, house_id, repeat_months, note) VALUES "
        "('Wartung Heizung', :a, :h1, 12, 'Heizungsbau Mertens'), ('Rauchwarnmelder prüfen', :b, NULL, 12, ''), "
        "('Zählerstände ablesen', :c, :h0, 12, 'Wasser und Heizung')"),
        {"a": today + timedelta(days=24), "b": today + timedelta(days=61), "c": today - timedelta(days=3),
         "h0": house_ids[0], "h1": house_ids[1]})
    await zaehler(conn, today)
    await ausbau(conn, today, house_ids)
    await arbeiten(conn, today, house_ids, unit_ids)


# Eigenleistungen: (Haus, Wohnung oder None, Jahre zurück, Monat, Tag, Art, Titel, Notiz, Stunden)
OWN_WORK = (
    (0, None, 1, 4, 6, "pflege", "Hecke geschnitten, Beete gemulcht", "", "3:30"),
    (0, None, 1, 11, 9, "wartung", "Dachrinnen gereinigt, Fallrohre gespült", "Laubfang Hofseite erneuert", "2,5"),
    (0, "WE 3", 1, 7, 2, "instandhaltung", "Wohnung nach Auszug gestrichen", "Wohnzimmer und Flur", "9"),
    (0, None, 0, 1, 15, "wartung", "Rauchwarnmelder geprüft", "alle Wohnungen und Treppenhaus", "1:45"),
    (0, "WE 6", 0, 2, 20, "reparatur", "Silikonfugen im Bad erneuert", "", "1,5"),
    (0, None, 0, 3, 3, "verwaltung", "Belege für die Nebenkostenabrechnung sortiert", "", "4"),
    (1, None, 0, 4, 11, "pflege", "Rasen vertikutiert und nachgesät", "", "2"),
    (2, "Laden", 0, 2, 8, "reparatur", "Türschließer eingestellt", "", "0:45"),
)


async def arbeiten(conn: AsyncConnection, today: date, house_ids: list[int], unit_ids: dict) -> None:
    """Instandhaltung und Tätigkeiten: Eigenleistungen mit Dauer und Stundensatz; als Fremdleistungen die einzelnen
    Ausgaben der Häuser und die Wartung der Heizung, verbunden mit ihrer Buchung."""
    rate = D("45")
    await works.save_default_rate(conn, rate)
    for house, unit, years, month, day, kind, title, note, hours in OWN_WORK:
        await works.save(conn, None, scope=access.ALL, house_id=house_ids[house], unit_id=unit_ids[house, unit] if unit else None,
                         done_on=min(_ago(today, years, month, day), today - timedelta(days=2)), kind=kind,
                         title=title, note=note, party="Robert Musterhof", hours=works.parse_hours(hours), rate=rate)
    booked = (await conn.execute(text(
        "SELECT id, booked_on, house_id, unit_id, category, -amount AS amount, label, party FROM bookings "
        "WHERE label = ANY(:labels) OR label LIKE 'Wartung Heizung %' ORDER BY booked_on, id"),
        {"labels": [entry[6] for entry in SINGLE]})).all()
    for row in booked:
        work_id = await works.save(conn, None, scope=access.ALL, house_id=row.house_id, unit_id=row.unit_id, done_on=row.booked_on,
                                   kind="wartung" if row.label.startswith("Wartung") else row.category,
                                   title=row.label, external=True, party=row.party, amount=row.amount)
        await conn.execute(text("UPDATE works SET booking_id = :b WHERE id = :w"), {"b": row.id, "w": work_id})


async def ausbau(conn: AsyncConnection, today: date, house_ids: list[int]) -> None:
    """Stammdaten zum ersten Haus, Eigentümer im Zeitverlauf, Personen eines Mietverhältnisses, eine Forderung."""
    first = house_ids[0]
    await conn.execute(text(
        "UPDATE houses SET land_register = 'Leipzig Blatt 4711, Flur 12, Flurstück 88/3', plot_area = 612, "
        "tax_value = 412000, tax_base = 127.72, tax_ref = '232/104/01234', energy_kind = 'verbrauch', "
        "energy_issued = :issued, energy_valid = :valid, heating = 'Gas-Zentralheizung, Brennwert' WHERE id = :h"),
        {"h": first, "issued": date(today.year - 10, today.month, 1) + timedelta(days=120),
         "valid": date(today.year, today.month, 1) + timedelta(days=120)})
    await estate.save_owner(conn, first, None, role="eigentum", valid_from=None, valid_to=date(today.year - 3, 12, 31),
                            sender=True, name="Gerda Musterhof", street="Parkweg 8", zip="04155", city="Leipzig",
                            iban="DE00 1111 1111 1111 1111 11", bank="Musterbank Leipzig", note="verstorben")
    await estate.save_owner(conn, first, None, role="eigentum", valid_from=date(today.year - 2, 1, 1), valid_to=None,
                            sender=True, name="Erbengemeinschaft Musterhof", street="Beispielallee 3", zip="04109",
                            city="Leipzig", iban="DE00 2222 2222 2222 2222 22", bank="Musterbank Leipzig",
                            note="Erbfall, Grundbuch berichtigt")
    lease = (await conn.execute(text(
        "SELECT l.id, l.unit_id, l.tenant, l.start_on FROM leases l JOIN units u ON u.id = l.unit_id "
        "WHERE u.house_id = :h AND l.tenant = 'Familie Aydın'"), {"h": first})).one_or_none()
    if lease is not None:
        for name, born, party in (("Deniz Aydın", date(1986, 4, 12), True), ("Elif Aydın", date(1988, 9, 3), True),
                                  ("Mert Aydın", date(2015, 1, 20), False), ("Lale Aydın", date(2018, 6, 7), False)):
            await estate.save_tenant(conn, lease.id, None, name=name, born_on=born, phone="", email="", party=party,
                                     note="")
        await conn.execute(text(
            "UPDATE leases SET iban = 'DE00 3333 3333 3333 3333 33', bank = 'Sparkasse Leipzig', "
            "deposit_kind = 'sparbuch', deposit_received_on = start_on, min_term_until = :until WHERE id = :l"),
            {"l": lease.id, "until": lease.start_on.replace(year=lease.start_on.year + 2)})
    former = (await conn.execute(text(
        "SELECT l.id FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = :h AND l.tenant = 'Jonas Sommer'"),
        {"h": first})).scalar_one_or_none()
    if former is not None:
        await claims.save(conn, None, scope=access.ALL, house_id=None, unit_id=None, lease_id=former, debtor="", kind="schaden",
                          label="Parkett im Wohnzimmer, Übergabeprotokoll", amount=D("640"),
                          due_on=today - timedelta(days=40), level=2, reference="", note="Ratenzahlung angeboten")
        await conn.execute(text(
            "UPDATE leases SET new_address = 'Hafenstraße 5, 04179 Leipzig', terminated_by = 'mieter', "
            "terminated_on = end_on - 92, deposit_kind = 'sparbuch', deposit_returned_on = end_on + 60, "
            "deposit_returned = deposit - 300 WHERE id = :l"), {"l": former})


# Zähler je Wohnung: (Art, Bezeichnung, Verbrauch im Jahr je m² Wohnfläche)
UNIT_METERS = (("wasser_kalt", "Bad", "0.55"), ("wasser_warm", "Bad", "0.30"), ("waerme", "", "85"))


async def zaehler(conn: AsyncConnection, today: date) -> None:
    """Zähler mit Ständen zum Ende der letzten vier Jahre: je Haus Hauptwasserzähler und Allgemeinstrom, je Wohnung
    Kaltwasser, Warmwasser und Wärmemenge. Zog im Zeitraum ein Mieter aus, gibt es dazu eine Zwischenablesung; ein
    Zähler ist gewechselt."""
    rnd = random.Random(11)
    days = [date(today.year - back, 12, 31) for back in (4, 3, 2, 1)]
    installed = date(today.year - 5, 3, 1)
    calibrated = date(installed.year + 6, 12, 31)
    rows = []

    async def meter(house_id: int, unit_id: int | None, kind: str, label: str, value: D, used: list[D],
                    until: date | None = None, moves: tuple = ()) -> None:
        meter_id = await meters.save(conn, None, scope=access.ALL, house_id=house_id, unit_id=unit_id, kind=kind, label=label,
                                     number=str(rnd.randint(10_000_000, 99_999_999)), installed_on=installed,
                                     calibrated_until=until)
        rows.append({"m": meter_id, "d": days[0], "v": value, "n": ""})
        for before, day, part in zip(days, days[1:], used, strict=False):
            for move in moves:
                if before < move < day:
                    share = D((move - before).days) / (day - before).days
                    rows.append({"m": meter_id, "d": move, "v": (value + part * share).quantize(D("0.001")),
                                 "n": "Zwischenablesung Mieterwechsel"})
            value += part
            rows.append({"m": meter_id, "d": day, "v": value, "n": ""})

    houses = (await conn.execute(text("SELECT id FROM houses ORDER BY id"))).scalars().all()
    for number, house_id in enumerate(houses):
        units = (await conn.execute(text("SELECT id, area FROM units WHERE house_id = :h ORDER BY sort, id"),
                                    {"h": house_id})).all()
        water = [D(0)] * (len(days) - 1)
        for unit in units:
            moves = tuple((await conn.execute(text(
                "SELECT end_on FROM leases WHERE unit_id = :u AND end_on > :a AND end_on < :b ORDER BY end_on"),
                {"u": unit.id, "a": days[0], "b": days[-1]})).scalars().all())
            for kind, label, per_area in UNIT_METERS:
                heat = kind == "waerme"
                used = [(unit.area * D(per_area) * rnd.randint(88, 112) / 100).quantize(D("1") if heat else D("0.001"))
                        for _ in water]
                if not heat:
                    water = [total + part for total, part in zip(water, used, strict=True)]
                start = D(rnd.randint(8000, 30000)) if heat else D(rnd.randint(40_000, 400_000)) / 1000
                await meter(house_id, unit.id, kind, label, start, used, calibrated, moves)
        # der Hauptzähler misst, was die Wohnungen verbrauchen, und etwas mehr (Treppenhaus, Garten)
        await meter(house_id, None, "wasser_kalt", "Hauptzähler", D(rnd.randint(1500, 4000)),
                    [(total * D("1.03")).quantize(D("0.001")) for total in water],
                    today + timedelta(days=75) if number == 1 else calibrated)
        await meter(house_id, None, "strom", "Allgemeinstrom", D(rnd.randint(12000, 30000)),
                    [D(700 + 60 * len(units) + rnd.randint(-80, 80)) for _ in water])
    if rows:
        await conn.execute(text("INSERT INTO meter_readings (meter_id, read_on, value, note) VALUES (:m, :d, :v, :n)"), rows)
    # ein Zählerwechsel: Der Allgemeinstrom des letzten Hauses bekam im vorletzten Jahr einen neuen Zähler
    swapped = (await conn.execute(text(
        "SELECT id FROM meters WHERE kind = 'strom' AND unit_id IS NULL ORDER BY house_id DESC LIMIT 1"))).scalar_one_or_none()
    if swapped is not None:
        on = date(today.year - 2, 5, 14)
        before, *later = (await conn.execute(text(
            "SELECT read_on, value FROM meter_readings WHERE meter_id = :m AND read_on >= :d ORDER BY read_on"),
            {"m": swapped, "d": days[1]})).all()
        final = before.value + ((later[0].value - before.value) * D(134) / 365).quantize(D(1))
        await conn.execute(text("DELETE FROM meter_readings WHERE meter_id = :m AND read_on > :d"), {"m": swapped, "d": on})
        new = await meters.replace(conn, swapped, on=on, final=final, number="20417753",
                                   calibrated_until=date(on.year + 8, 12, 31))
        await conn.execute(text("INSERT INTO meter_readings (meter_id, read_on, value) VALUES (:m, :d, :v)"),
                           [{"m": new, "d": row.read_on, "v": row.value - final} for row in later])


async def daten() -> None:
    engine = create_async_engine(get_settings().database_url)
    async with engine.begin() as conn:
        if (await conn.execute(text("SELECT 1 FROM houses LIMIT 1"))).first():
            sys.exit("Die Datenbank enthält schon Häuser. Beispieldaten kommen nur in eine leere Datenbank.")
        await fill(conn, date.today())
        counts = (await conn.execute(text(
            "SELECT (SELECT count(*) FROM houses), (SELECT count(*) FROM units), (SELECT count(*) FROM leases), "
            "(SELECT count(*) FROM bookings)"))).one()
    await engine.dispose()
    print(f"Angelegt: {counts[0]} Häuser, {counts[1]} Wohnungen, {counts[2]} Mietverträge, {counts[3]} Buchungen.")


# ---------------------------------------------------------------------------------------------------------------------
# Übungsfreigabe


def _pdf(lines: list[str], title: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    page.setTitle(title)
    page.setFont("Helvetica-Bold", 15)
    page.drawString(60, 780, title)
    page.setFont("Helvetica", 11)
    y = 745
    for line in lines:
        if y < 70:
            page.showPage()
            page.setFont("Helvetica", 11)
            y = 780
        page.drawString(60, y, line)
        y -= 17
    page.save()
    return buffer.getvalue()


def _scan(lines: list[str]) -> bytes:
    """PDF ohne Textebene, wie aus dem Scanner: der Text steht nur im Bild und braucht die Texterkennung."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (1240, 1754), 250)
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
    except OSError:
        font = ImageFont.load_default()
    for number, line in enumerate(lines):
        draw.text((110, 150 + number * 52), line, fill=20, font=font)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PDF", resolution=150)
    return buffer.getvalue()


def _odf(kind: str, body: str) -> bytes:
    """Eine LibreOffice-Datei (kind: text oder spreadsheet) mit dem angegebenen Inhalt von office:body."""
    import zipfile

    ns = " ".join(f'xmlns:{key}="urn:oasis:names:tc:opendocument:xmlns:{key}:1.0"' for key in ("office", "text", "table"))
    mime = f"application/vnd.oasis.opendocument.{kind}"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), mime)  # unkomprimiert und zuerst, so verlangt es das Format
        archive.writestr("content.xml", f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {ns} '
                                        f'office:version="1.3"><office:body>{body}</office:body></office:document-content>')
        archive.writestr("META-INF/manifest.xml",
                         '<?xml version="1.0" encoding="UTF-8"?><manifest:manifest '
                         'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
                         f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mime}"/>'
                         '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                         "</manifest:manifest>")
    return buffer.getvalue()


def dateien(root: Path) -> int:
    from docx import Document
    from openpyxl import Workbook

    today = date.today()
    year = today.year - 1
    count = 0

    def write(path: str, data: bytes) -> None:
        nonlocal count
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        count += 1

    for name, zip_code, city, *_rest, units in HOUSES:
        address = f"{name}, {zip_code} {city}"
        area = sum(D(unit[2]) for unit in units)
        for cost, party, per_area, months in OPERATING[:9]:
            amount = (area * D(per_area)).quantize(D("0.01"))
            on = date(year, months[-1], 14)
            write(f"{name}/Rechnungen/{year}/{on.isoformat()} {party} {cost}.pdf", _pdf([
                party, "", f"Objekt: {address}", f"Rechnungsdatum: {fmt.day(on)}",
                f"Rechnungsnummer: {year}-{abs(hash((name, cost))) % 90000 + 10000}", "",
                f"Leistung: {cost} für das Jahr {year}", f"Rechnungsbetrag: {fmt.eur2(amount)}", "",
                "Zahlbar innerhalb von 14 Tagen ohne Abzug.", "Empfänger: Hausverwaltung Musterhof, Beispielallee 3, 04109 Leipzig",
            ], f"Rechnung {cost}"))
        write(f"{name}/Versicherung/Gebäudeversicherung Police {year}.pdf", _pdf([
            "Sächsische Versicherung", "", f"Versichertes Objekt: {address}",
            "Versichert sind Feuer, Leitungswasser, Sturm und Hagel sowie Elementarschäden.",
            f"Jahresbeitrag {year}: {fmt.eur2((area * D('2.8')).quantize(D('0.01')))}",
            "Selbstbeteiligung je Schadenfall: 500,00 €", "Kündigungsfrist: drei Monate zum Ablauf des Versicherungsjahres.",
        ], "Versicherungsschein Wohngebäude"))
        for label, position, size, _rooms, features, _extras, leases in units:
            tenant, _persons, start, _end, per_area = leases[-1]
            start_on = _ago(today, *start)
            cold = (D(size) * D(per_area)).quantize(D("1"))
            write(f"{name}/{label}/Mietvertrag {tenant}.pdf", _pdf([
                f"Zwischen der Hausverwaltung Musterhof als Vermieter und {tenant} als Mieter",
                "wird folgender Mietvertrag über Wohnraum geschlossen.", "",
                f"§ 1 Mietsache: {label}, {position}, {address}, Wohnfläche {fmt.number(D(size), 1)} m².",
                f"Ausstattung: {features or 'keine Besonderheiten'}.", "",
                f"§ 2 Mietzeit: Das Mietverhältnis beginnt am {fmt.day(start_on)} und läuft auf unbestimmte Zeit.",
                "Die Kündigungsfrist beträgt drei Monate zum Monatsende.", "",
                f"§ 3 Miete: Die Kaltmiete beträgt monatlich {fmt.eur2(cold)}.",
                "Hinzu kommen Vorauszahlungen auf die Betriebskosten und die Heizkosten.", "",
                f"§ 4 Kaution: Der Mieter leistet eine Sicherheit von {fmt.eur2(cold * 3)}.",
                "Haustiere bedürfen der Zustimmung des Vermieters; Kleintiere sind erlaubt.", "",
                f"Leipzig, den {fmt.day(start_on - timedelta(days=21))}",
            ], "Mietvertrag"))
        label, tenant = units[0][0], units[0][6][-1][0]
        protocol = Document()
        protocol.add_heading("Übergabeprotokoll", 1)
        protocol.add_paragraph(f"Objekt: {address}, {label}. Mieter: {tenant}.")
        protocol.add_paragraph("Zählerstände bei Übergabe: Wasser kalt 412 m³, Wasser warm 188 m³, Heizung 10.482 kWh.")
        protocol.add_paragraph("Übergeben wurden drei Wohnungsschlüssel, zwei Kellerschlüssel und ein Briefkastenschlüssel.")
        buffer = io.BytesIO()
        protocol.save(buffer)
        write(f"{name}/{label}/Übergabeprotokoll {tenant}.docx", buffer.getvalue())
    book = Workbook()
    sheet = book.active
    sheet.title = "Zählerstände"
    sheet.append(["Wohnung", "Wasser kalt m³", "Wasser warm m³", "Heizung kWh"])
    for row, unit in enumerate(HOUSES[0][6]):
        sheet.append([unit[0], 30 + 9 * row, 14 + 4 * row, 4200 + 610 * row])
    buffer = io.BytesIO()
    book.save(buffer)
    write(f"{HOUSES[0][0]}/Zähler/Zählerstände {year}.xlsx", buffer.getvalue())
    # LibreOffice: eine ältere Abrechnung als Tabelle, ein Schreiben als Text; dazu eine Mahnung im Ordner der Rechnungen
    first = HOUSES[0]
    rows = "".join(
        "<table:table-row>" + "".join(f"<table:table-cell><text:p>{cell}</text:p></table:table-cell>" for cell in row)
        + "</table:table-row>"
        for row in (("Kostenart", "Gesamt", "Schlüssel"), ("Grundsteuer", "1.204,80 €", "Wohnfläche"),
                    ("Gebäudeversicherung", "1.861,40 €", "Wohnfläche"), ("Müllabfuhr", "742,00 €", "Personen")))
    write(f"{first[0]}/Nebenkosten/{year - 3}/Nebenkostenabrechnung {year - 3}.ods", _odf(
        "spreadsheet", f'<office:spreadsheet><table:table table:name="Abrechnung {year - 3}">{rows}</table:table>'
                       "</office:spreadsheet>"))
    write(f"{first[0]}/{first[6][0][0]}/Mieterhöhung {year - 2}.odt", _odf(
        "text", "<office:text><text:h>Mieterhöhungsverlangen</text:h><text:p>Sehr geehrte Mieterin, sehr geehrter Mieter,"
                "</text:p><text:p>wir bitten um Zustimmung zur Anpassung der Kaltmiete an die ortsübliche "
                f"Vergleichsmiete ab dem 01.07.{year - 2}.</text:p></office:text>"))
    write(f"{first[0]}/Rechnungen/{year}/{year}-11-02 Mahnung Stadtwerke.pdf", _pdf([
        "Stadtwerke Leipzig", "", f"Objekt: {first[0]}", "Zahlungserinnerung",
        "Unsere Rechnung ist noch nicht ausgeglichen. Bitte überweisen Sie den offenen Betrag."], "Mahnung"))
    write(f"Posteingang/Scan_{today:%Y%m%d}_0001.pdf", _scan([
        "Stadtwerke Leipzig", "", "Hausverwaltung Musterhof", "Beispielallee 3, 04109 Leipzig", "",
        "Verbrauchsstelle: Gartenweg 4, 04229 Leipzig", "", f"Jahresabrechnung Fernwärme {year}", "",
        "Verbrauch 61.240 kWh", "Rechnungsbetrag 7.964,20 EUR", "Abschläge gezahlt 7.200,00 EUR",
        "Nachzahlung 764,20 EUR", "", "Bitte überweisen Sie den Betrag bis zum Monatsende.",
    ]))
    write(f"Posteingang/Scan_{today:%Y%m%d}_0002.pdf", _scan([
        "Schornsteinfegermeister Kessler", "", "Feuerstättenbescheid", "", "Anwesen: Am Markt 7, 04600 Altenburg", "",
        "Die Feuerstättenschau hat keine Mängel ergeben.", "Nächste Kehrung und Messung im kommenden Frühjahr.",
    ]))
    return count


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "dateien":
        print(f"{dateien(Path(sys.argv[2]))} Dateien angelegt in {sys.argv[2]}.")
    elif len(sys.argv) == 2 and sys.argv[1] == "daten":
        asyncio.run(daten())
    else:
        sys.exit(__doc__)
