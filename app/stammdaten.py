"""Stammdaten der Verwaltung (Tabelle settings): Absender der Abrechnungen und Bankverbindung."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# Schlüssel -> Beschriftung im Formular
SENDER_FIELDS = {"name": "Name oder Firma", "street": "Straße und Hausnummer", "zip": "PLZ", "city": "Ort",
                 "phone": "Telefon", "email": "E-Mail", "iban": "IBAN", "bank": "Bank"}


async def sender(conn: AsyncConnection) -> dict:
    rows = await conn.execute(text("SELECT key, value FROM settings WHERE key LIKE 'sender_%'"))
    found = {row.key.removeprefix("sender_"): row.value for row in rows}
    return {key: found.get(key, "") for key in SENDER_FIELDS}


async def save_sender(conn: AsyncConnection, values: dict) -> None:
    for key in SENDER_FIELDS:
        await conn.execute(text(
            "INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
            {"k": f"sender_{key}", "v": str(values.get(key) or "").strip()[:200]})
