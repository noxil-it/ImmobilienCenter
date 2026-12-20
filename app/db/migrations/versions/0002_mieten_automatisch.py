"""Mieten automatisch buchen: Kennzeichen an der Buchung, Monate ohne Zahlung

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE = [
    # true: von der Anwendung aus dem Vertrag gebucht und seither nicht von Hand geändert; folgt dem Vertrag
    "ALTER TABLE bookings ADD COLUMN auto boolean NOT NULL DEFAULT false",
    # Monate, in denen ein Mieter nicht gezahlt hat: für sie wird keine Miete gebucht
    """
    CREATE TABLE rent_unpaid (
      lease_id  bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
      month     date NOT NULL,                      -- Monatserster
      marked_by bigint REFERENCES users(id) ON DELETE SET NULL,
      marked_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (lease_id, month)
    )
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rent_unpaid")
    op.execute("ALTER TABLE bookings DROP COLUMN IF EXISTS auto")
