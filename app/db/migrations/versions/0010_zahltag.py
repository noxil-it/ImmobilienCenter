"""Zahltag gültig ab: Ein geänderter Zahltag verschiebt vergangene Monate nicht mehr

Revision ID: 0010
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    # Monatserster, ab dem der Zahltag gilt; davor gilt der Monatserste, und gebuchte Monate behalten ihr Datum.
    # NULL: Der Zahltag gilt für alle Monate des Vertrags (so auch für alle Verträge von vor dieser Version).
    "ALTER TABLE leases ADD COLUMN pay_day_from date "
    "CHECK (pay_day_from = date_trunc('month', pay_day_from::timestamp)::date)",
]

DOWNGRADE: list[str] = [
    "ALTER TABLE leases DROP COLUMN IF EXISTS pay_day_from",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
