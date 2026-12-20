"""Verteilung der Nebenkosten: reine Rechnung ohne Datenbank."""

from datetime import date
from decimal import Decimal as D

from app.nk import LeaseIn, PositionIn, UnitIn, advance_proposal, advances_due, deadline, distribute, occupancy, span

START, END = date(2025, 1, 1), date(2025, 12, 31)
UNITS = [UnitIn(1, "WE 1", D("50")), UnitIn(2, "WE 2", D("100"))]
FULL = [LeaseIn(1, 1, "Anna", 1, date(2020, 1, 1), None), LeaseIn(2, 2, "Bernd", 3, date(2019, 5, 1), None)]


def amounts(result, position_id: int) -> dict:
    return {share.tenant: line.amount for share in result.shares for line in share.lines
            if line.position_id == position_id}


def test_flaeche_teilt_nach_quadratmetern():
    result = distribute(UNITS, FULL, [PositionIn(1, "Grundsteuer", "flaeche", D("900"))], START, END)
    assert amounts(result, 1) == {"Anna": D("300.00"), "Bernd": D("600.00")}
    assert not result.warnings and result.days == 365


def test_personen_und_einheiten():
    positions = [PositionIn(1, "Müll", "personen", D("400")), PositionIn(2, "Kabel", "einheiten", D("240"))]
    result = distribute(UNITS, FULL, positions, START, END)
    assert amounts(result, 1) == {"Anna": D("100.00"), "Bernd": D("300.00")}
    assert amounts(result, 2) == {"Anna": D("120.00"), "Bernd": D("120.00")}


def test_mieterwechsel_teilt_nach_tagen_und_leerstand_bleibt_beim_eigentuemer():
    leases = [LeaseIn(1, 1, "Anna", 1, date(2020, 1, 1), date(2025, 6, 30)),
              LeaseIn(3, 1, "Cem", 2, date(2025, 8, 1), None), FULL[1]]
    result = distribute(UNITS, leases, [PositionIn(1, "Grundsteuer", "flaeche", D("1095"))], START, END)
    got = amounts(result, 1)
    # WE 1 trägt ein Drittel = 365,00 €: 181 Tage Anna, 31 Tage leer, 153 Tage Cem
    assert got["Anna"] == D("181.00") and got["Cem"] == D("153.00") and got["Leerstand"] == D("31.00")
    assert got["Bernd"] == D("730.00")
    assert result.vacancy == D("31.00")
    assert [share.tenant for share in result.tenants] == ["Anna", "Cem", "Bernd"]


def test_verbrauch_und_direkt_brauchen_werte_je_wohnung():
    positions = [PositionIn(1, "Wasser", "verbrauch", D("600"), values={1: D("40"), 2: D("80")}),
                 PositionIn(2, "Heizung", "direkt", D("1500"), values={1: D("500"), 2: D("900")}),
                 PositionIn(3, "Strom", "verbrauch", D("100"))]
    result = distribute(UNITS, FULL, positions, START, END)
    assert amounts(result, 1) == {"Anna": D("200.00"), "Bernd": D("400.00")}
    assert amounts(result, 2) == {"Anna": D("500.00"), "Bernd": D("900.00")}
    assert amounts(result, 3) == {}
    assert len(result.warnings) == 2  # Summe der Heizkosten weicht ab; Strom ohne Werte nicht verteilt


def test_gutschrift_fuer_eine_wohnung_steht_nur_bei_ihr():
    # Hausmeisterarbeiten: Anna erledigt sie und erhält 120 €; Kabel zahlt nur Bernd
    positions = [PositionIn(1, "Gutschrift Hausmeister", "direkt", D("-120"), values={1: D("-120")}),
                 PositionIn(2, "Kabel", "direkt", D("90"), values={2: D("90")}),
                 PositionIn(3, "Ausgleich", "direkt", D("0"), values={1: D("-50"), 2: D("50")}),
                 PositionIn(4, "Wasser", "verbrauch", D("600"), values={1: D("40"), 2: D("80")}, unit="m³")]
    result = distribute(UNITS, FULL, positions, START, END)
    assert not result.warnings
    anna, bernd = result.tenants
    assert amounts(result, 1) == {"Anna": D("-120.00"), "Bernd": D("0.00")}
    assert amounts(result, 3) == {"Anna": D("-50.00"), "Bernd": D("50.00")}  # ergänzt sich zu null, zählt trotzdem
    assert [line.name for line in anna.lines if line.shown] == ["Gutschrift Hausmeister", "Ausgleich", "Wasser"]
    assert [line.name for line in bernd.lines if line.shown] == ["Kabel", "Ausgleich", "Wasser"]
    assert anna.costs == D("30.00") and bernd.costs == D("540.00")
    assert {line.unit for line in anna.lines} == {"", "m³"}


