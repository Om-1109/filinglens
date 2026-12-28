"""Helpers for DB tests: rejection assertions and valid-row builders (clearly fake data)."""

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic.config import Config
from sqlalchemy import Connection, Executable, Table, insert
from sqlalchemy.exc import DBAPIError

REPO_ROOT = Path(__file__).resolve().parents[2]
EMBEDDING_DIM = 384

# Postgres SQLSTATE codes for the violations we assert on.
NOT_NULL = "23502"
FOREIGN_KEY = "23503"
UNIQUE = "23505"
CHECK = "23514"
GENERATED_ALWAYS = "428C9"
DATA_EXCEPTION = "22000"


def alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    # configparser interpolation: a literal % in the URL must be doubled.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def rejected(conn: Connection, statement: Executable) -> psycopg.Error:
    """Run `statement` in a savepoint, assert the database rejects it, and return the error.

    The savepoint keeps the outer test transaction usable after the failure.
    """
    with pytest.raises(DBAPIError) as excinfo, conn.begin_nested():
        conn.execute(statement)
    orig = excinfo.value.orig
    assert isinstance(orig, psycopg.Error)
    return orig


def assert_violates(
    conn: Connection,
    statement: Executable,
    *,
    sqlstate: str,
    constraint: str | tuple[str, ...] | None = None,
    column: str | None = None,
) -> None:
    """Assert the statement fails with this SQLSTATE and, if given, this exact constraint/column.

    Checking the constraint name proves the intended rule fired, not some other one. A tuple
    means "any of these" (for rows that break two rules at once; Postgres reports only one).
    """
    err = rejected(conn, statement)
    assert err.sqlstate == sqlstate, f"{err.sqlstate}: {err}"
    if constraint is not None:
        allowed = (constraint,) if isinstance(constraint, str) else constraint
        assert err.diag.constraint_name in allowed, str(err)
    if column is not None:
        assert err.diag.column_name == column, str(err)


def vector(fill: float = 0.1, dim: int = EMBEDDING_DIM) -> list[float]:
    return [fill] * dim


class Rows:
    """Builds valid rows for each table; tests override one field to make it invalid."""

    def __init__(self, conn: Connection, tables: Mapping[str, Table]) -> None:
        self.conn = conn
        self.t = tables

    def stmt(self, table: str, values: Mapping[str, Any]) -> Executable:
        return insert(self.t[table]).values(**values)

    def add(self, table: str, values: Mapping[str, Any]) -> int:
        stmt = insert(self.t[table]).values(**values).returning(self.t[table].c.id)
        return int(self.conn.execute(stmt).scalar_one())

    def company_values(self, **over: Any) -> dict[str, Any]:
        return {"ticker": "FAKECO", "name": "Fake Widgets Ltd", "sector": "Widgets"} | over

    def company(self, **over: Any) -> int:
        return self.add("companies", self.company_values(**over))

    def document_values(self, company_id: int, **over: Any) -> dict[str, Any]:
        return {
            "doc_key": "FAKECO-AR-FY2024",
            "company_id": company_id,
            "doc_type": "annual_report",
            "fiscal_year": 2024,
            "quarter": None,
            "period_end": date(2024, 3, 31),
            "source_url": "https://example.com/fakeco/ar-fy2024.pdf",
            "file_name": "fakeco_ar_fy2024.pdf",
        } | over

    def document(self, company_id: int, **over: Any) -> int:
        return self.add("documents", self.document_values(company_id, **over))

    def page_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        return {"document_id": document_id, "page_no": 1, "text": "Revenue grew strongly."} | over

    def page(self, document_id: int, **over: Any) -> int:
        return self.add("pages", self.page_values(document_id, **over))

    def chunk_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        text = over.pop("text", "Revenue grew")
        return {
            "document_id": document_id,
            "page_no": 1,
            "chunk_index": 0,
            "heading": None,
            "text": text,
            "char_start": 0,
            "char_end": len(text),
            "token_count": 5,
            "embedding": vector(),
        } | over

    def chunk(self, document_id: int, **over: Any) -> int:
        return self.add("chunks", self.chunk_values(document_id, **over))

    def table_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        return {
            "document_id": document_id,
            "page_no": 1,
            "table_index": 0,
            "caption": "Fake results (₹ in crore)",
            "cells": [["Particulars", "FY2024"], ["Revenue", "1,234.50"]],
            "char_start": 0,
            "char_end": 10,
        } | over

    def table(self, document_id: int, **over: Any) -> int:
        return self.add("extracted_tables", self.table_values(document_id, **over))

    def table_row_values(self, table_id: int, **over: Any) -> dict[str, Any]:
        return {
            "table_id": table_id,
            "row_index": 1,
            "column_index": 1,
            "metric": "Revenue",
            "period_raw": "FY2024",
            "raw_value": "1,234.50",
            "page_no": 1,
        } | over

    def table_row(self, table_id: int, **over: Any) -> int:
        return self.add("table_rows", self.table_row_values(table_id, **over))

    def job_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        return {"document_id": document_id} | over

    def job(self, document_id: int, **over: Any) -> int:
        return self.add("ingest_jobs", self.job_values(document_id, **over))
