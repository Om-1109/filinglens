"""Alembic environment. Online mode only: every migration runs against a real database."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from filinglens.config import Settings
from filinglens.db.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _database_url() -> str:
    # A URL set on the Config (tests do this) wins over the environment.
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    url = Settings().database_url
    if not url:
        raise RuntimeError("FILINGLENS_DATABASE_URL is not set; cannot run migrations.")
    return url


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        # The metadata is only for `alembic check`; migrations are hand-written.
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            transaction_per_migration=True,
            compare_server_default=True,
            # CHECK constraints are ignored unless this plugin is named (it compares names only).
            autogenerate_plugins=["alembic.autogenerate.*", "alembic.ext.checkconstraint_byname"],
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline (--sql) migrations are not supported.")
run_migrations_online()
