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


def _smooth(points: list[tuple[float, float]]) -> str:
    """Weiche Linie durch die Punkte als SVG-Pfad (monotone kubische Kurve): Sie schwingt zwischen zwei Werten nicht
    über sie hinaus, also nie unter die Nulllinie."""
    if len(points) < 2:
        return ""
    widths = [points[i + 1][0] - points[i][0] for i in range(len(points) - 1)]
    slopes = [(points[i + 1][1] - points[i][1]) / widths[i] for i in range(len(points) - 1)]
    bends = [slopes[0], *((slopes[i - 1] + slopes[i]) / 2 if slopes[i - 1] * slopes[i] > 0 else 0.0
                          for i in range(1, len(slopes))), slopes[-1]]
    for i, slope in enumerate(slopes):
        if slope == 0:
            bends[i] = bends[i + 1] = 0.0
            continue
        a, b = bends[i] / slope, bends[i + 1] / slope
        if a * a + b * b > 9:
            scale = 3 / math.sqrt(a * a + b * b)
            bends[i], bends[i + 1] = scale * a * slope, scale * b * slope
    path = f"M{points[0][0]:.2f},{points[0][1]:.2f}"
    for i, width in enumerate(widths):
        (x0, y0), (x1, y1) = points[i], points[i + 1]
        path += (f"C{x0 + width / 3:.2f},{y0 + bends[i] * width / 3:.2f} "
                 f"{x1 - width / 3:.2f},{y1 - bends[i + 1] * width / 3:.2f} {x1:.2f},{y1:.2f}")
    return path


def signed_percent(value: float, digits: int = 0) -> str:
    """+12 %, −3 %, 0 %."""
    return ("+" if round(value, digits) > 0 else "") + fmt.percent(Decimal(str(round(value, digits + 2))), digits)


def lines(labels: list[str], rows: list[tuple[object, list]]) -> dict:
    """Viele Reihen verschiedener Einheit und Größe in einem Diagramm mit einer Achse: jede als Veränderung in
    Prozent gegenüber ihrem ersten Wert (der liegt auf der Nulllinie). labels: die Beschriftung je Stelle der
    Rechtsachse; rows: [(Schlüssel, [Wert oder None je Stelle])]. Eine Reihe braucht zwei Werte und einen ersten
    Wert über null, sonst fehlt sie im Ergebnis. None ist eine Lücke: Die Linie setzt dort aus.
    Gezeichnet wird in einer Fläche 100 × 100 (SVG, y nach unten); die Punkte tragen ihre Lage in Prozent."""
    drawn = []
    for key, values in rows:
        base = next((float(value) for value in values if value is not None), None)
        if base is None or base <= 0 or sum(value is not None for value in values) < 2:
            continue
        drawn.append((key, [None if value is None else float(value) / base * 100 - 100 for value in values]))
    changes = [value for _, row in drawn for value in row if value is not None]
    high, low = max([0.0, *changes]), min([0.0, *changes])
    step = _step(high - low) if high > low else 5.0
    top = math.ceil(high / step) * step or step
    bottom = math.floor(low / step) * step or -step
    span = top - bottom
    digits = 0 if step >= 1 else 1
    ticks, current = [], bottom
    while current <= top + step / 1000:
        ticks.append({"pos": round((current - bottom) / span * 100, 2), "label": signed_percent(current, digits),
                      "zero": abs(current) < step / 1000})
        current += step
    zero = round((top - 0) / span * 100, 2)  # Lage der Nulllinie von oben
    last = max(len(labels) - 1, 1)
    series = []
    for key, row in drawn:
        points, parts, run = [], [], []
        for index, value in enumerate(row):
            x = round(index / last * 100, 2)
            if value is not None:
                y = round((top - value) / span * 100, 2)
                points.append({"x": x, "bottom": round(100 - y, 2), "text": signed_percent(value)})
                run.append((x, y))
            if run and (value is None or index == len(row) - 1):
                line = _smooth(run)
                if line:
                    parts.append({"line": line, "fill": f"{line}L{run[-1][0]:.2f},{zero:.2f}L{run[0][0]:.2f},{zero:.2f}Z"})
                run = []
        series.append({"key": key, "parts": parts, "points": points,
                       "change": signed_percent(next(value for value in reversed(row) if value is not None))})
    return {"ticks": ticks, "series": series, "empty": not series,
            "labels": [{"x": round(index / last * 100, 2), "text": label,
                        "edge": "first" if index == 0 else "last" if index == len(labels) - 1 else ""}
                       for index, label in enumerate(labels)]}


def shares(items: list[tuple[str, Decimal]]) -> list[dict]:
    """Waagerechte Balken für Anteile an einer Summe: Name, Betrag, Anteil in Prozent, Breite gemessen am größten."""
    total = sum((amount for _, amount in items), Decimal(0))
    largest = max((amount for _, amount in items), default=Decimal(0))
    return [{"name": name, "amount": amount, "share": (amount / total * 100) if total > 0 else Decimal(0),
             "width": float(amount / largest * 100) if largest > 0 else 0.0} for name, amount in items]
