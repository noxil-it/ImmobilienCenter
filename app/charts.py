"""Maße für die Diagramme. Gezeichnet wird in den Vorlagen (_macros.html) als HTML ohne Skript: Säulen von einer
Nulllinie, Werte nach oben und unten, eine Achse. Die Farben der Reihen stehen in fester Reihenfolge in input.css
(--ic-s1 … --ic-s3); mehr als drei Reihen gibt es in einem Diagramm nicht."""

import math
import re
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


NARROW_LABELS = 8  # mehr Säulen haben auf einem Telefon keinen Platz für die ganze Beschriftung
NARROW_YEARS = 6  # so viele Jahre werden dann höchstens beschriftet
NARROW_NAME = 9  # längere Namen werden gekürzt


def _abbreviate(name: str) -> str:
    """Kürzel eines Namens für die Achse: „straße“ wird „str.“, sehr lange Wörter enden nach neun Buchstaben mit
    einem Punkt, Zahlen bleiben („Bahnhofstraße 12“ wird „Bahnhofstr. 12“)."""
    if len(name) <= NARROW_NAME:
        return name
    words = []
    for word in name.split():
        short = re.sub(r"(?i)stra(ß|ss)e$", "str.", word)
        words.append(short if len(short) <= 11 or not short[0].isalpha() else short[:9] + ".")
    return " ".join(words)


def short_labels(labels: list[str]) -> tuple[list[str], str]:
    """Beschriftung der Säulen auf schmalem Schirm und wie sie gesetzt wird ("" wie sonst, "tight": die Zahl darf über
    ihre Säule hinausragen, "wrap": zwei Zeilen). Viele Jahre: zweistellig und nur jedes zweite oder dritte, damit
    nicht unter jeder Säule dieselbe Ziffer steht; viele Monate: der Anfangsbuchstabe; wenige Säulen mit langen
    Namen (Häuser): ein Kürzel."""
    if len(labels) > NARROW_LABELS:
        if all(len(label) == 4 and label.isdigit() for label in labels):
            step = math.ceil(len(labels) / NARROW_YEARS)
            return [label[2:] if index % step == 0 else "" for index, label in enumerate(labels)], "tight"
        return [label[:1] for label in labels], ""
    short = [_abbreviate(label) for label in labels]
    return short, "wrap" if any(len(label) > NARROW_NAME for label in short) else ""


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
    short, narrow = short_labels([group[0] for group in groups])
    for (label, title, row, *link), brief in zip(groups, short, strict=True):
        marks = []
        for index, value in enumerate(row[:MAX_SERIES]):
            number = float(value)
            marks.append({"s": index + 1, "h": round(abs(number) / span * 100, 2), "neg": number < 0,
                          "text": fmt.eur(value), "name": series[index]})
        out.append({"label": label, "short": brief, "title": title, "bars": marks, "href": link[0] if link else ""})
    return {"series": [{"s": index + 1, "name": name} for index, name in enumerate(series)], "groups": out,
            "ticks": ticks, "zero": zero, "empty": not any(values), "narrow": narrow}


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


def _piece(run: list[tuple[float, float]], floor: float) -> list[dict]:
    """Ein zusammenhängendes Stück einer Linie mit der Fläche darunter bis floor; ein einzelner Punkt ist keins."""
    line = _smooth(run)
    if not line:
        return []
    return [{"line": line, "fill": f"{line}L{run[-1][0]:.2f},{floor:.2f}L{run[0][0]:.2f},{floor:.2f}Z"}]


NEAR_ZERO = 0.35  # liegt der kleinste Wert unter diesem Teil des größten, beginnt die Achse der Linien bei null


def lines(labels: list[str], rows: list[tuple], zero: bool = True) -> dict:
    """Viele Reihen derselben Einheit als Linien in einem Diagramm mit einer Achse. labels: die Beschriftung je
    Stelle der Rechtsachse; rows: [(Schlüssel, [Wert oder None je Stelle])] oder mit drittem Element: die Stellen,
    vor denen die Linie neu ansetzt (die Reihe springt dort, etwa nach einem Zählerwechsel). Eine Reihe braucht zwei
    Werte, sonst fehlt sie im Ergebnis. None ist eine Lücke: Die Linie setzt dort aus. Ein viertes Element nennt
    die Stellen, deren Wert geschätzt ist: Dorthin und von dort führt eine eigene Linie (soft, gestrichelt
    gezeichnet, ohne Fläche), die Punkte stehen in guesses statt in points.
    zero: Die Achse beginnt bei null. Ohne zero nur, wenn die Werte nahe an null liegen (NEAR_ZERO) – sonst reicht
    sie von einem runden Wert unter dem kleinsten bis über den größten, damit man hohe Stände noch steigen sieht.
    Gezeichnet wird in einer Fläche 100 × 100 (SVG, y nach unten); die Punkte tragen ihre Lage in Prozent."""
    drawn = [(row[0], [None if value is None else float(value) for value in row[1]], set(row[2]) if len(row) > 2 else set(),
              set(row[3]) if len(row) > 3 else set())
             for row in rows if sum(value is not None for value in row[1]) >= 2]
    numbers = [value for _, row, _, _ in drawn for value in row if value is not None]
    high, low = max(numbers, default=0.0), min(numbers, default=0.0)
    if zero or low <= high * NEAR_ZERO:
        high, low = max(high, 0.0), min(low, 0.0)
    step = _step(high - low) if high > low else _step(abs(high)) if high else 1.0
    bottom = math.floor(low / step + 1e-9) * step
    top = math.ceil(high / step - 1e-9) * step
    if top <= bottom:
        top = bottom + step
    span = top - bottom
    digits = 0 if step >= 1 else 1 if step >= 0.1 else 2
    ticks, current = [], bottom
    while current <= top + step / 1000:
        ticks.append({"pos": round((current - bottom) / span * 100, 2), "zero": abs(current) < step / 1000,
                      "label": fmt.number(Decimal(str(round(current, 6))), digits)})
        current += step
    # die Fläche unter der Linie reicht bis zur Nulllinie, ohne sie bis zum unteren Rand
    floor = min(max(round(top / span * 100, 2), 0.0), 100.0) if bottom <= 0 <= top else 100.0
    last = max(len(labels) - 1, 1)
    series = []
    for key, row, breaks, guessed in drawn:
        points, guesses, parts, soft, run, dash = [], [], [], [], [], []
        for index, value in enumerate(row):
            x = round(index / last * 100, 2)
            if value is None or index in breaks:
                parts += _piece(run, floor)
                soft += _piece(dash, floor)
                run, dash = [], []
            if value is None:
                continue
            y = round((top - value) / span * 100, 2)
            if index in guessed:
                # die gestrichelte Linie beginnt am letzten gemessenen Punkt
                if run:
                    parts += _piece(run, floor)
                    dash, run = [run[-1]], []
                dash.append((x, y))
                guesses.append({"x": x, "bottom": round(100 - y, 2)})
                continue
            if dash:  # und endet am nächsten
                soft += _piece([*dash, (x, y)], floor)
                dash = []
            points.append({"x": x, "bottom": round(100 - y, 2)})
            run.append((x, y))
        series.append({"key": key, "parts": parts + _piece(run, floor), "points": points,
                       "soft": soft + _piece(dash, floor), "guesses": guesses})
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
