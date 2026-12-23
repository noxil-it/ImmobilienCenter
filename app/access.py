"""Berechtigung je Haus und Modul: Leser und Verwalter lassen sich auf einzelne Häuser beschränken und dort auf
einzelne Module, lesend oder bearbeitend (users.all_houses, user_houses). Administratoren und alle mit „alle Häuser“
verhalten sich nach ihrer Rolle.

Vier Stellen greifen ineinander:
- `need()` in app/web/common.py prüft bei jeder Anfrage das Modul der Route (ROUTE_MODULES, MIXED) und die Nummern aus
  Pfad und Adresse (PATH_KINDS, QUERY_KINDS) gegen die Häuser, an denen der Benutzer dieses Modul hat.
- Listen und Summen bekommen den `Scope` ihres Moduls als Pflichtangabe (`user.scope_of(modul)`) und filtern damit in
  SQL (`scope.where`).
- Schreibende Funktionen bekommen den Scope mit „bearbeiten“ (`user.scope_of(modul, write=True)`) und prüfen das Haus
  dort, wo es endgültig feststeht (`scope.check`); Nummern aus Formularen prüft die Seite mit `require`.
- Dokumente: Wer das Modul Dokumente am Haus des Dokuments hat, sieht es überall. Alle anderen sehen es nur als Verweis
  an einem Eintrag, den sie lesen dürfen (LINKS): Name, Datei und Vorschaubild. Ein vorhandenes Dokument an einen
  Eintrag hängen darf nur, wer das Modul Dokumente hat (`scope.documents`).

Eine fremde Nummer gibt 404 wie eine, die es nicht gibt: Die Antwort verrät nicht, ob es den Eintrag gibt. Ein Modul,
das der Benutzer an keinem Haus hat, gibt 403. Aufrufe ohne Benutzer (Hintergrund, Skripte, Tests) geben `ALL` an.
"""

from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# Modul -> Beschriftung. Was dazugehört, steht in docs/ENTWICKLUNG.md; die Reihenfolge ist die der Oberfläche.
MODULES = {"objekt": "Objekt", "buchungen": "Buchungen", "nebenkosten": "Nebenkosten", "zaehler": "Zähler",
           "dokumente": "Dokumente", "instandhaltung": "Instandhaltung"}


class Denied(HTTPException):
    """Fremdes Haus oder unbekannte Nummer: für den Benutzer dasselbe."""

    def __init__(self) -> None:
        super().__init__(404, "Diese Seite gibt es nicht.")


