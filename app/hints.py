"""Fristen und Hinweise: was die Verwaltung als Nächstes ansehen sollte, und die Zahlen der Seitenleiste.

Nichts davon wird gespeichert; alles folgt aus dem Stand der Daten (Verträge, Buchungen, Abrechnungen,
Speicherorte). Dazu kommen die selbst eingetragenen Termine (Tabelle reminders).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import claims, fmt, meters, nk, rents

SOON_DAYS = 90
INDEXER_STALE_MINUTES = 10


@dataclass
class Hint:
    level: str  # danger | warning | info
    title: str
    text: str
    href: str
    due: date | None = None


async def nav(conn: AsyncConnection, today: date):
    """Zahlen für die Seitenleiste, in einer Abfrage."""
    return (await conn.execute(text("""
        SELECT (SELECT count(*) FROM houses) AS houses, (SELECT count(*) FROM units) AS units,
               (SELECT count(*) FROM nk_statements WHERE status = 'entwurf')
               + (SELECT count(*) FROM houses h WHERE EXISTS (
                    SELECT 1 FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = h.id
                    AND l.start_on <= :year_end AND (l.end_on IS NULL OR l.end_on >= :year_start))
                  AND NOT EXISTS (SELECT 1 FROM nk_statements s WHERE s.house_id = h.id AND s.period_end >= :year_end)) AS nk_open,
               (SELECT count(*) FROM shares) AS shares, (SELECT count(*) FROM shares WHERE status = 'ok') AS shares_ok,
               (SELECT count(*) FROM shares WHERE status = 'fehler') AS shares_failed,
               (SELECT count(*) FROM documents) AS documents,
               (SELECT count(*) FROM documents WHERE state = 'pending') AS pending"""),
        {"year_start": date(today.year - 1, 1, 1), "year_end": date(today.year - 1, 12, 31)})).one()


def _level(days_left: int) -> str:
    return "danger" if days_left < 30 else ("warning" if days_left < 90 else "info")


def _in_days(due: date, today: date) -> str:
    days = (due - today).days
    if days < 0:
        return f"seit {fmt.number(-days)} Tagen überfällig" if days < -1 else "seit gestern überfällig"
    if days == 0:
        return "heute"
    return "morgen" if days == 1 else f"in {fmt.number(days)} Tagen"


async def items(conn: AsyncConnection, today: date, *, limit: int | None = None) -> list[Hint]:
    hints: list[Hint] = []
    year = today.year - 1
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    for row in await conn.execute(text("""
            SELECT h.id, h.name FROM houses h WHERE EXISTS (
              SELECT 1 FROM leases l JOIN units u ON u.id = l.unit_id WHERE u.house_id = h.id
              AND l.start_on <= :end AND (l.end_on IS NULL OR l.end_on >= :start))
            AND NOT EXISTS (SELECT 1 FROM nk_statements s WHERE s.house_id = h.id AND s.period_end >= :end)
            ORDER BY h.name"""), {"start": year_start, "end": year_end}):
        due = nk.deadline(year_end)
        hints.append(Hint(_level((due - today).days), f"Nebenkostenabrechnung {year} · {row.name}",
                          f"Frist {fmt.day(due)}, {_in_days(due, today)}", f"/nebenkosten?haus={row.id}&jahr={year}", due))
    for row in await conn.execute(text(
            "SELECT s.id, s.period_start, s.period_end, h.name FROM nk_statements s JOIN houses h ON h.id = s.house_id "
            "WHERE s.status = 'entwurf' ORDER BY s.period_end")):
        due = nk.deadline(row.period_end)
        hints.append(Hint(_level((due - today).days), f"Entwurf Nebenkosten {row.period_end.year} · {row.name}",
                          f"Frist {fmt.day(due)}, {_in_days(due, today)}", f"/nebenkosten/{row.id}", due))
    for row in await conn.execute(text(
            "SELECT l.id, l.tenant, l.end_on, u.id AS unit_id, u.label, h.name FROM leases l JOIN units u ON u.id = l.unit_id "
            "JOIN houses h ON h.id = u.house_id WHERE l.end_on BETWEEN :today AND :soon "
            "AND NOT EXISTS (SELECT 1 FROM leases n WHERE n.unit_id = l.unit_id AND n.start_on > l.end_on) "
            "ORDER BY l.end_on"), {"today": today, "soon": today + timedelta(days=SOON_DAYS)}):
        hints.append(Hint("warning", f"Mietende {row.tenant}", f"{row.name} · {row.label}, {_in_days(row.end_on, today)} "
                          f"({fmt.day(row.end_on)}), noch kein Nachmieter", f"/wohnungen/{row.unit_id}", row.end_on))
    for row in await conn.execute(text(
            "SELECT s.id, s.name, s.status_text FROM shares s WHERE s.status = 'fehler' ORDER BY s.name")):
        hints.append(Hint("danger", f"Speicherort „{row.name}“ nicht erreichbar", row.status_text or "Verbindung prüfen",
                          "/speicherorte"))
    # offene Mieten: ganz offen (nicht gezahlt) und teilweise beglichen getrennt, die zweiten mit dem Rest
    unpaid = await rents.unpaid(conn, today)
    for partial, what in ((False, "nicht gezahlt"), (True, "teilweise offen")):
        rows = [row for row in unpaid if bool(row.paid) == partial]
        if not rows:
            continue
        count = len(rows)
        names = ", ".join(f"{row.tenant} ({fmt.month_name(row.month)}{f', Rest {fmt.eur2(row.rest)}' if partial else ''})"
                          for row in rows[:2]) + (f" und {count - 2} weitere" if count > 2 else "")
        if partial and count > 1:
            names += f", zusammen {fmt.eur2(sum(row.rest for row in rows))}"
        hints.append(Hint("warning", f"{count} {'Miete' if count == 1 else 'Mieten'} {what}", names, "/buchungen/offen"))
    for row in await conn.execute(text("""
            SELECT u.id, u.label, h.name, (SELECT max(p.end_on) FROM leases p WHERE p.unit_id = u.id AND p.end_on < :today) AS last_end
            FROM units u JOIN houses h ON h.id = u.house_id
            WHERE NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id = u.id AND l.start_on <= :today
                              AND (l.end_on IS NULL OR l.end_on >= :today))
            ORDER BY h.name, u.sort, u.label"""), {"today": today}):
        since = f"seit {fmt.day(row.last_end + timedelta(days=1))}" if row.last_end else "noch kein Mietvertrag"
        hints.append(Hint("info", f"Leerstand {row.name} · {row.label}", since, f"/wohnungen/{row.id}"))
    for row in await conn.execute(text(
            "SELECT r.id, r.title, r.due_on, h.name, u.label FROM reminders r LEFT JOIN houses h ON h.id = r.house_id "
            "LEFT JOIN units u ON u.id = r.unit_id WHERE r.done_at IS NULL AND r.due_on <= :soon ORDER BY r.due_on"),
            {"soon": today + timedelta(days=45)}):
        where = f"{row.name}{' · ' + row.label if row.label else ''}, " if row.name else ""
        hints.append(Hint(_level((row.due_on - today).days), row.title, f"{where}{_in_days(row.due_on, today)} "
                          f"({fmt.day(row.due_on)})", "/fristen", row.due_on))
    # aus den Stammdaten abgeleitet: Energieausweis, Kündigungsausschluss, Kaution nach dem Auszug
    for row in await conn.execute(text(
            "SELECT id, name, energy_valid FROM houses WHERE energy_valid <= :soon ORDER BY energy_valid"),
            {"soon": today + timedelta(days=180)}):
        hints.append(Hint(_level((row.energy_valid - today).days), f"Energieausweis · {row.name}",
                          f"gültig bis {fmt.day(row.energy_valid)}, {_in_days(row.energy_valid, today)}",
                          f"/haeuser/{row.id}", row.energy_valid))
    for row in await conn.execute(text(
            "SELECT l.tenant, l.min_term_until, u.id AS unit_id, u.label, h.name FROM leases l "
            "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
            "WHERE l.min_term_until BETWEEN :today AND :soon AND (l.end_on IS NULL OR l.end_on > l.min_term_until) "
            "ORDER BY l.min_term_until"), {"today": today, "soon": today + timedelta(days=SOON_DAYS)}):
        hints.append(Hint("info", f"Kündigungsausschluss endet · {row.tenant}",
                          f"{row.name} · {row.label}, {_in_days(row.min_term_until, today)} "
                          f"({fmt.day(row.min_term_until)})", f"/wohnungen/{row.unit_id}?tab=vertrag", row.min_term_until))
    for row in await conn.execute(text(
            "SELECT l.tenant, l.end_on, l.deposit, u.id AS unit_id, u.label, h.name, (SELECT sum(b.rent_deposit) "
            "FROM bookings b WHERE b.category = 'miete' AND b.lease_id = l.id) AS used FROM leases l "
            "JOIN units u ON u.id = l.unit_id JOIN houses h ON h.id = u.house_id "
            "WHERE l.end_on < :today AND l.end_on >= :from AND l.deposit > 0 AND l.deposit_returned_on IS NULL "
            "AND NOT l.start_unknown ORDER BY l.end_on"), {"today": today, "from": today - timedelta(days=3 * 365)}):
        hints.append(Hint("warning" if (today - row.end_on).days > 180 else "info",
                          f"Kaution noch nicht abgerechnet · {row.tenant}",
                          f"{row.name} · {row.label}, Mietende {fmt.day(row.end_on)}, {fmt.eur2(row.deposit)}"
                          + (f", davon {fmt.eur2(row.used)} mit Miete verrechnet" if row.used else ""),
                          f"/wohnungen/{row.unit_id}?tab=vertrag"))
    for row in await meters.due(conn, today):
        hints.append(Hint(_level((row.calibrated_until - today).days), f"Eichfrist · {meters.name(row)}",
                          f"{row.house_name}, {_in_days(row.calibrated_until, today)} ({fmt.day(row.calibrated_until)})",
                          f"/zaehler/{row.id}", row.calibrated_until))
    owed = await claims.summary(conn, today)
    if owed.n:
        hints.append(Hint("warning" if owed.overdue else "info",
                          f"{owed.n} {'Forderung' if owed.n == 1 else 'Forderungen'} offen",
                          f"{fmt.eur2(owed.rest)}" + (f", {owed.overdue} überfällig" if owed.overdue else ""),
                          "/buchungen/offen"))
    unassigned = (await conn.execute(text("SELECT count(*) FROM documents WHERE house_id IS NULL"))).scalar_one()
    if unassigned:
        hints.append(Hint("info", f"{fmt.number(unassigned)} {'Dokument' if unassigned == 1 else 'Dokumente'} ohne Zuordnung",
                          "Haus und Wohnung zuordnen", "/dokumente?ohne=1"))
    seen = (await conn.execute(text("SELECT value FROM settings WHERE key = 'indexer_seen'"))).scalar_one_or_none()
    has_shares = (await conn.execute(text("SELECT EXISTS (SELECT 1 FROM shares)"))).scalar_one()
    if has_shares:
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
