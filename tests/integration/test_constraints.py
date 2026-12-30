"""Schema constraints: valid rows are accepted, and each rule REJECTS bad data.

Every rejection test names the exact constraint (or NOT NULL column) that must fire, so a test
cannot pass because some unrelated rule happened to reject the row.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, get_args
from uuid import UUID

import psycopg
import pytest
from dbutil import (
    CHECK,
    DATA_EXCEPTION,
    FOREIGN_KEY,
    NOT_NULL,
    UNIQUE,
    Rows,
    assert_violates,
    vector,
)
from sqlalchemy import Connection, delete, null, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from filinglens.db.models import Base, Chunk, ExtractedTable, IngestionJob
from filinglens.tables import Reason

NOW = datetime(2024, 5, 1, 12, 0, tzinfo=UTC)
# A complete, valid set of fields for an indexed document.
INDEXED: dict[str, Any] = {"page_count": 12, "index_fingerprint": "fake-fp", "indexed_at": NOW}
# A valid lease on a running job.
LEASE: dict[str, Any] = {
    "lease_token": UUID("00000000-0000-0000-0000-000000000001"),
    "lease_expires_at": datetime(2030, 1, 1, tzinfo=UTC),
}
RUNNING: dict[str, Any] = {"status": "running", "attempts": 1, **LEASE}

FAILED: dict[str, Any] = {"flags": ["parse_failed"]}
NO_SIZE: dict[str, Any] = {"width_pt": None, "height_pt": None}
# Postgres sorts NaN above Infinity, so "> 0" alone accepts both.
NOT_FINITE = [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")]

# Rows that each break exactly one CHECK: (changed fields, constraint that must fire).
type Cases = list[tuple[dict[str, Any], str]]

DOCUMENT_CASES: Cases = [
    ({"doc_key": ""}, "ck_documents_doc_key"),
    ({"doc_key": "FAKECO-ar"}, "ck_documents_doc_key"),
    ({"doc_key": "fakeco_ar"}, "ck_documents_doc_key"),
    ({"doc_key": "fakeco--ar"}, "ck_documents_doc_key"),
    ({"doc_key": "-fakeco"}, "ck_documents_doc_key"),
    ({"doc_key": "fakeco-"}, "ck_documents_doc_key"),
    ({"doc_key": "fakeco\n"}, "ck_documents_doc_key"),
    ({"doc_key": "../fakeco"}, "ck_documents_doc_key"),
    ({"doc_type": "press_release", "fiscal_quarter": 1}, "ck_documents_doc_type"),
    ({"fiscal_year": 1999}, "ck_documents_fiscal_year"),
    ({"fiscal_year": 2101}, "ck_documents_fiscal_year"),
    ({"doc_type": "quarterly_results", "fiscal_quarter": 0}, "ck_documents_fiscal_quarter"),
    ({"doc_type": "quarterly_results", "fiscal_quarter": 5}, "ck_documents_fiscal_quarter"),
    ({"doc_type": "annual_report", "fiscal_quarter": 2}, "ck_documents_annual_has_no_quarter"),
    ({"doc_type": "quarterly_results"}, "ck_documents_annual_has_no_quarter"),
    ({"doc_type": "call_transcript"}, "ck_documents_annual_has_no_quarter"),
    ({"sha256": "A" * 64}, "ck_documents_sha256"),
    ({"sha256": "g" * 64}, "ck_documents_sha256"),
    ({"sha256": "a" * 63}, "ck_documents_sha256"),
    ({"sha256": "a" * 65}, "ck_documents_sha256"),
    ({"page_count": 0}, "ck_documents_page_count"),
    ({"page_count": 12, "index_fingerprint": "fake-fp"}, "ck_documents_indexed_together"),
    ({"page_count": 12, "indexed_at": NOW}, "ck_documents_indexed_together"),
    (INDEXED | {"page_count": None}, "ck_documents_indexed_has_page_count"),
]
PAGE_CASES: Cases = [
    ({"page_no": 0}, "ck_document_pages_page_no"),
    ({"width_pt": 0}, "ck_document_pages_width_pt"),
    ({"height_pt": 0}, "ck_document_pages_height_pt"),
    *[({"width_pt": n}, "ck_document_pages_width_pt") for n in NOT_FINITE],
    *[({"height_pt": n}, "ck_document_pages_height_pt") for n in NOT_FINITE],
    # With the flag set, only the "both or neither" rule can fire.
    (FAILED | {"width_pt": None}, "ck_document_pages_size_both_or_neither"),
    (FAILED | {"height_pt": None}, "ck_document_pages_size_both_or_neither"),
    (NO_SIZE, "ck_document_pages_size_known_unless_failed"),
    (NO_SIZE | {"flags": ["low_text"]}, "ck_document_pages_size_known_unless_failed"),
    # "= ANY" would give NULL here, and a CHECK lets NULL pass.
    (NO_SIZE | {"flags": [None]}, "ck_document_pages_size_known_unless_failed"),
    ({"numeric_recall": -0.01}, "ck_document_pages_numeric_recall"),
    ({"numeric_recall": 1.01}, "ck_document_pages_numeric_recall"),
]
TABLE_CASES: Cases = [
    ({"table_index": -1}, "ck_extracted_tables_table_index"),
    ({"n_rows": 0}, "ck_extracted_tables_n_rows"),
    ({"n_cols": 0}, "ck_extracted_tables_n_cols"),
    ({"bbox": [10, 10, 60, 20]}, "ck_extracted_tables_bbox_object"),
    ({"cells": {"Revenue": "1,234.50"}}, "ck_extracted_tables_cells_array"),
    ({"cells": "Revenue | 1,234.50"}, "ck_extracted_tables_cells_array"),
    ({"unit_multiplier": 0}, "ck_extracted_tables_unit_multiplier"),
    ({"unit_multiplier": -100000}, "ck_extracted_tables_unit_multiplier"),
    *[({"unit_multiplier": n}, "ck_extracted_tables_unit_multiplier") for n in NOT_FINITE],
    ({"basis": "combined"}, "ck_extracted_tables_basis"),
]
VALUE_CASES: Cases = [
    ({"row_index": -1}, "ck_table_values_row_index"),
    ({"col_index": -1}, "ck_table_values_col_index"),
    ({"value_kind": "money", "value": None}, "ck_table_values_value_kind"),
    ({"value_kind": "number", "value": None}, "ck_table_values_value_iff_number"),
    # "-" is never zero.
    ({"value_kind": "dash", "value": Decimal(0)}, "ck_table_values_value_iff_number"),
    ({"value_kind": "unparsed", "value": Decimal(1)}, "ck_table_values_value_iff_number"),
    *[({"value": n}, "ck_table_values_value_finite") for n in NOT_FINITE],
    ({"unchecked_reasons": ["row", "looks_odd"]}, "ck_table_values_unchecked_reasons"),
    ({"unchecked_reasons": [""]}, "ck_table_values_unchecked_reasons"),
    ({"unchecked_reasons": [None]}, "ck_table_values_unchecked_reasons"),
    ({"unchecked_reasons": ["row", None]}, "ck_table_values_unchecked_reasons"),
    *[
        (
            {"value_kind": kind, "value": None, "unchecked_reasons": ["row"]},
            "ck_table_values_unchecked_only_if_read",
        )
        for kind in ("reference", "unparsed")
    ],
]
CHUNK_CASES: Cases = [
    ({"chunk_index": -1}, "ck_chunks_chunk_index"),
    ({"kind": "figure"}, "ck_chunks_kind"),
    ({"kind": "table"}, "ck_chunks_table_iff_table_id"),
    ({"char_start": -1, "char_end": 11}, "ck_chunks_char_start"),
    ({"content": ""}, "ck_chunks_char_end_after_start"),
    # Also breaks the length rule; Postgres tests CHECKs in name order, so this one reports.
    ({"char_start": 9, "char_end": 3}, "ck_chunks_char_end_after_start"),
    # The span length must equal the content length ("Revenue grew" is 12 characters).
    ({"char_end": 11}, "ck_chunks_content_matches_span"),
    ({"char_end": 13}, "ck_chunks_content_matches_span"),
    ({"bboxes": {"l": 1}}, "ck_chunks_bboxes_array"),
    ({"token_count": 0}, "ck_chunks_token_count"),
    ({"token_count": 513}, "ck_chunks_token_count"),
]
JOB_CASES: Cases = [
    ({"status": "done"}, "ck_ingestion_jobs_status"),
    ({"status": "QUEUED"}, "ck_ingestion_jobs_status"),
    ({"metrics": []}, "ck_ingestion_jobs_metrics_object"),
    ({"max_attempts": 0}, "ck_ingestion_jobs_max_attempts"),
    ({"attempts": -1}, "ck_ingestion_jobs_attempts"),
    ({"attempts": 4, "max_attempts": 3}, "ck_ingestion_jobs_attempts"),
    # Running needs both lease fields ...
    (RUNNING | {"lease_token": None}, "ck_ingestion_jobs_lease_iff_running"),
    (RUNNING | {"lease_expires_at": None}, "ck_ingestion_jobs_lease_iff_running"),
    ({"status": "running"}, "ck_ingestion_jobs_lease_iff_running"),
    # ... and no other status may keep one.
    (LEASE, "ck_ingestion_jobs_lease_iff_running"),
    ({"lease_token": LEASE["lease_token"]}, "ck_ingestion_jobs_lease_iff_running"),
    ({"lease_expires_at": LEASE["lease_expires_at"]}, "ck_ingestion_jobs_lease_iff_running"),
    (LEASE | {"status": "failed", "finished_at": NOW}, "ck_ingestion_jobs_lease_iff_running"),
    ({"status": "succeeded"}, "ck_ingestion_jobs_finished_at_iff_done"),
    ({"status": "failed"}, "ck_ingestion_jobs_finished_at_iff_done"),
    ({"finished_at": NOW}, "ck_ingestion_jobs_finished_at_iff_done"),
    (RUNNING | {"finished_at": NOW}, "ck_ingestion_jobs_finished_at_iff_done"),
]
# Every key and foreign key. Each foreign key, UNIQUE and natural PK has its own test below, except
# uq_extracted_tables_id_document_id_page_no: it contains the PK, so no row can break it alone.
# It exists only as the target of fk_chunks_table.
KEYS = {
    "pk_companies",
    "pk_documents",
    "pk_document_pages",
    "pk_extracted_tables",
    "pk_table_values",
    "pk_chunks",
    "pk_ingestion_jobs",
    "uq_companies_symbol",
    "uq_documents_doc_key",
    "uq_extracted_tables_document_id_table_index",
    "uq_extracted_tables_id_document_id_page_no",
    "uq_chunks_document_id_chunk_index",
    "fk_documents_company_id",
    "fk_documents_supersedes_id",
    "fk_document_pages_document_id",
    "fk_extracted_tables_page",
    "fk_table_values_table_id",
    "fk_chunks_page",
    "fk_chunks_table",
    "fk_ingestion_jobs_document_id",
}


@pytest.fixture
def company_id(rows: Rows) -> int:
    return rows.company()


@pytest.fixture
def document_id(rows: Rows, company_id: int) -> int:
    return rows.document(company_id)


@pytest.fixture
def page_doc(rows: Rows, document_id: int) -> int:
    """A document with page 1, ready for chunks and tables."""
    rows.page(document_id)
    return document_id


@pytest.fixture
def table_id(rows: Rows, page_doc: int) -> int:
    return rows.table(page_doc)


def test_every_constraint_is_named_and_has_a_rejection_case(conn: Connection) -> None:
    """Fails when a constraint is added, renamed or left unnamed without a case here."""
    found = conn.execute(
        text(
            "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace"
            " AND conrelid <> 'alembic_version'::regclass"
        )
    )
    cases = DOCUMENT_CASES + PAGE_CASES + TABLE_CASES + VALUE_CASES + CHUNK_CASES + JOB_CASES
    # Needs the row's own id, so it has its own test instead of a case.
    checks = {constraint for _, constraint in cases} | {"ck_documents_not_self_superseding"}
    assert set(found.scalars()) == checks | KEYS


# ---------------------------------------------------------------- companies


def test_company_valid(rows: Rows) -> None:
    rows.company()


def test_company_symbol_unique(conn: Connection, rows: Rows) -> None:
    rows.company()
    assert_violates(
        conn,
        rows.stmt("companies", rows.company_values(name="Another Fake Ltd")),
        sqlstate=UNIQUE,
        constraint="uq_companies_symbol",
    )


@pytest.mark.parametrize("column", ["symbol", "name", "sector"])
def test_company_required_columns(conn: Connection, rows: Rows, column: str) -> None:
    assert_violates(
        conn,
        rows.stmt("companies", rows.company_values(**{column: None})),
        sqlstate=NOT_NULL,
        column=column,
    )


# ---------------------------------------------------------------- documents


def test_document_defaults_before_indexing(conn: Connection, rows: Rows, company_id: int) -> None:
    doc = rows.document(company_id)
    row = conn.execute(
        text(
            "SELECT ocr_enabled, supersedes_id, page_count, index_fingerprint, indexed_at"
            " FROM documents WHERE id=:i"
        ),
        {"i": doc},
    ).one()
    assert tuple(row) == (False, None, None, None, None)


def test_document_indexed(rows: Rows, company_id: int) -> None:
    rows.document(company_id, **INDEXED)


def test_document_page_count_may_be_known_before_indexing(rows: Rows, company_id: int) -> None:
    rows.document(company_id, page_count=12)


@pytest.mark.parametrize(
    ("doc_type", "quarter"),
    [
        ("annual_report", None),
        ("quarterly_results", 1),
        ("quarterly_results", 4),
        ("call_transcript", 2),
    ],
)
def test_document_quarter_rule_accepts(
    rows: Rows, company_id: int, doc_type: str, quarter: int | None
) -> None:
    rows.document(company_id, doc_type=doc_type, fiscal_quarter=quarter)


@pytest.mark.parametrize("year", [2000, 2100])
def test_document_fiscal_year_limits_accepted(rows: Rows, company_id: int, year: int) -> None:
    rows.document(company_id, fiscal_year=year)


@pytest.mark.parametrize(("over", "constraint"), DOCUMENT_CASES)
def test_document_checks_reject(
    conn: Connection, rows: Rows, company_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("documents", rows.document_values(company_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


@pytest.mark.parametrize(
    "column",
    [
        "company_id",
        "doc_key",
        "doc_type",
        "fiscal_year",
        "period_end",
        "published_on",
        "source_url",
        "sha256",
        "ocr_enabled",
    ],
)
def test_document_required_columns(
    conn: Connection, rows: Rows, company_id: int, column: str
) -> None:
    values = rows.document_values(company_id)
    values[column] = None
    assert_violates(conn, rows.stmt("documents", values), sqlstate=NOT_NULL, column=column)


def test_document_doc_key_unique(conn: Connection, rows: Rows, company_id: int) -> None:
    rows.document(company_id)
    assert_violates(
        conn,
        rows.stmt("documents", rows.document_values(company_id, sha256="b" * 64)),
        sqlstate=UNIQUE,
        constraint="uq_documents_doc_key",
    )


def test_document_same_pdf_under_two_doc_keys_allowed(rows: Rows, company_id: int) -> None:
    rows.document(company_id, doc_key="fakeco-1")
    rows.document(company_id, doc_key="fakeco-2")


def test_document_unknown_company_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("documents", rows.document_values(company_id=999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_documents_company_id",
    )


def test_company_with_documents_cannot_be_deleted(
    conn: Connection, rows: Rows, document_id: int, company_id: int
) -> None:
    companies = rows.t["companies"]
    assert_violates(
        conn,
        delete(companies).where(companies.c.id == company_id),
        sqlstate=FOREIGN_KEY,
        constraint="fk_documents_company_id",
    )


def test_document_supersedes_unknown_document_rejected(
    conn: Connection, rows: Rows, company_id: int
) -> None:
    assert_violates(
        conn,
        rows.stmt("documents", rows.document_values(company_id, supersedes_id=999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_documents_supersedes_id",
    )


def test_superseded_document_cannot_be_deleted(
    conn: Connection, rows: Rows, company_id: int, document_id: int
) -> None:
    rows.document(company_id, doc_key="fakeco-ar-fy2024-revised", supersedes_id=document_id)
    documents = rows.t["documents"]
    assert_violates(
        conn,
        delete(documents).where(documents.c.id == document_id),
        sqlstate=FOREIGN_KEY,
        constraint="fk_documents_supersedes_id",
    )


def test_document_cannot_supersede_itself(conn: Connection, rows: Rows, document_id: int) -> None:
    documents = rows.t["documents"]
    assert_violates(
        conn,
        update(documents).where(documents.c.id == document_id).values(supersedes_id=document_id),
        sqlstate=CHECK,
        constraint="ck_documents_not_self_superseding",
    )


def test_period_end_is_stored_as_given(conn: Connection, rows: Rows, company_id: int) -> None:
    # Not derived from fiscal_year: an unusual year-end is kept exactly.
    doc = rows.document(company_id, fiscal_year=2024, period_end=date(2023, 12, 31))
    stored = conn.execute(text("SELECT period_end FROM documents WHERE id=:i"), {"i": doc})
    assert stored.scalar_one() == date(2023, 12, 31)


# ---------------------------------------------------------------- document_pages


def test_page_defaults(conn: Connection, rows: Rows, document_id: int) -> None:
    rows.page(document_id)
    row = conn.execute(text("SELECT numeric_recall, flags FROM document_pages")).one()
    assert tuple(row) == (None, [])


@pytest.mark.parametrize("recall", [0, 1])
def test_page_numeric_recall_limits_accepted(rows: Rows, document_id: int, recall: int) -> None:
    rows.page(document_id, numeric_recall=recall)


@pytest.mark.parametrize("flags", [["parse_failed"], ["parse_failed", None]])
def test_failed_page_without_size_accepted(
    rows: Rows, document_id: int, flags: list[str | None]
) -> None:
    rows.page(document_id, **NO_SIZE, flags=flags, text="", raw_text="")


@pytest.mark.parametrize(("over", "constraint"), PAGE_CASES)
def test_page_checks_reject(
    conn: Connection, rows: Rows, document_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("document_pages", rows.page_values(document_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_page_no_unique_per_document(conn: Connection, rows: Rows, document_id: int) -> None:
    rows.page(document_id)
    assert_violates(
        conn,
        rows.stmt("document_pages", rows.page_values(document_id)),
        sqlstate=UNIQUE,
        constraint="pk_document_pages",
    )


def test_page_unknown_document_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("document_pages", rows.page_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_document_pages_document_id",
    )


@pytest.mark.parametrize("column", ["text", "raw_text", "flags"])
def test_page_required_columns(conn: Connection, rows: Rows, document_id: int, column: str) -> None:
    assert_violates(
        conn,
        rows.stmt("document_pages", rows.page_values(document_id, **{column: None})),
        sqlstate=NOT_NULL,
        column=column,
    )


# ---------------------------------------------------------------- extracted_tables


def test_table_defaults_are_unknown_and_null(conn: Connection, rows: Rows, page_doc: int) -> None:
    table = rows.table(page_doc, cells=[])
    row = conn.execute(
        text(
            "SELECT title, unit_raw, unit_multiplier, basis, basis_raw, flags"
            " FROM extracted_tables WHERE id=:i"
        ),
        {"i": table},
    ).one()
    assert tuple(row) == (None, None, None, "unknown", None, [])


def test_table_fully_described(rows: Rows, page_doc: int) -> None:
    rows.table(
        page_doc,
        title="Fake results",
        unit_raw="₹ in crore",
        unit_multiplier=Decimal(10_000_000),
        basis="consolidated",
        basis_raw="Consolidated",
        flags=["no_header"],
    )


def test_table_must_sit_on_a_real_page(conn: Connection, rows: Rows, page_doc: int) -> None:
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc, page_no=7)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_extracted_tables_page",
    )


@pytest.mark.parametrize(("over", "constraint"), TABLE_CASES)
def test_table_checks_reject(
    conn: Connection, rows: Rows, page_doc: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_table_index_unique_per_document(conn: Connection, rows: Rows, page_doc: int) -> None:
    rows.table(page_doc)
    rows.page(page_doc, page_no=2)
    # Another page does not help: table_index counts through the whole document.
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc, page_no=2)),
        sqlstate=UNIQUE,
        constraint="uq_extracted_tables_document_id_table_index",
    )


# ---------------------------------------------------------------- table_values


def test_table_value_defaults(conn: Connection, rows: Rows, table_id: int) -> None:
    rows.value(table_id)
    row = conn.execute(
        text("SELECT row_path, unit_override, unchecked_reasons FROM table_values")
    ).one()
    assert tuple(row) == ([], None, [])


@pytest.mark.parametrize("kind", ["number", "dash", "not_available"])
def test_table_value_accepts_every_reason_of_the_code(
    conn: Connection, rows: Rows, table_id: int, kind: str
) -> None:
    every = list(get_args(Reason.__value__))
    value = Decimal(1) if kind == "number" else None
    rows.value(table_id, value_kind=kind, value=value, unchecked_reasons=every)
    assert conn.execute(text("SELECT unchecked_reasons FROM table_values")).scalar_one() == every


def test_table_value_is_exact_numeric(conn: Connection, rows: Rows, table_id: int) -> None:
    # Far beyond float precision: must round-trip exactly as Decimal.
    exact = Decimal("123456789012345678901234.567890123456789")
    rows.value(table_id, value=exact, raw_value="123456789012345678901234.567890123456789")
    value = conn.execute(text("SELECT value FROM table_values")).scalar_one()
    assert isinstance(value, Decimal)
    assert value == exact


def test_table_value_negative_accepted(rows: Rows, table_id: int) -> None:
    rows.value(table_id, value=Decimal("-123"), raw_value="(123)")


@pytest.mark.parametrize("kind", ["dash", "not_available", "reference", "unparsed"])
def test_table_value_without_number_accepted(rows: Rows, table_id: int, kind: str) -> None:
    rows.value(table_id, value_kind=kind, value=None, raw_value="-", column_header="")


@pytest.mark.parametrize(("over", "constraint"), VALUE_CASES)
def test_table_value_checks_reject(
    conn: Connection, rows: Rows, table_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("table_values", rows.value_values(table_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


@pytest.mark.parametrize(
    "column",
    ["row_label", "row_path", "column_header", "raw_value", "value_kind", "unchecked_reasons"],
)
def test_table_value_required_columns(
    conn: Connection, rows: Rows, table_id: int, column: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("table_values", rows.value_values(table_id, **{column: None})),
        sqlstate=NOT_NULL,
        column=column,
    )


def test_table_value_cell_unique(conn: Connection, rows: Rows, table_id: int) -> None:
    rows.value(table_id)
    assert_violates(
        conn,
        rows.stmt("table_values", rows.value_values(table_id, row_label="Other")),
        sqlstate=UNIQUE,
        constraint="pk_table_values",
    )


def test_table_value_unknown_table_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("table_values", rows.value_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_table_values_table_id",
    )


# ---------------------------------------------------------------- chunks


def test_chunk_valid_at_token_limit(conn: Connection, rows: Rows, page_doc: int) -> None:
    chunk = rows.chunk(page_doc, token_count=512)
    prefix = conn.execute(text("SELECT context_prefix FROM chunks WHERE id=:i"), {"i": chunk})
    assert prefix.scalar_one() == ""


def test_table_chunk_valid(rows: Rows, page_doc: int, table_id: int) -> None:
    rows.chunk(page_doc, kind="table", table_id=table_id, context_prefix="Fake results")


def test_chunk_must_sit_on_a_real_page(conn: Connection, rows: Rows, page_doc: int) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, page_no=2)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_chunks_page",
    )


def test_chunk_unknown_table_rejected(conn: Connection, rows: Rows, page_doc: int) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, kind="table", table_id=999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_chunks_table",
    )


def test_chunk_cannot_use_a_table_on_another_page(
    conn: Connection, rows: Rows, page_doc: int, table_id: int
) -> None:
    rows.page(page_doc, page_no=2)
    values = rows.chunk_values(page_doc, page_no=2, kind="table", table_id=table_id)
    assert_violates(
        conn, rows.stmt("chunks", values), sqlstate=FOREIGN_KEY, constraint="fk_chunks_table"
    )


def test_chunk_cannot_use_a_table_in_another_document(
    conn: Connection, rows: Rows, company_id: int, table_id: int
) -> None:
    # Same page number, so only the document differs.
    other = rows.document(company_id, doc_key="fakeco-ar-fy2025")
    rows.page(other)
    values = rows.chunk_values(other, kind="table", table_id=table_id)
    assert_violates(
        conn, rows.stmt("chunks", values), sqlstate=FOREIGN_KEY, constraint="fk_chunks_table"
    )


@pytest.mark.parametrize(("over", "constraint"), CHUNK_CASES)
def test_chunk_checks_reject(
    conn: Connection, rows: Rows, page_doc: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_text_chunk_cannot_have_a_table(
    conn: Connection, rows: Rows, page_doc: int, table_id: int
) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, kind="text", table_id=table_id)),
        sqlstate=CHECK,
        constraint="ck_chunks_table_iff_table_id",
    )


def test_chunk_span_counts_characters_not_bytes(rows: Rows, page_doc: int) -> None:
    # "₹" is 3 bytes in UTF-8 but one character; offsets are character offsets.
    rows.chunk(page_doc, content="₹ 1,234 crore", char_start=4, char_end=17)


def test_chunk_index_unique_per_document(conn: Connection, rows: Rows, page_doc: int) -> None:
    rows.chunk(page_doc)
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc)),
        sqlstate=UNIQUE,
        constraint="uq_chunks_document_id_chunk_index",
    )


@pytest.mark.parametrize(
    "column", ["kind", "content", "context_prefix", "bboxes", "token_count", "embedding"]
)
def test_chunk_required_columns(conn: Connection, rows: Rows, page_doc: int, column: str) -> None:
    values = rows.chunk_values(page_doc)
    values[column] = null()  # None would be stored as JSON null in bboxes
    assert_violates(conn, rows.stmt("chunks", values), sqlstate=NOT_NULL, column=column)


@pytest.mark.parametrize("dim", [383, 385, 768])
def test_chunk_embedding_must_be_384_dims(
    conn: Connection, rows: Rows, page_doc: int, dim: int
) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, embedding=vector(dim=dim))),
        sqlstate=DATA_EXCEPTION,
    )


# ---------------------------------------------------------------- ingestion_jobs


def test_job_defaults(conn: Connection, rows: Rows, document_id: int) -> None:
    job = rows.job(document_id)
    row = conn.execute(
        text(
            "SELECT status, attempts, max_attempts, lease_token, lease_expires_at, error_code,"
            " error_message, metrics, finished_at, run_after <= now() AS due"
            " FROM ingestion_jobs WHERE id=:i"
        ),
        {"i": job},
    ).one()
    assert tuple(row) == ("queued", 0, 3, None, None, None, None, {}, None, True)


@pytest.mark.parametrize(("over", "constraint"), JOB_CASES)
def test_job_checks_reject(
    conn: Connection, rows: Rows, document_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("ingestion_jobs", rows.job_values(document_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_job_attempts_may_equal_max(rows: Rows, document_id: int) -> None:
    rows.job(document_id, status="failed", attempts=3, max_attempts=3, finished_at=NOW)


def test_running_job_with_lease_accepted(rows: Rows, document_id: int) -> None:
    rows.job(document_id, **RUNNING)


def test_claim_without_lease_rejected(conn: Connection, rows: Rows, document_id: int) -> None:
    # A claim UPDATE that flips to running but forgets the lease must fail.
    job = rows.job(document_id)
    jobs = rows.t["ingestion_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == job).values(status="running", attempts=1),
        sqlstate=CHECK,
        constraint="ck_ingestion_jobs_lease_iff_running",
    )


def test_running_job_cannot_drop_its_lease(conn: Connection, rows: Rows, document_id: int) -> None:
    job = rows.job(document_id, **RUNNING)
    jobs = rows.t["ingestion_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == job).values(lease_expires_at=None),
        sqlstate=CHECK,
        constraint="ck_ingestion_jobs_lease_iff_running",
    )


def _active(status: str) -> dict[str, Any]:
    return RUNNING if status == "running" else {"status": status}


@pytest.mark.parametrize(
    ("first", "second"),
    [("queued", "queued"), ("queued", "running"), ("running", "running"), ("running", "queued")],
)
def test_one_active_job_per_document(
    conn: Connection, rows: Rows, document_id: int, first: str, second: str
) -> None:
    rows.job(document_id, **_active(first))
    assert_violates(
        conn,
        rows.stmt("ingestion_jobs", rows.job_values(document_id, **_active(second))),
        sqlstate=UNIQUE,
        constraint="uq_ingestion_jobs_active_document",
    )


def test_finished_jobs_do_not_block_a_new_active_job(rows: Rows, document_id: int) -> None:
    rows.job(document_id, status="succeeded", attempts=1, finished_at=NOW)
    rows.job(document_id, status="failed", attempts=3, finished_at=NOW)
    rows.job(document_id, status="failed", attempts=2, finished_at=NOW)
    rows.job(document_id, status="queued")


def test_job_cannot_become_active_alongside_another(
    conn: Connection, rows: Rows, document_id: int
) -> None:
    rows.job(document_id, status="queued")
    finished = rows.job(document_id, status="failed", attempts=1, finished_at=NOW)
    jobs = rows.t["ingestion_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == finished).values(status="queued", finished_at=None),
        sqlstate=UNIQUE,
        constraint="uq_ingestion_jobs_active_document",
    )


def test_job_unknown_document_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("ingestion_jobs", rows.job_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_ingestion_jobs_document_id",
    )


@pytest.mark.parametrize("column", ["index_fingerprint", "run_after", "metrics"])
def test_job_required_columns(conn: Connection, rows: Rows, document_id: int, column: str) -> None:
    values = rows.job_values(document_id)
    values[column] = null()  # None would be stored as JSON null in metrics
    assert_violates(conn, rows.stmt("ingestion_jobs", values), sqlstate=NOT_NULL, column=column)


# ---------------------------------------------------------------- JSON null


@pytest.mark.parametrize(
    ("table", "column", "constraint"),
    [
        ("extracted_tables", "bbox", "ck_extracted_tables_bbox_object"),
        ("extracted_tables", "cells", "ck_extracted_tables_cells_array"),
        ("chunks", "bboxes", "ck_chunks_bboxes_array"),
        ("ingestion_jobs", "metrics", "ck_ingestion_jobs_metrics_object"),
    ],
)
def test_json_null_rejected_in_raw_sql(
    conn: Connection, rows: Rows, page_doc: int, table: str, column: str, constraint: str
) -> None:
    # JSON null is a value, so NOT NULL alone accepts it.
    rows.table(page_doc)
    rows.chunk(page_doc)
    rows.job(page_doc)
    assert_violates(
        conn,
        text(f"UPDATE {table} SET {column} = 'null'::jsonb"),  # noqa: S608
        sqlstate=CHECK,
        constraint=constraint,
    )


@pytest.mark.parametrize(
    ("model", "column"),
    [(ExtractedTable, "bbox"), (ExtractedTable, "cells"), (Chunk, "bboxes")],
)
def test_models_send_none_as_sql_null(
    conn: Connection, rows: Rows, page_doc: int, model: type[Base], column: str
) -> None:
    values = (rows.table_values if model is ExtractedTable else rows.chunk_values)(page_doc)
    with Session(conn, join_transaction_mode="create_savepoint") as session:
        session.add(model(**values | {column: None}))
        with pytest.raises(IntegrityError) as excinfo:
            session.flush()
    err = excinfo.value.orig
    assert isinstance(err, psycopg.Error)
    assert (err.sqlstate, err.diag.column_name) == (NOT_NULL, column)


def test_model_job_metrics_none_uses_the_default(
    conn: Connection, rows: Rows, document_id: int
) -> None:
    with Session(conn, join_transaction_mode="create_savepoint") as session:
        session.add(IngestionJob(**rows.job_values(document_id, metrics=None)))
        session.flush()
        assert session.scalars(select(IngestionJob.metrics)).one() == {}


# ---------------------------------------------------------------- cascades


def _count(conn: Connection, table: str) -> int:
    return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def test_deleting_document_cascades_to_all_content(
    conn: Connection, rows: Rows, table_id: int, page_doc: int
) -> None:
    rows.chunk(page_doc)
    rows.chunk(page_doc, chunk_index=1, kind="table", table_id=table_id)
    rows.value(table_id)
    rows.job(page_doc)
    documents = rows.t["documents"]

    conn.execute(delete(documents).where(documents.c.id == page_doc))

    for table in (
        "document_pages",
        "extracted_tables",
        "table_values",
        "chunks",
        "ingestion_jobs",
    ):
        assert _count(conn, table) == 0, table
    assert _count(conn, "companies") == 1


def test_deleting_page_cascades_to_its_chunks_and_tables(
    conn: Connection, rows: Rows, table_id: int, page_doc: int
) -> None:
    rows.page(page_doc, page_no=2)
    rows.chunk(page_doc, chunk_index=0, page_no=1)
    rows.chunk(page_doc, chunk_index=1, page_no=2)
    rows.chunk(page_doc, chunk_index=2, page_no=1, kind="table", table_id=table_id)
    rows.value(table_id)
    pages = rows.t["document_pages"]

    conn.execute(delete(pages).where(pages.c.document_id == page_doc, pages.c.page_no == 1))

    chunks = rows.t["chunks"]
    remaining = conn.execute(select(chunks.c.page_no)).scalars().all()
    assert remaining == [2]
    assert _count(conn, "extracted_tables") == 0
    assert _count(conn, "table_values") == 0


def test_deleting_table_cascades_to_its_values_and_chunks(
    conn: Connection, rows: Rows, table_id: int, page_doc: int
) -> None:
    rows.value(table_id)
    rows.chunk(page_doc, chunk_index=0)
    rows.chunk(page_doc, chunk_index=1, kind="table", table_id=table_id)
    extracted = rows.t["extracted_tables"]

    conn.execute(delete(extracted).where(extracted.c.id == table_id))

    chunks = rows.t["chunks"]
    assert conn.execute(select(chunks.c.kind)).scalars().all() == ["text"]
    assert _count(conn, "table_values") == 0
    assert _count(conn, "document_pages") == 1
