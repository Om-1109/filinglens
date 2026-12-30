"""Fixtures for tests against a real Postgres 17 + pgvector (Testcontainers).

Every test in this directory is marked `db` and needs Docker. One container is started per
session; the schema is migrated once with Alembic, and each test runs inside a transaction
that is rolled back, so tests never see each other's rows. A test that commits or starts
processes uses `own_engine` instead: a database of its own.
"""

from collections.abc import Iterator, Mapping
from itertools import count
from pathlib import Path

import pgvector.sqlalchemy  # noqa: F401  (registers the `vector` type for reflection)
import pytest
from alembic import command
from dbutil import Rows, alembic_config
from sqlalchemy import Connection, Engine, MetaData, Table, create_engine, make_url, text
from testcontainers.community.postgres import PostgresContainer

PG_IMAGE = "pgvector/pgvector:0.8.7-pg17"  # same image as docker-compose.yml
_DB_DIR = Path(__file__).parent
_numbers = count(1)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if _DB_DIR in item.path.parents:
            item.add_marker(pytest.mark.db)


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(PG_IMAGE, driver="psycopg") as container:
        yield container


@pytest.fixture(scope="session")
def database_url(postgres: PostgresContainer) -> str:
    return postgres.get_connection_url()


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    command.upgrade(alembic_config(database_url), "head")
    eng = create_engine(database_url)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def server(database_url: str) -> Iterator[Engine]:
    """For commands that Postgres refuses inside a transaction."""
    eng = create_engine(database_url, isolation_level="AUTOCOMMIT")
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def template(server: Engine, database_url: str) -> str:
    """The name of a migrated database that stays empty."""
    with server.connect() as connection:
        connection.execute(text("CREATE DATABASE migrated"))
    url = make_url(database_url).set(database="migrated")
    command.upgrade(alembic_config(url.render_as_string(hide_password=False)), "head")
    return "migrated"


@pytest.fixture
def own_engine(server: Engine, template: str) -> Iterator[Engine]:
    name = f"own_{next(_numbers)}"
    with server.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name} TEMPLATE {template}"))
    eng = create_engine(server.url.set(database=name))
    yield eng
    eng.dispose()
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture(scope="session")
def tables(engine: Engine) -> Mapping[str, Table]:
    metadata = MetaData()
    metadata.reflect(bind=engine)
    return metadata.tables


@pytest.fixture
def conn(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def rows(conn: Connection, tables: Mapping[str, Table]) -> Rows:
    return Rows(conn, tables)