def test_nicht_umlagefaehig_und_null_bleiben_aussen_vor():
    positions = [PositionIn(1, "Verwaltung", "flaeche", D("500"), allocable=False),
                 PositionIn(2, "Aufzug", "flaeche", D("0"))]
    result = distribute(UNITS, FULL, positions, START, END)
    assert all(not share.lines for share in result.shares)


def test_saldo_aus_vorauszahlung_und_kosten():
    result = distribute(UNITS, FULL, [PositionIn(1, "Grundsteuer", "flaeche", D("900"))], START, END)
    anna = result.shares[0]
    anna.advances = D("360")
    assert anna.costs == D("300.00") and anna.balance == D("60.00")
    rows = result.unit_rows()
    assert rows[0]["label"] == "WE 1" and rows[0]["balance"] == D("60.00")


def test_belegung_ohne_vertrag_ist_leerstand():
    shares = occupancy(UNITS, [FULL[1]], START, END)
    assert [(share.unit_id, share.lease_id, share.days) for share in shares] == [(1, None, 365), (2, 2, 365)]


def test_frist_endet_zwoelf_monate_nach_dem_zeitraum():
    assert deadline(END) == date(2026, 12, 31)
    assert deadline(date(2025, 6, 30)) == date(2026, 6, 30)


def test_vorauszahlungen_folgen_den_mietstaenden():
    class Terms:
        def __init__(self, valid_from, nk, heat):
            self.valid_from, self.nk, self.heat = valid_from, D(nk), D(heat)

    terms = [Terms(date(2020, 1, 1), 100, 50), Terms(date(2025, 7, 1), 120, 60)]
    assert advances_due(terms, START, END) == D("1980.00")  # 6 × 150 + 6 × 180


def test_monate_statt_tage():
    # Auszug Ende Oktober: zehn von zwölf Monaten, nicht 304 von 365 Tagen
    leases = [LeaseIn(1, 1, "Anna", 1, date(2020, 1, 1), date(2025, 10, 31)), FULL[1]]
    positions = [PositionIn(1, "Grundsteuer", "einheiten", D("1200"))]
    by_days = distribute(UNITS, leases, positions, START, END)
    by_months = distribute(UNITS, leases, positions, START, END, mode="monate")
    assert amounts(by_days, 1)["Anna"] == D("499.73") and amounts(by_months, 1)["Anna"] == D("500.00")
    assert amounts(by_months, 1)["Leerstand"] == D("100.00") and by_months.weight == 12
    assert span(date(2025, 2, 1), date(2025, 2, 14), "monate") == D("0.5")
    assert next(share for share in by_months.shares if share.tenant == "Anna").weight == 10


def test_personenzahl_im_verlauf_und_leerstand_als_person():
    # Bernd: bis Juni vier Personen, danach zwei; Anna allein
    bernd = LeaseIn(2, 2, "Bernd", 2, date(2019, 5, 1), None, steps=((date(2019, 5, 1), 4), (date(2025, 7, 1), 2)))
    positions = [PositionIn(1, "Müll", "personen", D("480"))]
    result = distribute(UNITS, [FULL[0], bernd], positions, START, END, mode="monate")
    # Anna 12 Personenmonate, Bernd 6 × 4 + 6 × 2 = 36
    assert amounts(result, 1) == {"Anna": D("120.00"), "Bernd": D("360.00")}
    # Leerstand zählt als eine Person, wenn es so eingestellt ist
    leases = [LeaseIn(1, 1, "Anna", 1, date(2020, 1, 1), date(2025, 6, 30)), LeaseIn(2, 2, "Bernd", 1, date(2019, 5, 1), None)]
    without = distribute(UNITS, leases, positions, START, END, mode="monate")
    with_one = distribute(UNITS, leases, positions, START, END, mode="monate", vacancy_persons=1)
    assert amounts(without, 1) == {"Anna": D("160.00"), "Bernd": D("320.00")}
    assert amounts(with_one, 1) == {"Anna": D("120.00"), "Leerstand": D("120.00"), "Bernd": D("240.00")}


