"""Migration 0001: upgrade -> downgrade -> upgrade on a fresh database, plus index checks."""

from collections.abc import Iterator

import pytest
from alembic import command
from dbutil import alembic_config
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from testcontainers.community.postgres import PostgresContainer

APP_TABLES = {
    "companies",
    "documents",
    "pages",
    "chunks",
    "extracted_tables",
    "table_rows",
    "ingest_jobs",
}


@pytest.fixture
def fresh_db_url(postgres: PostgresContainer, database_url: str) -> Iterator[str]:
    """An empty database on the same container, separate from the session-migrated one."""
    admin = create_engine(database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS roundtrip"))
        c.execute(text("CREATE DATABASE roundtrip"))
    yield make_url(database_url).set(database="roundtrip").render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS roundtrip WITH (FORCE)"))
    admin.dispose()


def _app_tables(url: str) -> set[str]:
    eng = create_engine(url)
    try:
        return set(inspect(eng).get_table_names()) - {"alembic_version"}
    finally:
        eng.dispose()


def _current_revision(url: str) -> str | None:
    eng = create_engine(url)
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    finally:
        eng.dispose()


def test_upgrade_downgrade_upgrade(fresh_db_url: str) -> None:
    cfg = alembic_config(fresh_db_url)

    command.upgrade(cfg, "head")
    assert _app_tables(fresh_db_url) == APP_TABLES
    assert _current_revision(fresh_db_url) == "0001"

    command.downgrade(cfg, "base")
    assert _app_tables(fresh_db_url) == set()
    assert _current_revision(fresh_db_url) is None

    command.upgrade(cfg, "head")
    assert _app_tables(fresh_db_url) == APP_TABLES
    assert _current_revision(fresh_db_url) == "0001"


def test_vector_extension_installed(engine: Engine) -> None:
    with engine.connect() as c:
        ext = c.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'"))
        assert ext.scalar_one() == "vector"


def _indexdefs(engine: Engine, table: str) -> dict[str, str]:
    with engine.connect() as c:
        result = c.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = :t"), {"t": table}
        )
        return {name: definition for name, definition in result}


def test_chunk_indexes(engine: Engine) -> None:
    defs = _indexdefs(engine, "chunks")
    assert "USING gin (tsv)" in defs["ix_chunks_tsv"]
    assert "USING btree (document_id, page_no)" in defs["ix_chunks_document_id_page_no"]
    # No ANN index on embedding, per plan.
    assert not any("hnsw" in d or "ivfflat" in d or "embedding" in d for d in defs.values())


def test_table_rows_metric_index(engine: Engine) -> None:
    assert "USING btree (metric)" in _indexdefs(engine, "table_rows")["ix_table_rows_metric"]


def test_ingest_job_partial_indexes(engine: Engine) -> None:
    defs = _indexdefs(engine, "ingest_jobs")
    active = "WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]))"

    unique_active = defs["uq_ingest_jobs_active_document"]
    assert unique_active.startswith("CREATE UNIQUE INDEX")
    assert "(document_id)" in unique_active
    assert active in unique_active

    claim = defs["ix_ingest_jobs_next_run_at_active"]
    assert "(next_run_at)" in claim
    assert active in claim


def test_primary_keys_are_generated_always_identity(engine: Engine) -> None:
    with engine.connect() as c:
        result = c.execute(
            text(
                "SELECT table_name, data_type, is_identity, identity_generation"
                " FROM information_schema.columns"
                " WHERE table_schema = 'public' AND column_name = 'id'"
            )
        )
        found = {r.table_name: (r.data_type, r.is_identity, r.identity_generation) for r in result}
    assert found == {t: ("bigint", "YES", "ALWAYS") for t in APP_TABLES}


def test_every_table_has_created_at(engine: Engine) -> None:
    with engine.connect() as c:
        result = c.execute(
            text(
                "SELECT table_name, data_type, is_nullable, column_default"
                " FROM information_schema.columns"
                " WHERE table_schema = 'public' AND column_name = 'created_at'"
            )
        )
        found = {r.table_name: (r.data_type, r.is_nullable, r.column_default) for r in result}
    assert found == {t: ("timestamp with time zone", "NO", "now()") for t in APP_TABLES}
