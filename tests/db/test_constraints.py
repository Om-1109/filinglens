"""Schema constraints: valid rows are accepted, and each important rule REJECTS bad data.

Every rejection test names the exact constraint (or NOT NULL column) that must fire, so a test
cannot pass because some unrelated rule happened to reject the row.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from dbutil import (
    CHECK,
    DATA_EXCEPTION,
    FOREIGN_KEY,
    GENERATED_ALWAYS,
    NOT_NULL,
    UNIQUE,
    Rows,
    assert_violates,
    vector,
)
from sqlalchemy import Connection, delete, select, text, update

SHA_A = "a" * 64
INGESTED_AT = datetime(2024, 5, 1, 12, 0, tzinfo=UTC)
# A complete, valid set of document content fields.
CONTENT: dict[str, Any] = {
    "sha256": SHA_A,
    "page_count": 12,
    "pipeline_version": "v1",
    "ingested_at": INGESTED_AT,
}
# A valid claim on a running job.
LOCK: dict[str, Any] = {
    "locked_by": "worker-1:00000000-0000-0000-0000-000000000000",
    "locked_until": datetime(2030, 1, 1, tzinfo=UTC),
}
SHA_B = "b" * 64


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


# ---------------------------------------------------------------- companies


def test_company_valid(rows: Rows) -> None:
    rows.company(sector=None)


def test_company_ticker_must_be_upper(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("companies", rows.company_values(ticker="FakeCo")),
        sqlstate=CHECK,
        constraint="ck_companies_ticker_upper",
    )


def test_company_ticker_unique(conn: Connection, rows: Rows) -> None:
    rows.company()
    assert_violates(
        conn,
        rows.stmt("companies", rows.company_values(name="Another Fake Ltd")),
        sqlstate=UNIQUE,
        constraint="uq_companies_ticker",
    )


@pytest.mark.parametrize("column", ["ticker", "name"])
def test_company_required_columns(conn: Connection, rows: Rows, column: str) -> None:
    assert_violates(
        conn,
        rows.stmt("companies", rows.company_values(**{column: None})),
        sqlstate=NOT_NULL,
        column=column,
    )


# ---------------------------------------------------------------- documents


def test_document_enqueued_without_content(conn: Connection, rows: Rows, company_id: int) -> None:
    doc = rows.document(company_id)
    row = conn.execute(
        text("SELECT sha256, page_count, pipeline_version, ingested_at FROM documents WHERE id=:i"),
        {"i": doc},
    ).one()
    assert tuple(row) == (None, None, None, None)


def test_document_with_full_content(rows: Rows, company_id: int) -> None:
    rows.document(company_id, **CONTENT)


@pytest.mark.parametrize(
    ("doc_type", "quarter"),
    [
        ("annual_report", None),
        ("quarterly_result", 1),
        ("quarterly_result", 4),
        ("transcript", None),
        ("transcript", 2),
    ],
)
def test_document_quarter_rule_accepts(
    rows: Rows, company_id: int, doc_type: str, quarter: int | None
) -> None:
    rows.document(company_id, doc_type=doc_type, quarter=quarter)


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"doc_type": "press_release"}, "ck_documents_doc_type"),
        ({"fiscal_year": 1999}, "ck_documents_fiscal_year"),
        ({"fiscal_year": 2101}, "ck_documents_fiscal_year"),
        ({"doc_type": "quarterly_result", "quarter": 0}, "ck_documents_quarter_range"),
        ({"doc_type": "quarterly_result", "quarter": 5}, "ck_documents_quarter_range"),
        ({"doc_type": "annual_report", "quarter": 2}, "ck_documents_quarter_matches_doc_type"),
        (
            {"doc_type": "quarterly_result", "quarter": None},
            "ck_documents_quarter_matches_doc_type",
        ),
        # sha256 must be 64 lowercase hex chars (content fields all set so only the hex rule fails).
        (CONTENT | {"sha256": "A" * 64}, "ck_documents_sha256_hex"),
        (CONTENT | {"sha256": "g" * 64}, "ck_documents_sha256_hex"),
        (CONTENT | {"sha256": "a" * 63}, "ck_documents_sha256_hex"),
        (CONTENT | {"page_count": 0}, "ck_documents_page_count_positive"),
        # Content fields (sha256, page_count, pipeline_version, ingested_at) are all NULL or
        # all set: partial combinations are rejected.
        ({"sha256": SHA_A}, "ck_documents_content_all_or_none"),
        ({"page_count": 3}, "ck_documents_content_all_or_none"),
        ({"pipeline_version": "v1"}, "ck_documents_content_all_or_none"),
        ({"ingested_at": INGESTED_AT}, "ck_documents_content_all_or_none"),
        ({"sha256": SHA_A, "page_count": 3}, "ck_documents_content_all_or_none"),
        ({"page_count": 3, "pipeline_version": "v1"}, "ck_documents_content_all_or_none"),
        # Everything but ingested_at: rejected.
        (CONTENT | {"ingested_at": None}, "ck_documents_content_all_or_none"),
        # Everything but one of the others: rejected.
        (CONTENT | {"sha256": None}, "ck_documents_content_all_or_none"),
        (CONTENT | {"page_count": None}, "ck_documents_content_all_or_none"),
        (CONTENT | {"pipeline_version": None}, "ck_documents_content_all_or_none"),
    ],
)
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
    ["doc_key", "company_id", "doc_type", "fiscal_year", "period_end", "source_url", "file_name"],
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
        rows.stmt("documents", rows.document_values(company_id, file_name="other.pdf")),
        sqlstate=UNIQUE,
        constraint="uq_documents_doc_key",
    )


def test_document_same_pdf_under_two_doc_keys_rejected(
    conn: Connection, rows: Rows, company_id: int
) -> None:
    rows.document(company_id, doc_key="FAKECO-AR-FY2024", **CONTENT)
    assert_violates(
        conn,
        rows.stmt("documents", rows.document_values(company_id, doc_key="FAKECO-X", **CONTENT)),
        sqlstate=UNIQUE,
        constraint="uq_documents_sha256",
    )


def test_many_documents_may_lack_content(rows: Rows, company_id: int) -> None:
    # UNIQUE(sha256) must not block several enqueued (sha256 IS NULL) documents.
    rows.document(company_id, doc_key="FAKECO-1")
    rows.document(company_id, doc_key="FAKECO-2")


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


def test_period_end_is_stored_as_given(conn: Connection, rows: Rows, company_id: int) -> None:
    # Not derived from fiscal_year: an unusual year-end is kept exactly.
    doc = rows.document(company_id, fiscal_year=2024, period_end=date(2023, 12, 31))
    stored = conn.execute(text("SELECT period_end FROM documents WHERE id=:i"), {"i": doc})
    assert stored.scalar_one() == date(2023, 12, 31)


# ---------------------------------------------------------------- pages


def test_page_defaults(conn: Connection, rows: Rows, document_id: int) -> None:
    page = rows.page(document_id)
    flag = conn.execute(text("SELECT possibly_scanned FROM pages WHERE id=:i"), {"i": page})
    assert flag.scalar_one() is False


def test_page_no_starts_at_one(conn: Connection, rows: Rows, document_id: int) -> None:
    assert_violates(
        conn,
        rows.stmt("pages", rows.page_values(document_id, page_no=0)),
        sqlstate=CHECK,
        constraint="ck_pages_page_no_positive",
    )


def test_page_no_unique_per_document(conn: Connection, rows: Rows, document_id: int) -> None:
    rows.page(document_id)
    assert_violates(
        conn,
        rows.stmt("pages", rows.page_values(document_id)),
        sqlstate=UNIQUE,
        constraint="uq_pages_document_id_page_no",
    )


def test_page_unknown_document_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("pages", rows.page_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_pages_document_id",
    )


def test_page_text_required(conn: Connection, rows: Rows, document_id: int) -> None:
    assert_violates(
        conn,
        rows.stmt("pages", rows.page_values(document_id, text=None)),
        sqlstate=NOT_NULL,
        column="text",
    )


# ---------------------------------------------------------------- chunks


def test_chunk_valid_at_token_limit(rows: Rows, page_doc: int) -> None:
    rows.chunk(page_doc, token_count=512, heading="Segment results")


def test_chunk_must_sit_on_a_real_page(conn: Connection, rows: Rows, page_doc: int) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, page_no=2)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_chunks_page",
    )


def test_chunk_empty_text_rejected(conn: Connection, rows: Rows, page_doc: int) -> None:
    # Empty text always breaks the span rule too (char_end > char_start with zero length is
    # impossible), and Postgres reports whichever CHECK it evaluates first.
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, text="", char_start=0, char_end=0)),
        sqlstate=CHECK,
        constraint=("ck_chunks_text_nonempty", "ck_chunks_span_matches_text"),
    )


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"chunk_index": -1}, "ck_chunks_chunk_index_nonnegative"),
        ({"char_start": -1, "char_end": 11}, "ck_chunks_char_start_nonnegative"),
        # char_end must be after char_start ...
        ({"char_start": 5, "char_end": 5}, "ck_chunks_span_matches_text"),
        ({"char_start": 9, "char_end": 3}, "ck_chunks_span_matches_text"),
        # ... and the span length must equal the text length ("Revenue grew" is 12 chars).
        ({"char_start": 0, "char_end": 11}, "ck_chunks_span_matches_text"),
        ({"char_start": 0, "char_end": 13}, "ck_chunks_span_matches_text"),
        ({"token_count": 0}, "ck_chunks_token_count"),
        ({"token_count": 513}, "ck_chunks_token_count"),
    ],
)
def test_chunk_checks_reject(
    conn: Connection, rows: Rows, page_doc: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_chunk_span_counts_characters_not_bytes(rows: Rows, page_doc: int) -> None:
    # "₹" is 3 bytes in UTF-8 but one character; offsets are character offsets.
    rows.chunk(page_doc, text="₹ 1,234 crore", char_start=4, char_end=17)


def test_chunk_index_unique_per_document(conn: Connection, rows: Rows, page_doc: int) -> None:
    rows.chunk(page_doc)
    assert_violates(
        conn,
        rows.stmt("chunks", rows.chunk_values(page_doc)),
        sqlstate=UNIQUE,
        constraint="uq_chunks_document_id_chunk_index",
    )


@pytest.mark.parametrize("column", ["text", "token_count", "embedding"])
def test_chunk_required_columns(conn: Connection, rows: Rows, page_doc: int, column: str) -> None:
    values = rows.chunk_values(page_doc)
    values[column] = None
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


def test_chunk_tsv_is_generated_with_heading_weighted_a(
    conn: Connection, rows: Rows, page_doc: int
) -> None:
    chunk = rows.chunk(page_doc, heading="Dividend", text="Revenue grew")
    tsv = conn.execute(text("SELECT tsv::text FROM chunks WHERE id=:i"), {"i": chunk}).scalar_one()
    assert "'dividend':1A" in tsv
    assert "'revenu':2B" in tsv
    assert "'grew':3B" in tsv


def test_chunk_tsv_cannot_be_written(conn: Connection, rows: Rows, page_doc: int) -> None:
    chunk = rows.chunk(page_doc)
    assert_violates(
        conn,
        text("UPDATE chunks SET tsv = to_tsvector('english', 'forged') WHERE id = :i").bindparams(
            i=chunk
        ),
        sqlstate=GENERATED_ALWAYS,
    )


# ---------------------------------------------------------------- extracted_tables


def test_table_valid(rows: Rows, page_doc: int) -> None:
    rows.table(page_doc, caption=None, cells=[])


def test_table_must_sit_on_a_real_page(conn: Connection, rows: Rows, page_doc: int) -> None:
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc, page_no=7)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_extracted_tables_page",
    )


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"table_index": -1}, "ck_extracted_tables_table_index_nonnegative"),
        ({"cells": {"Revenue": "1,234.50"}}, "ck_extracted_tables_cells_array"),
        ({"cells": "Revenue | 1,234.50"}, "ck_extracted_tables_cells_array"),
        # char_end > char_start holds here, so only the non-negative rule can fire.
        ({"char_start": -1, "char_end": 10}, "ck_extracted_tables_char_start_nonnegative"),
        ({"char_start": 10, "char_end": 10}, "ck_extracted_tables_span"),
        ({"char_start": 10, "char_end": 4}, "ck_extracted_tables_span"),
    ],
)
def test_table_checks_reject(
    conn: Connection, rows: Rows, page_doc: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_table_index_unique_per_page(conn: Connection, rows: Rows, page_doc: int) -> None:
    rows.table(page_doc)
    assert_violates(
        conn,
        rows.stmt("extracted_tables", rows.table_values(page_doc)),
        sqlstate=UNIQUE,
        constraint="uq_extracted_tables_document_id_page_no_table_index",
    )


# ---------------------------------------------------------------- table_rows


def test_table_row_defaults_are_unknown_and_null(
    conn: Connection, rows: Rows, table_id: int
) -> None:
    row_id = rows.table_row(table_id)
    row = conn.execute(
        text(
            "SELECT period_type, basis, value, currency, unit, unit_raw, period_end"
            " FROM table_rows WHERE id=:i"
        ),
        {"i": row_id},
    ).one()
    assert tuple(row) == ("unknown", "unknown", None, None, None, None, None)


def test_table_row_value_is_exact_numeric(conn: Connection, rows: Rows, table_id: int) -> None:
    # Far beyond float precision: must round-trip exactly as Decimal.
    exact = Decimal("123456789012345678901234.567890123456789")
    row_id = rows.table_row(
        table_id, value=exact, raw_value="1,23,45,67,89,01,23,45,67,89,01,234.56"
    )
    stored = conn.execute(text("SELECT value FROM table_rows WHERE id=:i"), {"i": row_id})
    value = stored.scalar_one()
    assert isinstance(value, Decimal)
    assert value == exact


def test_table_row_fully_described(rows: Rows, table_id: int) -> None:
    rows.table_row(
        table_id,
        period_end=date(2024, 3, 31),
        period_type="full_year",
        basis="consolidated",
        value=Decimal("1234.50"),
        currency="INR",
        unit="crore",
        unit_raw="₹ in crore",
        period_raw="",  # blank header is stored as empty string
    )


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"row_index": -1}, "ck_table_rows_row_index_nonnegative"),
        ({"column_index": -1}, "ck_table_rows_column_index_nonnegative"),
        ({"period_type": "annual"}, "ck_table_rows_period_type"),
        ({"basis": "combined"}, "ck_table_rows_basis"),
        ({"currency": "inr"}, "ck_table_rows_currency"),
        ({"currency": "₹"}, "ck_table_rows_currency"),
        ({"unit": "crores"}, "ck_table_rows_unit"),
        ({"unit": "Cr"}, "ck_table_rows_unit"),
    ],
)
def test_table_row_checks_reject(
    conn: Connection, rows: Rows, table_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("table_rows", rows.table_row_values(table_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


@pytest.mark.parametrize(
    "column", ["metric", "period_raw", "raw_value", "page_no", "period_type", "basis"]
)
def test_table_row_required_columns(
    conn: Connection, rows: Rows, table_id: int, column: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("table_rows", rows.table_row_values(table_id, **{column: None})),
        sqlstate=NOT_NULL,
        column=column,
    )


def test_table_row_cell_unique(conn: Connection, rows: Rows, table_id: int) -> None:
    rows.table_row(table_id)
    assert_violates(
        conn,
        rows.stmt("table_rows", rows.table_row_values(table_id, metric="Other")),
        sqlstate=UNIQUE,
        constraint="uq_table_rows_table_id_cell",
    )


def test_table_row_unknown_table_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("table_rows", rows.table_row_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_table_rows_table_id",
    )


# ---------------------------------------------------------------- ingest_jobs


def test_job_defaults(conn: Connection, rows: Rows, document_id: int) -> None:
    job = rows.job(document_id)
    row = conn.execute(
        text(
            "SELECT status, attempts, max_attempts, locked_until, locked_by, last_error,"
            " next_run_at <= now() AS due, updated_at IS NOT NULL AS has_updated"
            " FROM ingest_jobs WHERE id=:i"
        ),
        {"i": job},
    ).one()
    assert tuple(row) == ("queued", 0, 5, None, None, None, True, True)


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"status": "done"}, "ck_ingest_jobs_status"),
        ({"status": "QUEUED"}, "ck_ingest_jobs_status"),
        ({"attempts": -1}, "ck_ingest_jobs_attempts_nonnegative"),
        ({"max_attempts": 0}, "ck_ingest_jobs_max_attempts_positive"),
        ({"attempts": 6, "max_attempts": 5}, "ck_ingest_jobs_attempts_within_max"),
        # running requires both locked_by and locked_until.
        ({"status": "running", "attempts": 1}, "ck_ingest_jobs_running_has_lock"),
        (
            {"status": "running", "attempts": 1, "locked_until": LOCK["locked_until"]},
            "ck_ingest_jobs_running_has_lock",
        ),
        (
            {"status": "running", "attempts": 1, "locked_by": LOCK["locked_by"]},
            "ck_ingest_jobs_running_has_lock",
        ),
    ],
)
def test_job_checks_reject(
    conn: Connection, rows: Rows, document_id: int, over: dict[str, Any], constraint: str
) -> None:
    assert_violates(
        conn,
        rows.stmt("ingest_jobs", rows.job_values(document_id, **over)),
        sqlstate=CHECK,
        constraint=constraint,
    )


def test_job_attempts_may_equal_max(rows: Rows, document_id: int) -> None:
    rows.job(document_id, status="failed", attempts=5, max_attempts=5)


def test_running_job_with_lock_accepted(rows: Rows, document_id: int) -> None:
    rows.job(document_id, status="running", attempts=1, **LOCK)


def test_claim_without_lock_rejected(conn: Connection, rows: Rows, document_id: int) -> None:
    # A claim UPDATE that flips to running but forgets the lease must fail.
    job = rows.job(document_id)
    jobs = rows.t["ingest_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == job).values(status="running", attempts=1),
        sqlstate=CHECK,
        constraint="ck_ingest_jobs_running_has_lock",
    )


def test_running_job_cannot_drop_its_lock(conn: Connection, rows: Rows, document_id: int) -> None:
    job = rows.job(document_id, status="running", attempts=1, **LOCK)
    jobs = rows.t["ingest_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == job).values(locked_until=None),
        sqlstate=CHECK,
        constraint="ck_ingest_jobs_running_has_lock",
    )


def _active(status: str) -> dict[str, Any]:
    return {"status": status, "attempts": 1, **LOCK} if status == "running" else {"status": status}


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
        rows.stmt("ingest_jobs", rows.job_values(document_id, **_active(second))),
        sqlstate=UNIQUE,
        constraint="uq_ingest_jobs_active_document",
    )


def test_finished_jobs_do_not_block_a_new_active_job(rows: Rows, document_id: int) -> None:
    rows.job(document_id, status="succeeded", attempts=1)
    rows.job(document_id, status="failed", attempts=5)
    rows.job(document_id, status="failed", attempts=2)
    rows.job(document_id, status="queued")


def test_job_cannot_become_active_alongside_another(
    conn: Connection, rows: Rows, document_id: int
) -> None:
    rows.job(document_id, status="queued")
    finished = rows.job(document_id, status="failed", attempts=1)
    jobs = rows.t["ingest_jobs"]
    assert_violates(
        conn,
        update(jobs).where(jobs.c.id == finished).values(status="queued"),
        sqlstate=UNIQUE,
        constraint="uq_ingest_jobs_active_document",
    )


def test_job_unknown_document_rejected(conn: Connection, rows: Rows) -> None:
    assert_violates(
        conn,
        rows.stmt("ingest_jobs", rows.job_values(999_999)),
        sqlstate=FOREIGN_KEY,
        constraint="fk_ingest_jobs_document_id",
    )


# ---------------------------------------------------------------- cascades


def _count(conn: Connection, table: str) -> int:
    return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def test_deleting_document_cascades_to_all_content(
    conn: Connection, rows: Rows, table_id: int, page_doc: int
) -> None:
    rows.chunk(page_doc)
    rows.table_row(table_id)
    rows.job(page_doc)
    documents = rows.t["documents"]

    conn.execute(delete(documents).where(documents.c.id == page_doc))

    for table in ("pages", "chunks", "extracted_tables", "table_rows", "ingest_jobs"):
        assert _count(conn, table) == 0, table


def test_deleting_page_cascades_to_its_chunks_and_tables(
    conn: Connection, rows: Rows, table_id: int, page_doc: int
) -> None:
    rows.page(page_doc, page_no=2)
    rows.chunk(page_doc, chunk_index=0, page_no=1)
    rows.chunk(page_doc, chunk_index=1, page_no=2)
    rows.table_row(table_id)
    pages = rows.t["pages"]

    conn.execute(delete(pages).where(pages.c.document_id == page_doc, pages.c.page_no == 1))

    chunks = rows.t["chunks"]
    remaining = conn.execute(select(chunks.c.page_no)).scalars().all()
    assert remaining == [2]
    assert _count(conn, "extracted_tables") == 0
    assert _count(conn, "table_rows") == 0
