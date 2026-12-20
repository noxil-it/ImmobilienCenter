"""Zähler: Vorgänger nachträglich, Wechsel ohne Datum, Beleg am Wechsel

Revision ID: 0007
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    # Angaben zum Zählerwechsel stehen beim Nachfolger (dem Zähler mit replaces_id): Ausbaustand des Vorgängers und
    # Einbaustand, wenn der Tag nicht bekannt ist (mit Datum sind es Ablesungen), und der Beleg des Wechsels
    "ALTER TABLE meters ADD COLUMN swap_final numeric(14,3) CHECK (swap_final >= 0)",
    "ALTER TABLE meters ADD COLUMN swap_initial numeric(14,3) CHECK (swap_initial >= 0)",
    "ALTER TABLE meters ADD COLUMN swap_document_id bigint REFERENCES documents(id) ON DELETE SET NULL",
]

DOWNGRADE: list[str] = [
    "ALTER TABLE meters DROP COLUMN swap_document_id",
    "ALTER TABLE meters DROP COLUMN swap_initial",
    "ALTER TABLE meters DROP COLUMN swap_final",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
