"""Änderungsprotokoll: Liste mit Filtern und Export, nur für Administratoren."""

from datetime import date

from fastapi import APIRouter, Request

from app import audit, fmt
from app.web.common import Admin, OptInt, csv_response, page_window, render

router = APIRouter(include_in_schema=False)
PAGE = 50


def _day(raw: str) -> date | None:
    try:
        return fmt.parse_date(raw)
    except ValueError:
        return None


def _csv_text(value: str) -> str:
    """Excel rechnet Zellen aus, die wie eine Formel beginnen; die Felder kommen aus Eingaben."""
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


@router.get("/einstellungen/protokoll")
async def audit_page(request: Request, session: Admin, benutzer: OptInt = None, von: str = "", bis: str = "",
                     q: str = "", seite: int = 1, druck: str = ""):
    page, size, offset = page_window(seite, PAGE, druck)
    day_from, day_to = _day(von), _day(bis)
    async with request.app.state.engine.connect() as conn:
        rows, count = await audit.listing(conn, user_id=benutzer, query=q, day_from=day_from, day_to=day_to,
                                          offset=offset, limit=size)
        names = await audit.users(conn)
    filters = {"benutzer": benutzer, "von": day_from.isoformat() if day_from else "",
               "bis": day_to.isoformat() if day_to else "", "q": q.strip()}
    return await render(request, "audit.html", {
        "rows": rows, "count": count, "names": names, "filters": filters, "filtered": any(filters.values()),
        "page": page, "pages": max(1, -(-count // size))}, session=session, active="settings")


@router.get("/einstellungen/protokoll/export")
async def audit_export(request: Request, session: Admin, benutzer: OptInt = None, von: str = "", bis: str = "",
                       q: str = ""):
    async with request.app.state.engine.connect() as conn:
        rows, _ = await audit.listing(conn, user_id=benutzer, query=q, day_from=_day(von), day_to=_day(bis),
                                      limit=50000)
    return csv_response(
        "Aenderungsprotokoll.csv", ["Zeitpunkt", "Benutzer", "Vorgang", "Pfad", "Status", "Adresse", "Einzelheiten"],
        [[f"{row.at.astimezone():%d.%m.%Y %H:%M:%S}", _csv_text(row.username), row.action, row.path, row.status,
          row.client, _csv_text(row.details)] for row in rows])
