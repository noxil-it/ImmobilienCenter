"""Aus der Erstbefüllung: Einheit des Verbrauchs, Datum der Abrechnung, Abrechnungsjahr, Belege ohne Buchung

Revision ID: 0003
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = [
    # Einheit des Verbrauchs (m³, kWh) beim Schlüssel „verbrauch“; leer: „Einheiten“
    "ALTER TABLE nk_positions ADD COLUMN unit text NOT NULL DEFAULT ''",
    # Datum auf der Abrechnung; leer: der Tag, an dem das PDF entsteht
    "ALTER TABLE nk_statements ADD COLUMN issued_on date",
    # Abrechnungsjahr einer Betriebskosten-Buchung, wenn es vom Jahr des Datums abweicht (Bescheid für 2025 vom
    # Januar 2026); leer: das Jahr des Datums
    "ALTER TABLE bookings ADD COLUMN cost_year integer CHECK (cost_year BETWEEN 1950 AND 2200)",
    # geprüft und bewusst nicht gebucht (Mahnung, ersetzter Bescheid, an den Mieter adressiert): der Grund; NULL: offen
    "ALTER TABLE documents ADD COLUMN no_booking text",
    "ALTER TABLE documents ADD COLUMN no_booking_by bigint REFERENCES users(id) ON DELETE SET NULL",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS no_booking_by")
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS no_booking")
    op.execute("ALTER TABLE bookings DROP COLUMN IF EXISTS cost_year")
    op.execute("ALTER TABLE nk_statements DROP COLUMN IF EXISTS issued_on")
    op.execute("ALTER TABLE nk_positions DROP COLUMN IF EXISTS unit")
