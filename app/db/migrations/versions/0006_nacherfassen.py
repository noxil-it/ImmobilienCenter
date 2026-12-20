"""Nacherfassen: Abzüge, Leerstand, Datum je Schreiben; Abzug je Wohnung

Revision ID: 0006
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    # nacherfasste Ergebnisse: Abzüge und Gutschriften (costs bleibt der Betrag danach), Datum des Schreibens,
    # Nachzahlung noch offen, ein Ergebnis für zwei aufeinanderfolgende Verträge
    "ALTER TABLE nk_results ADD COLUMN credits numeric(12,2) NOT NULL DEFAULT 0",
    "ALTER TABLE nk_results ADD COLUMN issued_on date",
    "ALTER TABLE nk_results ADD COLUMN open boolean NOT NULL DEFAULT false",
    "ALTER TABLE nk_results ADD COLUMN also_lease_id bigint REFERENCES leases(id) ON DELETE SET NULL",
    # Abzug vom Verbrauch einer Wohnung (fest oder in Prozent), mit dem gemessenen Wert bei der Übernahme
    """
    CREATE TABLE nk_unit_deducts (
        position_id bigint NOT NULL REFERENCES nk_positions(id) ON DELETE CASCADE,
        unit_id     bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
        amount      numeric(14,3) NOT NULL CHECK (amount >= 0),
        percent     boolean NOT NULL DEFAULT false,
        measured    numeric(14,3),
        PRIMARY KEY (position_id, unit_id),
        CHECK (NOT percent OR amount <= 100)
    )
    """,
]

DOWNGRADE: list[str] = [
    "DROP TABLE nk_unit_deducts",
    "ALTER TABLE nk_results DROP COLUMN also_lease_id",
    "ALTER TABLE nk_results DROP COLUMN open",
    "ALTER TABLE nk_results DROP COLUMN issued_on",
    "ALTER TABLE nk_results DROP COLUMN credits",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
