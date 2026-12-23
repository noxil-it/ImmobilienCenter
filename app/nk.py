"""Nebenkostenabrechnung: Kostenpositionen eines Hauses auf die Mietverhältnisse des Zeitraums verteilen.

Jede Position hat einen Umlageschlüssel. Der Anteil einer Wohnung folgt aus dem Schlüssel, der Anteil eines
Mietverhältnisses daran aus seiner Zeit im Zeitraum (Mieterwechsel, Leerstand): nach Tagen oder, wenn die
Abrechnung so eingestellt ist, nach Monaten (zehn von zwölf). Was auf Leerstand entfällt, trägt der Eigentümer; es
steht in der Verteilung, aber in keiner Abrechnung. Eine Position kann auf einen Teil der Wohnungen beschränkt
sein; die übrigen tragen dann nichts. Für Verbrauch und direkte Beträge kann bei Mieterwechsel der Wert eines
Mietverhältnisses aus der Zwischenablesung eingetragen sein, ebenso der des Leerstands; der Rest der Wohnung verteilt
sich nach Zeit.

    Wohnfläche   Fläche der Wohnung / Fläche aller Wohnungen
    Einheiten    jede Wohnung gleich
    Anteile      Miteigentumsanteile der Wohnung / Summe aller
    Personen     Personen × Zeit des Mietverhältnisses / Summe über alle (die Personenzahl kann sich im Lauf des
                 Vertrags ändern; Leerstand zählt mit der Personenzahl, die an der Abrechnung eingestellt ist,
                 oder mit der, die für den Leerstand dieser Wohnung eingetragen ist)
    Verbrauch    eingetragener Verbrauch der Wohnung / Summe aller
    Direkt       der je Wohnung eingetragene Betrag (z. B. aus der Abrechnung des Messdienstes)

Vorauszahlungen: „Soll“ rechnet nach den vereinbarten Vorauszahlungen (tagesgenau), „Ist“ nach den gebuchten Mieten.
Die Rechnung selbst (distribute) kennt keine Datenbank und ist für sich geprüft (tests/test_nk.py).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, estate, fmt, meters
from app.access import Scope

ZERO = Decimal(0)
KEYS = {"flaeche": "Wohnfläche", "personen": "Personen", "einheiten": "Einheiten", "verbrauch": "Verbrauch",
        "mea": "Anteile", "direkt": "Direkt je Wohnung"}
# Einheit der Bezugsgröße in der Abrechnung
KEY_UNITS = {"flaeche": "m²", "personen": "Personentage", "einheiten": "Einheiten", "verbrauch": "Einheiten",
             "mea": "Anteile", "direkt": "€"}
PER_UNIT_KEYS = ("verbrauch", "direkt")  # brauchen einen Wert je Wohnung
TIME_MODES = {"tage": "nach Tagen", "monate": "nach Monaten"}
# Verbrauch aus den Zählern: wie abgelesen oder im Verhältnis der Wohnungszähler auf den Hauptzähler gebracht
METER_SCALES = {"": "wie abgelesen", "genau": "auf Hauptzähler", "ganz": "auf Hauptzähler, ganze Einheiten"}


@dataclass(frozen=True)
class UnitIn:
    id: int
    label: str
    area: Decimal
    mea: Decimal | None = None


@dataclass(frozen=True)
class LeaseIn:
    id: int
    unit_id: int
    tenant: str
    persons: int
    start_on: date
    end_on: date | None
    steps: tuple = ()  # Personenzahl im Verlauf: (gültig ab, Personen), zeitlich geordnet; leer: persons gilt durchweg


@dataclass(frozen=True)
class PositionIn:
    id: int
    name: str
    key: str
    amount: Decimal
    allocable: bool = True
    values: dict = field(default_factory=dict)  # Nummer der Wohnung -> Verbrauch oder Betrag
    unit: str = ""  # Einheit des Verbrauchs (m³, kWh)
    only: frozenset | None = None  # nur diese Wohnungen tragen die Position; None: alle
    lease_values: dict = field(default_factory=dict)  # Mietverhältnis -> Verbrauch oder Betrag (Zwischenablesung)
    vacancy_values: dict = field(default_factory=dict)  # Wohnung -> Verbrauch oder Betrag ihres Leerstands
    note: str = ""  # Erläuterung für die Abrechnung (Hochrechnung auf den Hauptzähler)
    unit_notes: dict = field(default_factory=dict)  # Wohnung -> Erläuterung (Abzug vom gemessenen Verbrauch)


@dataclass
class Line:
    """Anteil eines Mietverhältnisses an einer Position."""
    position_id: int
    name: str
    key: str
    total: Decimal  # Gesamtkosten der Position
    base_total: Decimal  # Bezugsgröße aller
    base: Decimal  # Bezugsgröße dieses Mietverhältnisses
    amount: Decimal
    unit: str = ""  # Einheit des Verbrauchs, falls angegeben
    note: str = ""

    @property
    def credit(self) -> bool:
        """Gutschrift oder Abzug für dieses Mietverhältnis; die Abrechnung weist sie unter den Kosten aus."""
        return self.amount < 0

    @property
    def shown(self) -> bool:
        """Steht in der Abrechnung des Mieters: Ein direkt zugeordneter Betrag (auch die Gutschrift) einer anderen
        Wohnung geht ihn nichts an."""
        return not (self.key == "direkt" and self.amount == 0)


@dataclass
class Share:
    """Ein Mietverhältnis im Zeitraum (oder der Leerstand einer Wohnung: lease_id None)."""
    unit_id: int
    unit_label: str
    lease_id: int | None
    tenant: str
    persons: int
    start: date
    end: date
    days: int
    lines: list[Line] = field(default_factory=list)
    advances: Decimal = ZERO
    weight: Decimal = ZERO  # Zeitanteil: Tage oder Monate (auch Bruchteile)
    person_weight: Decimal = ZERO  # Personen × Zeit
    advance_new: Decimal | None = None  # vorgeschlagene Vorauszahlung je Monat
    address: dict | None = None  # für das Schreiben: names, lines (Anschrift nach Auszug), iban, bank

    @property
    def costs(self) -> Decimal:
        return sum((line.amount for line in self.lines), ZERO)

    @property
    def credits(self) -> Decimal:
        """Gutschriften und Abzüge (negativ); costs enthält sie schon."""
        return sum((line.amount for line in self.lines if line.credit), ZERO)

    @property
    def gross(self) -> Decimal:
        """Kosten vor Gutschriften und Abzügen."""
        return self.costs - self.credits

    @property
    def balance(self) -> Decimal:
        """Positiv: Guthaben des Mieters; negativ: Nachzahlung."""
        return self.advances - self.costs


@dataclass
class Result:
    shares: list[Share]
    warnings: list[str]
    days: int
    weight: Decimal = ZERO  # Zeit des ganzen Zeitraums in der Zählweise der Abrechnung
    mode: str = "tage"

    @property
    def tenants(self) -> list[Share]:
        return [share for share in self.shares if share.lease_id is not None]

    @property
    def vacancy(self) -> Decimal:
        """Kosten, die auf Leerstand entfallen und beim Eigentümer bleiben."""
        return sum((share.costs for share in self.shares if share.lease_id is None), ZERO)

    def unit_rows(self) -> list[dict]:
        """Je Wohnung eine Zeile für die Vorschau: Kosten, Vorauszahlungen und Saldo ihrer Mieter."""
        rows: dict[int, dict] = {}
        for share in self.shares:
            row = rows.setdefault(share.unit_id, {"unit_id": share.unit_id, "label": share.unit_label,
                                                  "costs": ZERO, "advances": ZERO, "tenants": []})
            if share.lease_id is not None:
                row["costs"] += share.costs
                row["advances"] += share.advances
                row["tenants"].append(share.tenant)
        for row in rows.values():
            row["balance"] = row["advances"] - row["costs"]
        return list(rows.values())


def span(first: date, last: date, mode: str = "tage") -> Decimal:
    """Zeit von first bis last (einschließlich): in Tagen oder in Monaten, angebrochene Monate nach ihren Tagen."""
    if first > last:
        return ZERO
    if mode != "monate":
        return Decimal((last - first).days + 1)
    total = ZERO
    for month in fmt.months_in(first, last):
        month_last = fmt.month_end(month)
        lower, upper = max(month, first), min(month_last, last)
        total += Decimal((upper - lower).days + 1) / Decimal(month_last.day)
    return total


def person_time(lease: LeaseIn, first: date, last: date, mode: str = "tage") -> Decimal:
    """Personen × Zeit eines Mietverhältnisses von first bis last, mit der Personenzahl im Verlauf."""
    if not lease.steps:
        return lease.persons * span(first, last, mode)
    total = ZERO
    for index, (valid_from, persons) in enumerate(lease.steps):
        lower = first if index == 0 else max(first, valid_from)  # vor dem ersten Eintrag gilt der erste
        upper = last if index + 1 == len(lease.steps) else min(last, lease.steps[index + 1][0] - timedelta(days=1))
        total += persons * span(lower, upper, mode)
    return total


def occupancy(units: list[UnitIn], leases: list[LeaseIn], start: date, end: date, mode: str = "tage",
              vacancy_persons: int = 0, vacancy_by_unit: dict | None = None) -> list[Share]:
    """Je Wohnung die Mietverhältnisse im Zeitraum, auf ihn beschnitten, und der Leerstand dazwischen.
    vacancy_by_unit: Personenzahl für den Leerstand einzelner Wohnungen, sonst gilt vacancy_persons."""
    shares: list[Share] = []

    def vacant(unit: UnitIn, first: date, last: date) -> Share:
        weight = span(first, last, mode)
        persons = (vacancy_by_unit or {}).get(unit.id, vacancy_persons)
        return Share(unit.id, unit.label, None, "Leerstand", persons, first, last, (last - first).days + 1,
                     weight=weight, person_weight=persons * weight)

    for unit in units:
        cursor = start
        own = sorted((lease for lease in leases if lease.unit_id == unit.id), key=lambda lease: lease.start_on)
        for lease in own:
            first, last = max(lease.start_on, start), min(lease.end_on or end, end)
            if first > last:
                continue
            if first > cursor:
                shares.append(vacant(unit, cursor, first - timedelta(days=1)))
            shares.append(Share(unit.id, unit.label, lease.id, lease.tenant, lease.persons, first, last,
                                (last - first).days + 1, weight=span(first, last, mode),
                                person_weight=person_time(lease, first, last, mode)))
            cursor = max(cursor, last + timedelta(days=1))
        if cursor <= end:
            shares.append(vacant(unit, cursor, end))
    return shares


def _within_unit(position: PositionIn, per_unit: dict, shares: list[Share], warnings: list[str]) -> dict:
    """Den Wert jeder Wohnung auf ihre Mietverhältnisse verteilen: nach Zeit; wer einen eigenen Wert aus der
    Zwischenablesung hat, bekommt den (auch der Leerstand, wenn für ihn einer eingetragen ist), und der Rest der
    Wohnung geht nach Zeit an die übrigen."""
    bases: dict[int, Decimal] = {}
    by_unit: dict[int, list[Share]] = {}
    for share in shares:
        by_unit.setdefault(share.unit_id, []).append(share)
    for unit_id, own in by_unit.items():
        value = per_unit.get(unit_id, ZERO)
        fixed = {id(share): fmt.dec(position.lease_values[share.lease_id]) for share in own
                 if share.lease_id is not None and share.lease_id in position.lease_values} if value else {}
        if value and unit_id in position.vacancy_values:
            empty = [share for share in own if share.lease_id is None]
            empty_time = sum((share.weight for share in empty), ZERO)
            for share in empty:  # mehrere Lücken einer Wohnung teilen sich den Wert nach Zeit
                fixed[id(share)] = (fmt.dec(position.vacancy_values[unit_id]) * share.weight / empty_time
                                    if empty_time else ZERO)
        rest = [share for share in own if id(share) not in fixed]
        left = value - sum(fixed.values(), ZERO)
        time = sum((share.weight for share in rest), ZERO)
        if fixed and left != 0 and not time:
            warnings.append(f"„{position.name}“, {own[0].unit_label}: Die Werte der Mietverhältnisse ergeben "
                            f"{fmt.number(value - left, 2)}, die Wohnung nennt {fmt.number(value, 2)}.")
        for share in own:
            if id(share) in fixed:
                bases[id(share)] = fixed[id(share)]
            else:
                bases[id(share)] = left * share.weight / time if time else ZERO
    return bases


def distribute(units: list[UnitIn], leases: list[LeaseIn], positions: list[PositionIn], start: date,
               end: date, *, mode: str = "tage", vacancy_persons: int = 0,
               vacancy_by_unit: dict | None = None) -> Result:
    """Die umlagefähigen Positionen auf die Mietverhältnisse verteilen. Vorauszahlungen setzt der Aufrufer."""
    days = (end - start).days + 1
    shares = occupancy(units, leases, start, end, mode, vacancy_persons, vacancy_by_unit)
    warnings: list[str] = []
    for position in positions:
        key = position.key
        # „Direkt“ kann sich zu null ergänzen (Gutschrift für eine Wohnung, Umlage auf die anderen)
        direct_values = key == "direkt" and any(fmt.dec(value) != 0 for value in position.values.values())
        if not position.allocable or (position.amount == 0 and not direct_values):
            continue
        taking = [unit for unit in units if position.only is None or unit.id in position.only]
        if not taking:
            warnings.append(f"„{position.name}“: Keine Wohnung ist beteiligt; die Position ist nicht verteilt.")
            continue
        chosen = {unit.id for unit in taking}
        if key == "personen":
            bases = {id(share): share.person_weight if share.unit_id in chosen else ZERO for share in shares}
            total = sum(bases.values(), ZERO)
            if total == 0:
                warnings.append(f"„{position.name}“: Keine Personen im Zeitraum, verteilt wird nach Wohnfläche.")
                key = "flaeche"
        if key in ("flaeche", "einheiten", "mea", "verbrauch", "direkt"):
            if key == "flaeche":
                per_unit = {unit.id: unit.area for unit in taking}
            elif key == "einheiten":
                per_unit = {unit.id: Decimal(1) for unit in taking}
            elif key == "mea":
                per_unit = {unit.id: unit.mea or ZERO for unit in taking}
                if any(unit.mea is None for unit in taking):
                    warnings.append(f"„{position.name}“: Nicht bei jeder Wohnung sind Anteile eingetragen.")
            else:
                per_unit = {unit.id: fmt.dec(position.values.get(unit.id, 0)) for unit in taking}
            unit_total = sum(per_unit.values(), ZERO)
            if key == "direkt":
                if unit_total != position.amount:
                    warnings.append(f"„{position.name}“: Die Beträge je Wohnung ergeben {fmt.eur2(unit_total)}, "
                                    f"die Position nennt {fmt.eur2(position.amount)}.")
            elif unit_total == 0:
                what = {"flaeche": "Wohnflächen", "mea": "Anteile", "verbrauch": "Verbrauchswerte"}.get(key, "Werte")
                warnings.append(f"„{position.name}“: Es fehlen die {what}; die Position ist nicht verteilt.")
                continue
            # Anteil der Wohnung nach Schlüssel, darin der Anteil des Mietverhältnisses nach Zeit
            bases = _within_unit(position if key in PER_UNIT_KEYS else PositionIn(position.id, position.name, key,
                                                                                  position.amount),
                                 per_unit, shares, warnings)
            total = unit_total
        for share in shares:
            base = bases[id(share)]
            if key == "direkt":
                amount = fmt.cents(base)
            else:
                amount = fmt.cents(position.amount * base / total) if total else ZERO
            if base == 0 and amount == 0 and (share.lease_id is None or share.unit_id not in chosen):
                continue
            share.lines.append(Line(position.id, position.name, key, position.amount,
                                    position.amount if key == "direkt" else total, base, amount,
                                    position.unit if key == "verbrauch" else "",
                                    " ".join(part for part in (position.note, position.unit_notes.get(share.unit_id))
                                             if part) if key == "verbrauch" else ""))
    if not units:
        warnings.append("Das Haus hat noch keine Wohnungen.")
    return Result(shares, warnings, days, span(start, end, mode), mode)


def scale_target(main: Decimal, deduct: Decimal, mode: str) -> Decimal:
    """Menge, auf die hochgerechnet wird: Verbrauch des Hauptzählers abzüglich des Abzugs (Gartenwasser beim
    Abwasser), bei „ganz“ auf ganze Einheiten gerundet."""
    quantum = Decimal(1) if mode == "ganz" else Decimal("0.001")
    return max(main - deduct, ZERO).quantize(quantum, rounding=ROUND_HALF_UP)


def scale_to_main(values: dict, target: Decimal, mode: str) -> dict:
    """Die Werte der Wohnungszähler im selben Verhältnis auf target bringen. Die Summe trifft target genau: Gerundet
    wird ab, den Rest bekommen die mit dem größten abgeschnittenen Bruchteil („ganz“: ganze Einheiten)."""
    total = sum(values.values(), ZERO)
    if total <= 0 or target <= 0:
        return dict(values)
    quantum = Decimal(1) if mode == "ganz" else Decimal("0.001")
    raw = {key: value * target / total for key, value in values.items()}
    scaled = {key: value.quantize(quantum, rounding=ROUND_DOWN) for key, value in raw.items()}
    left = int((target - sum(scaled.values(), ZERO)) / quantum)
    for key in sorted(raw, key=lambda key: raw[key] - scaled[key], reverse=True)[:max(left, 0)]:
        scaled[key] += quantum
    return scaled


def advance_proposal(costs: Decimal, weight: Decimal, total_weight: Decimal, months: Decimal, pct: Decimal) -> Decimal:
    """Neue Vorauszahlung je Monat aus den Kosten eines Mietverhältnisses: auf den ganzen Zeitraum hochgerechnet,
    um die erwartete Erhöhung in Prozent angehoben, durch die Monate geteilt und auf volle Euro aufgerundet."""
    if weight <= 0 or months <= 0 or costs <= 0:
        return ZERO
    yearly = costs * total_weight / weight * (Decimal(100) + pct) / Decimal(100)
    return (yearly / months).quantize(Decimal(1), rounding="ROUND_CEILING")


def advances_due(terms: list, start: date, end: date) -> Decimal:
    """Vereinbarte Vorauszahlungen (Nebenkosten und Heizung) eines Mietverhältnisses im Zeitraum, tagesgenau:
    terms sind seine Mietstände (valid_from, nk, heat), zeitlich geordnet."""
    if not terms or start > end:
        return ZERO
    total = ZERO
    for month in fmt.months_in(start, end):
        month_last = fmt.month_end(month)
        first, last = max(month, start), min(month_last, end)
        # ändert sich die Miete mitten im Monat, zählt jeder Stand mit seinen Tagen (wie bei den Mietbuchungen)
        cuts = sorted({first, *(term.valid_from for term in terms if first < term.valid_from <= last)})
        for index, begin in enumerate(cuts):
            until = cuts[index + 1] - timedelta(days=1) if index + 1 < len(cuts) else last
            valid = [term for term in terms if term.valid_from <= begin] or terms[:1]
            monthly = valid[-1].nk + valid[-1].heat
            total += monthly * ((until - begin).days + 1) / ((month_last - month).days + 1)
    return fmt.cents(total)


# --- Datenbank -------------------------------------------------------------------------------------------------------

async def statements(conn: AsyncConnection, *, scope: Scope) -> list:
    params: dict = {}
    return (await conn.execute(text(f"""
        SELECT s.*, h.name AS house_name,
               (SELECT count(*) FROM units u WHERE u.house_id = s.house_id) AS units,
               (SELECT coalesce(sum(p.amount), 0) FROM nk_positions p WHERE p.statement_id = s.id AND p.allocable) AS total,
               (SELECT count(*) FROM nk_positions p WHERE p.statement_id = s.id) AS positions,
               (SELECT count(*) FROM nk_positions p WHERE p.statement_id = s.id AND p.amount <> 0
                AND p.document_id IS NULL) AS missing
        FROM nk_statements s JOIN houses h ON h.id = s.house_id
        WHERE {scope.where("s.house_id", params)}
        ORDER BY s.status DESC, s.period_end DESC, h.name, s.id"""), params)).all()


async def statement(conn: AsyncConnection, statement_id: int):
    return (await conn.execute(text(
        "SELECT s.*, h.name AS house_name, h.street, h.zip, h.city FROM nk_statements s "
        "JOIN houses h ON h.id = s.house_id WHERE s.id = :id"), {"id": statement_id})).one_or_none()


def deadline(period_end: date) -> date:
    """Bis dahin muss die Abrechnung beim Mieter sein: zwölf Monate nach Ende des Zeitraums (§ 556 Abs. 3 BGB)."""
    return fmt.add_months(period_end + timedelta(days=1), 12) - timedelta(days=1)


async def positions(conn: AsyncConnection, statement_id: int, *, scope: Scope) -> list:
    """Die Positionen einer Abrechnung. document_name ist leer (None), wenn der Benutzer den Beleg nicht sehen darf;
    document_id bleibt, wie es gespeichert ist."""
    params = {"s": statement_id}
    return (await conn.execute(text(
        "SELECT p.*, d.name AS document_name, d.house_id AS document_house_id, c.builtin FROM nk_positions p "
        f"LEFT JOIN documents d ON d.id = p.document_id AND {scope.where('d.house_id', params)} "
        "LEFT JOIN cost_types c ON c.id = p.cost_type_id WHERE p.statement_id = :s ORDER BY p.sort, p.id"),
        params)).all()


async def create(conn: AsyncConnection, *, scope: Scope, house_id: int, start: date | None, end: date | None,
                 user_id: int | None, manual: bool = False) -> int:
    """Neuen Entwurf anlegen. Die Positionen kommen aus der letzten Abrechnung des Hauses (ohne Beträge), sonst aus
    dem Katalog der Kostenarten."""
    scope.check(house_id)
    if start is None or end is None or end < start:
        raise estate.Invalid("Bitte einen gültigen Zeitraum angeben.")
    if (end - start).days > 366:
        raise estate.Invalid("Der Abrechnungszeitraum darf höchstens zwölf Monate lang sein.")
    if (await conn.execute(text(
            "SELECT 1 FROM nk_statements WHERE house_id = :h AND period_start <= :end AND period_end >= :start"),
            {"h": house_id, "start": start, "end": end})).first():
        raise estate.Invalid("Für diesen Zeitraum gibt es bei diesem Haus schon eine Abrechnung.")
    # nacherfasste Jahre (die Abrechnungsfrist ist vorbei): keine PDFs, nichts auf die Freigabe, solange es niemand wählt
    current = deadline(end) >= date.today()
    statement_id = (await conn.execute(text(
        "INSERT INTO nk_statements (house_id, period_start, period_end, created_by, opt_pdf, opt_store, manual) "
        "VALUES (:h, :start, :end, :u, :current, :current, :manual) RETURNING id"),
        {"h": house_id, "start": start, "end": end, "u": user_id, "current": current and not manual,
         "manual": manual})).scalar_one()
    if manual:  # nacherfasst: Das Ergebnis wird eingetragen, Positionen braucht es nicht
        return statement_id
    previous = (await conn.execute(text(
        # die letzte mit Positionen: auch eine nacherfasste, die aus einem Entwurf entstanden ist
        "SELECT s.id FROM nk_statements s WHERE s.house_id = :h AND s.id <> :id "
        "AND EXISTS (SELECT 1 FROM nk_positions p WHERE p.statement_id = s.id) ORDER BY s.period_end DESC, s.id DESC LIMIT 1"),
        {"h": house_id, "id": statement_id})).scalar_one_or_none()
    if previous is not None:
        await conn.execute(text(
            "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, allocable, sort, unit, meter_kind, "
            "meter_scale, deduct_after) SELECT :id, cost_type_id, name, dist_key, allocable, sort, unit, meter_kind, "
            "meter_scale, deduct_after "
            "FROM nk_positions WHERE statement_id = :prev"),
            {"id": statement_id, "prev": previous})
        # dazu, welche Wohnungen eine Position tragen, und die Zählweise der Zeit
        await conn.execute(text(
            "INSERT INTO nk_position_units (position_id, unit_id) SELECT n.id, pu.unit_id FROM nk_position_units pu "
            "JOIN nk_positions o ON o.id = pu.position_id AND o.statement_id = :prev "
            "JOIN nk_positions n ON n.statement_id = :id AND n.sort = o.sort AND n.name = o.name"),
            {"id": statement_id, "prev": previous})
        await conn.execute(text(  # der Abzug je Wohnung gilt weiter, der gemessene Wert nicht
            "INSERT INTO nk_unit_deducts (position_id, unit_id, amount, percent) SELECT n.id, d.unit_id, d.amount, "
            "d.percent FROM nk_unit_deducts d JOIN nk_positions o ON o.id = d.position_id AND o.statement_id = :prev "
            "JOIN nk_positions n ON n.statement_id = :id AND n.sort = o.sort AND n.name = o.name"),
            {"id": statement_id, "prev": previous})
        await conn.execute(text(
            "UPDATE nk_statements s SET time_mode = o.time_mode, vacancy_persons = o.vacancy_persons, "
            "advance_mode = o.advance_mode FROM nk_statements o WHERE s.id = :id AND o.id = :prev"),
            {"id": statement_id, "prev": previous})
    else:
        # aus dem Katalog, mit dem Schlüssel des Hauses, wo einer hinterlegt ist; was über die Heizkostenabrechnung
        # verteilt wird, ist keine eigene Position
        await conn.execute(text(
            "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, allocable, sort) "
            "SELECT :id, c.id, c.name, coalesce(k.dist_key, c.dist_key), c.allocable, c.sort FROM cost_types c "
            "LEFT JOIN house_cost_keys k ON k.cost_type_id = c.id AND k.house_id = :h WHERE c.active AND NOT c.heating"),
            {"id": statement_id, "h": house_id})
    return statement_id


async def booked(conn: AsyncConnection, house_id: int, start: date, end: date) -> dict[int, dict]:
    """Je Kostenart, was im Zeitraum als Betriebskosten gebucht ist: Summe und ein Beleg, wenn genau einer dranhängt."""
    rows = await conn.execute(text(
        "SELECT b.cost_type_id, -sum(b.amount) AS total, count(*) AS n, "
        "count(DISTINCT b.document_id) AS docs, max(b.document_id) AS document_id FROM bookings b "
        "WHERE b.house_id = :h AND b.category = 'betriebskosten' AND b.cost_type_id IS NOT NULL "
        # mit Abrechnungsjahr zählt das Jahr, in dem der Zeitraum endet; sonst das Datum der Buchung
        "AND ((b.cost_year IS NULL AND b.booked_on BETWEEN :start AND :end) OR b.cost_year = :year) GROUP BY 1"),
        {"h": house_id, "start": start, "end": end, "year": end.year})
    return {row.cost_type_id: {"total": fmt.dec(row.total), "count": row.n,
                               "document_id": row.document_id if row.docs == 1 else None} for row in rows}


async def booked_heating(conn: AsyncConnection, house_id: int, start: date, end: date) -> list:
    """Was im Zeitraum auf Kostenarten gebucht ist, die über die Heizkostenabrechnung verteilt werden."""
    return (await conn.execute(text(
        "SELECT c.name, -sum(b.amount) AS total FROM bookings b JOIN cost_types c ON c.id = b.cost_type_id "
        "WHERE b.house_id = :h AND b.category = 'betriebskosten' AND c.heating "
        "AND ((b.cost_year IS NULL AND b.booked_on BETWEEN :start AND :end) OR b.cost_year = :year) "
        "GROUP BY c.name, c.sort ORDER BY c.sort, c.name"),
        {"h": house_id, "start": start, "end": end, "year": end.year})).all()


async def house_keys(conn: AsyncConnection, house_id: int) -> dict[int, str]:
    """Umlageschlüssel je Kostenart, die für dieses Haus vom Katalog abweichen."""
    return {row.cost_type_id: row.dist_key for row in await conn.execute(text(
        "SELECT cost_type_id, dist_key FROM house_cost_keys WHERE house_id = :h"), {"h": house_id})}


async def set_house_key(conn: AsyncConnection, house_id: int, cost_type_id: int, key: str) -> None:
    """Schlüssel einer Kostenart für ein Haus festlegen; gleich dem Katalog oder leer: die Abweichung entfällt."""
    default = (await conn.execute(text("SELECT dist_key FROM cost_types WHERE id = :c"),
                                  {"c": cost_type_id})).scalar_one_or_none()
    if default is None:
        return
    if key not in KEYS or key == default:
        await conn.execute(text("DELETE FROM house_cost_keys WHERE house_id = :h AND cost_type_id = :c"),
                           {"h": house_id, "c": cost_type_id})
        return
    await conn.execute(text(
        "INSERT INTO house_cost_keys (house_id, cost_type_id, dist_key) VALUES (:h, :c, :k) "
        "ON CONFLICT (house_id, cost_type_id) DO UPDATE SET dist_key = excluded.dist_key"),
        {"h": house_id, "c": cost_type_id, "k": key})


async def save_positions(conn: AsyncConnection, statement_id: int, items: list[dict], *, scope: Scope) -> None:
    """Die Positionen des Entwurfs durch die übergebene Liste ersetzen (vorhandene bleiben mit ihrer Nummer, damit
    die Werte je Wohnung erhalten bleiben). Ein Beleg muss für den Benutzer sichtbar sein; einen, den er nicht sieht,
    behält die Position."""
    await access.require(conn, scope, "statement", statement_id)
    known = {row.id: row.document_id for row in await positions(conn, statement_id, scope=access.ALL)}
    kept: set[int] = set()
    for index, item in enumerate(items):
        name = str(item.get("name") or "").strip()[:120]
        key = item.get("key") if item.get("key") in KEYS else "flaeche"
        if not name:
            continue
        try:
            amount = fmt.cents(fmt.parse_decimal(str(item.get("amount") or ""), default=ZERO))
        except ValueError:
            amount = ZERO
        if abs(amount) >= Decimal("10000000000"):
            amount = ZERO
        position_id = item.get("id") if isinstance(item.get("id"), int) and item.get("id") in known else None
        document = item.get("document_id") if isinstance(item.get("document_id"), int) else None
        values = {"s": statement_id, "name": name, "key": key, "amount": amount,
                  "allocable": bool(item.get("allocable")), "sort": (index + 1) * 10,
                  "document": await access.kept_document(conn, scope, document, known.get(position_id))}
        if position_id is None:
            cost_type = item.get("cost_type_id") if isinstance(item.get("cost_type_id"), int) else None
            position_id = (await conn.execute(text(
                "INSERT INTO nk_positions (statement_id, cost_type_id, name, dist_key, amount, allocable, document_id, sort) "
                "VALUES (:s, (SELECT id FROM cost_types WHERE id = :cost_type), :name, :key, :amount, :allocable, "
                "(SELECT id FROM documents WHERE id = :document), :sort) RETURNING id"),
                {**values, "cost_type": cost_type})).scalar_one()
            item["id"] = position_id
        else:
            await conn.execute(text(
                "UPDATE nk_positions SET name = :name, dist_key = :key, amount = :amount, allocable = :allocable, "
                "document_id = (SELECT id FROM documents WHERE id = :document), sort = :sort "
                "WHERE id = :id AND statement_id = :s"), {**values, "id": position_id})
        kept.add(position_id)
    gone = list(known.keys() - kept)
    if gone:
        await conn.execute(text("DELETE FROM nk_positions WHERE id = ANY(:ids)"), {"ids": gone})
    # Werte je Wohnung gibt es nur bei Verbrauch und Direkt
    await conn.execute(text(
        "DELETE FROM nk_values v USING nk_positions p WHERE p.id = v.position_id AND p.statement_id = :s "
        "AND p.dist_key NOT IN ('verbrauch', 'direkt')"), {"s": statement_id})


async def save_values(conn: AsyncConnection, statement_id: int, values: dict[tuple[int, int], Decimal],
                      units: dict[int, str] | None = None, *, meter_kinds: dict[int, str] | None = None,
                      only: dict[int, set[int]] | None = None,
                      lease_values: dict[tuple[int, int], Decimal | None] | None = None,
                      meter_scales: dict[int, str] | None = None, meter_deducts: dict[int, Decimal] | None = None,
                      meter_totals: dict[int, Decimal | None] | None = None,
                      deduct_after: dict[int, bool] | None = None,
                      vacancy_values: dict[tuple[int, int], Decimal | None] | None = None,
                      measured: dict[int, tuple] | None = None) -> None:
    """Verbrauch oder Betrag je (Position, Wohnung) speichern, dazu je Position die Einheit des Verbrauchs, die Art
    des Zählers und die beteiligten Wohnungen (only: Position -> Wohnungen; alle oder keine: keine Beschränkung),
    und Werte einzelner Mietverhältnisse aus der Zwischenablesung (None: Eintrag entfällt). meter_scales und
    meter_deducts: Hochrechnung auf den Hauptzähler und Abzug je Position; meter_totals: Gesamtmenge von Hand statt
    des Hauptzählers (None: wieder der Hauptzähler); deduct_after: Abzug je Wohnung erst nach der Hochrechnung;
    vacancy_values: Wert des Leerstands je
    (Position, Wohnung); measured: je Position (Verbrauch des Hauptzählers, Summe der Wohnungszähler) bei der
    Übernahme aus den Zählern."""
    for position_id, scale in (meter_scales or {}).items():
        await conn.execute(text("UPDATE nk_positions SET meter_scale = :m WHERE id = :p AND statement_id = :s"),
                           {"m": scale if scale in METER_SCALES else "", "p": position_id, "s": statement_id})
    for position_id, deduct in (meter_deducts or {}).items():
        await conn.execute(text("UPDATE nk_positions SET meter_deduct = :d WHERE id = :p AND statement_id = :s"),
                           {"d": max(deduct, ZERO), "p": position_id, "s": statement_id})
    for position_id, total in (meter_totals or {}).items():
        await conn.execute(text("UPDATE nk_positions SET meter_total = :t WHERE id = :p AND statement_id = :s"),
                           {"t": total if total is not None and total > 0 else None, "p": position_id,
                            "s": statement_id})
    for position_id, after in (deduct_after or {}).items():
        await conn.execute(text("UPDATE nk_positions SET deduct_after = :a WHERE id = :p AND statement_id = :s"),
                           {"a": bool(after), "p": position_id, "s": statement_id})
    for position_id, (main, total) in (measured or {}).items():
        await conn.execute(text(
            "UPDATE nk_positions SET meter_main = :main, meter_sum = :total WHERE id = :p AND statement_id = :s"),
            {"main": main, "total": total, "p": position_id, "s": statement_id})
    for (position_id, unit_id), value in (vacancy_values or {}).items():
        if value is None:
            await conn.execute(text(
                "DELETE FROM nk_vacancy_values v USING nk_positions p WHERE v.position_id = p.id AND p.id = :p "
                "AND p.statement_id = :s AND v.unit_id = :u"), {"p": position_id, "u": unit_id, "s": statement_id})
            continue
        await conn.execute(text(
            "INSERT INTO nk_vacancy_values (position_id, unit_id, value) SELECT p.id, u.id, :v FROM nk_positions p, "
            "units u, nk_statements s WHERE p.id = :p AND u.id = :u AND s.id = :s AND p.statement_id = s.id "
            "AND u.house_id = s.house_id ON CONFLICT (position_id, unit_id) DO UPDATE SET value = excluded.value"),
            {"p": position_id, "u": unit_id, "v": value, "s": statement_id})
    for position_id, unit in (units or {}).items():
        await conn.execute(text("UPDATE nk_positions SET unit = :u WHERE id = :p AND statement_id = :s"),
                           {"u": unit.strip()[:12], "p": position_id, "s": statement_id})
    for position_id, kind in (meter_kinds or {}).items():
        # nur bekannte Arten: Der Wert steht in der Seite in einem Attribut, das der Browser als Skript auswertet
        await conn.execute(text("UPDATE nk_positions SET meter_kind = :k WHERE id = :p AND statement_id = :s"),
                           {"k": kind.strip() if kind.strip() in meters.KINDS else "", "p": position_id,
                            "s": statement_id})
    if only:
        all_units = {row.id for row in await conn.execute(text(
            "SELECT u.id FROM units u JOIN nk_statements s ON s.house_id = u.house_id WHERE s.id = :s"),
            {"s": statement_id})}
        for position_id, chosen in only.items():
            await conn.execute(text(
                "DELETE FROM nk_position_units pu USING nk_positions p WHERE pu.position_id = p.id AND p.id = :p "
                "AND p.statement_id = :s"), {"p": position_id, "s": statement_id})
            chosen &= all_units
            if chosen and chosen != all_units:
                await conn.execute(text(
                    "INSERT INTO nk_position_units (position_id, unit_id) SELECT p.id, :u FROM nk_positions p "
                    "WHERE p.id = :p AND p.statement_id = :s"),
                    [{"p": position_id, "u": unit_id, "s": statement_id} for unit_id in sorted(chosen)])
    for (position_id, lease_id), value in (lease_values or {}).items():
        if value is None:
            await conn.execute(text(
                "DELETE FROM nk_lease_values v USING nk_positions p WHERE v.position_id = p.id AND p.id = :p "
                "AND p.statement_id = :s AND v.lease_id = :l"), {"p": position_id, "l": lease_id, "s": statement_id})
            continue
        await conn.execute(text(
            "INSERT INTO nk_lease_values (position_id, lease_id, value) SELECT p.id, l.id, :v FROM nk_positions p, "
            "leases l JOIN units u ON u.id = l.unit_id, nk_statements s WHERE p.id = :p AND l.id = :l AND s.id = :s "
            "AND p.statement_id = s.id AND u.house_id = s.house_id "
            "ON CONFLICT (position_id, lease_id) DO UPDATE SET value = excluded.value"),
            {"p": position_id, "l": lease_id, "v": value, "s": statement_id})
    for (position_id, unit_id), value in values.items():
        await conn.execute(text(
            "INSERT INTO nk_values (position_id, unit_id, value) SELECT p.id, u.id, :v FROM nk_positions p, units u, "
            "nk_statements s WHERE p.id = :p AND u.id = :u AND s.id = :s AND p.statement_id = s.id "
            "AND u.house_id = s.house_id ON CONFLICT (position_id, unit_id) DO UPDATE SET value = excluded.value"),
            {"p": position_id, "u": unit_id, "v": value, "s": statement_id})
    # Bei „Direkt“ ist der Betrag der Position die Summe der Wohnungen
    await conn.execute(text(
        "UPDATE nk_positions p SET amount = coalesce((SELECT sum(v.value) FROM nk_values v WHERE v.position_id = p.id), 0) "
        "WHERE p.statement_id = :s AND p.dist_key = 'direkt' AND EXISTS (SELECT 1 FROM nk_values v WHERE v.position_id = p.id)"),
        {"s": statement_id})


def parse_deduct(raw) -> tuple[Decimal, bool] | None:
    """Abzug je Wohnung aus der Eingabe: „12“ oder „12,5“ (Menge), „10 %“ (Anteil). Leer oder 0: kein Abzug."""
    value = str(raw or "").strip()
    percent = value.endswith("%")
    amount = fmt.parse_decimal(value.rstrip("% "))
    if amount is None or amount == 0:
        return None
    if amount < 0 or (percent and amount > 100):
        raise ValueError(f"„{value}“ ist kein Abzug.")
    return amount, percent


def deducted(measured: Decimal, amount: Decimal, percent: bool, quantum: Decimal = Decimal("0.001")) -> Decimal:
    """Verbrauch einer Wohnung nach dem Abzug, nie unter null."""
    net = measured * (100 - amount) / 100 if percent else measured - amount
    return max(net, ZERO).quantize(quantum, rounding=ROUND_HALF_UP)


def scaled_after(position) -> bool:
    """Der Abzug je Wohnung wirkt erst nach der Hochrechnung (nur, wenn hochgerechnet wird)."""
    return bool(position.meter_scale and position.deduct_after)


def _quantum(position) -> Decimal:
    return Decimal(1) if position.meter_scale == "ganz" and position.deduct_after else Decimal("0.001")


async def unit_deducts(conn: AsyncConnection, statement_id: int) -> dict[tuple[int, int], object]:
    return {(row.position_id, row.unit_id): row for row in await conn.execute(text(
        "SELECT d.* FROM nk_unit_deducts d JOIN nk_positions p ON p.id = d.position_id WHERE p.statement_id = :s"),
        {"s": statement_id})}


async def save_unit_deducts(conn: AsyncConnection, statement_id: int, deducts: dict[tuple[int, int], tuple | None],
                            measured: dict[tuple[int, int], Decimal] | None = None) -> None:
    """Abzug je (Position, Wohnung): (Menge oder Prozent, percent) oder None (entfällt). measured: der gemessene
    Verbrauch bei der Übernahme aus den Zählern."""
    for (position_id, unit_id), entry in deducts.items():
        if entry is None:
            await conn.execute(text(
                "DELETE FROM nk_unit_deducts d USING nk_positions p WHERE d.position_id = p.id AND p.id = :p "
                "AND p.statement_id = :s AND d.unit_id = :u"), {"p": position_id, "u": unit_id, "s": statement_id})
            continue
        await conn.execute(text(
            "INSERT INTO nk_unit_deducts (position_id, unit_id, amount, percent) SELECT p.id, u.id, :a, :pct "
            "FROM nk_positions p, units u, nk_statements s WHERE p.id = :p AND u.id = :u AND s.id = :s "
            "AND p.statement_id = s.id AND u.house_id = s.house_id "
            "ON CONFLICT (position_id, unit_id) DO UPDATE SET amount = excluded.amount, percent = excluded.percent"),
            {"p": position_id, "u": unit_id, "a": entry[0], "pct": entry[1], "s": statement_id})
    for (position_id, unit_id), value in (measured or {}).items():
        await conn.execute(text(
            "UPDATE nk_unit_deducts d SET measured = :m FROM nk_positions p WHERE d.position_id = p.id AND p.id = :p "
            "AND p.statement_id = :s AND d.unit_id = :u"), {"m": value, "p": position_id, "u": unit_id, "s": statement_id})


def deduct_notes(position, deducts: dict, values: dict) -> dict[int, str]:
    """Je Wohnung die Erläuterung zum Abzug. Leer, wenn der Wert danach von Hand geändert ist; bei Hochrechnung auf
    den Hauptzähler steht der gemessene Verbrauch da, das Verhältnis erklärt die Erläuterung der Position. Wirkt der
    Abzug erst nach der Hochrechnung, ist measured der hochgerechnete Verbrauch."""
    after = scaled_after(position)
    notes = {}
    unit = f" {position.unit}" if position.unit else ""
    for (position_id, unit_id), row in deducts.items():
        if position_id != position.id or row.measured is None:
            continue
        net = deducted(fmt.dec(row.measured), fmt.dec(row.amount), row.percent, _quantum(position))
        if (after or not position.meter_scale) and fmt.dec(values.get(unit_id, 0)) != net:
            continue
        less = f"{_amount(row.amount)} %" if row.percent else f"{_amount(row.amount)}{unit}"
        source = "hochgerechnet" if after else "laut Zähler"
        notes[unit_id] = (f"{position.name}: Verbrauch {source} {_amount(row.measured)}{unit}, abzüglich {less}"
                          f"{'' if position.meter_scale and not after else f' = {_amount(net)}{unit}'}.")
    return notes


async def save_vacancy(conn: AsyncConnection, statement_id: int, persons: dict[int, int | None]) -> None:
    """Personenzahl für den Leerstand einzelner Wohnungen (None: es gilt die Zahl der Abrechnung)."""
    for unit_id, count in persons.items():
        if count is None:
            await conn.execute(text("DELETE FROM nk_vacancy WHERE statement_id = :s AND unit_id = :u"),
                               {"s": statement_id, "u": unit_id})
            continue
        await conn.execute(text(
            "INSERT INTO nk_vacancy (statement_id, unit_id, persons) SELECT s.id, u.id, :n FROM nk_statements s "
            "JOIN units u ON u.house_id = s.house_id WHERE s.id = :s AND u.id = :u "
            "ON CONFLICT (statement_id, unit_id) DO UPDATE SET persons = excluded.persons"),
            {"s": statement_id, "u": unit_id, "n": min(max(count, 0), 20)})


async def vacancy(conn: AsyncConnection, statement_id: int) -> dict[int, int]:
    return {row.unit_id: row.persons for row in await conn.execute(text(
        "SELECT unit_id, persons FROM nk_vacancy WHERE statement_id = :s"), {"s": statement_id})}


def _amount(value) -> str:
    """Menge ohne überflüssige Nullen: 215, 153,571."""
    text_ = fmt.number(value, 3)
    return text_.rstrip("0").rstrip(",") if "," in text_ else text_


def meter_note(position, values: dict, deducts: dict | None = None) -> str:
    """Erläuterung zu einer Position, deren Verbrauch auf den Hauptzähler (oder die vorgegebene Gesamtmenge)
    hochgerechnet ist. Leer, wenn nicht hochgerechnet wurde oder die Werte der Wohnungen danach von Hand geändert
    sind. deducts: die Abzüge je Wohnung der Abrechnung, für den Abzug nach der Hochrechnung."""
    if not position.meter_scale or position.meter_main is None or position.meter_sum is None:
        return ""
    target = scale_target(fmt.dec(position.meter_main), fmt.dec(position.meter_deduct), position.meter_scale)
    less = ZERO
    if scaled_after(position):
        for (position_id, _unit), row in (deducts or {}).items():
            if position_id == position.id and row.measured is not None:
                measured = fmt.dec(row.measured)
                less += measured - deducted(measured, fmt.dec(row.amount), row.percent, _quantum(position))
    if sum((fmt.dec(value) for value in values.values()), ZERO) != target - less:
        return ""
    unit = f" {position.unit}" if position.unit else ""
    deduct = f", abzüglich {_amount(position.meter_deduct)}{unit}" if position.meter_deduct else ""
    source = "Gesamtverbrauch" if position.meter_total is not None else "Verbrauch laut Hauptzähler"
    text_ = (f"{position.name}: {source} {_amount(position.meter_main)}{unit}{deduct}; die Wohnungszähler zeigen "
             f"zusammen {_amount(position.meter_sum)}{unit}. ")
    if less:
        return text_ + (f"Hochgerechnet sind {_amount(target)}{unit} im Verhältnis der Wohnungszähler; nach den "
                        f"Abzügen je Wohnung sind {_amount(target - less)}{unit} verteilt.")
    return text_ + f"Verteilt sind {_amount(target)}{unit} im Verhältnis der Wohnungszähler."


async def compute(conn: AsyncConnection, row) -> Result:
    """Die Abrechnung `row` (aus statement) mit dem Stand der Datenbank rechnen."""
    unit_rows = (await conn.execute(text(
        # umgelegt wird nach der Umlagefläche, wo sie von der Vertragsfläche abweicht
        "SELECT id, label, coalesce(area_alloc, area) AS area, mea FROM units WHERE house_id = :h ORDER BY sort, label, id"),
        {"h": row.house_id})).all()
    units = [UnitIn(u.id, u.label, fmt.dec(u.area), u.mea) for u in unit_rows]
    lease_rows = (await conn.execute(text(
        "SELECT l.id, l.unit_id, l.tenant, l.persons, l.start_on, l.end_on FROM leases l JOIN units u ON u.id = l.unit_id "
        "WHERE u.house_id = :h AND l.start_on <= :end AND (l.end_on IS NULL OR l.end_on >= :start) "
        # Vorgänger ohne Vertragsdaten nehmen nur teil, wenn ein Beginn „spätestens ab“ eingetragen ist
        "AND (NOT l.start_unknown OR l.start_on < l.end_on)"),
        {"h": row.house_id, "start": row.period_start, "end": row.period_end})).all()
    steps: dict[int, list] = {}
    for item in await conn.execute(text(
            "SELECT lease_id, valid_from, persons FROM lease_occupancy WHERE lease_id = ANY(:ids) ORDER BY valid_from"),
            {"ids": [r.id for r in lease_rows]}):
        steps.setdefault(item.lease_id, []).append((item.valid_from, item.persons))
    leases = [LeaseIn(r.id, r.unit_id, r.tenant, r.persons, r.start_on, r.end_on, tuple(steps.get(r.id, ())))
              for r in lease_rows]
    only: dict[int, set] = {}
    for item in await conn.execute(text(
            "SELECT pu.position_id, pu.unit_id FROM nk_position_units pu JOIN nk_positions p ON p.id = pu.position_id "
            "WHERE p.statement_id = :s"), {"s": row.id}):
        only.setdefault(item.position_id, set()).add(item.unit_id)
    lease_values: dict[int, dict] = {}
    for item in await conn.execute(text(
            "SELECT v.position_id, v.lease_id, v.value FROM nk_lease_values v JOIN nk_positions p ON p.id = v.position_id "
            "WHERE p.statement_id = :s"), {"s": row.id}):
        lease_values.setdefault(item.position_id, {})[item.lease_id] = item.value
    value_rows = (await conn.execute(text(
        "SELECT v.position_id, v.unit_id, v.value FROM nk_values v JOIN nk_positions p ON p.id = v.position_id "
        "WHERE p.statement_id = :s"), {"s": row.id})).all()
    values: dict[int, dict] = {}
    for value in value_rows:
        values.setdefault(value.position_id, {})[value.unit_id] = value.value
    vacancy_values: dict[int, dict] = {}
    for item in await conn.execute(text(
            "SELECT v.position_id, v.unit_id, v.value FROM nk_vacancy_values v JOIN nk_positions p "
            "ON p.id = v.position_id WHERE p.statement_id = :s"), {"s": row.id}):
        vacancy_values.setdefault(item.position_id, {})[item.unit_id] = item.value
    deducts = await unit_deducts(conn, row.id)
    items = [PositionIn(p.id, p.name, p.dist_key, fmt.dec(p.amount), p.allocable, values.get(p.id, {}), p.unit,
                        frozenset(only[p.id]) if p.id in only else None, lease_values.get(p.id, {}),
                        vacancy_values.get(p.id, {}), meter_note(p, values.get(p.id, {}), deducts),
                        deduct_notes(p, deducts, values.get(p.id, {})))
             for p in await positions(conn, row.id, scope=access.ALL)]
    result = distribute(units, leases, items, row.period_start, row.period_end, mode=row.time_mode,
                        vacancy_persons=row.vacancy_persons, vacancy_by_unit=await vacancy(conn, row.id))
    lease_terms = await estate.terms(conn, [lease.id for lease in leases])
    paid = {}
    if row.advance_mode == "ist":
        paid_rows = await conn.execute(text(
            "SELECT b.lease_id, sum(coalesce(b.rent_nk, 0) + coalesce(b.rent_heat, 0)) AS total FROM bookings b "
            "WHERE b.category = 'miete' AND b.lease_id = ANY(:ids) AND b.rent_month BETWEEN :start AND :end GROUP BY 1"),
            {"ids": [lease.id for lease in leases], "start": fmt.month_start(row.period_start), "end": row.period_end})
        paid = {item.lease_id: fmt.dec(item.total) for item in paid_rows}
    for share in result.tenants:
        if row.advance_mode == "ist":
            share.advances = paid.get(share.lease_id, ZERO)
        else:
            share.advances = advances_due(lease_terms.get(share.lease_id, []), share.start, share.end)
    if row.advance_from:  # Neuberechnung der Vorauszahlung für alle, deren Vertrag dann noch läuft
        months = span(row.period_start, row.period_end, "monate")
        running = {lease.id for lease in leases if lease.end_on is None or lease.end_on >= row.advance_from}
        for share in result.tenants:
            if share.lease_id in running:
                share.advance_new = advance_proposal(share.costs, share.weight, result.weight, months,
                                                     fmt.dec(row.advance_pct))
    return result


# --- Übersicht je Haus und Jahr ----------------------------------------------------------------------------------------

# Der Tag, zu dem eine Buchung bei den Nebenkosten zählt: Vorauszahlungen im Monat der Miete, Betriebskosten mit
# Abrechnungsjahr in diesem Jahr (wie in booked), sonst am Datum der Buchung
COUNTS_ON = """CASE WHEN b.category = 'miete' THEN coalesce(b.rent_month, b.booked_on)
    WHEN b.cost_year IS NOT NULL AND b.cost_year <> extract(year FROM b.booked_on) THEN make_date(b.cost_year, 12, 31)
    ELSE b.booked_on END"""
OVERVIEW_YEARS = 3  # so viele Jahre stehen in der Tabelle der Kostenarten nebeneinander


@dataclass
class Balance:
    """Nebenkosten eines Hauses in einem Zeitraum. None: dazu gibt es nichts. Was gebucht ist, geht vor; für ein Jahr
    ohne Buchungen stehen die Beträge der Abrechnung da (from_statement)."""
    advances: Decimal | None = None  # Vorauszahlungen der Mieter
    costs: Decimal | None = None  # umlagefähige Kosten
    from_statement: bool = False  # die Kosten stammen (auch) aus einer Abrechnung
    statement: object = None  # die letzte Abrechnung des Zeitraums
    partial: bool = False  # Summe, in der einem Haus Kosten oder Vorauszahlungen fehlen

    @property
    def result(self) -> Decimal | None:
        """Positiv: Die Mieter haben mehr vorausgezahlt, als angefallen ist."""
        return None if self.partial or self.advances is None or self.costs is None else self.advances - self.costs

    def add(self, advances: Decimal | None, costs: Decimal | None) -> None:
        if advances is not None:
            self.advances = (self.advances or ZERO) + advances
        if costs is not None:
            self.costs = (self.costs or ZERO) + costs


def overall(balances: list[Balance]) -> Balance:
    """Summe über mehrere Häuser. Einen Saldo gibt es nur, wenn keinem Haus eine der beiden Seiten fehlt."""
    total = Balance()
    for balance in balances:
        total.add(balance.advances, balance.costs)
    total.partial = any((balance.advances is None) != (balance.costs is None) for balance in balances)
    return total


async def _booked_years(conn: AsyncConnection, *, scope: Scope, house_id: int | None, start: date, end: date) -> list:
    """Je Haus und Jahr, was zwischen start und end zählt; has_…, ob es in dem Jahr überhaupt etwas gibt."""
    params = {"start": start, "end": end, "h": house_id}
    return (await conn.execute(text(f"""
        SELECT d.house_id, extract(year FROM d.day)::int AS year,
               sum(d.advance) FILTER (WHERE d.category = 'miete' AND d.day BETWEEN :start AND :end) AS advances,
               -sum(d.amount) FILTER (WHERE d.category = 'betriebskosten' AND d.day BETWEEN :start AND :end) AS costs,
               bool_or(d.category = 'miete') AS has_advances, bool_or(d.category = 'betriebskosten') AS has_costs
        FROM (SELECT b.house_id, b.category, b.amount, coalesce(b.rent_nk, 0) + coalesce(b.rent_heat, 0) AS advance,
                     {COUNTS_ON} AS day
              FROM bookings b WHERE (b.category = 'betriebskosten' OR (b.category = 'miete'
                  AND coalesce(b.rent_nk, 0) + coalesce(b.rent_heat, 0) <> 0))
              AND (CAST(:h AS bigint) IS NULL OR b.house_id = :h) AND {scope.where("b.house_id", params)}) d
        GROUP BY 1, 2"""), params)).all()


async def _outcomes(conn: AsyncConnection, *, scope: Scope, house_id: int | None) -> list:
    """Die Abrechnungen mit Kosten, Vorauszahlungen und Ergebnis (Nachzahlungen und Guthaben der Mieter), älteste
    zuerst. Kosten und Vorauszahlungen fehlen (None), solange nichts eingetragen ist."""
    params: dict = {"h": house_id}
    return (await conn.execute(text(f"""
        SELECT s.id, s.house_id, s.period_start, s.period_end, s.status, s.step, s.manual,
               coalesce(nullif(p.total, 0), nullif(r.costs, 0)) AS costs, r.advances,
               coalesce(r.owed, 0) AS owed, coalesce(r.credit, 0) AS credit
        FROM nk_statements s
        LEFT JOIN LATERAL (SELECT sum(x.amount) AS total FROM nk_positions x
                           WHERE x.statement_id = s.id AND x.allocable) p ON true
        LEFT JOIN LATERAL (SELECT sum(x.costs) AS costs, sum(x.advances) AS advances,
                                  -sum(x.balance) FILTER (WHERE x.balance < 0) AS owed,
                                  sum(x.balance) FILTER (WHERE x.balance > 0) AS credit
                           FROM nk_results x WHERE x.statement_id = s.id) r ON true
        WHERE (CAST(:h AS bigint) IS NULL OR s.house_id = :h) AND {scope.where("s.house_id", params)}
        ORDER BY s.period_end, s.id"""), params)).all()


def _combine(booked_rows: list, outcomes: list, start: date, end: date, key) -> dict:
    """Buchungen und Abrechnungen zusammenführen; key(Haus, Jahr) bestimmt die Zeile."""
    rows: dict = {}
    for row in booked_rows:
        if row.advances is not None or row.costs is not None:
            rows.setdefault(key(row.house_id, row.year), Balance()).add(row.advances, row.costs)
    paid = {(row.house_id, row.year) for row in booked_rows if row.has_advances}
    spent = {(row.house_id, row.year) for row in booked_rows if row.has_costs}
    for item in outcomes:
        if not start <= item.period_end <= end:
            continue
        year = (item.house_id, item.period_end.year)
        balance = rows.setdefault(key(*year), Balance())
        costs = item.costs if year not in spent else None
        balance.add(item.advances if year not in paid else None, costs)
        balance.from_statement = balance.from_statement or costs is not None
        balance.statement = item
    return rows


async def by_house(conn: AsyncConnection, start: date, end: date, *, scope: Scope, money: Scope) -> dict[int, Balance]:
    """Nebenkosten je Haus im Zeitraum. scope: Häuser mit dem Modul Nebenkosten (Abrechnungen), money: mit dem Modul
    Buchungen (Gebuchtes)."""
    return _combine(await _booked_years(conn, scope=money, house_id=None, start=start, end=end),
                    await _outcomes(conn, scope=scope, house_id=None), start, end, lambda house, year: house)


async def by_year(conn: AsyncConnection, house_id: int, *, scope: Scope, money: Scope) -> list[tuple[int, Balance]]:
    """Nebenkosten eines Hauses je Jahr, das neueste zuerst; nur Jahre, zu denen es etwas gibt."""
    start, end = date.min, date.max
    rows = _combine(await _booked_years(conn, scope=money, house_id=house_id, start=start, end=end),
                    await _outcomes(conn, scope=scope, house_id=house_id), start, end, lambda house, year: year)
    return sorted(rows.items(), reverse=True)


async def by_cost_type(conn: AsyncConnection, house_id: int, *, scope: Scope,
                       money: Scope) -> tuple[list[int], list[tuple[str, list[Decimal | None]]]]:
    """Umlagefähige Kosten eines Hauses nach Kostenart für die letzten Jahre mit Kosten: (Jahre, [(Name, Beträge)]).
    Ein Jahr ohne gebuchte Betriebskosten kommt aus den Positionen seiner Abrechnung."""
    params: dict = {"h": house_id}
    found = [(row.year, row.sort, row.name, row.total) for row in await conn.execute(text(
        f"SELECT extract(year FROM {COUNTS_ON})::int AS year, coalesce(c.sort, 100000) AS sort, "
        "coalesce(c.name, 'Ohne Kostenart') AS name, -sum(b.amount) AS total FROM bookings b "
        "LEFT JOIN cost_types c ON c.id = b.cost_type_id WHERE b.house_id = :h AND b.category = 'betriebskosten' "
        f"AND {money.where('b.house_id', params)} GROUP BY 1, 2, 3"), params)]
    booked_years = {year for year, *_ in found}
    params = {"h": house_id}
    found += [(row.year, row.sort, row.name, row.total) for row in await conn.execute(text(
        "SELECT extract(year FROM s.period_end)::int AS year, min(coalesce(c.sort, p.sort)) AS sort, p.name, "
        "sum(p.amount) AS total FROM nk_positions p JOIN nk_statements s ON s.id = p.statement_id "
        "LEFT JOIN cost_types c ON c.id = p.cost_type_id WHERE s.house_id = :h AND p.allocable AND p.amount <> 0 "
        f"AND {scope.where('s.house_id', params)} GROUP BY 1, 3"), params) if row.year not in booked_years]
    years = sorted({year for year, *_ in found})[-OVERVIEW_YEARS:]
    names: dict[str, int] = {}
    amounts: dict[tuple[str, int], Decimal] = {}
    for year, sort, name, total in found:
        if year in years:
            names[name] = min(sort, names.get(name, sort))
            amounts[name, year] = amounts.get((name, year), ZERO) + total
    return years, [(name, [amounts.get((name, year)) for year in years])
                   for name in sorted(names, key=lambda name: (names[name], name))]


# --- Nacherfassen ------------------------------------------------------------------------------------------------

@dataclass
class ManualIn:
    """Ein festgehaltenes Ergebnis einer nacherfassten Abrechnung, wie es im Schreiben steht: für ein Mietverhältnis
    (lease_id) oder für einen Leerstand der Wohnung (lease_id None; mehrere Leerstände einer Wohnung in zeitlicher
    Folge). costs sind die Kosten vor Abzügen und Zuschlägen."""
    unit_id: int
    lease_id: int | None = None
    costs: Decimal = ZERO
    credits: Decimal = ZERO  # Abzüge und Gutschriften, mindern die Kosten
    surcharges: Decimal = ZERO  # Zuschläge nach den Kosten (Anteil an einer Reparatur)
    advances: Decimal = ZERO
    advance_new: Decimal | None = None  # neue Vorauszahlung je Monat laut Schreiben
    issued_on: date | None = None  # Datum dieses Schreibens
    document_id: int | None = None
    open: bool = False  # die Nachzahlung steht noch aus: offener Posten
    also_lease_id: int | None = None  # ein Ergebnis mit dem Vormieter derselben Wohnung


def manual_rows(result: Result, stored: list) -> list[dict]:
    """Zeilen der nacherfassten Abrechnung: je Mietverhältnis und je Leerstand des Zeitraums eine, mit dem
    festgehaltenen Ergebnis. key ist der Name der Felder: die Nummer des Vertrags oder „v<Wohnung>n<lfd.>“."""
    by_lease = {r.lease_id: r for r in stored if r.lease_id is not None}
    vacant: dict[int, list] = {}
    for r in stored:
        if r.lease_id is None:
            vacant.setdefault(r.unit_id, []).append(r)
    rows, count, last = [], {}, {}
    for share in result.shares:
        if share.lease_id is None:
            n = count.get(share.unit_id, 0)
            count[share.unit_id] = n + 1
            kept = vacant.get(share.unit_id, [])
            rows.append({"key": f"v{share.unit_id}n{n}", "share": share, "r": kept[n] if n < len(kept) else None,
                         "previous": None})
        else:
            rows.append({"key": str(share.lease_id), "share": share, "r": by_lease.get(share.lease_id),
                         "previous": last.get(share.unit_id)})
            last[share.unit_id] = share
    return rows


async def save_manual(conn: AsyncConnection, statement_id: int, entries: list[ManualIn], *,
                      issued_on: date | None = None) -> int:
    """Das Ergebnis einer früher verschickten Abrechnung festhalten, ohne sie neu zu rechnen: ersetzt die bisher
    festgehaltenen Ergebnisse, schließt die Abrechnung ab und führt die offenen Posten nach. Mieter und Tage kommen
    aus dem Zeitraum der Abrechnung; ein Mietverhältnis außerhalb davon zählt mit null Tagen. Ohne issued_on gilt
    das späteste Datum der Schreiben. Liefert die Zahl der offenen Nachzahlungen. ValueError, wenn die Abrechnung
    nicht nacherfasst ist oder ein Eintrag nicht zum Haus gehört."""
    from app import claims  # claims kennt die Abrechnung nicht, ledger schon: kein Kreis, aber spät gebunden

    row = await statement(conn, statement_id)
    if row is None or not row.manual:
        raise ValueError("Diese Abrechnung ist nicht nacherfasst.")
    result = await compute(conn, row)
    shares = {share.lease_id: share for share in result.tenants}
    vacant: dict[int, list[Share]] = {}
    for share in result.shares:
        if share.lease_id is None:
            vacant.setdefault(share.unit_id, []).append(share)
    units = {unit.id for unit in await conn.execute(text("SELECT id FROM units WHERE house_id = :h"),
                                                    {"h": row.house_id})}
    known = {lease.id: lease for lease in await conn.execute(text(
        "SELECT l.id, l.unit_id, l.tenant FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = :h"),
        {"h": row.house_id})}
    rows, seen = [], {}
    for entry in entries:
        if entry.unit_id not in units:
            raise ValueError("Die Wohnung gehört nicht zum Haus der Abrechnung.")
        credits, surcharges = fmt.cents(fmt.dec(entry.credits)), fmt.cents(fmt.dec(entry.surcharges))
        if credits < 0:  # ein Abzug mit Minus ist ein Zuschlag
            credits, surcharges = ZERO, surcharges - credits
        costs = fmt.cents(fmt.dec(entry.costs)) - credits + abs(surcharges)
        if entry.lease_id is None:
            n = seen.get(entry.unit_id, 0)
            seen[entry.unit_id] = n + 1
            share = vacant.get(entry.unit_id, [])[n] if n < len(vacant.get(entry.unit_id, [])) else None
            # Leerstand trägt der Eigentümer: keine Vorauszahlungen, kein Ergebnis
            rows.append({"u": entry.unit_id, "l": None, "t": "Leerstand", "days": share.days if share else 0,
                         "costs": costs, "credits": credits, "sur": abs(surcharges), "advances": ZERO,
                         "balance": ZERO, "new": None, "also": None, "open": False})
        else:
            lease = known.get(entry.lease_id)
            if lease is None or lease.unit_id != entry.unit_id:
                raise ValueError("Das Mietverhältnis gehört nicht zu dieser Wohnung.")
            share, previous = shares.get(entry.lease_id), None
            tenant, days = (share.tenant, share.days) if share else (lease.tenant, 0)
            if entry.also_lease_id is not None:
                previous = known.get(entry.also_lease_id)
                if previous is None or previous.unit_id != entry.unit_id or previous.id == entry.lease_id:
                    raise ValueError("Ein Ergebnis für zwei Verträge geht nur in derselben Wohnung.")
                earlier = shares.get(previous.id)
                tenant, days = f"{previous.tenant} / {tenant}", days + (earlier.days if earlier else 0)
            advances = fmt.cents(fmt.dec(entry.advances))
            rows.append({"u": entry.unit_id, "l": entry.lease_id, "t": tenant, "days": days, "costs": costs,
                         "credits": credits, "sur": abs(surcharges), "advances": advances,
                         "balance": advances - costs, "new": entry.advance_new,
                         "also": previous.id if previous else None,
                         "open": bool(entry.open) and advances - costs < 0})
        rows[-1].update({"s": statement_id, "on": entry.issued_on, "d": entry.document_id})
    merged = {item["also"] for item in rows if item["also"] is not None}
    rows = [item for item in rows if item["l"] is None or item["l"] not in merged]
    if len({item["l"] for item in rows if item["l"] is not None}) != sum(1 for item in rows if item["l"] is not None):
        raise ValueError("Ein Mietverhältnis steht doppelt in der Abrechnung.")
    await conn.execute(text("DELETE FROM nk_results WHERE statement_id = :s"), {"s": statement_id})
    if rows:
        await conn.execute(text(
            "INSERT INTO nk_results (statement_id, unit_id, lease_id, tenant, days, costs, credits, surcharges, "
            "advances, balance, advance_new, issued_on, also_lease_id, open, document_id) VALUES (:s, :u, :l, :t, "
            ":days, :costs, :credits, :sur, :advances, :balance, :new, :on, :also, :open, "
            "(SELECT id FROM documents WHERE id = :d AND house_id = (SELECT house_id FROM nk_statements WHERE id = :s)))"),
            rows)
    issued = issued_on or max((item["on"] for item in rows if item["on"]), default=None)
    await conn.execute(text(
        "UPDATE nk_statements SET status = 'abgeschlossen', step = 4, issued_on = :issued, "
        "finalized_at = coalesce(finalized_at, now()) WHERE id = :id"), {"issued": issued, "id": statement_id})
    return await claims.sync_statement(conn, statement_id)


def advance_now(terms: list, when: date) -> Decimal:
    """Vereinbarte Vorauszahlung je Monat (Nebenkosten und Heizung) am Stichtag."""
    valid = [term for term in terms if term.valid_from <= when] or terms[:1]
    return fmt.dec(valid[-1].nk) + fmt.dec(valid[-1].heat) if valid else ZERO
