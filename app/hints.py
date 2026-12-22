"""Fristen und Hinweise: was die Verwaltung als Nächstes ansehen sollte, und die Zahlen der Seitenleiste.

Nichts davon wird gespeichert; alles folgt aus dem Stand der Daten (Verträge, Buchungen, Abrechnungen,
Speicherorte). Dazu kommen die selbst eingetragenen Termine (Tabelle reminders).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import claims, fmt, meters, nk, rents
from app.access import Scope

SOON_DAYS = 90
# Anliegen eines Mieters mit einer Nachricht, die die Verwaltung noch nicht geöffnet hat (wie portal.NEW_FOR_STAFF;
# hier wiederholt, weil app/portal.py die Zähler und Abrechnungen einbindet und selbst nichts von den Hinweisen weiß)
NEW_FOR_STAFF = ("EXISTS (SELECT 1 FROM tenant_messages n WHERE n.thread_id = t.id AND n.from_tenant "
                 "AND n.created_at > coalesce(t.staff_seen_at, '-infinity'))")
INDEXER_STALE_MINUTES = 10


@dataclass
class Hint:
    level: str  # danger | warning | info
    title: str
    text: str
    href: str
    due: date | None = None


def _modules(scope: Scope, of):
    """Geltungsbereich je Modul: of(modul) -> Scope (User.scope_of); ohne Angabe gilt scope für jedes Modul."""
    return of if of is not None else (lambda module: scope)


async def nav(conn: AsyncConnection, today: date, *, scope: Scope, of=None):
    """Zahlen für die Seitenleiste, in einer Abfrage, jede für die Häuser ihres Moduls (of: User.scope_of). Der Stand
    der Speicherorte und des Index gilt dem Betrieb: Wer nur einzelne Häuser hat, bekommt dort 0, die Seitenleiste
    zeigt den Block dann nicht."""
    own = _modules(scope, of)
    estate, statements = own("objekt"), own("nebenkosten")
    params = {"year_start": date(today.year - 1, 1, 1), "year_end": date(today.year - 1, 12, 31),
              "ops": not scope.limited}
    return (await conn.execute(text(f"""
        SELECT (SELECT count(*) FROM houses h WHERE {estate.where("h.id", params)}) AS houses,
               (SELECT count(*) FROM units u WHERE {estate.where("u.house_id", params)}) AS units,
               (SELECT count(*) FROM nk_statements s WHERE s.status = 'entwurf'
                AND {statements.where("s.house_id", params)})
               + (SELECT count(*) FROM houses h WHERE EXISTS (
                    SELECT 1 FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = h.id
                    AND l.start_on <= :year_end AND (l.end_on IS NULL OR l.end_on >= :year_start))
                  AND NOT EXISTS (SELECT 1 FROM nk_statements s WHERE s.house_id = h.id AND s.period_end >= :year_end)
                  AND {statements.where("h.id", params)}) AS nk_open,
               (SELECT count(*) FROM tenant_threads t JOIN leases l ON l.id = t.lease_id JOIN units u ON u.id = l.unit_id
                WHERE {estate.where("u.house_id", params)} AND {NEW_FOR_STAFF}) AS portal_new,
               (SELECT count(*) FROM shares WHERE :ops) AS shares,
               (SELECT count(*) FROM shares WHERE status = 'ok' AND :ops) AS shares_ok,
               (SELECT count(*) FROM shares WHERE status = 'fehler' AND :ops) AS shares_failed,
               (SELECT count(*) FROM documents WHERE :ops) AS documents,
               (SELECT count(*) FROM documents WHERE state = 'pending' AND :ops) AS pending"""), params)).one()


def _level(days_left: int) -> str:
    return "danger" if days_left < 30 else ("warning" if days_left < 90 else "info")


def _in_days(due: date, today: date) -> str:
    days = (due - today).days
    if days < 0:
        return f"seit {fmt.number(-days)} Tagen überfällig" if days < -1 else "seit gestern überfällig"
    if days == 0:
        return "heute"
    return "morgen" if days == 1 else f"in {fmt.number(days)} Tagen"


async def items(conn: AsyncConnection, today: date, *, scope: Scope, of=None, limit: int | None = None) -> list[Hint]:
    """Die Hinweise zu den Häusern des Benutzers, jeder für die Häuser seines Moduls (of: User.scope_of; ohne Angabe
    gilt scope für alle): Abrechnungen – nebenkosten; Mietende, Leerstand, Termine, Energieausweis,
    Kündigungsausschluss, Kaution – objekt; offene Mieten und Forderungen – buchungen; Eichfristen – zaehler. Was dem
    Betrieb gilt (Speicherort nicht erreichbar, Indexer, Dokumente ohne Zuordnung) und Termine ohne Haus sehen nur
    Benutzer mit allen Häusern."""
    hints: list[Hint] = []
    year = today.year - 1
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    modules = _modules(scope, of)

    def own(module: str, column: str, **params) -> tuple[str, dict]:
        """(Bedingung auf die Hausnummer für dieses Modul, Werte der Abfrage)"""
        return modules(module).where(column, params), params

    where, params = own("nebenkosten", "h.id", start=year_start, end=year_end)
    for row in await conn.execute(text(f"""
            SELECT h.id, h.name FROM houses h WHERE EXISTS (
              SELECT 1 FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = h.id
              AND l.start_on <= :end AND (l.end_on IS NULL OR l.end_on >= :start))
            AND NOT EXISTS (SELECT 1 FROM nk_statements s WHERE s.house_id = h.id AND s.period_end >= :end)
            AND {where} ORDER BY h.name, h.id"""), params):
        due = nk.deadline(year_end)
        hints.append(Hint(_level((due - today).days), f"Nebenkostenabrechnung {year} · {row.name}",
                          f"Frist {fmt.day(due)}, {_in_days(due, today)}", f"/nebenkosten?haus={row.id}&jahr={year}", due))
    where, params = own("nebenkosten", "s.house_id")
    for row in await conn.execute(text(
            "SELECT s.id, s.period_start, s.period_end, h.name FROM nk_statements s JOIN houses h ON h.id = s.house_id "
            f"WHERE s.status = 'entwurf' AND {where} ORDER BY s.period_end, s.id"), params):
        due = nk.deadline(row.period_end)
        hints.append(Hint(_level((due - today).days), f"Entwurf Nebenkosten {row.period_end.year} · {row.name}",
                          f"Frist {fmt.day(due)}, {_in_days(due, today)}", f"/nebenkosten/{row.id}", due))
    where, params = own("objekt", "u.house_id", today=today, soon=today + timedelta(days=SOON_DAYS))
    for row in await conn.execute(text(
            "SELECT l.id, l.tenant, l.end_on, u.id AS unit_id, u.label, h.name FROM leases l JOIN units u ON u.id = l.unit_id "
            "JOIN houses h ON h.id = u.house_id WHERE l.end_on BETWEEN :today AND :soon "
            "AND NOT EXISTS (SELECT 1 FROM leases n WHERE n.unit_id = l.unit_id AND n.start_on > l.end_on) "
            f"AND {where} ORDER BY l.end_on, l.id"), params):
        hints.append(Hint("warning", f"Mietende {row.tenant}", f"{row.name} · {row.label}, {_in_days(row.end_on, today)} "
                          f"({fmt.day(row.end_on)}), noch kein Nachmieter", f"/wohnungen/{row.unit_id}", row.end_on))
    where, params = own("objekt", "u.house_id")
    waiting = (await conn.execute(text(
        "SELECT count(*) FROM tenant_threads t JOIN leases l ON l.id = t.lease_id JOIN units u ON u.id = l.unit_id "
        f"WHERE {where} AND {NEW_FOR_STAFF}"), params)).scalar_one()
    if waiting:
        hints.append(Hint("info", "Eine neue Nachricht eines Mieters" if waiting == 1
                          else f"{waiting} Anliegen mit neuen Nachrichten von Mietern",
                          "im Mieterbereich noch nicht geöffnet", "/mieterbereich"))
    for row in [] if scope.limited else await conn.execute(text(
            "SELECT s.id, s.name, s.status_text FROM shares s WHERE s.status = 'fehler' ORDER BY s.name, s.id")):
        hints.append(Hint("danger", f"Speicherort „{row.name}“ nicht erreichbar", row.status_text or "Verbindung prüfen",
                          "/speicherorte"))
    # offene Mieten: ganz offen (nicht gezahlt) und teilweise beglichen getrennt, die zweiten mit dem Rest
    # der Name des Mieters nur mit dem Modul Objekt, sonst steht die Wohnung da
    unpaid = await rents.unpaid(conn, today, scope=modules("buchungen"), tenants=modules("objekt"))
    for partial, what in ((False, "nicht gezahlt"), (True, "teilweise offen")):
        rows = [row for row in unpaid if bool(row.paid) == partial]
        if not rows:
            continue
        count = len(rows)
        names = ", ".join(f"{row.tenant or row.unit_label} ({fmt.month_name(row.month)}"
                          f"{f', Rest {fmt.eur2(row.rest)}' if partial else ''})"
                          for row in rows[:2]) + (f" und {count - 2} weitere" if count > 2 else "")
        if partial and count > 1:
            names += f", zusammen {fmt.eur2(sum(row.rest for row in rows))}"
        hints.append(Hint("warning", f"{count} {'Miete' if count == 1 else 'Mieten'} {what}", names, "/buchungen/offen"))
    where, params = own("objekt", "u.house_id", today=today)
    for row in await conn.execute(text(f"""
            SELECT u.id, u.label, h.name, (SELECT max(p.end_on) FROM leases p WHERE p.unit_id = u.id AND p.end_on < :today) AS last_end
            FROM units u JOIN houses h ON h.id = u.house_id
            WHERE NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id = u.id AND l.start_on <= :today
                              AND (l.end_on IS NULL OR l.end_on >= :today))
              AND {where}
            ORDER BY h.name, u.sort, u.label, u.id"""), params):
        since = f"seit {fmt.day(row.last_end + timedelta(days=1))}" if row.last_end else "noch kein Mietvertrag"
        hints.append(Hint("info", f"Leerstand {row.name} · {row.label}", since, f"/wohnungen/{row.id}"))
    where, params = own("objekt", "r.house_id", soon=today + timedelta(days=45))
    for row in await conn.execute(text(
            "SELECT r.id, r.title, r.due_on, h.name, u.label FROM reminders r LEFT JOIN houses h ON h.id = r.house_id "
            "LEFT JOIN units u ON u.id = r.unit_id WHERE r.done_at IS NULL AND r.due_on <= :soon "
            f"AND {where} ORDER BY r.due_on, r.id"), params):
        where = f"{row.name}{' · ' + row.label if row.label else ''}, " if row.name else ""
        hints.append(Hint(_level((row.due_on - today).days), row.title, f"{where}{_in_days(row.due_on, today)} "
                          f"({fmt.day(row.due_on)})", "/fristen", row.due_on))
    # aus den Stammdaten abgeleitet: Energieausweis, Kündigungsausschluss, Kaution nach dem Auszug
    where, params = own("objekt", "h.id", soon=today + timedelta(days=180))
    for row in await conn.execute(text(
            f"SELECT h.id, h.name, h.energy_valid FROM houses h WHERE h.energy_valid <= :soon AND {where} "
            "ORDER BY h.energy_valid, h.id"), params):
        hints.append(Hint(_level((row.energy_valid - today).days), f"Energieausweis · {row.name}",
                          f"gültig bis {fmt.day(row.energy_valid)}, {_in_days(row.energy_valid, today)}",
                          f"/haeuser/{row.id}", row.energy_valid))
    where, params = own("objekt", "u.house_id", today=today, soon=today + timedelta(days=SOON_DAYS))
    for row in await conn.execute(text(
            "SELECT l.tenant, l.min_term_until, u.id AS unit_id, u.label, h.name FROM leases l "
            "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
            "WHERE l.min_term_until BETWEEN :today AND :soon AND (l.end_on IS NULL OR l.end_on > l.min_term_until) "
            f"AND {where} ORDER BY l.min_term_until, l.id"), params):
        hints.append(Hint("info", f"Kündigungsausschluss endet · {row.tenant}",
                          f"{row.name} · {row.label}, {_in_days(row.min_term_until, today)} "
                          f"({fmt.day(row.min_term_until)})", f"/wohnungen/{row.unit_id}?tab=vertrag", row.min_term_until))
    where, params = own("objekt", "u.house_id", today=today)
    params["from"] = today - timedelta(days=3 * 365)
    # was mit der Miete verrechnet wurde, steht in den Buchungen: nur mit diesem Modul am Haus
    used = modules("buchungen").only("u.house_id", "(SELECT sum(b.rent_deposit) FROM bookings b "
                                     "WHERE b.category = 'miete' AND b.lease_id = l.id)", params)
    for row in await conn.execute(text(
            f"SELECT l.tenant, l.end_on, l.deposit, u.id AS unit_id, u.label, h.name, {used} AS used FROM leases l "
            "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
            "WHERE l.end_on < :today AND l.end_on >= :from AND l.deposit > 0 AND l.deposit_returned_on IS NULL "
            f"AND NOT l.start_unknown AND {where} ORDER BY l.end_on, l.id"), params):
        hints.append(Hint("warning" if (today - row.end_on).days > 180 else "info",
                          f"Kaution noch nicht abgerechnet · {row.tenant}",
                          f"{row.name} · {row.label}, Mietende {fmt.day(row.end_on)}, {fmt.eur2(row.deposit)}"
                          + (f", davon {fmt.eur2(row.used)} mit Miete verrechnet" if row.used else ""),
                          f"/wohnungen/{row.unit_id}?tab=vertrag"))
    for row in await meters.due(conn, today, scope=modules("zaehler")):
        hints.append(Hint(_level((row.calibrated_until - today).days), f"Eichfrist · {meters.name(row)}",
                          f"{row.house_name}, {_in_days(row.calibrated_until, today)} ({fmt.day(row.calibrated_until)})",
                          f"/zaehler/{row.id}", row.calibrated_until))
    owed = await claims.summary(conn, today, scope=modules("buchungen"))
    if owed.n:
        hints.append(Hint("warning" if owed.overdue else "info",
                          f"{owed.n} {'Forderung' if owed.n == 1 else 'Forderungen'} offen",
                          f"{fmt.eur2(owed.rest)}" + (f", {owed.overdue} überfällig" if owed.overdue else ""),
                          "/buchungen/offen"))
    unassigned = 0 if scope.limited else (await conn.execute(text(
        "SELECT count(*) FROM documents WHERE house_id IS NULL"))).scalar_one()
    if unassigned:
        hints.append(Hint("info", f"{fmt.number(unassigned)} {'Dokument' if unassigned == 1 else 'Dokumente'} ohne Zuordnung",
                          "Haus und Wohnung zuordnen", "/dokumente?ohne=1"))
    seen = (await conn.execute(text("SELECT value FROM settings WHERE key = 'indexer_seen'"))).scalar_one_or_none()
    has_shares = (await conn.execute(text("SELECT EXISTS (SELECT 1 FROM shares)"))).scalar_one()
    if has_shares and not scope.limited:
        stale = True
        if seen:
            try:
                stale = datetime.now(UTC) - datetime.fromisoformat(seen) > timedelta(minutes=INDEXER_STALE_MINUTES)
            except ValueError:
                stale = True
        if stale:
            hints.append(Hint("danger", "Der Indexer läuft nicht", "Speicherorte werden nicht abgeglichen", "/speicherorte"))
    order = {"danger": 0, "warning": 1, "info": 2}
    hints.sort(key=lambda hint: (order[hint.level], hint.due or date.max))
    return hints[:limit] if limit else hints
