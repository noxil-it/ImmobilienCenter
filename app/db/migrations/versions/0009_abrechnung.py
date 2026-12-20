"""Abrechnung: Zuschläge je Mieter, Leerstand ohne Ergebnis, Abzug nach der Hochrechnung, Gesamtmenge von Hand

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE = [
    # Zuschlag nach den Kosten (Anteil an einer Reparatur): steht im Schreiben neben den Kosten
    "ALTER TABLE nk_results ADD COLUMN surcharges numeric(12,2) NOT NULL DEFAULT 0",
    # Leerstand trägt der Eigentümer: kein Ergebnis, damit Summen ihn nicht als Nachzahlung zählen
    "UPDATE nk_results SET balance = 0 WHERE lease_id IS NULL",
    # Hochrechnung: Gesamtmenge von Hand (laut Bescheid) statt des Hauptzählers; Abzug je Wohnung erst danach
    "ALTER TABLE nk_positions ADD COLUMN meter_total numeric(14,3) CHECK (meter_total >= 0)",
    "ALTER TABLE nk_positions ADD COLUMN deduct_after boolean NOT NULL DEFAULT false",
]

DOWNGRADE = [
    "ALTER TABLE nk_positions DROP COLUMN deduct_after",
    "ALTER TABLE nk_positions DROP COLUMN meter_total",
    "UPDATE nk_results SET balance = advances - costs WHERE lease_id IS NULL",
    "ALTER TABLE nk_results DROP COLUMN surcharges",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
