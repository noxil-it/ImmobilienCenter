"""Ausbau nach der Erstbefüllung: Abrechnung, Buchungen, Stammdaten, Zähler, Änderungsprotokoll

Revision ID: 0004
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

KEYS = "('flaeche', 'personen', 'einheiten', 'verbrauch', 'mea', 'direkt')"

UPGRADE = [
    # ---------------------------------------------------------------- Abrechnung
    # Personen im Haushalt ab einem Datum (wie die Mietstände); leases.persons ist der Stand von heute
    """
    CREATE TABLE lease_occupancy (
      lease_id   bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
      valid_from date NOT NULL,
      persons    integer NOT NULL CHECK (persons >= 0),
      PRIMARY KEY (lease_id, valid_from)
    )
    """,
    "INSERT INTO lease_occupancy (lease_id, valid_from, persons) SELECT id, start_on, persons FROM leases",
    # Zeitanteile nach Tagen oder nach Monaten; Personenzahl, mit der Leerstand beim Schlüssel „Personen“ zählt
    "ALTER TABLE nk_statements ADD COLUMN time_mode text NOT NULL DEFAULT 'tage' CHECK (time_mode IN ('tage', 'monate'))",
    "ALTER TABLE nk_statements ADD COLUMN vacancy_persons integer NOT NULL DEFAULT 0 CHECK (vacancy_persons >= 0)",
    # nacherfasst: Ergebnis wie verschickt eingetragen, nicht gerechnet
    "ALTER TABLE nk_statements ADD COLUMN manual boolean NOT NULL DEFAULT false",
    # Neuberechnung der Vorauszahlung: erwartete Erhöhung in Prozent, neuer Betrag ab diesem Datum (leer: keine)
    "ALTER TABLE nk_statements ADD COLUMN advance_pct numeric(5,2) NOT NULL DEFAULT 0",
    "ALTER TABLE nk_statements ADD COLUMN advance_from date",
    # Position nur für diese Wohnungen; ohne Zeilen: für alle
    """
    CREATE TABLE nk_position_units (
      position_id bigint NOT NULL REFERENCES nk_positions(id) ON DELETE CASCADE,
      unit_id     bigint NOT NULL REFERENCES units(id) ON DELETE CASCADE,
      PRIMARY KEY (position_id, unit_id)
    )
    """,
    # Verbrauch oder Betrag eines Mietverhältnisses aus einer Zwischenablesung; der Rest der Wohnung verteilt sich
    # nach Zeit auf die übrigen
    """
    CREATE TABLE nk_lease_values (
      position_id bigint NOT NULL REFERENCES nk_positions(id) ON DELETE CASCADE,
      lease_id    bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
      value       numeric(14,3) NOT NULL,
      PRIMARY KEY (position_id, lease_id)
    )
    """,
    # Art des Zählers, aus dessen Ständen der Verbrauch einer Position kommt
    "ALTER TABLE nk_positions ADD COLUMN meter_kind text NOT NULL DEFAULT ''",
    # Umlageschlüssel einer Kostenart für ein Haus, abweichend vom Katalog
    f"""
    CREATE TABLE house_cost_keys (
      house_id     bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      cost_type_id bigint NOT NULL REFERENCES cost_types(id) ON DELETE CASCADE,
      dist_key     text NOT NULL CHECK (dist_key IN {KEYS}),
      PRIMARY KEY (house_id, cost_type_id)
    )
    """,
    # wird über die Heizkostenabrechnung eines Abrechners verteilt (Heizöl, Wartung, Gebühren): keine eigene Position
    "ALTER TABLE cost_types ADD COLUMN heating boolean NOT NULL DEFAULT false",
    "ALTER TABLE nk_results ADD COLUMN advance_new numeric(12,2)",  # vorgeschlagene Vorauszahlung je Monat

    # ---------------------------------------------------------------- Buchungen
    # Teile eines Belegs mit mehreren Kostenarten: Nummer der ersten Buchung der Gruppe
    "ALTER TABLE bookings ADD COLUMN split_of bigint REFERENCES bookings(id) ON DELETE SET NULL",
    "ALTER TABLE bookings ADD COLUMN document_page integer CHECK (document_page > 0)",  # Seite im Beleg
    "CREATE INDEX bookings_split ON bookings (split_of) WHERE split_of IS NOT NULL",
    # weitere Belege einer Buchung (Korrekturrechnung, Änderungsbescheid); der erste steht an der Buchung selbst
    """
    CREATE TABLE booking_documents (
      booking_id  bigint NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
      document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      page        integer CHECK (page > 0),
      PRIMARY KEY (booking_id, document_id)
    )
    """,
    # Mahnstufe eines nicht gezahlten Monats (0 keine, 1–3 Mahnung, 4 gerichtlich)
    "ALTER TABLE rent_unpaid ADD COLUMN level integer NOT NULL DEFAULT 0 CHECK (level BETWEEN 0 AND 4)",
    "ALTER TABLE rent_unpaid ADD COLUMN note text NOT NULL DEFAULT ''",
    # Forderungen gegen Mieter und frühere Mieter außerhalb der laufenden Miete
    """
    CREATE TABLE claims (
      id           bigserial PRIMARY KEY,
      house_id     bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      unit_id      bigint REFERENCES units(id) ON DELETE SET NULL,
      lease_id     bigint REFERENCES leases(id) ON DELETE SET NULL,
      debtor       text NOT NULL,
      kind         text NOT NULL CHECK (kind IN ('miete', 'nebenkosten', 'verfahren', 'schaden', 'sonstiges')),
      label        text NOT NULL DEFAULT '',
      amount       numeric(12,2) NOT NULL CHECK (amount > 0),
      paid         numeric(12,2) NOT NULL DEFAULT 0,
      due_on       date,
      level        integer NOT NULL DEFAULT 0 CHECK (level BETWEEN 0 AND 4),
      reference    text NOT NULL DEFAULT '',        -- Aktenzeichen, Gericht
      note         text NOT NULL DEFAULT '',
      closed_on    date,                            -- erledigt (bezahlt oder ausgebucht)
      written_off  boolean NOT NULL DEFAULT false,  -- ausgebucht: nicht mehr einbringlich
      statement_id bigint REFERENCES nk_statements(id) ON DELETE CASCADE,  -- aus dieser Abrechnung entstanden
      document_id  bigint REFERENCES documents(id) ON DELETE SET NULL,
      created_by   bigint REFERENCES users(id) ON DELETE SET NULL,
      created_at   timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX claims_open ON claims (house_id) WHERE closed_on IS NULL",

    # ---------------------------------------------------------------- Haus
    "ALTER TABLE houses ADD COLUMN land_register text NOT NULL DEFAULT ''",   # Grundbuch: Blatt, Flur, Flurstück
    "ALTER TABLE houses ADD COLUMN plot_area numeric(10,2)",                  # Grundstück in m²
    "ALTER TABLE houses ADD COLUMN tax_value numeric(14,2)",                  # Grundsteuerwert / Einheitswert
    "ALTER TABLE houses ADD COLUMN tax_base numeric(12,2)",                   # Grundsteuermessbetrag
    "ALTER TABLE houses ADD COLUMN tax_ref text NOT NULL DEFAULT ''",         # Aktenzeichen des Finanzamts
    "ALTER TABLE houses ADD COLUMN energy_kind text NOT NULL DEFAULT ''",     # Bedarfs- oder Verbrauchsausweis
    "ALTER TABLE houses ADD COLUMN energy_issued date",
    "ALTER TABLE houses ADD COLUMN energy_valid date",
    "ALTER TABLE houses ADD COLUMN heating text NOT NULL DEFAULT ''",         # Heizungsart
    "ALTER TABLE houses ADD COLUMN purchase_note text NOT NULL DEFAULT ''",   # „180.000 DM“, Schenkung, Erbfall
    "ALTER TABLE houses ADD COLUMN stats_from date",                          # „Gesamt“ der Auswertung ab hier
    # Eigentümer und Vermieter im Zeitverlauf; zugleich Absender der Abrechnungen dieses Zeitraums
    """
    CREATE TABLE house_owners (
      id         bigserial PRIMARY KEY,
      house_id   bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      name       text NOT NULL,
      role       text NOT NULL DEFAULT 'eigentum' CHECK (role IN ('eigentum', 'niessbrauch', 'verwaltung')),
      valid_from date,
      valid_to   date,
      street     text NOT NULL DEFAULT '',
      zip        text NOT NULL DEFAULT '',
      city       text NOT NULL DEFAULT '',
      phone      text NOT NULL DEFAULT '',
      email      text NOT NULL DEFAULT '',
      iban       text NOT NULL DEFAULT '',
      bank       text NOT NULL DEFAULT '',
      sender     boolean NOT NULL DEFAULT true,    -- als Absender der Abrechnungen verwenden
      note       text NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX house_owners_house ON house_owners (house_id, valid_from)",

    # ---------------------------------------------------------------- Wohnung
    "ALTER TABLE units ADD COLUMN kind text NOT NULL DEFAULT 'wohnung' "
    "CHECK (kind IN ('wohnung', 'gewerbe', 'garage', 'stellplatz', 'keller', 'sonstiges'))",
    "ALTER TABLE units ADD COLUMN parent_id bigint REFERENCES units(id) ON DELETE SET NULL",  # Nebenobjekt von
    "ALTER TABLE units ADD COLUMN area_alloc numeric(8,2)",  # Umlagefläche, wenn sie von der Vertragsfläche abweicht

    # ---------------------------------------------------------------- Mietverhältnis
    "ALTER TABLE leases ADD COLUMN start_unknown boolean NOT NULL DEFAULT false",  # Vorgänger ohne Vertragsdaten
    "ALTER TABLE leases ADD COLUMN iban text NOT NULL DEFAULT ''",
    "ALTER TABLE leases ADD COLUMN bank text NOT NULL DEFAULT ''",
    "ALTER TABLE leases ADD COLUMN new_address text NOT NULL DEFAULT ''",          # Anschrift nach dem Auszug
    "ALTER TABLE leases ADD COLUMN terminated_on date",                            # Kündigung vom
    "ALTER TABLE leases ADD COLUMN terminated_by text NOT NULL DEFAULT '' "
    "CHECK (terminated_by IN ('', 'mieter', 'vermieter', 'einvernehmlich'))",
    "ALTER TABLE leases ADD COLUMN end_reason text NOT NULL DEFAULT ''",
    "ALTER TABLE leases ADD COLUMN min_term_until date",                           # Kündigungsausschluss bis
    "ALTER TABLE leases ADD COLUMN legal_ref text NOT NULL DEFAULT ''",            # Rechtsstreit: Gericht, Aktenzeichen
    "ALTER TABLE leases ADD COLUMN deposit_kind text NOT NULL DEFAULT '' "
    "CHECK (deposit_kind IN ('', 'bar', 'sparbuch', 'verpfaendet', 'kautionskonto', 'buergschaft'))",
    "ALTER TABLE leases ADD COLUMN deposit_account text NOT NULL DEFAULT ''",
    "ALTER TABLE leases ADD COLUMN deposit_received_on date",
    "ALTER TABLE leases ADD COLUMN deposit_interest numeric(12,2)",
    "ALTER TABLE leases ADD COLUMN deposit_returned_on date",
    "ALTER TABLE leases ADD COLUMN deposit_returned numeric(12,2)",
    # Personen des Mietverhältnisses: Vertragspartner und Mitbewohner
    """
    CREATE TABLE tenants (
      id        bigserial PRIMARY KEY,
      lease_id  bigint NOT NULL REFERENCES leases(id) ON DELETE CASCADE,
      name      text NOT NULL,
      born_on   date,
      phone     text NOT NULL DEFAULT '',
      email     text NOT NULL DEFAULT '',
      party     boolean NOT NULL DEFAULT true,     -- Vertragspartner
      note      text NOT NULL DEFAULT '',          -- früherer Name, Auszug
      sort      integer NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX tenants_lease ON tenants (lease_id, sort)",
    # weiterer Bestandteil der Miete (Garage, Stellplatz, Gewerbeanteil, Pauschale); zählt zur Kaltmiete
    "ALTER TABLE lease_terms ADD COLUMN extra numeric(12,2) NOT NULL DEFAULT 0",
    "ALTER TABLE lease_terms ADD COLUMN extra_label text NOT NULL DEFAULT ''",
    "ALTER TABLE lease_terms ADD COLUMN document_id bigint REFERENCES documents(id) ON DELETE SET NULL",
    "ALTER TABLE documents ADD COLUMN lease_id bigint REFERENCES leases(id) ON DELETE SET NULL",
    "CREATE INDEX documents_lease ON documents (lease_id) WHERE lease_id IS NOT NULL",
    "ALTER TABLE reminders ADD COLUMN unit_id bigint REFERENCES units(id) ON DELETE CASCADE",
    "ALTER TABLE reminders ADD COLUMN document_id bigint REFERENCES documents(id) ON DELETE SET NULL",

    # ---------------------------------------------------------------- Zähler
    """
    CREATE TABLE meters (
      id               bigserial PRIMARY KEY,
      house_id         bigint NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
      unit_id          bigint REFERENCES units(id) ON DELETE CASCADE,   -- NULL: Zähler des Hauses
      kind             text NOT NULL CHECK (kind IN ('wasser_kalt', 'wasser_warm', 'gas', 'strom', 'waerme',
                                                     'heizkosten', 'sonstiges')),
      label            text NOT NULL DEFAULT '',     -- „Küche“, „Allgemeinstrom“
      number           text NOT NULL DEFAULT '',     -- Zählernummer
      unit             text NOT NULL DEFAULT '',     -- m³, kWh, Einheiten
      installed_on     date,
      removed_on       date,                         -- ausgebaut; die Stände bleiben
      calibrated_until date,                         -- Ende der Eichfrist
      note             text NOT NULL DEFAULT '',
      sort             integer NOT NULL DEFAULT 0,
      created_at       timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX meters_house ON meters (house_id, unit_id)",
    """
    CREATE TABLE meter_readings (
      id          bigserial PRIMARY KEY,
      meter_id    bigint NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
      read_on     date NOT NULL,
      value       numeric(14,3) NOT NULL CHECK (value >= 0),
      note        text NOT NULL DEFAULT '',          -- Zwischenablesung, Zählerwechsel, geschätzt
      document_id bigint REFERENCES documents(id) ON DELETE SET NULL,
      created_by  bigint REFERENCES users(id) ON DELETE SET NULL,
      created_at  timestamptz NOT NULL DEFAULT now(),
      UNIQUE (meter_id, read_on)
    )
    """,

    # ---------------------------------------------------------------- Änderungsprotokoll
    """
    CREATE TABLE audit_log (
      id        bigserial PRIMARY KEY,
      at        timestamptz NOT NULL DEFAULT now(),
      user_id   bigint REFERENCES users(id) ON DELETE SET NULL,
      username  text NOT NULL DEFAULT '',            -- bleibt, auch wenn das Konto gelöscht wird
      action    text NOT NULL,                       -- lesbar: „Buchung geändert“
      path      text NOT NULL,
      status    integer NOT NULL,
      client    text NOT NULL DEFAULT '',
      details   text NOT NULL DEFAULT ''             -- die übermittelten Felder, gekürzt; ohne Kennwörter
    )
    """,
    "CREATE INDEX audit_log_at ON audit_log (at DESC)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS audit_log, meter_readings, meters, tenants, house_owners, claims, booking_documents, "
    "house_cost_keys, nk_lease_values, nk_position_units, lease_occupancy",
    "ALTER TABLE reminders DROP COLUMN IF EXISTS unit_id, DROP COLUMN IF EXISTS document_id",
    "ALTER TABLE documents DROP COLUMN IF EXISTS lease_id",
    "ALTER TABLE lease_terms DROP COLUMN IF EXISTS extra, DROP COLUMN IF EXISTS extra_label, DROP COLUMN IF EXISTS document_id",
    "ALTER TABLE leases DROP COLUMN IF EXISTS start_unknown, DROP COLUMN IF EXISTS iban, DROP COLUMN IF EXISTS bank, "
    "DROP COLUMN IF EXISTS new_address, DROP COLUMN IF EXISTS terminated_on, DROP COLUMN IF EXISTS terminated_by, "
    "DROP COLUMN IF EXISTS end_reason, DROP COLUMN IF EXISTS min_term_until, DROP COLUMN IF EXISTS legal_ref, "
    "DROP COLUMN IF EXISTS deposit_kind, DROP COLUMN IF EXISTS deposit_account, DROP COLUMN IF EXISTS deposit_received_on, "
    "DROP COLUMN IF EXISTS deposit_interest, DROP COLUMN IF EXISTS deposit_returned_on, DROP COLUMN IF EXISTS deposit_returned",
    "ALTER TABLE units DROP COLUMN IF EXISTS kind, DROP COLUMN IF EXISTS parent_id, DROP COLUMN IF EXISTS area_alloc",
    "ALTER TABLE houses DROP COLUMN IF EXISTS land_register, DROP COLUMN IF EXISTS plot_area, DROP COLUMN IF EXISTS tax_value, "
    "DROP COLUMN IF EXISTS tax_base, DROP COLUMN IF EXISTS tax_ref, DROP COLUMN IF EXISTS energy_kind, "
    "DROP COLUMN IF EXISTS energy_issued, DROP COLUMN IF EXISTS energy_valid, DROP COLUMN IF EXISTS heating, "
    "DROP COLUMN IF EXISTS purchase_note, DROP COLUMN IF EXISTS stats_from",
    "ALTER TABLE rent_unpaid DROP COLUMN IF EXISTS level, DROP COLUMN IF EXISTS note",
    "ALTER TABLE bookings DROP COLUMN IF EXISTS split_of, DROP COLUMN IF EXISTS document_page",
    "ALTER TABLE nk_results DROP COLUMN IF EXISTS advance_new",
    "ALTER TABLE cost_types DROP COLUMN IF EXISTS heating",
    "ALTER TABLE nk_positions DROP COLUMN IF EXISTS meter_kind",
    "ALTER TABLE nk_statements DROP COLUMN IF EXISTS time_mode, DROP COLUMN IF EXISTS vacancy_persons, "
    "DROP COLUMN IF EXISTS manual, DROP COLUMN IF EXISTS advance_pct, DROP COLUMN IF EXISTS advance_from",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
