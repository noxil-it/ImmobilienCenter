"""Berechtigung je Haus: Leser und Verwalter lassen sich auf einzelne Häuser beschränken (users.all_houses,
user_houses). Administratoren und alle mit „alle Häuser“ sehen alles.

Drei Stellen greifen ineinander:
- `need()` in app/web/common.py prüft bei jeder Anfrage die Nummern aus Pfad und Adresse (PATH_KINDS, QUERY_KINDS).
- Listen und Summen bekommen den `Scope` als Pflichtangabe und filtern damit in SQL (`scope.where`).
- Schreibende Funktionen prüfen das Haus dort, wo es endgültig feststeht (`scope.check`); Nummern aus Formularen
  prüft die Seite mit `require`.

Eine fremde Nummer gibt 404 wie eine, die es nicht gibt: Die Antwort verrät nicht, ob es den Eintrag gibt.
Aufrufe ohne Benutzer (Hintergrund, Skripte, Tests) geben `ALL` an.
"""

from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class Denied(HTTPException):
    """Fremdes Haus oder unbekannte Nummer: für den Benutzer dasselbe."""

    def __init__(self) -> None:
        super().__init__(404, "Diese Seite gibt es nicht.")


@dataclass(frozen=True)
class Scope:
    """Die Häuser eines Benutzers. houses = None: alle. Eine leere Menge: keins."""

    houses: frozenset[int] | None = None

    @property
    def limited(self) -> bool:
        return self.houses is not None

    def allows(self, house_id: int | None) -> bool:
        """Darf der Benutzer dieses Haus? Ohne Haus (None) nur, wer alle Häuser hat."""
        return self.houses is None or (house_id is not None and house_id in self.houses)

    def check(self, house_id: int | None) -> None:
        if not self.allows(house_id):
            raise Denied

    def unknown(self, error: Exception) -> Exception:
        """Fehler für eine Nummer, die es nicht gibt: Wer nur einzelne Häuser hat, bekommt dasselbe 404 wie bei einer
        fremden Nummer, sonst ließe sich an der Meldung ablesen, welche Nummern es gibt."""
        return Denied() if self.limited else error

    def where(self, column: str, params: dict) -> str:
        """SQL-Bedingung auf die Spalte mit der Hausnummer; legt den Wert in params. Zeilen ohne Haus (NULL) fallen
        bei beschränkten Benutzern weg."""
        if self.houses is None:
            return "true"
        params["scope_houses"] = sorted(self.houses)
        return f"{column} = ANY(:scope_houses)"


ALL = Scope()

# Wo das Haus eines Eintrags steht: Art -> Abfrage, die zur Nummer (:id) die Hausnummer liefert
HOUSE_SQL = {
    "house": "SELECT id FROM houses WHERE id = :id",
    "unit": "SELECT house_id FROM units WHERE id = :id",
    "lease": "SELECT u.house_id FROM leases l JOIN units u ON u.id = l.unit_id WHERE l.id = :id",
    "booking": "SELECT house_id FROM bookings WHERE id = :id",
    "statement": "SELECT house_id FROM nk_statements WHERE id = :id",
    "meter": "SELECT house_id FROM meters WHERE id = :id",
    "document": "SELECT house_id FROM documents WHERE id = :id",
    "claim": "SELECT house_id FROM claims WHERE id = :id",
    "work": "SELECT house_id FROM works WHERE id = :id",
    "reminder": "SELECT house_id FROM reminders WHERE id = :id",
}

# Pfadparameter -> Art. need() prüft jeden bei jeder Anfrage; tests/test_haeuser_rechte.py verlangt, dass jeder
# Pfadparameter der Anwendung hier oder in PATH_FREE steht.
PATH_KINDS = {"house_id": "house", "unit_id": "unit", "lease_id": "lease", "booking_id": "booking",
              "statement_id": "statement", "meter_id": "meter", "document_id": "document", "claim_id": "claim",
              "work_id": "work", "reminder_id": "reminder"}
# Pfadparameter ohne eigene Prüfung, mit Grund
PATH_FREE = {
    "owner_id": "SQL bindet an das Haus aus dem Pfad (estate.save_owner, delete_owner)",
    "terms_id": "SQL bindet an das Mietverhältnis aus dem Pfad (estate.delete_terms)",
    "reading_id": "SQL bindet an den Zähler aus dem Pfad (meters.delete_reading)",
    "cost_type_id": "Katalog ohne Haus; ändern dürfen ihn nur Unbeschränkte (access.unlimited)",
    "user_id": "nur Administratoren",
    "share_id": "nur Administratoren",
    "folder_id": "nur Administratoren",
}
# Adressparameter (?haus=7) -> Art; gilt auf jeder Seite, die den Namen kennt. „bearbeiten“ ist bei den Fristen ein
# Termin, bei den Speicherorten ein Speicherort; dorthin kommen nur Administratoren, die nie beschränkt sind.
QUERY_KINDS = {"haus": "house", "wohnung": "unit", "vertrag": "lease", "beleg": "document", "dokument": "document",
               "d": "document", "forderung": "claim", "bearbeiten": "reminder"}
