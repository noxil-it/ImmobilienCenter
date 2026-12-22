"""Mieter-Bereich: Zugänge für Mieter, eigene Zähler, Nachrichten und Mitteilungen

Revision ID: 0014
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

KINDS = ("wasser_kalt", "wasser_warm", "gas", "strom", "waerme", "heizkosten", "einspeisung", "heizoel", "sonstiges")
_KINDS = ", ".join(f"'{kind}'" for kind in KINDS)
TOPICS = ("allgemein", "schaden", "abrechnung", "vertrag", "zaehler")
_TOPICS = ", ".join(f"'{topic}'" for topic in TOPICS)

UPGRADE: list[str] = [
    # Rolle Mieter: unter allen anderen, sie öffnet nur den Mieter-Bereich (/mein)
    "ALTER TABLE users DROP CONSTRAINT users_role_check",
    "ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('leser', 'verwalter', 'admin', 'mieter'))",
    # ein Zugang gehört zu einem oder mehreren Mietverhältnissen (Wohnung und Garage, Umzug im Haus)
    """
    CREATE TABLE user_leases (
        user_id    bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        lease_id   bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, lease_id)
    )
    """,
    "CREATE INDEX user_leases_lease ON user_leases (lease_id)",
    # Ablesungen, die ein Mieter gemeldet hat
    "ALTER TABLE meter_readings ADD COLUMN by_tenant boolean NOT NULL DEFAULT false",
    # eigene Zähler des Mieters (Strom, Gas beim Versorger): gehören zum Mietverhältnis, die Verwaltung sieht sie nicht
    f"""
    CREATE TABLE tenant_meters (
        id         bigserial PRIMARY KEY,
        lease_id   bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
        kind       text NOT NULL CHECK (kind IN ({_KINDS})),
        label      text NOT NULL DEFAULT '',
        number     text NOT NULL DEFAULT '',
        unit       text NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX tenant_meters_lease ON tenant_meters (lease_id)",
    """
    CREATE TABLE tenant_meter_readings (
        id         bigserial PRIMARY KEY,
        meter_id   bigint NOT NULL REFERENCES tenant_meters(id) ON DELETE CASCADE,
        read_on    date NOT NULL,
        value      numeric(14,3) NOT NULL CHECK (value >= 0),
        note       text NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (meter_id, read_on)
    )
    """,
    # Nachrichten: ein Anliegen je Thema, darin die Nachrichten beider Seiten. gelesen: *_seen_at
    f"""
    CREATE TABLE tenant_threads (
        id             bigserial PRIMARY KEY,
        lease_id       bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
        subject        text NOT NULL CHECK (subject <> ''),
        topic          text NOT NULL DEFAULT 'allgemein' CHECK (topic IN ({_TOPICS})),
        closed_at      timestamptz,
        tenant_seen_at timestamptz,
        staff_seen_at  timestamptz,
        created_at     timestamptz NOT NULL DEFAULT now(),
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX tenant_threads_lease ON tenant_threads (lease_id, updated_at DESC)",
    """
    CREATE TABLE tenant_messages (
        id          bigserial PRIMARY KEY,
        thread_id   bigint NOT NULL REFERENCES tenant_threads(id) ON DELETE CASCADE,
        from_tenant boolean NOT NULL,
        user_id     bigint REFERENCES users(id) ON DELETE SET NULL,
        author      text NOT NULL DEFAULT '',
        body        text NOT NULL CHECK (body <> ''),
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX tenant_messages_thread ON tenant_messages (thread_id, created_at)",
    # Mitteilungen der Verwaltung an die Mieter eines Hauses (house_id NULL: aller Häuser)
    """
    CREATE TABLE notices (
        id           bigserial PRIMARY KEY,
        house_id     bigint REFERENCES houses(id) ON DELETE CASCADE,
        title        text NOT NULL CHECK (title <> ''),
        body         text NOT NULL DEFAULT '',
        important    boolean NOT NULL DEFAULT false,
        published_on date NOT NULL DEFAULT current_date,
        expires_on   date,
        created_by   bigint REFERENCES users(id) ON DELETE SET NULL,
        created_at   timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX notices_house ON notices (house_id, published_on DESC)",
    """
    CREATE TABLE notice_reads (
        notice_id bigint NOT NULL REFERENCES notices(id) ON DELETE CASCADE,
        lease_id  bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
        read_at   timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (notice_id, lease_id)
    )
    """,
]

DOWNGRADE: list[str] = [
    "DROP TABLE notice_reads",
    "DROP TABLE notices",
    "DROP TABLE tenant_messages",
    "DROP TABLE tenant_threads",
    "DROP TABLE tenant_meter_readings",
    "DROP TABLE tenant_meters",
    "ALTER TABLE meter_readings DROP COLUMN by_tenant",
    "DROP TABLE user_leases",
    "DELETE FROM users WHERE role = 'mieter'",
    "ALTER TABLE users DROP CONSTRAINT users_role_check",
    "ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('leser', 'verwalter', 'admin'))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
