"""Mieter-Bereich: was ein Mieter von seinem Mietverhältnis sieht und selbst einträgt, und was die Verwaltung dazu
beiträgt (Zugänge, Antworten, Mitteilungen).

Ein Zugang ist ein Konto der Rolle Mieter (app/auth/service.py), das zu einem oder mehreren Mietverhältnissen gehört
(user_leases). Jede Funktion für den Mieter bekommt das Mietverhältnis (Zeile aus `leases`) und bindet ihr SQL daran;
Nummern aus dem Pfad prüft `check_paths` vorab (PATHS). Der Mieter sieht:

- Wohnung, Miete und Mietentwicklung, offene Posten – ohne Notizen und Vermerke der Verwaltung;
- abgeschlossene Nebenkostenabrechnungen mit seinen Anteilen, wie sie im Schreiben stehen – nie die Belege dahinter
  und nichts von anderen Mietern;
- die Zähler seiner Wohnung mit den Ablesungen seiner Mietzeit, und er meldet selbst Stände (by_tenant);
- eigene Zähler (tenant_meters, etwa der Stromzähler beim Versorger): Sie gehören ihm, die Verwaltung sieht sie nicht;
- Nachrichten (tenant_threads, tenant_messages) und Mitteilungen der Verwaltung (notices).

Die Seite der Verwaltung gehört zum Modul Objekt und filtert wie überall nach den Häusern des Benutzers (scope).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app import access, claims, fmt, meters, nk
from app.access import Denied, Scope
from app.auth.service import TENANT, create_user, delete_user_sessions, password_problem, set_password
from app.estate import Invalid

# Thema einer Nachricht -> Beschriftung
TOPICS = {"allgemein": "Allgemeines", "schaden": "Schaden oder Mangel", "abrechnung": "Nebenkostenabrechnung",
          "vertrag": "Vertrag und Miete", "zaehler": "Zähler"}
SUBJECT_MAX = 120
BODY_MAX = 4000
NOTE_MAX = 200
BACK_DAYS = 31  # so weit zurück darf ein Mieter eine Ablesung datieren
UNDO_DAYS = 7  # so lange nimmt er eine eigene Meldung wieder zurück
EDGE_DAYS = meters.TOLERANCE_DAYS  # Ablesungen kurz vor dem Einzug und kurz nach dem Auszug gehören zur Mietzeit
HOURLY = 30  # Nachrichten eines Mietverhältnisses je Stunde
OWN_METERS = 20  # eigene Zähler je Mietverhältnis
ZERO = Decimal(0)

_LEASE = """
    SELECT l.id, l.unit_id, l.tenant, l.email, l.phone, l.persons, l.start_on, l.end_on, l.start_unknown, l.deposit,
           l.deposit_kind, l.notice_months, l.rent_type, l.pay_day, l.terminated_on, u.house_id, u.label AS unit_label,
           u.position, u.area, u.rooms, u.kind AS unit_kind, h.name AS house_name, h.street, h.zip, h.city
    FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id"""
# Zähler der Wohnung, die in der Mietzeit eingebaut waren. Nach einem Wechsel ohne Datum gilt wie bei der Verwaltung
# (meters.listing): Der alte läuft bis zum Einbau des neuen, sonst bis zu seiner letzten Ablesung; danach der neue.
_LAST_READ = meters._LAST_READ  # noqa: SLF001
_METER = ("m.unit_id = :unit AND (m.removed_on IS NULL OR m.removed_on >= :start) "
          "AND (CAST(:end AS date) IS NULL OR m.installed_on IS NULL OR m.installed_on <= :end) "
          "AND NOT (m.removed_on IS NULL AND EXISTS (SELECT 1 FROM meters s WHERE s.replaces_id = m.id AND "
          f"coalesce(s.installed_on, {_LAST_READ.format('m.id')}, DATE '0001-01-01') < :start)) "
          "AND NOT (m.installed_on IS NULL AND CAST(:end AS date) IS NOT NULL AND EXISTS (SELECT 1 FROM meters p "
          f"WHERE p.id = m.replaces_id AND (p.removed_on > :end OR (p.removed_on IS NULL AND "
          f"{_LAST_READ.format('p.id')} >= :end))))")
# Ablesungen der Mietzeit: ab der letzten kurz vor dem Einzug (Übergabe), bis zur ersten kurz nach dem Auszug
_READ = ("r.read_on >= coalesce((SELECT max(x.read_on) FROM meter_readings x WHERE x.meter_id = r.meter_id "
         "AND x.read_on BETWEEN CAST(:start AS date) - :edge AND :start), :start) "
         "AND (CAST(:end AS date) IS NULL OR r.read_on <= coalesce((SELECT min(x.read_on) FROM meter_readings x "
         "WHERE x.meter_id = r.meter_id AND x.read_on BETWEEN :end AND CAST(:end AS date) + :edge), :end))")
# Nummern im Pfad des Mieter-Bereichs: Name -> Abfrage, die nur beim eigenen Mietverhältnis eine Zeile liefert.
# None: Die Funktion bindet die Nummer selbst an den Eintrag aus dem Pfad. Ein Name, der hier fehlt, gibt 404.
PATHS = {
    "result_id": ("SELECT 1 FROM nk_results r JOIN nk_statements s ON s.id = r.statement_id "
                  "WHERE r.id = :id AND r.lease_id = :lease AND s.status = 'abgeschlossen'"),
    "meter_id": f"SELECT 1 FROM meters m WHERE m.id = :id AND {_METER}",
    "own_id": "SELECT 1 FROM tenant_meters WHERE id = :id AND lease_id = :lease",
    "thread_id": "SELECT 1 FROM tenant_threads WHERE id = :id AND lease_id = :lease",
    "reading_id": None,
}


def _span(lease) -> dict:
    return {"lease": lease.id, "unit": lease.unit_id, "start": lease.start_on, "end": lease.end_on, "edge": EDGE_DAYS}


def running(lease, today: date) -> bool:
    return lease.start_on <= today and (lease.end_on is None or lease.end_on >= today)


# --- Mietverhältnis des Kontos ---------------------------------------------------------------------------------------

async def leases(conn: AsyncConnection, user_id: int) -> list:
    """Die Mietverhältnisse eines Zugangs: laufende zuerst, dann die jüngsten."""
    return (await conn.execute(text(
        f"{_LEASE} JOIN user_leases x ON x.lease_id = l.id WHERE x.user_id = :u "
        "ORDER BY (l.end_on IS NOT NULL AND l.end_on < current_date), l.start_on DESC, l.id DESC"),
        {"u": user_id})).all()


async def check_paths(conn: AsyncConnection, lease, path_params: dict) -> None:
    """Jede Nummer im Pfad gehört zum Mietverhältnis, sonst 404 – wie bei einer, die es nicht gibt."""
    for name, value in path_params.items():
        if name not in PATHS or not (str(value).isascii() and str(value).isdigit()):
            raise Denied
        query = PATHS[name]
        if query is not None and (await conn.execute(text(query), {**_span(lease), "id": int(value)})).first() is None:
            raise Denied


async def terms(conn: AsyncConnection, lease_id: int) -> list:
    """Die Miete im Verlauf, der älteste Stand zuerst; ohne Anlass und Schreiben."""
    return (await conn.execute(text(
        "SELECT valid_from, cold + extra AS cold, extra, extra_label, nk, heat, cold + extra + nk + heat AS total "
        "FROM lease_terms WHERE lease_id = :l ORDER BY valid_from, id"), {"l": lease_id})).all()


def rent_at(rows: list, when: date):
    """Der Mietstand, der am Stichtag gilt (vor dem ersten: der erste)."""
    valid = [row for row in rows if row.valid_from <= when] or rows[:1]
    return valid[-1] if valid else None


async def open_claims(conn: AsyncConnection, lease_id: int) -> list:
    """Offene Posten des Mietverhältnisses: Art, Betrag, Rest und Fälligkeit – ohne Vermerke der Verwaltung."""
    return [{"kind": claims.KINDS.get(row.kind, "Forderung"), "amount": row.amount, "rest": row.amount - row.paid,
             "due_on": row.due_on, "period": row.period_end}
            for row in await conn.execute(text(
                "SELECT c.kind, c.amount, c.paid, c.due_on, s.period_end FROM claims c "
                "LEFT JOIN nk_statements s ON s.id = c.statement_id WHERE c.lease_id = :l AND c.closed_on IS NULL "
                "AND NOT c.written_off AND c.amount > c.paid ORDER BY c.due_on NULLS LAST, c.id"), {"l": lease_id})]


# --- Nebenkostenabrechnungen ------------------------------------------------------------------------------------------

async def statements(conn: AsyncConnection, lease_id: int) -> list:
    """Die abgeschlossenen Abrechnungen des Mietverhältnisses, die jüngste zuerst."""
    return (await conn.execute(text(
        "SELECT r.id, r.days, r.costs, r.credits, r.surcharges, r.advances, r.balance, r.advance_new, "
        "coalesce(r.issued_on, s.issued_on, CAST(s.finalized_at AS date)) AS issued_on, s.period_start, s.period_end "
        "FROM nk_results r JOIN nk_statements s ON s.id = r.statement_id "
        "WHERE r.lease_id = :l AND s.status = 'abgeschlossen' ORDER BY s.period_end DESC, r.id DESC"),
        {"l": lease_id})).all()


async def statement(conn: AsyncConnection, lease, result_id: int) -> dict | None:
    """Eine Abrechnung, wie sie im Schreiben steht: das festgehaltene Ergebnis und, wenn die Abrechnung hier gerechnet
    wurde und noch dazu passt, die Anteile je Kostenart (share). Belege kommen nicht mit."""
    row = (await conn.execute(text(
        "SELECT r.id, r.statement_id, r.days, r.costs, r.credits, r.surcharges, r.advances, r.balance, r.advance_new, "
        "coalesce(r.issued_on, s.issued_on, CAST(s.finalized_at AS date)) AS issued_on "
        "FROM nk_results r JOIN nk_statements s ON s.id = r.statement_id "
        "WHERE r.id = :id AND r.lease_id = :l AND s.status = 'abgeschlossen'"),
        {"id": result_id, "l": lease.id})).one_or_none()
    if row is None:
        return None
    head = await nk.statement(conn, row.statement_id)
    share = result = None
    if not head.manual:
        result = await nk.compute(conn, head)
        share = next((item for item in result.tenants if item.lease_id == lease.id), None)
        # seit dem Abschluss geändert (Mietstand, Werte): Dann gilt allein, was festgehalten ist
        if share is not None and (abs(share.costs - row.costs) >= Decimal("0.01")
                                  or abs(share.advances - row.advances) >= Decimal("0.01")):
            share = None
    lines = [line for line in share.lines if line.shown] if share else []
    return {"row": row, "head": head, "share": share, "result": result,
            "costs": [line for line in lines if not line.credit], "credits": [line for line in lines if line.credit],
            "notes": list(dict.fromkeys(line.note for line in lines if line.note)),
            "gross": row.costs + row.credits - row.surcharges,
            "partial": share is not None and share.days < result.days}


# --- Zähler der Wohnung -----------------------------------------------------------------------------------------------

@dataclass
class Reading:
    id: int
    read_on: date
    value: Decimal
    used: Decimal | None = None  # seit der vorigen Ablesung
    days: int | None = None
    note: str = ""
    by_tenant: bool = False
    mine: bool = False  # vom angemeldeten Mieter gemeldet und noch zurückzunehmen

    @property
    def per_day(self) -> Decimal | None:
        return self.used / self.days if self.used is not None and self.days and self.used >= 0 else None


@dataclass
class Meter:
    """Ein Zähler, wie ihn der Mieter sieht: der Wohnung (von der Verwaltung geführt) oder sein eigener (own)."""

    id: int
    own: bool
    kind: str
    label: str
    number: str
    unit: str
    removed_on: date | None = None
    rows: list[Reading] = field(default_factory=list)  # die neueste Ablesung zuerst
    open: bool = True  # nimmt Ablesungen an
    replaced: bool = False  # gewechselt: Ein Nachfolger nennt diesen Zähler als Vorgänger
    # Zählerwechsel ohne Datum in der Mietzeit: Ausbaustand dieses Zählers, Einbaustand dieses (neuen) Zählers
    final: Decimal | None = None
    initial: Decimal | None = None

    @property
    def gone(self) -> bool:
        """Ausgebaut oder durch einen neuen Zähler ersetzt: Er nimmt keine Stände mehr an."""
        return self.removed_on is not None or self.replaced

    @property
    def href(self) -> str:
        return f"/mein/zaehler/eigene/{self.id}" if self.own else f"/mein/zaehler/{self.id}"

    @property
    def title(self) -> str:
        kind = meters.KINDS[self.kind][0]
        label = self.label.strip()
        return label if kind.lower() in label.lower() else f"{kind} {label}".strip()

    @property
    def last(self) -> Reading | None:
        return self.rows[0] if self.rows else None

    @property
    def used(self) -> Decimal | None:
        """Verbrauch über alle Ablesungen der Mietzeit, dazu nach einem Wechsel ohne Datum das Stück bis zum
        Ausbaustand und ab dem Einbaustand; None ohne zwei Stände."""
        steps = [row.used for row in self.rows if row.used is not None and row.used >= 0]
        if self.rows and self.final is not None and self.final >= self.rows[0].value:
            steps.append(self.final - self.rows[0].value)
        if self.rows and self.initial is not None and self.rows[-1].value >= self.initial:
            steps.append(self.rows[-1].value - self.initial)
        return sum(steps, ZERO) if steps else None

    @property
    def per_year(self) -> Decimal | None:
        """Verbrauch je Jahr, hochgerechnet aus allen Ablesungen; None, wenn sie weniger als 30 Tage umfassen."""
        days = sum(row.days for row in self.rows if row.per_day is not None)
        return self.used / days * Decimal("365.25") if days >= 30 else None

    @property
    def peak(self) -> Decimal:
        return max((row.per_day for row in self.rows if row.per_day is not None), default=ZERO)


_SWAP_NOTES = (meters.NOTE_OUT, meters.NOTE_IN)  # diese Notizen der Verwaltung sieht auch der Mieter


def _readings(rows) -> list[Reading]:
    return [Reading(row.id, row.read_on, row.value, row.used, row.days,
                    row.note if getattr(row, "by_tenant", True) or row.note in _SWAP_NOTES else "",
                    getattr(row, "by_tenant", True), bool(getattr(row, "mine", True))) for row in rows]


async def unit_meters(conn: AsyncConnection, lease, user_id: int, today: date, meter_id: int | None = None) -> list[Meter]:
    """Die Zähler der Wohnung mit den Ablesungen der Mietzeit. Notizen stehen nur an Meldungen von Mietern und an
    den Ständen eines Zählerwechsels. Nach einem Wechsel stehen beide Zähler da: der alte ohne Meldung (gone), der
    neue mit seiner eigenen Reihe. meter_id: nur dieser Zähler."""
    params = {**_span(lease), "kinds": list(meters.KINDS)}
    found = (await conn.execute(text(
        "SELECT m.id, m.kind, m.label, m.number, m.unit, m.removed_on, m.replaces_id, m.swap_initial, "
        "(SELECT s.id FROM meters s WHERE s.replaces_id = m.id) AS replaced_by, "
        f"(SELECT s.swap_final FROM meters s WHERE s.replaces_id = m.id) AS swap_final FROM meters m WHERE {_METER} "
        "ORDER BY (m.removed_on IS NOT NULL OR EXISTS (SELECT 1 FROM meters s WHERE s.replaces_id = m.id)), "
        "array_position(CAST(:kinds AS text[]), m.kind), m.sort, m.label, m.id"), params)).all()
    shown = {meter.id for meter in found}  # ein Wechsel zählt nur, wenn beide Zähler in die Mietzeit fallen
    rows: dict[int, list] = {meter.id: [] for meter in found}
    if found:
        for row in await conn.execute(text(f"""
                SELECT r.id, r.meter_id, r.read_on, r.value, r.note, r.by_tenant,
                       r.by_tenant AND r.created_by = :user AND r.created_at > now() - make_interval(days => :undo) AS mine,
                       r.value - lag(r.value) OVER w AS used, r.read_on - lag(r.read_on) OVER w AS days
                FROM meter_readings r WHERE r.meter_id = ANY(:ids) AND {_READ}
                WINDOW w AS (PARTITION BY r.meter_id ORDER BY r.read_on, r.id) ORDER BY r.read_on DESC, r.id DESC"""),
                {**params, "ids": list(rows), "user": user_id, "undo": UNDO_DAYS}):
            rows[row.meter_id].append(row)
    return [Meter(meter.id, False, meter.kind, meter.label, meter.number, meter.unit, meter.removed_on,
                  _readings(rows[meter.id]), replaced=meter.replaced_by is not None,
                  open=meter.removed_on is None and meter.replaced_by is None and running(lease, today),
                  final=meter.swap_final if meter.replaced_by in shown else None,
                  initial=meter.swap_initial if meter.replaces_id in shown else None)
            for meter in found if meter_id is None or meter.id == meter_id]


async def add_reading(conn: AsyncConnection, lease, meter_id: int, read_on: date | None, value: Decimal | None,
                      note: str, user_id: int, today: date) -> None:
    """Ein Mieter meldet einen Stand: nur im laufenden Mietverhältnis, höchstens BACK_DAYS zurück, nicht in der
    Zukunft, und der Stand muss in die Reihe passen (ohne die Ausnahme, die eine Notiz der Verwaltung erlaubt).
    Eine Ablesung der Verwaltung vom selben Tag bleibt, wie sie ist."""
    if not running(lease, today):
        raise Invalid("Das Mietverhältnis läuft nicht mehr: Zählerstände lassen sich nicht mehr melden.")
    meter = await meters.get(conn, meter_id)
    if meter is None or meter.unit_id != lease.unit_id:
        raise Denied
    if meter.removed_on is not None or meter.replaced_by is not None:
        raise Invalid("Dieser Zähler ist ausgebaut. Bitte melden Sie den Stand am neuen Zähler.")
    if read_on is None:
        raise Invalid("Bitte das Datum der Ablesung angeben.")
    if read_on > today:
        raise Invalid("Das Datum liegt in der Zukunft.")
    if read_on < max(lease.start_on, today - timedelta(days=BACK_DAYS)):
        raise Invalid(f"Das Datum liegt zu weit zurück (höchstens {BACK_DAYS} Tage, nicht vor dem Mietbeginn).")
    taken = (await conn.execute(text(
        "SELECT by_tenant AND created_by = :u AS mine FROM meter_readings WHERE meter_id = :m AND read_on = :d"),
        {"m": meter_id, "d": read_on, "u": user_id})).one_or_none()
    if taken is not None and not taken.mine:
        raise Invalid(f"Für den {fmt.day(read_on)} ist schon ein Stand erfasst.")
    try:
        value = await meters._checked(conn, meter, read_on, value, "")  # noqa: SLF001 - dieselbe Prüfung wie beim Zähler
    except Invalid as exc:  # der Hinweis auf die Notiz am Zähler gilt der Verwaltung
        message = str(exc).split(" Ein kleinerer Stand")[0]
        # ein kleinerer Stand ist oft ein neuer Zähler, den die Verwaltung noch nicht eingetragen hat
        raise Invalid(message + (" Wurde der Zähler gewechselt, schreiben Sie bitte der Verwaltung."
                                 if "kleiner als der vorige" in message else " Bitte prüfen Sie die Eingabe.")) from None
    await conn.execute(text(
        "INSERT INTO meter_readings (meter_id, read_on, value, note, created_by, by_tenant) "
        "VALUES (:m, :d, :value, :note, :u, true) ON CONFLICT (meter_id, read_on) DO UPDATE SET "
        "value = excluded.value, note = excluded.note, created_at = now() "
        "WHERE meter_readings.by_tenant AND meter_readings.created_by = :u"),
        {"m": meter_id, "d": read_on, "value": value, "note": note.strip()[:NOTE_MAX], "u": user_id})


async def delete_reading(conn: AsyncConnection, meter_id: int, reading_id: int, user_id: int) -> bool:
    """Die eigene Meldung zurücknehmen, solange sie frisch ist. Ablesungen der Verwaltung bleiben."""
    return bool((await conn.execute(text(
        "DELETE FROM meter_readings WHERE id = :id AND meter_id = :m AND by_tenant AND created_by = :u "
        "AND created_at > now() - make_interval(days => :undo)"),
        {"id": reading_id, "m": meter_id, "u": user_id, "undo": UNDO_DAYS})).rowcount)


# --- eigene Zähler des Mieters -----------------------------------------------------------------------------------------

async def own_meters(conn: AsyncConnection, lease_id: int, own_id: int | None = None) -> list[Meter]:
    params = {"l": lease_id, "id": own_id, "kinds": list(meters.KINDS)}
    found = (await conn.execute(text(
        "SELECT id, kind, label, number, unit FROM tenant_meters WHERE lease_id = :l "
        "AND (CAST(:id AS bigint) IS NULL OR id = :id) "
        "ORDER BY array_position(CAST(:kinds AS text[]), kind), label, id"), params)).all()
    rows: dict[int, list] = {meter.id: [] for meter in found}
    if found:
        for row in await conn.execute(text(
                "SELECT r.id, r.meter_id, r.read_on, r.value, r.note, r.value - lag(r.value) OVER w AS used, "
                "r.read_on - lag(r.read_on) OVER w AS days FROM tenant_meter_readings r WHERE r.meter_id = ANY(:ids) "
                "WINDOW w AS (PARTITION BY r.meter_id ORDER BY r.read_on, r.id) ORDER BY r.read_on DESC, r.id DESC"),
                {"ids": list(rows)}):
            rows[row.meter_id].append(row)
    return [Meter(meter.id, True, meter.kind, meter.label, meter.number, meter.unit, None, _readings(rows[meter.id]))
            for meter in found]


async def save_own_meter(conn: AsyncConnection, lease_id: int, own_id: int | None, *, kind: str, label: str,
                         number: str, unit: str) -> int:
    if kind not in meters.KINDS:
        raise Invalid("Bitte eine Art wählen.")
    values = {"l": lease_id, "kind": kind, "label": label.strip()[:80], "number": number.strip()[:60],
              "unit": unit.strip()[:12] or meters.KINDS[kind][1], "id": own_id}
    if own_id is not None:
        changed = (await conn.execute(text(
            "UPDATE tenant_meters SET kind = :kind, label = :label, number = :number, unit = :unit "
            "WHERE id = :id AND lease_id = :l RETURNING id"), values)).scalar_one_or_none()
        if changed is None:
            raise Denied
        return changed
    count = (await conn.execute(text("SELECT count(*) FROM tenant_meters WHERE lease_id = :l"), values)).scalar_one()
    if count >= OWN_METERS:
        raise Invalid(f"Mehr als {OWN_METERS} eigene Zähler lassen sich nicht anlegen.")
    return (await conn.execute(text(
        "INSERT INTO tenant_meters (lease_id, kind, label, number, unit) VALUES (:l, :kind, :label, :number, :unit) "
        "RETURNING id"), values)).scalar_one()


async def delete_own_meter(conn: AsyncConnection, lease_id: int, own_id: int) -> None:
    await conn.execute(text("DELETE FROM tenant_meters WHERE id = :id AND lease_id = :l"), {"id": own_id, "l": lease_id})


async def add_own_reading(conn: AsyncConnection, lease_id: int, own_id: int, read_on: date | None,
                          value: Decimal | None, note: str, today: date) -> None:
    """Stand eines eigenen Zählers: je Tag einer, derselbe Tag überschreibt."""
    if read_on is None:
        raise Invalid("Bitte das Datum der Ablesung angeben.")
    if read_on > today or read_on.year < 1950:
        raise Invalid("Das Datum ist nicht plausibel.")
    value = meters._value(value)  # noqa: SLF001 - dieselbe Prüfung wie beim Zähler der Verwaltung
    saved = await conn.execute(text(
        "INSERT INTO tenant_meter_readings (meter_id, read_on, value, note) "
        "SELECT m.id, :d, :value, :note FROM tenant_meters m WHERE m.id = :id AND m.lease_id = :l "
        "ON CONFLICT (meter_id, read_on) DO UPDATE SET value = excluded.value, note = excluded.note"),
        {"id": own_id, "l": lease_id, "d": read_on, "value": value, "note": note.strip()[:NOTE_MAX]})
    if not saved.rowcount:
        raise Denied


async def delete_own_reading(conn: AsyncConnection, lease_id: int, own_id: int, reading_id: int) -> None:
    await conn.execute(text(
        "DELETE FROM tenant_meter_readings r USING tenant_meters m WHERE r.id = :id AND r.meter_id = m.id "
        "AND m.id = :own AND m.lease_id = :l"), {"id": reading_id, "own": own_id, "l": lease_id})


# --- Nachrichten ---------------------------------------------------------------------------------------------------------

# neu für die Verwaltung: eine Nachricht des Mieters nach dem letzten Öffnen; für den Mieter umgekehrt
_NEW = ("EXISTS (SELECT 1 FROM tenant_messages n WHERE n.thread_id = t.id AND n.from_tenant = {tenant} "
        "AND n.created_at > coalesce(t.{seen}, '-infinity'))")
NEW_FOR_STAFF = _NEW.format(tenant="true", seen="staff_seen_at")
NEW_FOR_TENANT = _NEW.format(tenant="false", seen="tenant_seen_at")
_THREAD = ("t.id, t.lease_id, t.subject, t.topic, t.closed_at, t.created_at, t.updated_at, "
           "(SELECT count(*) FROM tenant_messages n WHERE n.thread_id = t.id) AS messages, "
           "(SELECT left(n.body, 160) FROM tenant_messages n WHERE n.thread_id = t.id ORDER BY n.created_at DESC, "
           "n.id DESC LIMIT 1) AS preview, "
           "(SELECT n.from_tenant FROM tenant_messages n WHERE n.thread_id = t.id ORDER BY n.created_at DESC, "
           "n.id DESC LIMIT 1) AS last_from_tenant")


def _text(raw: str, limit: int, what: str) -> str:
    value = "\n".join(line.rstrip() for line in (raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()
    if not value:
        raise Invalid(f"Bitte {what} angeben.")
    if len(value) > limit:
        raise Invalid(f"Der Text ist zu lang (höchstens {fmt.number(limit)} Zeichen).")
    return value


async def threads(conn: AsyncConnection, lease_id: int, limit: int = 200) -> list:
    """Die Nachrichten eines Mietverhältnisses aus Sicht des Mieters, die zuletzt bewegte zuerst."""
    return (await conn.execute(text(
        f"SELECT {_THREAD}, {NEW_FOR_TENANT} AS unread FROM tenant_threads t WHERE t.lease_id = :l "
        "ORDER BY t.updated_at DESC, t.id DESC LIMIT :n"), {"l": lease_id, "n": limit})).all()


async def thread(conn: AsyncConnection, thread_id: int):
    """Ein Anliegen mit Mieter, Wohnung und Haus. Die Nummer hat der Aufrufer geprüft (need, check_paths)."""
    return (await conn.execute(text(
        f"SELECT {_THREAD}, l.tenant, l.unit_id, u.house_id, u.label AS unit_label, h.name AS house_name "
        "FROM tenant_threads t JOIN leases l ON l.id = t.lease_id JOIN units u ON u.id = l.unit_id "
        "JOIN houses h ON h.id = u.house_id WHERE t.id = :id"), {"id": thread_id})).one_or_none()


async def messages(conn: AsyncConnection, thread_id: int) -> list:
    return (await conn.execute(text(
        "SELECT id, from_tenant, author, body, created_at FROM tenant_messages WHERE thread_id = :t "
        "ORDER BY created_at, id"), {"t": thread_id})).all()


async def _post(conn: AsyncConnection, thread_id: int, body: str, user, from_tenant: bool) -> None:
    await conn.execute(text(
        "INSERT INTO tenant_messages (thread_id, from_tenant, user_id, author, body) VALUES (:t, :f, :u, :a, :b)"),
        {"t": thread_id, "f": from_tenant, "u": user.id if user else None,
         "a": user.display_name[:120] if user else "", "b": body})
    # wer schreibt, hat gelesen; eine Antwort öffnet ein erledigtes Anliegen wieder
    seen = "tenant_seen_at" if from_tenant else "staff_seen_at"
    await conn.execute(text(
        f"UPDATE tenant_threads SET updated_at = now(), closed_at = NULL, {seen} = now() WHERE id = :t"),
        {"t": thread_id})


async def _not_flooding(conn: AsyncConnection, lease_id: int) -> None:
    recent = (await conn.execute(text(
        "SELECT count(*) FROM tenant_messages n JOIN tenant_threads t ON t.id = n.thread_id WHERE t.lease_id = :l "
        "AND n.from_tenant AND n.created_at > now() - interval '1 hour'"), {"l": lease_id})).scalar_one()
    if recent >= HOURLY:
        raise Invalid("Das waren viele Nachrichten in kurzer Zeit. Bitte versuchen Sie es später noch einmal.")


async def start_thread(conn: AsyncConnection, lease_id: int, *, subject: str, topic: str, body: str, user,
                       from_tenant: bool) -> int:
    """Ein neues Anliegen mit seiner ersten Nachricht: vom Mieter oder von der Verwaltung an den Mieter."""
    subject = " ".join((subject or "").split())
    if not subject:
        raise Invalid("Bitte einen Betreff angeben.")
    if len(subject) > SUBJECT_MAX:
        raise Invalid(f"Der Betreff ist zu lang (höchstens {SUBJECT_MAX} Zeichen).")
    body = _text(body, BODY_MAX, "eine Nachricht")
    if from_tenant:
        await _not_flooding(conn, lease_id)
    thread_id = (await conn.execute(text(
        "INSERT INTO tenant_threads (lease_id, subject, topic) VALUES (:l, :s, :t) RETURNING id"),
        {"l": lease_id, "s": subject, "t": topic if topic in TOPICS else "allgemein"})).scalar_one()
    await _post(conn, thread_id, body, user, from_tenant)
    return thread_id


async def reply(conn: AsyncConnection, thread_id: int, body: str, user, from_tenant: bool) -> None:
    body = _text(body, BODY_MAX, "eine Nachricht")
    if from_tenant:
        lease_id = (await conn.execute(text("SELECT lease_id FROM tenant_threads WHERE id = :t"),
                                       {"t": thread_id})).scalar_one()
        await _not_flooding(conn, lease_id)
    await _post(conn, thread_id, body, user, from_tenant)


async def seen(conn: AsyncConnection, thread_id: int, by_tenant: bool) -> None:
    column = "tenant_seen_at" if by_tenant else "staff_seen_at"
    await conn.execute(text(f"UPDATE tenant_threads SET {column} = now() WHERE id = :t"), {"t": thread_id})


async def set_closed(conn: AsyncConnection, thread_id: int, closed: bool) -> None:
    await conn.execute(text(
        "UPDATE tenant_threads SET closed_at = CASE WHEN :c THEN coalesce(closed_at, now()) END, staff_seen_at = now() "
        "WHERE id = :t"), {"t": thread_id, "c": closed})


async def inbox(conn: AsyncConnection, *, scope: Scope, house_id: int | None = None, closed: bool = False,
                limit: int = 300) -> list:
    """Die Anliegen der Mieter für die Verwaltung: neue zuerst, dann die zuletzt bewegten."""
    params: dict = {"h": house_id, "closed": closed, "n": limit}
    return (await conn.execute(text(
        f"SELECT {_THREAD}, {NEW_FOR_STAFF} AS unread, l.tenant, l.unit_id, u.house_id, u.label AS unit_label, "
        "h.name AS house_name FROM tenant_threads t JOIN leases l ON l.id = t.lease_id "
        "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
        f"WHERE {scope.where('u.house_id', params)} AND (CAST(:h AS bigint) IS NULL OR u.house_id = :h) "
        "AND (t.closed_at IS NOT NULL) = :closed ORDER BY unread DESC, t.updated_at DESC, t.id DESC LIMIT :n"),
        params)).all()


async def staff_counts(conn: AsyncConnection, *, scope: Scope):
    """Für die Reiter der Verwaltung: offene und erledigte Anliegen, davon neue."""
    params: dict = {}
    return (await conn.execute(text(
        f"SELECT count(*) FILTER (WHERE t.closed_at IS NULL) AS open, count(*) FILTER (WHERE t.closed_at IS NOT NULL) "
        f"AS closed, count(*) FILTER (WHERE {NEW_FOR_STAFF}) AS unread FROM tenant_threads t "
        "JOIN leases l ON l.id = t.lease_id JOIN units u ON u.id = l.unit_id "
        f"WHERE {scope.where('u.house_id', params)}"), params)).one()


# --- Mitteilungen ----------------------------------------------------------------------------------------------------------

# Eine Mitteilung erreicht ein Mietverhältnis, wenn sie seinem Haus (oder allen) gilt und in seiner Mietzeit erscheint
_REACHES = ("(n.house_id IS NULL OR n.house_id = :house) AND n.published_on <= :today AND n.published_on >= :start "
            "AND (CAST(:end AS date) IS NULL OR n.published_on <= :end)")


async def notices_for(conn: AsyncConnection, lease, today: date, limit: int = 100) -> list:
    """Die Mitteilungen für ein Mietverhältnis, die jüngste zuerst; abgelaufene fehlen. unread: noch nicht gesehen."""
    return (await conn.execute(text(
        "SELECT n.id, n.title, n.body, n.important, n.published_on, n.expires_on, n.house_id, "
        "NOT EXISTS (SELECT 1 FROM notice_reads x WHERE x.notice_id = n.id AND x.lease_id = :lease) AS unread "
        f"FROM notices n WHERE {_REACHES} AND (n.expires_on IS NULL OR n.expires_on >= :today) "
        "ORDER BY n.published_on DESC, n.id DESC LIMIT :n"),
        {**_span(lease), "house": lease.house_id, "today": today, "n": limit})).all()


async def mark_read(conn: AsyncConnection, lease_id: int, notice_ids: list[int]) -> None:
    if notice_ids:
        await conn.execute(text(
            "INSERT INTO notice_reads (notice_id, lease_id) SELECT id, :l FROM notices WHERE id = ANY(:ids) "
            "ON CONFLICT DO NOTHING"), {"l": lease_id, "ids": notice_ids})


async def tenant_counts(conn: AsyncConnection, lease, today: date):
    """Für die Seitenleiste des Mieters: Anliegen mit neuer Antwort und ungelesene Mitteilungen."""
    return (await conn.execute(text(
        f"SELECT (SELECT count(*) FROM tenant_threads t WHERE t.lease_id = :lease AND {NEW_FOR_TENANT}) AS t_messages, "
        f"(SELECT count(*) FROM notices n WHERE {_REACHES} AND (n.expires_on IS NULL OR n.expires_on >= :today) "
        "AND NOT EXISTS (SELECT 1 FROM notice_reads x WHERE x.notice_id = n.id AND x.lease_id = :lease)) AS t_notices"),
        {**_span(lease), "house": lease.house_id, "today": today})).one()


async def notices(conn: AsyncConnection, *, scope: Scope, limit: int = 200) -> list:
    """Die Mitteilungen für die Verwaltung. readers: Mietverhältnisse, die sie gesehen haben; audience: die
    Mietverhältnisse mit Zugang, denen sie gilt."""
    params: dict = {"n": limit}
    return (await conn.execute(text(f"""
        SELECT n.*, h.name AS house_name,
               (SELECT count(*) FROM notice_reads x WHERE x.notice_id = n.id) AS readers,
               (SELECT count(*) FROM leases l JOIN units u ON u.id = l.unit_id
                WHERE (n.house_id IS NULL OR u.house_id = n.house_id) AND l.start_on <= n.published_on
                AND (l.end_on IS NULL OR l.end_on >= n.published_on)
                AND EXISTS (SELECT 1 FROM user_leases x WHERE x.lease_id = l.id)) AS audience
        FROM notices n LEFT JOIN houses h ON h.id = n.house_id WHERE {scope.where("n.house_id", params)}
        ORDER BY n.published_on DESC, n.id DESC LIMIT :n"""), params)).all()


async def notice(conn: AsyncConnection, notice_id: int):
    return (await conn.execute(text("SELECT * FROM notices WHERE id = :id"), {"id": notice_id})).one_or_none()


async def save_notice(conn: AsyncConnection, notice_id: int | None, *, scope: Scope, house_id: int | None, title: str,
                      body: str, important: bool, published_on: date | None, expires_on: date | None,
                      user_id: int | None) -> int:
    """Mitteilung anlegen oder ändern. Ohne Haus gilt sie den Mietern aller Häuser: nur für Unbeschränkte."""
    scope.check(house_id)
    if house_id is not None and (await conn.execute(text("SELECT 1 FROM houses WHERE id = :h"),
                                                    {"h": house_id})).first() is None:
        raise Denied
    title = " ".join((title or "").split())
    if not title:
        raise Invalid("Bitte einen Titel angeben.")
    if len(title) > SUBJECT_MAX:
        raise Invalid(f"Der Titel ist zu lang (höchstens {SUBJECT_MAX} Zeichen).")
    body = (body or "").replace("\r\n", "\n").strip()
    if len(body) > BODY_MAX:
        raise Invalid(f"Der Text ist zu lang (höchstens {fmt.number(BODY_MAX)} Zeichen).")
    published_on = published_on or date.today()
    if expires_on is not None and expires_on < published_on:
        raise Invalid("Die Mitteilung kann nicht vor ihrem Erscheinen ablaufen.")
    values = {"h": house_id, "t": title, "b": body, "i": important, "p": published_on, "e": expires_on, "u": user_id,
              "id": notice_id}
    if notice_id is None:
        return (await conn.execute(text(
            "INSERT INTO notices (house_id, title, body, important, published_on, expires_on, created_by) "
            "VALUES (:h, :t, :b, :i, :p, :e, :u) RETURNING id"), values)).scalar_one()
    await conn.execute(text(
        "UPDATE notices SET house_id = :h, title = :t, body = :b, important = :i, published_on = :p, expires_on = :e "
        "WHERE id = :id"), values)
    return notice_id


async def delete_notice(conn: AsyncConnection, notice_id: int) -> None:
    await conn.execute(text("DELETE FROM notices WHERE id = :id"), {"id": notice_id})


# --- Zugänge ---------------------------------------------------------------------------------------------------------------

async def accounts(conn: AsyncConnection, today: date, *, scope: Scope, house_id: int | None = None,
                   lease_id: int | None = None) -> list[dict]:
    """Die Mietverhältnisse, die einen Zugang haben oder bekommen können (laufend, künftig, im letzten Jahr beendet
    oder mit Zugang), je mit ihren Zugängen."""
    params: dict = {"today": today, "h": house_id, "l": lease_id, "since": today - timedelta(days=366)}
    rows = (await conn.execute(text(f"""
        SELECT l.id, l.tenant, l.email, l.start_on, l.end_on, l.unit_id, u.house_id, u.label AS unit_label,
               h.name AS house_name
        FROM leases l JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id
        WHERE {scope.where("u.house_id", params)} AND NOT l.start_unknown
          AND (CAST(:h AS bigint) IS NULL OR u.house_id = :h) AND (CAST(:l AS bigint) IS NULL OR l.id = :l)
          AND (l.end_on IS NULL OR l.end_on >= :since OR EXISTS (SELECT 1 FROM user_leases x WHERE x.lease_id = l.id))
        ORDER BY h.name, u.house_id, u.sort, u.label, l.start_on DESC, l.id"""), params)).all()
    users: dict[int, list] = {row.id: [] for row in rows}
    if rows:
        for user in await conn.execute(text(
                "SELECT x.lease_id, a.id, a.username, a.display_name, a.active, a.must_change_password, "
                "a.last_login_at FROM user_leases x JOIN users a ON a.id = x.user_id "
                "WHERE x.lease_id = ANY(:ids) AND a.role = 'mieter' ORDER BY a.username"), {"ids": list(users)}):
            users[user.lease_id].append(user)
    return [{"lease": row, "users": users[row.id],
             "state": "künftig" if row.start_on > today else "beendet" if row.end_on and row.end_on < today else ""}
            for row in rows]


async def _all_in_scope(conn: AsyncConnection, scope: Scope, user_id: int) -> bool:
    """Gehört jedes Mietverhältnis des Zugangs zu einem Haus des Benutzers? Ein Zugang gilt für alle seine
    Mietverhältnisse zugleich: Wer ihn verknüpft, sein Kennwort setzt oder ihn sperrt, handelt für jedes davon."""
    if not scope.limited:
        return True
    params: dict = {"u": user_id}
    return (await conn.execute(text(
        "SELECT 1 FROM user_leases x JOIN leases l ON l.id = x.lease_id JOIN units u ON u.id = l.unit_id "
        f"WHERE x.user_id = :u AND NOT ({scope.where('u.house_id', params)}) LIMIT 1"), params)).first() is None


FOREIGN_ACCOUNT = ("Dieser Zugang gehört auch zu einem Mietverhältnis in einem Haus, das Sie nicht bearbeiten. Kennwort "
                   "und Sperre ändert, wer alle Häuser des Zugangs bearbeitet.")


async def account_create(conn: AsyncConnection, lease_id: int, *, scope: Scope, username: str, display_name: str,
                         password: str, settings) -> tuple[int, bool]:
    """Einen Zugang für das Mietverhältnis anlegen; das Kennwort gilt bis zur ersten Anmeldung. Gibt es den
    Benutzernamen schon als Zugang eines Mieters, gilt dieser Zugang danach auch für dieses Mietverhältnis (zweites
    Element True) – aber nur, wenn der Benutzer (scope: Objekt mit „bearbeiten“) alle Mietverhältnisse bearbeitet, zu
    denen der Zugang schon gehört: Sonst käme er über das eigene Mietverhältnis an einen Zugang eines fremden Hauses.
    ValueError mit einer Meldung für die Oberfläche."""
    name = username.strip().lower()
    known = (await conn.execute(text("SELECT id, role FROM users WHERE username = :n"), {"n": name})).one_or_none()
    # dieselbe Meldung wie bei einem Konto der Verwaltung: Sie verrät nicht, wessen Zugang es ist
    if known is not None and (known.role != TENANT or not await _all_in_scope(conn, scope, known.id)):
        raise ValueError("Diesen Benutzernamen gibt es schon.")
    if known is None:
        lease = (await conn.execute(text("SELECT tenant, email FROM leases WHERE id = :l"), {"l": lease_id})).one()
        user_id = await create_user(conn, username=name, display_name=display_name.strip() or lease.tenant,
                                    email=lease.email, role=TENANT, password=password, must_change_password=True,
                                    settings=settings)
        # Mieter haben nie „alle Häuser“
        await conn.execute(text("UPDATE users SET all_houses = false WHERE id = :u"), {"u": user_id})
    else:
        user_id = known.id
    try:
        async with conn.begin_nested():
            await conn.execute(text("INSERT INTO user_leases (user_id, lease_id) VALUES (:u, :l)"),
                               {"u": user_id, "l": lease_id})
    except IntegrityError:
        raise ValueError("Dieser Zugang gehört schon zu dem Mietverhältnis.") from None
    return user_id, known is not None


async def account(conn: AsyncConnection, lease_id: int, user_id: int):
    """Der Zugang eines Mieters an diesem Mietverhältnis; None für jedes andere Konto."""
    return (await conn.execute(text(
        "SELECT a.id, a.username, a.active FROM users a JOIN user_leases x ON x.user_id = a.id "
        "WHERE a.id = :u AND x.lease_id = :l AND a.role = 'mieter'"), {"u": user_id, "l": lease_id})).one_or_none()


async def account_update(conn: AsyncConnection, lease_id: int, user_id: int, *, scope: Scope, active: bool,
                         password: str, settings) -> None:
    """Zugang sperren oder freigeben, ein neues Kennwort setzen (gilt bis zur nächsten Anmeldung). Beides trifft
    jedes Mietverhältnis des Zugangs: Der Benutzer (scope: Objekt mit „bearbeiten“) muss sie alle bearbeiten."""
    if await account(conn, lease_id, user_id) is None:
        raise Denied
    if not await _all_in_scope(conn, scope, user_id):
        raise ValueError(FOREIGN_ACCOUNT)
    if password:
        problem = password_problem(password, settings)
        if problem:
            raise ValueError(problem)
        await set_password(conn, user_id, password, True)
    await conn.execute(text("UPDATE users SET active = :a WHERE id = :u"), {"a": active, "u": user_id})
    if password or not active:
        await delete_user_sessions(conn, user_id)


async def account_delete(conn: AsyncConnection, lease_id: int, user_id: int) -> None:
    """Den Zugang von diesem Mietverhältnis lösen; gehört er zu keinem weiteren, wird das Konto gelöscht."""
    if await account(conn, lease_id, user_id) is None:
        raise Denied
    await conn.execute(text("DELETE FROM user_leases WHERE user_id = :u AND lease_id = :l"),
                       {"u": user_id, "l": lease_id})
    await conn.execute(text(
        "DELETE FROM users a WHERE a.id = :u AND a.role = 'mieter' "
        "AND NOT EXISTS (SELECT 1 FROM user_leases x WHERE x.user_id = a.id)"), {"u": user_id})
    await delete_user_sessions(conn, user_id)


async def house_access(conn: AsyncConnection, scope: Scope, lease_id: int | None) -> None:
    """Für Nummern aus Formularen: Das Mietverhältnis gehört zu einem Haus des Benutzers (sonst 404)."""
    await access.require(conn, scope, "lease", lease_id)
    if lease_id is None or (await conn.execute(text("SELECT 1 FROM leases WHERE id = :l"), {"l": lease_id})).first() is None:
        raise Denied
