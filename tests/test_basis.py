"""Formatierung, Zuordnung der Dokumente, Verschlüsselung: ohne Datenbank."""

from datetime import date
from decimal import Decimal as D

import pytest

from app import charts, fmt
from shared import match
from shared.secretbox import SecretBox

HOUSES = [(1, "Lindenstraße 12", "Lindenstraße 12"), (2, "Gartenweg 4", "Gartenweg 4")]


def test_zahlen_und_betraege():
    assert fmt.eur(D("12345.5")) == "12.346\xa0€"
    assert fmt.eur2(D("-1234.5")).replace("−", "-") == "-1.234,50\xa0€"
    assert fmt.number(D("58.4"), 1) == "58,4"
    assert fmt.parse_decimal("1.234,56") == D("1234.56")
    assert fmt.parse_decimal("58.4") == D("58.4")
    assert fmt.parse_decimal("") is None


def test_datum():
    assert fmt.parse_date("2025-03-14") == date(2025, 3, 14)
    assert fmt.parse_date("14.03.2025") == date(2025, 3, 14)
    assert fmt.parse_date("") is None
    with pytest.raises(ValueError):
        fmt.parse_date("32.13.2025")
    assert fmt.day(date(2025, 3, 4)) == "04.03.2025"
    assert fmt.add_months(date(2025, 11, 20), 3) == date(2026, 2, 1)
    assert fmt.month_end(date(2024, 2, 10)) == date(2024, 2, 29)
    assert fmt.months_between(date(2020, 1, 15), date(2025, 3, 14)) == 61


def test_ordner_und_wohnung_erkennen():
    assert match.house_for_folder("Lindenstr. 12", HOUSES) == 1
    assert match.house_for_folder("lindenstrasse_12", HOUSES) == 1
    assert match.house_for_folder("Gartenweg 4 (Leipzig)", HOUSES) == 2
    assert match.house_for_folder("Posteingang", HOUSES) is None
    units = [(10, "WE 1"), (11, "WE 12"), (12, "Laden")]
    assert match.unit_for_path("Lindenstraße 12/WE 1/Mietvertrag.pdf", units) == 10
    assert match.unit_for_path("Lindenstraße 12/WE12/Mietvertrag.pdf", units) == 11
    assert match.unit_for_path("Lindenstraße 12/Rechnungen/2025/Wasser.pdf", units) is None
    assert match.unit_for_path("WE03/2025_Mietvertrag.pdf", units) is None  # „WE 3“ gibt es hier nicht
    assert match.unit_for_path("Schriftverkehr/Wohnung 12 Brief.pdf", units) == 11
    assert match.unit_for_path("Schriftverkehr/Ladenhüter.pdf", units) is None
    assert match.unit_for_path("Allgemein/2024_WE1_Protokoll.pdf", units) == 10


def test_wohnung_nach_geschoss():
    units = [(1, "EG"), (2, "1. OG"), (3, "2.OG")]
    # ein Punkt im Ordnernamen ist keine Endung
    assert match.unit_for_path("1.OG/Mietvertrag.pdf", units) == 2
    assert match.unit_for_path("Mieter/2. OG/Kündigung.pdf", units) == 3
    assert match.unit_for_path("1. Obergeschoss/Schreiben.pdf", units) == 2
    assert match.unit_for_path("Erdgeschoss/Schreiben.pdf", units) == 1
    assert match.unit_for_path("EG links/Schreiben.pdf", units) == 1
    # kurze Bezeichnungen nur als eigenes Wort
    for path in ("Rechnungen/2024/Schornsteinfeger.pdf", "Mietverträge/Entwurf.pdf", "Rechnungen/Beleg 4711.pdf",
                 "Verbandsgemeinde Nahe-Glan/Bescheid.pdf", "Rechnungen/Innogy 2023.pdf", "Gegenschreiben.pdf"):
        assert match.unit_for_path(path, units) is None, path
    # der Ordner geht vor dem Dateinamen; ohne Ordner zählt der Dateiname
    assert match.unit_for_path("2.OG/Übergabe an EG.pdf", units) == 3
    assert match.unit_for_path("Schriftverkehr/Mahnung EG.pdf", units) == 1
    assert match.unit_for_path("Schriftverkehr/EG und 1.OG.pdf", units) is None


def test_art_und_datum_aus_dem_namen():
    assert match.classify("Haus/Rechnungen/2025/Stadtwerke.pdf", "pdf") == "rechnung"
    assert match.classify("Haus/WE 1/Mietvertrag Winter.pdf", "pdf") == "vertrag"
    # der Dateiname geht vor dem Ordner
    assert match.classify("Haus/Rechnungen/2025/Mahnung Stadtwerke.pdf", "pdf") == "schriftverkehr"
    assert match.classify("Haus/Rechnungen/Kündigung Stromvertrag.pdf", "pdf") == "schriftverkehr"
    assert match.classify("Haus/Rechnungen/Vertragsbestätigung Gas.pdf", "pdf") == "vertrag"
    assert match.classify("Haus/Rechnungen/ista Einzelabrechnung 2024.pdf", "pdf") == "abrechnung"
    assert match.classify("Haus/Rechnungen/2025/Scan_0042.pdf", "pdf") == "rechnung"
    assert match.classify("Haus/Sonstiges/Scan_0042.pdf", "pdf", "Rechnungsnummer 4711") == "rechnung"
    assert match.date_in_name("2025-03-14 Stadtwerke Wasser.pdf") == date(2025, 3, 14)
    assert match.date_in_name("Rechnung 14.03.2025.pdf") == date(2025, 3, 14)
    assert match.date_in_name("Mietvertrag.pdf") is None


def test_haus_und_mieter_im_text():
    body = "Verbrauchsstelle: Gartenweg 4, 04229 Leipzig\nJahresabrechnung"
    assert match.house_in_text(body, HOUSES) == 2
    assert match.tenant_in_text("Sehr geehrte Frau Carla Winter,", [(5, "Carla Winter"), (6, "Jonas Sommer")]) == 5


def test_kennwort_verschluesselt_und_zurueck():
    box = SecretBox("ein-schluessel-nur-fuer-die-tests-mit-genug-zeichen")
    assert box.enabled
    secret = box.encrypt("geheim")
    assert secret != "geheim" and box.decrypt(secret) == "geheim"
    assert not SecretBox("").enabled


def test_balken_mit_negativen_werten():
    chart = charts.bars([("2024", "2024", [D("1000"), D("-500")]), ("2025", "2025", [D("2000"), D("0")])],
                        ["Einnahmen", "Ergebnis"])
    assert not chart["empty"] and len(chart["groups"]) == 2
    first = chart["groups"][0]["bars"]
    assert not first[0]["neg"] and first[1]["neg"]
    assert 0 < chart["zero"] < 100
    assert charts.bars([], ["a"])["empty"]
