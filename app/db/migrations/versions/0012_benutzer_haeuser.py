"""Benutzer je Haus: Leser und Verwalter lassen sich auf einzelne Häuser beschränken

Revision ID: 0012
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    # true: alle Häuser, wie bisher. false: nur die Häuser aus user_houses; ohne Einträge sieht der Benutzer nichts.
    # Administratoren sehen immer alles, gleich was hier steht.
    "ALTER TABLE users ADD COLUMN all_houses boolean NOT NULL DEFAULT true",
    """
    CREATE TABLE user_houses (
      user_id  bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      house_id bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      PRIMARY KEY (user_id, house_id)
    )
    """,
    "CREATE INDEX user_houses_house ON user_houses (house_id)",
]

DOWNGRADE: list[str] = [
    "DROP TABLE IF EXISTS user_houses",
    "ALTER TABLE users DROP COLUMN IF EXISTS all_houses",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
