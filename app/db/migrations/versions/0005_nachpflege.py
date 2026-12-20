"""Nachpflege: Zählerarten, Zählerwechsel, Hochrechnung auf den Hauptzähler, Leerstand je Wohnung

Revision ID: 0005
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

KINDS_OLD = "('wasser_kalt', 'wasser_warm', 'gas', 'strom', 'waerme', 'heizkosten', 'sonstiges')"
KINDS = ("('wasser_kalt', 'wasser_warm', 'gas', 'strom', 'waerme', 'heizkosten', 'einspeisung', 'heizoel', "
         "'sonstiges')")

UPGRADE = [
    # ---------------------------------------------------------------- Zähler
    # Einspeisung/Erzeugung (PV) und Heizöl als eigene Arten: Sie zählen nicht zum Verbrauch von „Strom“
    "ALTER TABLE meters DROP CONSTRAINT meters_kind_check",
    f"ALTER TABLE meters ADD CONSTRAINT meters_kind_check CHECK (kind IN {KINDS})",
    # Zählerwechsel: der neue Zähler nennt seinen Vorgänger; beide zusammen sind eine Reihe
    "ALTER TABLE meters ADD COLUMN replaces_id bigint REFERENCES meters(id) ON DELETE SET NULL",
    "CREATE UNIQUE INDEX meters_replaces ON meters (replaces_id) WHERE replaces_id IS NOT NULL",

    # ---------------------------------------------------------------- Abrechnung
    # Verbrauch aus den Zählern: auf den Hauptzähler hochrechnen ('genau' oder 'ganz' = auf ganze Einheiten),
    # Abzug vom Hauptzähler (Gartenwasser beim Abwasser); dazu, was bei der Übernahme gemessen war
    "ALTER TABLE nk_positions ADD COLUMN meter_scale text NOT NULL DEFAULT '' "
    "CHECK (meter_scale IN ('', 'genau', 'ganz'))",
    "ALTER TABLE nk_positions ADD COLUMN meter_deduct numeric(14,3) NOT NULL DEFAULT 0",
    "ALTER TABLE nk_positions ADD COLUMN meter_main numeric(14,3)",
    "ALTER TABLE nk_positions ADD COLUMN meter_sum numeric(14,3)",
    # Leerstand einer Wohnung: eigene Personenzahl (sonst die der Abrechnung) ...
    """
    CREATE TABLE nk_vacancy (
      statement_id bigint NOT NULL REFERENCES nk_statements(id) ON DELETE CASCADE,
      unit_id      bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      persons      integer NOT NULL CHECK (persons >= 0),
      PRIMARY KEY (statement_id, unit_id)
    )
    """,
    # ... und eigener Verbrauch oder Betrag je Position (0: der Leerstand trägt nichts)
    """
    CREATE TABLE nk_vacancy_values (
      position_id bigint NOT NULL REFERENCES nk_positions(id) ON DELETE CASCADE,
      unit_id     bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      value       numeric(14,3) NOT NULL,
      PRIMARY KEY (position_id, unit_id)
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS nk_vacancy_values, nk_vacancy",
    "ALTER TABLE nk_positions DROP COLUMN IF EXISTS meter_scale, DROP COLUMN IF EXISTS meter_deduct, "
    "DROP COLUMN IF EXISTS meter_main, DROP COLUMN IF EXISTS meter_sum",
    "DROP INDEX IF EXISTS meters_replaces",
    "ALTER TABLE meters DROP COLUMN IF EXISTS replaces_id",
    "UPDATE meters SET kind = 'sonstiges' WHERE kind IN ('einspeisung', 'heizoel')",
    "ALTER TABLE meters DROP CONSTRAINT meters_kind_check",
    f"ALTER TABLE meters ADD CONSTRAINT meters_kind_check CHECK (kind IN {KINDS_OLD})",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
