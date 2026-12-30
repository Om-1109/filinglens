"""The database connection."""

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import ArgumentError

from filinglens.config import Settings
from filinglens.errors import ConfigError


def make_engine(settings: Settings) -> Engine:
    if settings.database_url is None:
        raise ConfigError("FILINGLENS_DATABASE_URL is not set, see .env.example")
    try:
        return create_engine(
            settings.database_url,
            # An error message must not hold the rows that were sent: they have the filing's text.
            hide_parameters=True,
            # A worker is busy for minutes between two queries, and Postgres may restart meanwhile.
            pool_pre_ping=True,
        )
    except ArgumentError:
        # Without the URL: it can hold a password.
        raise ConfigError("FILINGLENS_DATABASE_URL is not a valid URL, see .env.example") from None