@dataclass(frozen=True)
class Scope:
    """Die Häuser eines Benutzers in einem Modul. houses = None: alle. Eine leere Menge: keins.

    library: die Häuser, an denen er das Modul Dokumente hat (None: dieselben wie houses). Daran hängt, welche
    vorhandenen Dokumente und Ordner er einem Eintrag zuordnen darf (`documents`)."""

    houses: frozenset[int] | None = None
    library: frozenset[int] | None = None

    @property
    def limited(self) -> bool:
        return self.houses is not None

    @property
    def documents(self) -> "Scope":
        """Der Geltungsbereich für die Auswahl vorhandener Dokumente und Ordner: das Modul Dokumente."""
        return self if self.houses is None or self.library is None else Scope(self.library)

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
        bei beschränkten Benutzern weg. Mehrere Geltungsbereiche in einer Abfrage bekommen je einen eigenen Namen."""
        if self.houses is None:
            return "true"
        wanted, name, count = sorted(self.houses), "scope_houses", 1
        while name in params and params[name] != wanted:
            count += 1
            name = f"scope_houses_{count}"
        params[name] = wanted
        return f"{column} = ANY(:{name})"

    def only(self, column: str, value: str, params: dict, otherwise: str = "NULL") -> str:
        """SQL-Ausdruck: value nur für Zeilen, deren Haus (column) erlaubt ist, sonst otherwise. Für Angaben eines
        anderen Moduls an einer Zeile (der Name des Mieters neben einer Buchung)."""
        if self.houses is None:
            return value
        return f"CASE WHEN {self.where(column, params)} THEN {value} ELSE {otherwise} END"


ALL = Scope()
NONE = Scope(frozenset())

# Routen: Pfadanfang -> Modul. Es gilt der längste passende Anfang. need() verlangt das Modul an mindestens einem
# Haus (sonst 403) und prüft jede Nummer aus Pfad und Adresse gegen die Häuser dieses Moduls; bei POST und bei Seiten
# für Verwalter gegen die Häuser mit „bearbeiten“. tests/test_haeuser_rechte.py verlangt, dass jede Route hier, in
# MIXED oder in OPEN_ROUTES steht (oder nur Administratoren offensteht).
LINKED = "verlinkt"  # Datei und Vorschaubild eines Dokuments: Modul Dokumente oder ein Verweis (LINKS)
ROUTE_MODULES = {
    "/haeuser": "objekt", "/wohnungen": "objekt", "/vertraege": "objekt", "/fristen": "objekt",
    "/buchungen": "buchungen", "/statistiken": "buchungen", "/wohnungen/{unit_id}/ergebnis.csv": "buchungen",
    "/nebenkosten": "nebenkosten",
    "/zaehler": "zaehler",
    "/dokumente": "dokumente",
    "/dokumente/{document_id}/datei": LINKED, "/dokumente/{document_id}/vorschau.jpg": LINKED,
    "/instandhaltung": "instandhaltung", "/taetigkeiten": "instandhaltung",
    # Nachrichten der Mieter, Mitteilungen an sie und ihre Zugänge: gehören zu den Mietverhältnissen
    "/mieterbereich": "objekt",
}
# Der Mieter-Bereich: Routen unter diesem Anfang hängen an need_tenant() (app/web/common.py) statt an need(). Sie
# stehen nur Konten der Rolle Mieter offen und zeigen allein, was zum Mietverhältnis des Kontos gehört; jede Nummer
# im Pfad bindet app/portal.py (PATHS) an dieses Mietverhältnis. Module und Häuser spielen dort keine Rolle.
TENANT_AREA = "/mein"
# Seiten (GET) aus Teilen mehrerer Module, mit dem, was welches Modul beiträgt. Sie stehen jedem offen; jeder Teil
# erscheint nur mit seinem Modul, und eine Nummer in der Adresse gehört zum Modul ihrer Art (KIND_MODULE).
MIXED = {
    "/": "Kennzahlen und Diagramm: buchungen; „Vermietet“: objekt; Nebenkosten: gebucht buchungen, Abrechnung nebenkosten; "
         "Hinweise: je nach Art (app/hints.py)",
    "/fristen": "Hinweise: je nach Art; Termine und ihr Formular: objekt; Auswahl eines Dokuments: dokumente",
    "/schnellzugriff": "Häuser, Wohnungen und Mieter: objekt; Dokumente: dokumente",
}
# Art eines Eintrags -> das Modul, zu dem er gehört
KIND_MODULE = {"house": "objekt", "unit": "objekt", "lease": "objekt", "reminder": "objekt", "booking": "buchungen",
               "claim": "buchungen", "statement": "nebenkosten", "meter": "zaehler", "document": "dokumente",
               "work": "instandhaltung", "thread": "objekt", "notice": "objekt"}
# Verweise auf Dokumente: (Tabelle, Spalte mit dem Dokument, Modul des Eintrags, Haus des Eintrags zur Zeile x).
# Wer den Eintrag lesen darf, sieht das Dokument daran, wenn es zu einem Haus gehört, an dem er dieses Modul hat.
# tests/test_haeuser_rechte.py verlangt, dass jede Spalte, die auf documents verweist, hier steht.
_STATEMENT_HOUSE = "(SELECT s.house_id FROM nk_statements s WHERE s.id = x.statement_id)"
LINKS = (
    ("bookings", "document_id", "buchungen", "x.house_id"),
    ("booking_documents", "document_id", "buchungen", "(SELECT b.house_id FROM bookings b WHERE b.id = x.booking_id)"),
    ("claims", "document_id", "buchungen", "x.house_id"),
    ("nk_positions", "document_id", "nebenkosten", _STATEMENT_HOUSE),
    ("nk_results", "document_id", "nebenkosten", _STATEMENT_HOUSE),
    ("meters", "swap_document_id", "zaehler", "x.house_id"),
    ("meter_readings", "document_id", "zaehler", "(SELECT m.house_id FROM meters m WHERE m.id = x.meter_id)"),
    ("lease_terms", "document_id", "objekt",
     "(SELECT u.house_id FROM leases l JOIN units u ON u.id = l.unit_id WHERE l.id = x.lease_id)"),
    ("reminders", "document_id", "objekt", "x.house_id"),
    ("works", "invoice_id", "instandhaltung", "x.house_id"),
    ("work_documents", "document_id", "instandhaltung", "(SELECT w.house_id FROM works w WHERE w.id = x.work_id)"),
)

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
    "thread": ("SELECT u.house_id FROM tenant_threads t JOIN leases l ON l.id = t.lease_id "
               "JOIN units u ON u.id = l.unit_id WHERE t.id = :id"),
    "notice": "SELECT house_id FROM notices WHERE id = :id",  # ohne Haus: an alle, nur für Unbeschränkte
}

# Pfadparameter -> Art. need() prüft jeden bei jeder Anfrage; tests/test_haeuser_rechte.py verlangt, dass jeder
# Pfadparameter der Anwendung hier oder in PATH_FREE steht.
PATH_KINDS = {"house_id": "house", "unit_id": "unit", "lease_id": "lease", "booking_id": "booking",
              "statement_id": "statement", "meter_id": "meter", "document_id": "document", "claim_id": "claim",
              "work_id": "work", "reminder_id": "reminder", "thread_id": "thread", "notice_id": "notice"}
# Pfadparameter ohne eigene Prüfung, mit Grund
PATH_FREE = {
    "owner_id": "SQL bindet an das Haus aus dem Pfad (estate.save_owner, delete_owner)",
    "terms_id": "SQL bindet an das Mietverhältnis aus dem Pfad (estate.delete_terms)",
    "reading_id": "SQL bindet an den Zähler aus dem Pfad (meters.delete_reading, portal.delete_reading)",
    "result_id": "nur im Mieter-Bereich: portal.PATHS bindet an das Mietverhältnis des Kontos",
    "own_id": "nur im Mieter-Bereich: portal.PATHS bindet an das Mietverhältnis des Kontos",
    "cost_type_id": "Katalog ohne Haus; ändern dürfen ihn nur Unbeschränkte (access.unlimited)",
    "user_id": "nur Administratoren; beim Zugang eines Mieters bindet SQL an den Vertrag aus dem Pfad (portal.account)",
    "share_id": "nur Administratoren",
    "folder_id": "nur Administratoren",
}
# Adressparameter (?haus=7) -> Art; gilt auf jeder Seite, die den Namen kennt. „bearbeiten“ ist bei den Fristen ein
# Termin, bei den Speicherorten ein Speicherort; dorthin kommen nur Administratoren, die nie beschränkt sind.
QUERY_KINDS = {"haus": "house", "wohnung": "unit", "vertrag": "lease", "beleg": "document", "dokument": "document",
               "d": "document", "forderung": "claim", "bearbeiten": "reminder", "mitteilung": "notice"}
# Adressparameter ohne eigene Prüfung, mit Grund
QUERY_FREE = {
    "ablesung": "die Seite nimmt nur eine Ablesung des Zählers aus dem Pfad",
    "eigentuemer": "die Seite nimmt nur einen Eigentümer des Hauses aus dem Pfad",
    "ort": "Speicherort der Ordneransicht; docs.folders und docs.folder_files filtern nach Haus",
    "benutzer": "Protokoll, nur Administratoren",
    **dict.fromkeys(("alle", "art", "bis", "druck", "jahr", "jahre", "laden", "leistung", "monat", "ocr", "offen", "ohne",
                     "pfad", "q", "schritt", "seite", "sort", "stand", "stichtag", "tab", "von", "weiter", "zeitraum",
                     "zurueck", "thema", "betreff"), "Filter, Anzeige oder Suchtext, keine Nummer eines Eintrags"),
}
# Routen, die nicht an need() hängen, mit Grund
OPEN_ROUTES = {
    "/favicon.ico": "Bild ohne Daten",
    "/api/health": "Betriebszustand ohne Daten der Häuser",
    "/sw.js": "Skript ohne Daten (zeigt „Keine Verbindung“)",
    "/offline": "Seite „Keine Verbindung“ ohne Daten",
    "/static": "Dateien der Oberfläche",
    "/anmelden": "vor der Anmeldung",
    "/abmelden": "nur die eigene Sitzung",
    "/konto": "nur das eigene Konto",
    "/konto/kennwort": "nur das eigene Konto",
    "/konto/farbmodus": "nur das eigene Konto",
}


def module_of(path: str, method: str = "GET") -> str | None:
    """Wozu eine Route gehört (path: ihr Muster, etwa /zaehler/{meter_id}): ein Modul, LINKED, „gemischt“ für eine
    Seite aus MIXED oder None, wenn sie nicht eingeordnet ist."""
    if method in ("GET", "HEAD") and path in MIXED:
        return "gemischt"
    best = max((prefix for prefix in ROUTE_MODULES if path == prefix or path.startswith(prefix + "/")),
               key=len, default=None)
    return ROUTE_MODULES.get(best)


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
    """Zeigt ein Eintrag dieses Moduls das Dokument, das an ihm hängt (Beleg, Rechnung, Anlage, Nachweis)? Ja, wenn
    es zu einem Haus gehört, an dem der Benutzer das Modul hat. Dokumente ohne Haus sehen nur Unbeschränkte."""
    return await visible(conn, scope, "document", document_id)


async def require_document(conn: AsyncConnection, scope: Scope, document_id: int | None) -> None:
    """Ein vorhandenes Dokument neu an einen Eintrag hängen: Das verlangt das Modul Dokumente an seinem Haus (sonst
    404). Keine Angabe (None) ist erlaubt."""
    if document_id is not None and not await visible(conn, scope.documents, "document", document_id):
        raise Denied


async def document_open(conn: AsyncConnection, user, document_id: int) -> bool:
    """Darf der Benutzer Datei und Vorschaubild öffnen? Mit dem Modul Dokumente am Haus des Dokuments, oder wenn es
    an einem Eintrag hängt, den er lesen darf (LINKS)."""
    if user.rights is None:
        return True
    found, house_id = await house_of(conn, "document", document_id)
    if not found or house_id is None:
        return False
    if user.scope_of("dokumente").allows(house_id):
        return True
    params: dict = {"d": document_id}
    linked = [f"EXISTS (SELECT 1 FROM {table} x WHERE x.{column} = :d AND {user.scope_of(module).where(house, params)})"
              for table, column, module, house in LINKS if user.scope_of(module).allows(house_id)]
    return bool(linked) and (await conn.execute(text(f"SELECT {' OR '.join(linked)}"), params)).scalar_one()


def unlimited(scope: Scope) -> None:
    """Nur für Benutzer mit allen Häusern (Haus anlegen, Katalog der Kostenarten): sonst 403."""
    if scope.limited:
        from app.auth.deps import Forbidden

        raise Forbidden


def demand(user, module: str, house_id: int | None, write: bool = False) -> None:
    """Für den Teil einer Seite oder eines Formulars, der zu einem anderen Modul gehört (aus einer Arbeit buchen, die
    Abrechnung mit Namen und Anschrift der Mieter drucken): ohne dieses Modul an dem Haus 403."""
    if not user.can(module, house_id, write=write):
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


async def check_request(request: Request, user, write: bool) -> None:
    """Die Route gehört zu einem Modul, das der Benutzer an mindestens einem Haus haben muss (sonst 403); alle Nummern
    aus Pfad und Adresse müssen zu einem Haus gehören, an dem er es hat (sonst 404). write: Die Route ändert etwas
    oder ist eine Seite zum Ändern, sie verlangt „bearbeiten“."""
    if user.rights is None:
        return
    module = module_of(getattr(request.scope.get("route"), "path", ""), request.method)
    if module is None:  # nicht eingeordnet: lieber zu als offen
        raise Denied
    if module in MODULES and not user.scope_of(module, write).houses:
        from app.auth.deps import Forbidden

        raise Forbidden
    wanted: list[tuple[str, int, bool]] = []  # Art, Nummer, steht im Pfad
    for name, value in request.path_params.items():
        if name in PATH_FREE:
            continue
        kind = PATH_KINDS.get(name)
        if kind is None:  # nicht eingeordnet: lieber zu als offen
            raise Denied
        number = _number(str(value))
        if number is None:
            raise Denied
        wanted.append((kind, number, True))
    for name, value in request.query_params.multi_items():
        kind = QUERY_KINDS.get(name)
        number = _number(value) if kind else None
        if number is not None:
            wanted.append((kind, number, False))
    if not wanted:
        return
    async with request.app.state.engine.connect() as conn:
        for kind, number, in_path in dict.fromkeys(wanted):
            if module == LINKED:
                if kind != "document" or not await document_open(conn, user, number):
                    raise Denied
            elif kind == "document":
                # im Pfad das Dokument, um das es geht; in der Adresse eines, das die Seite einem Eintrag vorschlägt
                await require(conn, user.scope_of("dokumente", write and in_path and module == "dokumente"), kind, number)
            elif module == "gemischt":
                await require(conn, user.scope_of(KIND_MODULE[kind]), kind, number)
            else:
                await require(conn, user.scope_of(module, write), kind, number)


async def kept_document(conn: AsyncConnection, scope: Scope, new_id: int | None, current_id: int | None,
                        linked: bool = False) -> int | None:
    """Verweis auf ein Dokument beim Speichern eines Eintrags: Ein neuer verlangt das Modul Dokumente (sonst 404).
    Einen vorhandenen, den der Benutzer nicht sieht (und den sein Formular deshalb nicht mitschickt), behält der
    Eintrag. linked: Das neue Dokument hat nicht der Benutzer aus dem Bestand gewählt – es ist eben in diesem Formular
    hochgeladen oder hängt schon an dem Eintrag, aus dem dieser entsteht; dann genügt, dass der Eintrag es zeigt."""
    if not scope.limited or new_id == current_id:
        return new_id
    if linked:
        if new_id is not None and not await document_visible(conn, scope, new_id):
            raise Denied
    else:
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
    """Wie require_document für mehrere: vorhandene Dokumente neu an einen Eintrag hängen."""
    await require_all(conn, scope.documents, "document", document_ids)
