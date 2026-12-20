"""Stammdaten der Verwaltung (Tabelle settings): Absender der Abrechnungen und Bankverbindung."""

from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import estate

# Schlüssel -> Beschriftung im Formular
SENDER_FIELDS = {"name": "Name oder Firma", "street": "Straße und Hausnummer", "zip": "PLZ", "city": "Ort",
                 "phone": "Telefon", "email": "E-Mail", "iban": "IBAN", "bank": "Bank"}


async def sender(conn: AsyncConnection, house_id: int | None = None, when: date | None = None) -> dict:
    """Absender der Schreiben. Mit Haus und Stichtag: wer dort zu der Zeit Vermieter ist (Tabelle house_owners), mit
    seiner Anschrift und Bankverbindung; ohne Eintrag gelten die Stammdaten der Verwaltung."""
    rows = await conn.execute(text("SELECT key, value FROM settings WHERE key LIKE 'sender_%'"))
    found = {row.key.removeprefix("sender_"): row.value for row in rows}
    general = {key: found.get(key, "") for key in SENDER_FIELDS}
    if house_id is None:
        return general
    owner = await estate.owner_at(conn, house_id, when or date.today())
    if owner is None:
        return general
    # Anschrift und Bank gehören zusammen: nichts aus den allgemeinen Stammdaten dazumischen, wenn der Eintrag sie hat
    own = {key: getattr(owner, key) for key in SENDER_FIELDS}
    if not own["street"] and not own["city"]:
        own |= {key: general[key] for key in ("street", "zip", "city")}
    if not own["iban"]:
        own |= {key: general[key] for key in ("iban", "bank")}
    return own


async def save_sender(conn: AsyncConnection, values: dict) -> None:
    for key in SENDER_FIELDS:
        await conn.execute(text(
            "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
            {"k": f"sender_{key}", "v": str(values.get(key) or "").strip()[:200]})
