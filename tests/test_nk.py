"""Verteilung der Nebenkosten: reine Rechnung ohne Datenbank."""

from datetime import date
from decimal import Decimal as D

from app.nk import LeaseIn, PositionIn, UnitIn, advances_due, deadline, distribute, occupancy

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
