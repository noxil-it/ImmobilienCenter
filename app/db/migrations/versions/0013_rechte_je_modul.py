"""Rechte je Modul: Je Benutzer, Haus und Modul steht, ob er dort liest oder auch bearbeitet

Revision ID: 0013
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

MODULES = ("objekt", "buchungen", "nebenkosten", "zaehler", "dokumente", "instandhaltung")
_LIST = ", ".join(f"'{module}'" for module in MODULES)

UPGRADE: list[str] = [
    "ALTER TABLE user_houses DROP CONSTRAINT user_houses_pkey",
    # write: false – lesen, true – bearbeiten. Kein Recht: keine Zeile. Die Rolle bleibt Obergrenze (Leser schreiben nie).
    "ALTER TABLE user_houses ADD COLUMN module text, ADD COLUMN write boolean NOT NULL DEFAULT false",
    # was bisher zugewiesen war, gilt weiter für alles: jedes Modul, bearbeiten
    f"""
    INSERT INTO user_houses (user_id, house_id, module, write)
    SELECT h.user_id, h.house_id, m.module, true FROM user_houses h CROSS JOIN unnest(ARRAY[{_LIST}]) AS m(module)
    WHERE h.module IS NULL
    """,
    "DELETE FROM user_houses WHERE module IS NULL",
    "ALTER TABLE user_houses ALTER COLUMN module SET NOT NULL",
    "ALTER TABLE user_houses ADD PRIMARY KEY (user_id, house_id, module)",
    f"ALTER TABLE user_houses ADD CONSTRAINT user_houses_module CHECK (module IN ({_LIST}))",
]

DOWNGRADE: list[str] = [
    # zurück auf eine Zeile je Haus: Ein Haus mit irgendeinem Recht ist danach wieder ganz zugewiesen
    """
    DELETE FROM user_houses a USING user_houses b
    WHERE a.user_id = b.user_id AND a.house_id = b.house_id AND a.module > b.module
    """,
    "ALTER TABLE user_houses DROP CONSTRAINT IF EXISTS user_houses_module",
    "ALTER TABLE user_houses DROP CONSTRAINT user_houses_pkey",
    "ALTER TABLE user_houses DROP COLUMN module, DROP COLUMN write",
    "ALTER TABLE user_houses ADD PRIMARY KEY (user_id, house_id)",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