# Adressparameter ohne eigene Prüfung, mit Grund
QUERY_FREE = {
    "ablesung": "die Seite nimmt nur eine Ablesung des Zählers aus dem Pfad",
    "eigentuemer": "die Seite nimmt nur einen Eigentümer des Hauses aus dem Pfad",
    "ort": "Speicherort der Ordneransicht; docs.folders und docs.folder_files filtern nach Haus",
    "benutzer": "Protokoll, nur Administratoren",
    **dict.fromkeys(("alle", "art", "bis", "druck", "jahr", "jahre", "laden", "leistung", "monat", "ocr", "offen", "ohne",
                     "pfad", "q", "schritt", "seite", "sort", "stand", "stichtag", "tab", "von", "weiter", "zeitraum",
                     "zurueck"), "Filter, Anzeige oder Suchtext, keine Nummer eines Eintrags"),
}
# Routen, die nicht an need() hängen, mit Grund
OPEN_ROUTES = {
    "/favicon.ico": "Bild ohne Daten",
    "/api/health": "Betriebszustand ohne Daten der Häuser",
    "/static": "Dateien der Oberfläche",
    "/anmelden": "vor der Anmeldung",
    "/abmelden": "nur die eigene Sitzung",
    "/konto": "nur das eigene Konto",
    "/konto/kennwort": "nur das eigene Konto",
    "/konto/farbmodus": "nur das eigene Konto",
}


async def house_of(conn: AsyncConnection, kind: str, number: int) -> tuple[bool, int | None]:
    """(gibt es den Eintrag?, sein Haus). Dokumente und Termine können ohne Haus sein."""
    row = (await conn.execute(text(HOUSE_SQL[kind]), {"id": number})).one_or_none()
    return (False, None) if row is None else (True, row[0])


async def visible(conn: AsyncConnection, scope: Scope, kind: str, number: int | None) -> bool:
    """Darf der Benutzer diesen Eintrag sehen? Unbeschränkte immer (ob es ihn gibt, klärt die Seite)."""
    if not scope.limited:
        return True
    if number is None:
        return False
    found, house_id = await house_of(conn, kind, number)
    return found and scope.allows(house_id)


async def require(conn: AsyncConnection, scope: Scope, kind: str, number: int | None) -> None:
    """404, wenn der Eintrag nicht zu den Häusern des Benutzers gehört. Für Nummern aus Formularen."""
    if not await visible(conn, scope, kind, number):
        raise Denied


async def document_visible(conn: AsyncConnection, scope: Scope, document_id: int | None) -> bool:
    """Dokument sichtbar? Für jeden Verweis auf ein Dokument (Beleg, Rechnung, Anlage, Nachweis). Dokumente ohne
    Haus sehen nur Unbeschränkte."""
    return await visible(conn, scope, "document", document_id)


async def require_document(conn: AsyncConnection, scope: Scope, document_id: int | None) -> None:
    """Wie require für ein Dokument; keine Angabe (None) ist erlaubt."""
    if document_id is not None and not await document_visible(conn, scope, document_id):
        raise Denied


def unlimited(scope: Scope) -> None:
    """Nur für Benutzer mit allen Häusern (Haus anlegen, Katalog der Kostenarten): sonst 403."""
    if scope.limited:
        from app.auth.deps import Forbidden

        raise Forbidden


def _number(value: str) -> int | None:
    """Nummer aus Pfad oder Adresse. Leer zählt wie nicht angegeben; alles andere als Ziffern wird abgelehnt."""
    value = value.strip()
    if not value:
        return None
    if not (value.isascii() and value.isdigit()):
        raise Denied
    return int(value)


async def check_request(request: Request, scope: Scope) -> None:
    """Alle Nummern aus Pfad und Adresse müssen zu den Häusern des Benutzers gehören."""
    if not scope.limited:
        return
    wanted: list[tuple[str, int]] = []
    for name, value in request.path_params.items():
        if name in PATH_FREE:
            continue
        kind = PATH_KINDS.get(name)
        if kind is None:  # nicht eingeordnet: lieber zu als offen
            raise Denied
        number = _number(str(value))
        if number is None:
            raise Denied
        wanted.append((kind, number))
    for name, value in request.query_params.multi_items():
        kind = QUERY_KINDS.get(name)
        number = _number(value) if kind else None
        if number is not None:
            wanted.append((kind, number))
    if not wanted:
        return
    async with request.app.state.engine.connect() as conn:
        for kind, number in dict.fromkeys(wanted):
            await require(conn, scope, kind, number)


async def kept_document(conn: AsyncConnection, scope: Scope, new_id: int | None, current_id: int | None) -> int | None:
    """Verweis auf ein Dokument beim Speichern eines Eintrags: Ein neuer muss sichtbar sein (sonst 404). Einen
    vorhandenen, den der Benutzer nicht sieht (und den sein Formular deshalb nicht mitschickt), behält der Eintrag."""
    if not scope.limited or new_id == current_id:
        return new_id
    await require_document(conn, scope, new_id)
    if current_id is not None and not await document_visible(conn, scope, current_id):
        return current_id
    return new_id


async def require_all(conn: AsyncConnection, scope: Scope, kind: str, numbers) -> None:
    """Wie require für viele Nummern einer Art auf einmal (Dokumente, Zähler): Jede muss sichtbar sein."""
    wanted = sorted(set(numbers))
    if not scope.limited or not wanted:
        return
    params: dict = {"ids": wanted}
    seen = (await conn.execute(text(
        f"SELECT count(*) FROM {_MANY[kind]} x WHERE x.id = ANY(:ids) AND {scope.where('x.house_id', params)}"),
        params)).scalar_one()
    if seen != len(wanted):
        raise Denied


_MANY = {"document": "documents", "meter": "meters"}


async def require_documents(conn: AsyncConnection, scope: Scope, document_ids: list[int]) -> None:
    await require_all(conn, scope, "document", document_ids)
