"""Arbeiten: Instandhaltung und Tätigkeiten je Haus, mit Rechnung, Dokumenten und Verzeichnissen

Revision ID: 0011
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

UPGRADE: list[str] = [
    """
    CREATE TABLE works (
      id         bigserial PRIMARY KEY,
      house_id   bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      unit_id    bigint REFERENCES units(id) ON DELETE SET NULL,      -- NULL: betrifft das ganze Haus
      done_on    date NOT NULL,
      kind       text NOT NULL DEFAULT 'instandhaltung' CHECK (kind IN ('instandhaltung', 'wartung', 'reparatur',
                 'modernisierung', 'pflege', 'verwaltung', 'sonstiges')),
      title      text NOT NULL CHECK (title <> ''),
      note       text NOT NULL DEFAULT '',
      external   boolean NOT NULL DEFAULT false,   -- Fremdleistung (Firma mit Rechnung) statt Eigenleistung
      party      text NOT NULL DEFAULT '',         -- wer: Firma oder Person
      -- Eigenleistung: Dauer in Stunden und der Stundensatz, wie er beim Eintragen galt. Der Satz steht am Eintrag,
      -- damit eine spätere Änderung der Vorgabe (settings: work_rate) alte Einträge nicht verändert.
      hours      numeric(8,2) CHECK (hours >= 0),
      rate       numeric(8,2) CHECK (rate >= 0),
      amount     numeric(12,2) CHECK (amount >= 0),                        -- Fremdleistung: Rechnungsbetrag
      invoice_id bigint REFERENCES documents(id) ON DELETE SET NULL,       -- Fremdleistung: die Rechnung
      booking_id bigint REFERENCES bookings(id) ON DELETE SET NULL,        -- als Ausgabe gebucht
      created_by bigint REFERENCES users(id) ON DELETE SET NULL,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX works_house_date ON works (house_id, done_on)",
    "CREATE INDEX works_date ON works (done_on)",
    # weitere Dokumente: Fotos, Angebote, Protokolle
    """
    CREATE TABLE work_documents (
      work_id     bigint NOT NULL REFERENCES works(id) ON DELETE CASCADE,
      document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      PRIMARY KEY (work_id, document_id)
    )
    """,
    "CREATE INDEX work_documents_document ON work_documents (document_id)",
    # Verzeichnisse, wie die Ordneransicht der Dokumente sie führt (/dokumente?ort=<root>&pfad=<folder>):
    # root ist die Nummer des Speicherorts oder 'ablage', folder der Pfad darin mit "/"
    """
    CREATE TABLE work_folders (
      work_id bigint NOT NULL REFERENCES works(id) ON DELETE CASCADE,
      root    text NOT NULL,
      folder  text NOT NULL,
      PRIMARY KEY (work_id, root, folder)
    )
    """,
]

DOWNGRADE: list[str] = [
    "DROP TABLE IF EXISTS work_folders",
    "DROP TABLE IF EXISTS work_documents",
    "DROP TABLE IF EXISTS works",
    "DELETE FROM settings WHERE key = 'work_rate'",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
