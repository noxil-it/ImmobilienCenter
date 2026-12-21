"""Maße für die Diagramme. Gezeichnet wird in den Vorlagen (_macros.html) als HTML ohne Skript: Säulen von einer
Nulllinie, Werte nach oben und unten, eine Achse. Die Farben der Reihen stehen in fester Reihenfolge in input.css
(--ic-s1 … --ic-s3); mehr als drei Reihen gibt es in einem Diagramm nicht."""

import math
from decimal import Decimal

from app import fmt

MAX_SERIES = 3


def _step(span: float, parts: int = 4) -> float:
    """Runder Abstand der Hilfslinien: 1, 2, 2,5 oder 5 mal eine Zehnerpotenz."""
    if span <= 0:
        return 1.0
    raw = span / parts
    power = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


def short_eur(value: float) -> str:
    """Beschriftung der Achse: 800 €, 12 T€, 1,2 Mio. €."""
    size = abs(value)
    if size >= 1_000_000:
        return fmt.number(Decimal(str(value / 1_000_000)), 1) + " Mio. €"
    if size >= 10_000:
        return fmt.number(Decimal(str(value / 1000)), 0 if value % 1000 == 0 else 1) + " T€"
    return fmt.number(Decimal(str(value)), 0) + " €"


def bars(groups: list[tuple], series: list[str]) -> dict:
    """groups: [(kurze Beschriftung, lange Beschriftung, [Wert je Reihe])], wahlweise mit einer Adresse als viertem
    Teil: Dann führt ein Klick auf die Gruppe dorthin. Liefert Skala, Nulllinie und je Säule Höhe und Lage in Prozent
    der Zeichenfläche."""
    series = series[:MAX_SERIES]
    values = [float(value) for group in groups for value in group[2][:MAX_SERIES]]
    high, low = max([0.0, *values]), min([0.0, *values])
    step = _step(high - low)
    top = math.ceil(high / step) * step or step
    bottom = math.floor(low / step) * step
    span = top - bottom
    ticks = []
    current = bottom
    while current <= top + step / 1000:
        ticks.append({"pos": round((current - bottom) / span * 100, 2), "label": short_eur(current), "zero": abs(current) < step / 1000})
        current += step
    zero = round((0 - bottom) / span * 100, 2)
    out = []
    for label, title, row, *link in groups:
        marks = []
        for index, value in enumerate(row[:MAX_SERIES]):
            number = float(value)
            marks.append({"s": index + 1, "h": round(abs(number) / span * 100, 2), "neg": number < 0,
                          "text": fmt.eur(value), "name": series[index]})
        out.append({"label": label, "title": title, "bars": marks, "href": link[0] if link else ""})
    return {"series": [{"s": index + 1, "name": name} for index, name in enumerate(series)], "groups": out,
            "ticks": ticks, "zero": zero, "empty": not any(values)}


def shares(items: list[tuple[str, Decimal]]) -> list[dict]:
    """Waagerechte Balken für Anteile an einer Summe: Name, Betrag, Anteil in Prozent, Breite gemessen am größten."""
    total = sum((amount for _, amount in items), Decimal(0))
    largest = max((amount for _, amount in items), default=Decimal(0))
    return [{"name": name, "amount": amount, "share": (amount / total * 100) if total > 0 else Decimal(0),
             "width": float(amount / largest * 100) if largest > 0 else 0.0} for name, amount in items]
