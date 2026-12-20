from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings
from app.logsetup import setup_logging

setup_logging(get_settings().log_level)

# Migrationen sind handgeschriebenes SQL (generierte tsvector-Spalte), deshalb kein Autogenerate.
target_metadata = None


def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline-Modus wird nicht unterstützt")
run_migrations_online()
