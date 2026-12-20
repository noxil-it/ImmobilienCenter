"""Mieten: Zeitraum nicht gezahlt, Teilzahlung, Zahltag, Anpassung im Monat

Revision ID: 0008
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    # Zahltag: Tag im Monat, an dem die Miete als eingegangen gebucht wird (1 = am Monatsersten)
    "ALTER TABLE leases ADD COLUMN pay_day integer NOT NULL DEFAULT 1 CHECK (pay_day BETWEEN 1 AND 28)",
    # Verrechnung: Teil des Betrags einer Mietbuchung, der nicht gezahlt, sondern mit einem Guthaben des Mieters
    # oder mit der Kaution verrechnet ist. Eine Teilzahlung braucht keine Spalte: Die Buchung trägt, was beglichen
    # ist, und der Monat bleibt in rent_unpaid als offen gekennzeichnet.
    "ALTER TABLE bookings ADD COLUMN rent_credit numeric(12,2) NOT NULL DEFAULT 0 CHECK (rent_credit >= 0)",
    "ALTER TABLE bookings ADD COLUMN rent_deposit numeric(12,2) NOT NULL DEFAULT 0 CHECK (rent_deposit >= 0)",
]

DOWNGRADE: list[str] = [
    "ALTER TABLE bookings DROP COLUMN IF EXISTS rent_deposit",
    "ALTER TABLE bookings DROP COLUMN IF EXISTS rent_credit",
    "ALTER TABLE leases DROP COLUMN IF EXISTS pay_day",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
