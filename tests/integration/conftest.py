"""Fixtures for tests against a real Postgres 17 + pgvector (Testcontainers).

Every test in this directory is marked `db` and needs Docker. One container is started per
session; the schema is migrated once with Alembic, and each test runs inside a transaction
that is rolled back, so tests never see each other's rows.
"""

from collections.abc import Iterator, Mapping
from pathlib import Path

import pgvector.sqlalchemy  # noqa: F401  (registers the `vector` type for reflection)
import pytest
from alembic import command
from dbutil import Rows, alembic_config
from sqlalchemy import Connection, Engine, MetaData, Table, create_engine
from testcontainers.community.postgres import PostgresContainer

PG_IMAGE = "pgvector/pgvector:0.8.7-pg17"  # same image as docker-compose.yml
_DB_DIR = Path(__file__).parent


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
