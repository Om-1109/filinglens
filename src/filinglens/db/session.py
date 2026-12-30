"""The database connection."""

from sqlalchemy import Engine, create_engine, make_url
from sqlalchemy.exc import ArgumentError

from filinglens.config import Settings
from filinglens.errors import ConfigError


def make_engine(settings: Settings) -> Engine:
    if settings.database_url is None:
        raise ConfigError("FILINGLENS_DATABASE_URL is not set, see .env.example")
    # No message has a part of the URL: it can be a part of the password.
    try:
        url = make_url(settings.database_url)
    except (ArgumentError, ValueError):
        raise ConfigError("FILINGLENS_DATABASE_URL is not a valid URL, see .env.example") from None
    if url.drivername != "postgresql+psycopg":
        raise ConfigError("FILINGLENS_DATABASE_URL must start with postgresql+psycopg://")
    if "@" in (url.host or ""):
        # The rest of the password is taken for the host, and a failed connection would show it.
        raise ConfigError('in the password of FILINGLENS_DATABASE_URL, write "%40" for "@"')
    return create_engine(
        url,
        # An error message must not hold the rows that were sent: they have the filing's text.
        hide_parameters=True,
        # A worker is busy for minutes between two queries, and Postgres may restart meanwhile.
        pool_pre_ping=True,
    )
