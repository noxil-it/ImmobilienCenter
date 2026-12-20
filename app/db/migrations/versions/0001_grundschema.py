"""Grundschema: Benutzer, Häuser, Wohnungen, Mietverträge, Buchungen, Nebenkosten, Speicherorte, Dokumente

Revision ID: 0001
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Umlageschlüssel einer Kostenposition (app/nk.py)
KEYS = "('flaeche', 'personen', 'einheiten', 'verbrauch', 'mea', 'direkt')"
# Arten von Buchungen (app/ledger.py): Einnahmen positiv, Ausgaben negativ
CATEGORIES = ("('miete', 'nk_nachzahlung', 'sonstige_einnahme', 'betriebskosten', 'instandhaltung', "
              "'modernisierung', 'reparatur', 'verwaltung', 'nk_erstattung', 'sonstige_ausgabe')")

UPGRADE = [
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    """
    CREATE TABLE users (
      id            bigserial PRIMARY KEY,
      username      text UNIQUE NOT NULL,          -- klein geschrieben
      display_name  text NOT NULL,
      email         text,
      password_hash text NOT NULL,
      role          text NOT NULL CHECK (role IN ('leser', 'verwalter', 'admin')),
      active        boolean NOT NULL DEFAULT true,
      must_change_password boolean NOT NULL DEFAULT false,
      theme         text NOT NULL DEFAULT '',      -- system | light | dark; leer: noch nichts gewählt
      created_at    timestamptz NOT NULL DEFAULT now(),
      last_login_at timestamptz
    )
    """,
    """
    CREATE TABLE sessions (
      token_hash   text PRIMARY KEY,               -- SHA-256 des Cookie-Werts
      user_id      bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      csrf_token   text NOT NULL,
      created_at   timestamptz NOT NULL DEFAULT now(),
      last_seen_at timestamptz NOT NULL DEFAULT now(),
      expires_at   timestamptz NOT NULL
    )
    """,
    "CREATE INDEX sessions_user ON sessions (user_id)",
    # Stammdaten der Verwaltung (Absender der Abrechnungen, Bankverbindung) und Schalter
    "CREATE TABLE settings (key text PRIMARY KEY, value text NOT NULL)",
    """
    CREATE TABLE houses (
      id             bigserial PRIMARY KEY,
      name           text NOT NULL,                -- Anzeigename, meist Straße und Hausnummer
      street         text NOT NULL DEFAULT '',
      zip            text NOT NULL DEFAULT '',
      city           text NOT NULL DEFAULT '',
      year_built     integer,
      purchased_on   date,
      purchase_price numeric(14,2),
      notes          text NOT NULL DEFAULT '',
      created_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE units (
      id         bigserial PRIMARY KEY,
      house_id   bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      label      text NOT NULL,                    -- „WE 3“
      position   text NOT NULL DEFAULT '',         -- Lage: „2. OG links“
      area       numeric(8,2) NOT NULL DEFAULT 0,  -- Wohnfläche in m²
      rooms      numeric(4,1),
      features   text NOT NULL DEFAULT '',         -- Balkon, Einbauküche …
      extras     text NOT NULL DEFAULT '',         -- Kellerabteil, Stellplatz …
      mea        numeric(10,3),                    -- Miteigentumsanteile, falls danach umgelegt wird
      sort       integer NOT NULL DEFAULT 0,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (house_id, label)
    )
    """,
    """
    CREATE TABLE leases (
      id            bigserial PRIMARY KEY,
      unit_id       bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      tenant        text NOT NULL,
      email         text NOT NULL DEFAULT '',
      phone         text NOT NULL DEFAULT '',
      persons       integer NOT NULL DEFAULT 1 CHECK (persons >= 0),
      start_on      date NOT NULL,
      end_on        date,                          -- letzter Tag des Mietverhältnisses; NULL: läuft
      deposit       numeric(12,2),
      deposit_note  text NOT NULL DEFAULT '',
      rent_type     text NOT NULL DEFAULT 'standard' CHECK (rent_type IN ('standard', 'index', 'staffel')),
      notice_months integer NOT NULL DEFAULT 3,
      notes         text NOT NULL DEFAULT '',
      created_at    timestamptz NOT NULL DEFAULT now(),
      CHECK (end_on IS NULL OR end_on >= start_on)
    )
    """,
    "CREATE INDEX leases_unit ON leases (unit_id, start_on)",
    # Miete ab einem Datum; die erste Zeile gilt ab Mietbeginn, jede Anpassung ist eine weitere
    """
    CREATE TABLE lease_terms (
      id         bigserial PRIMARY KEY,
      lease_id   bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
      valid_from date NOT NULL,
      cold       numeric(12,2) NOT NULL DEFAULT 0, -- Kaltmiete
      nk         numeric(12,2) NOT NULL DEFAULT 0, -- Vorauszahlung Nebenkosten
      heat       numeric(12,2) NOT NULL DEFAULT 0, -- Vorauszahlung Heizkosten
      note       text NOT NULL DEFAULT '',
      UNIQUE (lease_id, valid_from)
    )
    """,
    f"""
    CREATE TABLE cost_types (
      id       bigserial PRIMARY KEY,
      name     text UNIQUE NOT NULL,
      dist_key text NOT NULL DEFAULT 'flaeche' CHECK (dist_key IN {KEYS}),
      allocable boolean NOT NULL DEFAULT true,     -- umlagefähig
      builtin  boolean NOT NULL DEFAULT false,     -- aus dem Katalog der Betriebskostenverordnung
      active   boolean NOT NULL DEFAULT true,
      sort     integer NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE shares (
      id            bigserial PRIMARY KEY,
      name          text NOT NULL,
      host          text NOT NULL,
      share         text NOT NULL,
      subfolder     text NOT NULL DEFAULT '',      -- mit "/"
      domain        text NOT NULL DEFAULT '',
      username      text NOT NULL DEFAULT '',
      password_enc  text NOT NULL DEFAULT '',      -- verschlüsselt mit SETTINGS_KEY (shared/secretbox.py)
      purpose       text NOT NULL DEFAULT 'haeuser' CHECK (purpose IN ('haeuser', 'eingang', 'belege')),
      writable      boolean NOT NULL DEFAULT false,
      fulltext      boolean NOT NULL DEFAULT true,
      ocr           boolean NOT NULL DEFAULT true,
      auto_assign   boolean NOT NULL DEFAULT true,
      recursive     boolean NOT NULL DEFAULT true,
      interval_min  integer NOT NULL DEFAULT 15 CHECK (interval_min >= 1),
      status        text NOT NULL DEFAULT 'neu' CHECK (status IN ('neu', 'ok', 'fehler')),
      status_text   text NOT NULL DEFAULT '',
      file_count    integer NOT NULL DEFAULT 0,
      folder_count  integer NOT NULL DEFAULT 0,
      last_scan_at  timestamptz,
      scan_requested boolean NOT NULL DEFAULT true,
      created_at    timestamptz NOT NULL DEFAULT now()
    )
    """,
    # Ordner auf oberster Ebene einer Freigabe und das Haus, zu dem ihre Dateien gehören
    """
    CREATE TABLE share_folders (
      id       bigserial PRIMARY KEY,
      share_id bigint NOT NULL REFERENCES shares(id) ON DELETE CASCADE,
      folder   text NOT NULL,
      house_id bigint REFERENCES houses(id) ON DELETE SET NULL,
      manual   boolean NOT NULL DEFAULT false,     -- von Hand zugeordnet: der Abgleich ändert es nicht mehr
      UNIQUE (share_id, folder)
    )
    """,
    """
    CREATE TABLE documents (
      id          bigserial PRIMARY KEY,
      share_id    bigint REFERENCES shares(id) ON DELETE CASCADE,  -- NULL: hochgeladen oder hier erzeugt
      path        text NOT NULL,                   -- in der Freigabe mit "/"; sonst der Name der Datei in UPLOAD_DIR
      name        text NOT NULL,
      ext         text NOT NULL DEFAULT '',
      size_bytes  bigint NOT NULL DEFAULT 0,
      mtime       timestamptz,
      house_id    bigint REFERENCES houses(id) ON DELETE SET NULL,
      unit_id     bigint REFERENCES units(id) ON DELETE SET NULL,
      category    text NOT NULL DEFAULT 'sonstiges',
      doc_date    date,
      pages       integer NOT NULL DEFAULT 0,
      state       text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'ok', 'ocr', 'skipped', 'error')),
      error       text NOT NULL DEFAULT '',
      tries       integer NOT NULL DEFAULT 0,
      assigned    text NOT NULL DEFAULT '' CHECK (assigned IN ('', 'auto', 'manual')),
      category_manual boolean NOT NULL DEFAULT false,
      added_at    timestamptz NOT NULL DEFAULT now(),
      indexed_at  timestamptz,
      uploaded_by bigint REFERENCES users(id) ON DELETE SET NULL
    )
    """,
    "CREATE UNIQUE INDEX documents_share_path ON documents (share_id, path) WHERE share_id IS NOT NULL",
    "CREATE INDEX documents_house ON documents (house_id, unit_id)",
    "CREATE INDEX documents_state ON documents (state) WHERE state = 'pending'",
    "CREATE INDEX documents_name_trgm ON documents USING gin (name gin_trgm_ops)",
    """
    CREATE TABLE document_pages (
      document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      page        integer NOT NULL,
      body        text NOT NULL,
      tsv         tsvector GENERATED ALWAYS AS (to_tsvector('german', body)) STORED,
      PRIMARY KEY (document_id, page)
    )
    """,
    "CREATE INDEX document_pages_tsv ON document_pages USING gin (tsv)",
    # Bild der ersten Seite für die Vorschau (JPEG)
    """
    CREATE TABLE document_thumbs (
      document_id bigint PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
      image       bytea NOT NULL
    )
    """,
    f"""
    CREATE TABLE bookings (
      id           bigserial PRIMARY KEY,
      booked_on    date NOT NULL,
      house_id     bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      unit_id      bigint REFERENCES units(id) ON DELETE CASCADE,     -- NULL: betrifft das ganze Haus
      lease_id     bigint REFERENCES leases(id) ON DELETE SET NULL,
      category     text NOT NULL CHECK (category IN {CATEGORIES}),
      amount       numeric(12,2) NOT NULL,          -- Einnahme positiv, Ausgabe negativ
      rent_cold    numeric(12,2),                   -- nur bei „miete“: Anteile des Betrags
      rent_nk      numeric(12,2),
      rent_heat    numeric(12,2),
      rent_month   date,                            -- nur bei „miete“: der Monat, für den gezahlt wurde (Monatserster)
      label        text NOT NULL DEFAULT '',
      party        text NOT NULL DEFAULT '',        -- Zahler oder Empfänger
      cost_type_id bigint REFERENCES cost_types(id) ON DELETE SET NULL,
      document_id  bigint REFERENCES documents(id) ON DELETE SET NULL,
      created_by   bigint REFERENCES users(id) ON DELETE SET NULL,
      created_at   timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX bookings_house_date ON bookings (house_id, booked_on)",
    "CREATE INDEX bookings_unit_date ON bookings (unit_id, booked_on)",
    "CREATE UNIQUE INDEX bookings_rent_month ON bookings (lease_id, rent_month) WHERE category = 'miete' AND rent_month IS NOT NULL",
    """
    CREATE TABLE nk_statements (
      id           bigserial PRIMARY KEY,
      house_id     bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      period_start date NOT NULL,
      period_end   date NOT NULL,
      status       text NOT NULL DEFAULT 'entwurf' CHECK (status IN ('entwurf', 'abgeschlossen')),
      step         integer NOT NULL DEFAULT 2,     -- so weit ist der Entwurf (2 Kosten, 3 Verteilung, 4 Vorschau)
      advance_mode text NOT NULL DEFAULT 'soll' CHECK (advance_mode IN ('soll', 'ist')),
      opt_pdf      boolean NOT NULL DEFAULT true,  -- PDF je Mieter
      opt_receipts boolean NOT NULL DEFAULT true,  -- Belegübersicht als Anlage
      opt_store    boolean NOT NULL DEFAULT true,  -- im Ordner der Wohnung auf der Freigabe ablegen
      created_by   bigint REFERENCES users(id) ON DELETE SET NULL,
      created_at   timestamptz NOT NULL DEFAULT now(),
      finalized_at timestamptz,
      CHECK (period_end >= period_start),
      UNIQUE (house_id, period_start, period_end)
    )
    """,
    f"""
    CREATE TABLE nk_positions (
      id           bigserial PRIMARY KEY,
      statement_id bigint NOT NULL REFERENCES nk_statements(id) ON DELETE CASCADE,
      cost_type_id bigint REFERENCES cost_types(id) ON DELETE SET NULL,
      name         text NOT NULL,
      dist_key     text NOT NULL CHECK (dist_key IN {KEYS}),
      amount       numeric(12,2) NOT NULL DEFAULT 0,
      allocable    boolean NOT NULL DEFAULT true,
      document_id  bigint REFERENCES documents(id) ON DELETE SET NULL,
      sort         integer NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX nk_positions_statement ON nk_positions (statement_id, sort)",
    # Verbrauch (Schlüssel „verbrauch“) oder Betrag (Schlüssel „direkt“) einer Wohnung für eine Position
    """
    CREATE TABLE nk_values (
      position_id bigint NOT NULL REFERENCES nk_positions(id) ON DELETE CASCADE,
      unit_id     bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      value       numeric(14,3) NOT NULL DEFAULT 0,
      PRIMARY KEY (position_id, unit_id)
    )
    """,
    # Ergebnis je Mietverhältnis, festgehalten beim Abschließen
    """
    CREATE TABLE nk_results (
      id           bigserial PRIMARY KEY,
      statement_id bigint NOT NULL REFERENCES nk_statements(id) ON DELETE CASCADE,
      unit_id      bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      lease_id     bigint REFERENCES leases(id) ON DELETE SET NULL,
      tenant       text NOT NULL,
      days         integer NOT NULL,
      costs        numeric(12,2) NOT NULL,
      advances     numeric(12,2) NOT NULL,
      balance      numeric(12,2) NOT NULL,         -- positiv: Guthaben des Mieters
      document_id  bigint REFERENCES documents(id) ON DELETE SET NULL
    )
    """,
    "CREATE INDEX nk_results_statement ON nk_results (statement_id)",
    """
    CREATE TABLE reminders (
      id            bigserial PRIMARY KEY,
      title         text NOT NULL,
      due_on        date NOT NULL,
      house_id      bigint REFERENCES houses(id) ON DELETE CASCADE,
      repeat_months integer,                       -- wiederkehrend alle … Monate
      note          text NOT NULL DEFAULT '',
      done_at       timestamptz,
      created_at    timestamptz NOT NULL DEFAULT now()
    )
    """,
]

# Katalog nach § 2 Betriebskostenverordnung, mit üblichem Umlageschlüssel. Alles lässt sich in der Oberfläche
# umbenennen, abschalten und ergänzen.
COST_TYPES = [
    ("Grundsteuer", "flaeche", True), ("Wasser und Abwasser", "verbrauch", True),
    ("Heizung und Warmwasser", "direkt", True), ("Aufzug", "flaeche", True),
    ("Straßenreinigung", "flaeche", True), ("Müllabfuhr", "personen", True),
    ("Gebäudereinigung", "flaeche", True), ("Gartenpflege", "flaeche", True),
    ("Allgemeinstrom", "einheiten", True), ("Schornsteinfeger", "einheiten", True),
    ("Gebäudeversicherung", "flaeche", True), ("Haftpflichtversicherung", "flaeche", True),
    ("Hauswart", "flaeche", True), ("Kabel und Antenne", "einheiten", True),
    ("Wartung Rauchwarnmelder", "einheiten", True), ("Winterdienst", "flaeche", True),
    ("Kontoführung", "einheiten", False), ("Hausverwaltung", "einheiten", False),
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)
    for position, (name, key, allocable) in enumerate(COST_TYPES, start=1):
        op.execute(
            "INSERT INTO cost_types (name, dist_key, allocable, builtin, sort) VALUES "
            f"('{name}', '{key}', {'true' if allocable else 'false'}, true, {position * 10})"
        )


def downgrade() -> None:
    for table in ("reminders", "nk_results", "nk_values", "nk_positions", "nk_statements",
                  "bookings", "document_thumbs", "document_pages", "documents", "share_folders", "shares", "cost_types",
                  "lease_terms", "leases", "units", "houses", "settings", "sessions", "users"):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
