"""Helpers for DB tests: rejection assertions and valid-row builders (clearly fake data)."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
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
    constraint: str | None = None,
    column: str | None = None,
) -> None:
    """Assert the statement fails with this SQLSTATE and, if given, this exact constraint/column.

    Checking the constraint name proves the intended rule fired, not some other one.
    """
    err = rejected(conn, statement)
    assert err.sqlstate == sqlstate, f"{err.sqlstate}: {err}"
    if constraint is not None:
        assert err.diag.constraint_name == constraint, str(err)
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
        return {"symbol": "FAKECO", "name": "Fake Widgets Ltd", "sector": "Widgets"} | over

    def company(self, **over: Any) -> int:
        return self.add("companies", self.company_values(**over))

    def document_values(self, company_id: int, **over: Any) -> dict[str, Any]:
        return {
            "company_id": company_id,
            "doc_key": "fakeco-ar-fy2024",
            "doc_type": "annual_report",
            "fiscal_year": 2024,
            "fiscal_quarter": None,
            "period_end": date(2024, 3, 31),
            "published_on": date(2024, 5, 20),
            "source_url": "https://example.com/fakeco/ar-fy2024.pdf",
            "sha256": "a" * 64,
        } | over

    def document(self, company_id: int, **over: Any) -> int:
        return self.add("documents", self.document_values(company_id, **over))

    def page_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        return {
            "document_id": document_id,
            "page_no": 1,
            "text": "Revenue grew strongly.",
            "raw_text": "Fake Widgets Ltd\nRevenue grew strongly.",
            "width_pt": 595.0,
            "height_pt": 842.0,
        } | over

    def page(self, document_id: int, **over: Any) -> None:
        self.conn.execute(self.stmt("document_pages", self.page_values(document_id, **over)))

    def table_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        cell = {
            "row": 0,
            "col": 0,
            "row_span": 1,
            "col_span": 1,
            "text": "1,234.50",
            "is_column_header": False,
            "is_row_header": False,
            "bbox": {"l": 10, "t": 10, "r": 60, "b": 20},
        }
        return {
            "document_id": document_id,
            "page_no": 1,
            "table_index": 0,
            "bbox": {"l": 10, "t": 10, "r": 60, "b": 20},
            "n_rows": 1,
            "n_cols": 1,
            "cells": [cell],
        } | over

    def table(self, document_id: int, **over: Any) -> int:
        return self.add("extracted_tables", self.table_values(document_id, **over))

    def value_values(self, table_id: int, **over: Any) -> dict[str, Any]:
        return {
            "table_id": table_id,
            "row_index": 1,
            "col_index": 1,
            "row_label": "Revenue",
            "column_header": "FY2024",
            "raw_value": "1,234.50",
            "value": Decimal("1234.50"),
            "value_kind": "number",
        } | over

    def value(self, table_id: int, **over: Any) -> None:
        self.conn.execute(self.stmt("table_values", self.value_values(table_id, **over)))

    def chunk_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        content = over.pop("content", "Revenue grew")
        return {
            "document_id": document_id,
            "page_no": 1,
            "chunk_index": 0,
            "kind": "text",
            "content": content,
            "char_start": 0,
            "char_end": len(content),
            "bboxes": [{"l": 10, "t": 10, "r": 60, "b": 20}],
            "token_count": 5,
            "embedding": vector(),
        } | over

    def chunk(self, document_id: int, **over: Any) -> int:
        return self.add("chunks", self.chunk_values(document_id, **over))

    def job_values(self, document_id: int, **over: Any) -> dict[str, Any]:
        return {"document_id": document_id, "index_fingerprint": "fake-fingerprint"} | over

    def job(self, document_id: int, **over: Any) -> int:
        return self.add("ingestion_jobs", self.job_values(document_id, **over))