def test_umlage_nur_auf_gewaehlte_wohnungen():
    units = [*UNITS, UnitIn(3, "WE 3", D("50"))]
    leases = [*FULL, LeaseIn(3, 3, "Clara", 2, date(2021, 1, 1), None)]
    positions = [PositionIn(1, "Kabel", "einheiten", D("300"), only=frozenset({1, 3})),
                 PositionIn(2, "Hausmeister", "flaeche", D("300"), only=frozenset({2, 3})),
                 PositionIn(3, "Müll", "personen", D("300"), only=frozenset({1, 2})),
                 PositionIn(4, "Niemand", "flaeche", D("10"), only=frozenset())]
    result = distribute(units, leases, positions, START, END)
    assert amounts(result, 1) == {"Anna": D("150.00"), "Clara": D("150.00")}
    assert amounts(result, 2) == {"Bernd": D("200.00"), "Clara": D("100.00")}
    assert amounts(result, 3) == {"Anna": D("75.00"), "Bernd": D("225.00")}
    assert amounts(result, 4) == {} and len(result.warnings) == 1


def test_zwischenablesung_bei_mieterwechsel():
    # WE 1: Anna bis Ende September, danach zwei Monate leer, ab Dezember Dora. Zähler der Wohnung: 40 m³ im Jahr,
    # davon laut Zwischenablesung 36 bei Anna und 4 bei Dora
    leases = [LeaseIn(1, 1, "Anna", 1, date(2020, 1, 1), date(2025, 9, 30)),
              LeaseIn(4, 1, "Dora", 1, date(2025, 12, 1), None), FULL[1]]
    water = PositionIn(1, "Wasser", "verbrauch", D("600"), values={1: D("40"), 2: D("80")})
    by_time = distribute(UNITS, leases, [water], START, END)
    assert amounts(by_time, 1)["Leerstand"] > D("30")  # nach Tagen trüge der Leerstand zwei Monate Wasser
    exact = PositionIn(1, "Wasser", "verbrauch", D("600"), values={1: D("40"), 2: D("80")},
                       lease_values={1: D("36"), 4: D("4")})
    result = distribute(UNITS, leases, [exact], START, END)
    assert amounts(result, 1) == {"Anna": D("180.00"), "Dora": D("20.00"), "Bernd": D("400.00")}
    # nur Anna abgelesen: der Rest der Wohnung verteilt sich nach Tagen auf Leerstand und Dora
    partly = PositionIn(1, "Wasser", "verbrauch", D("600"), values={1: D("40"), 2: D("80")}, lease_values={1: D("36")})
    rest = amounts(distribute(UNITS, leases, [partly], START, END), 1)
    assert rest["Anna"] == D("180.00") and rest["Leerstand"] + rest["Dora"] == D("20.00") and rest["Leerstand"] > rest["Dora"]


def test_vorschlag_fuer_die_neue_vorauszahlung():
    # 1.260 € Kosten in zwölf Monaten, 5 % Erhöhung erwartet: 110,25 € -> 111 €
    assert advance_proposal(D("1260"), D(12), D(12), D(12), D(5)) == D(111)
    # nur zehn Monate bewohnt: auf das Jahr hochgerechnet
    assert advance_proposal(D("1000"), D(10), D(12), D(12), D(0)) == D(100)
    assert advance_proposal(D("-20"), D(12), D(12), D(12), D(5)) == 0
