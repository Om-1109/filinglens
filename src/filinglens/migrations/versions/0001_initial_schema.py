"""Initial schema: companies, documents, pages, chunks, tables, table rows, ingest jobs.

Revision ID: 0001
Revises:
Create Date: 2026-12-21

Conventions (docs/plans/weeks5-6.md):
- Every PK is bigint GENERATED ALWAYS AS IDENTITY.
- Every table has created_at timestamptz NOT NULL DEFAULT now().
- Enum-like columns are text + CHECK (not PG ENUM), so adding a value is a one-line migration.
- Constraints are named explicitly so errors and later migrations can refer to them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 384  # BAAI/bge-small-en-v1.5
MAX_CHUNK_TOKENS = 512  # bge limit, special tokens and heading included


def _id() -> sa.Column[int]:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True)


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _in(column: str, values: Sequence[str]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


DOC_TYPES = ("annual_report", "quarterly_result", "transcript")
PERIOD_TYPES = ("quarter", "half_year", "nine_months", "full_year", "point_in_time", "unknown")
BASES = ("consolidated", "standalone", "unknown")
CURRENCIES = ("INR", "USD", "other")
UNITS = ("ones", "thousand", "lakh", "crore", "million", "billion", "percent", "per_share", "count")
JOB_STATUSES = ("queued", "running", "succeeded", "failed")
ACTIVE_JOB = "status IN ('queued', 'running')"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "companies",
        _id(),
        sa.Column("ticker", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("sector", sa.Text, nullable=True),
        _created_at(),
        sa.UniqueConstraint("ticker", name="uq_companies_ticker"),
        sa.CheckConstraint("ticker = upper(ticker)", name="ck_companies_ticker_upper"),
    )

    op.create_table(
        "documents",
        _id(),
        sa.Column("doc_key", sa.Text, nullable=False),
        sa.Column("company_id", sa.BigInteger, nullable=False),
        sa.Column("doc_type", sa.Text, nullable=False),
        sa.Column("fiscal_year", sa.SmallInteger, nullable=False),
        sa.Column("quarter", sa.SmallInteger, nullable=True),
        # Source of truth from the manifest; never derived from fiscal_year.
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("file_name", sa.Text, nullable=False),
        # Content fields: set together, only inside the content transaction.
        sa.Column("sha256", sa.CHAR(64), nullable=True),
        sa.Column("page_count", sa.Integer, nullable=True),
        sa.Column("pipeline_version", sa.Text, nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.UniqueConstraint("doc_key", name="uq_documents_doc_key"),
        sa.UniqueConstraint("sha256", name="uq_documents_sha256"),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name="fk_documents_company_id",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_in("doc_type", DOC_TYPES), name="ck_documents_doc_type"),
        sa.CheckConstraint("fiscal_year BETWEEN 2000 AND 2100", name="ck_documents_fiscal_year"),
        sa.CheckConstraint("quarter BETWEEN 1 AND 4", name="ck_documents_quarter_range"),
        sa.CheckConstraint(
            "(doc_type = 'annual_report' AND quarter IS NULL)"
            " OR (doc_type = 'quarterly_result' AND quarter IS NOT NULL)"
            " OR doc_type = 'transcript'",
            name="ck_documents_quarter_matches_doc_type",
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256_hex"),
        sa.CheckConstraint("page_count > 0", name="ck_documents_page_count_positive"),
        sa.CheckConstraint(
            "(sha256 IS NULL AND page_count IS NULL AND pipeline_version IS NULL"
            " AND ingested_at IS NULL)"
            " OR (sha256 IS NOT NULL AND page_count IS NOT NULL AND pipeline_version IS NOT NULL"
            " AND ingested_at IS NOT NULL)",
            name="ck_documents_content_all_or_none",
        ),
    )

    op.create_table(
        "pages",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        # Physical PDF page, starting at 1 (not the printed page number).
        sa.Column("page_no", sa.Integer, nullable=False),
        # Canonical page text, tables included, NUL-free. Chunk offsets index into it.
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("possibly_scanned", sa.Boolean, nullable=False, server_default=sa.false()),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_pages_document_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("document_id", "page_no", name="uq_pages_document_id_page_no"),
        sa.CheckConstraint("page_no >= 1", name="ck_pages_page_no_positive"),
    )

    op.create_table(
        "chunks",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("chunk_index", sa.Integer, nullable=False),
        # Kept apart from text; holds repeated table headers for continuation chunks.
        sa.Column("heading", sa.Text, nullable=True),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("char_start", sa.Integer, nullable=False),
        sa.Column("char_end", sa.Integer, nullable=False),
        sa.Column("token_count", sa.Integer, nullable=False),
        sa.Column("embedding", VECTOR(EMBEDDING_DIM), nullable=False),
        sa.Column(
            "tsv",
            TSVECTOR,
            sa.Computed(
                "setweight(to_tsvector('english', coalesce(heading, '')), 'A')"
                " || setweight(to_tsvector('english', text), 'B')",
                persisted=True,
            ),
        ),
        _created_at(),
        # Composite FK: a chunk must sit on a real page of its document.
        sa.ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["pages.document_id", "pages.page_no"],
            name="fk_chunks_page",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_chunks_document_id_chunk_index"),
        sa.CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index_nonnegative"),
        sa.CheckConstraint("length(text) > 0", name="ck_chunks_text_nonempty"),
        sa.CheckConstraint("char_start >= 0", name="ck_chunks_char_start_nonnegative"),
        sa.CheckConstraint(
            "char_end > char_start AND char_length(text) = char_end - char_start",
            name="ck_chunks_span_matches_text",
        ),
        sa.CheckConstraint(
            f"token_count BETWEEN 1 AND {MAX_CHUNK_TOKENS}", name="ck_chunks_token_count"
        ),
    )
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], postgresql_using="gin")
    op.create_index("ix_chunks_document_id_page_no", "chunks", ["document_id", "page_no"])
    # Deliberately no HNSW (or any ANN) index on embedding, per the plan.

    op.create_table(
        "extracted_tables",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("table_index", sa.Integer, nullable=False),
        sa.Column("caption", sa.Text, nullable=True),
        # Raw rows of cell strings, as extracted.
        sa.Column("cells", JSONB, nullable=False),
        # Where the table's rendered text sits in pages.text.
        sa.Column("char_start", sa.Integer, nullable=False),
        sa.Column("char_end", sa.Integer, nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["pages.document_id", "pages.page_no"],
            name="fk_extracted_tables_page",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "document_id",
            "page_no",
            "table_index",
            name="uq_extracted_tables_document_id_page_no_table_index",
        ),
        sa.CheckConstraint("table_index >= 0", name="ck_extracted_tables_table_index_nonnegative"),
        sa.CheckConstraint("jsonb_typeof(cells) = 'array'", name="ck_extracted_tables_cells_array"),
        sa.CheckConstraint("char_start >= 0", name="ck_extracted_tables_char_start_nonnegative"),
        sa.CheckConstraint("char_end > char_start", name="ck_extracted_tables_span"),
    )

    op.create_table(
        "table_rows",
        _id(),
        sa.Column("table_id", sa.BigInteger, nullable=False),
        sa.Column("row_index", sa.Integer, nullable=False),
        sa.Column("column_index", sa.Integer, nullable=False),
        sa.Column("metric", sa.Text, nullable=False),
        # Header exactly as printed; empty string if the header is blank.
        sa.Column("period_raw", sa.Text, nullable=False),
        sa.Column("period_end", sa.Date, nullable=True),
        sa.Column("period_type", sa.Text, nullable=False, server_default="unknown"),
        sa.Column("basis", sa.Text, nullable=False, server_default="unknown"),
        # Unconstrained NUMERIC (never float). NULL when parsing fails or the cell is "-".
        sa.Column("value", sa.Numeric, nullable=True),
        sa.Column("raw_value", sa.Text, nullable=False),
        # Never guessed: NULL if not stated. value is stored in its stated unit, not scaled.
        sa.Column("currency", sa.Text, nullable=True),
        sa.Column("unit", sa.Text, nullable=True),
        sa.Column("unit_raw", sa.Text, nullable=True),
        # Copy of the table's page; set by the app.
        sa.Column("page_no", sa.Integer, nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["extracted_tables.id"],
            name="fk_table_rows_table_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "table_id", "row_index", "column_index", name="uq_table_rows_table_id_cell"
        ),
        sa.CheckConstraint("row_index >= 0", name="ck_table_rows_row_index_nonnegative"),
        sa.CheckConstraint("column_index >= 0", name="ck_table_rows_column_index_nonnegative"),
        sa.CheckConstraint(_in("period_type", PERIOD_TYPES), name="ck_table_rows_period_type"),
        sa.CheckConstraint(_in("basis", BASES), name="ck_table_rows_basis"),
        sa.CheckConstraint(_in("currency", CURRENCIES), name="ck_table_rows_currency"),
        sa.CheckConstraint(_in("unit", UNITS), name="ck_table_rows_unit"),
    )
    op.create_index("ix_table_rows_metric", "table_rows", ["metric"])

    op.create_table(
        "ingest_jobs",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer, nullable=False, server_default="5"),
        sa.Column(
            "next_run_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        # Claim token: worker id + a fresh uuid for each claim.
        sa.Column("locked_by", sa.Text, nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_ingest_jobs_document_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in("status", JOB_STATUSES), name="ck_ingest_jobs_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_ingest_jobs_attempts_nonnegative"),
        sa.CheckConstraint("max_attempts > 0", name="ck_ingest_jobs_max_attempts_positive"),
        sa.CheckConstraint("attempts <= max_attempts", name="ck_ingest_jobs_attempts_within_max"),
        # A running job is always held by a claim: both the token and the lease are set.
        sa.CheckConstraint(
            "status <> 'running' OR (locked_by IS NOT NULL AND locked_until IS NOT NULL)",
            name="ck_ingest_jobs_running_has_lock",
        ),
    )
    # At most one active (queued or running) job per document.
    op.create_index(
        "uq_ingest_jobs_active_document",
        "ingest_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_JOB),
    )
    # Used by the claim query.
    op.create_index(
        "ix_ingest_jobs_next_run_at_active",
        "ingest_jobs",
        ["next_run_at"],
        postgresql_where=sa.text(ACTIVE_JOB),
    )


def downgrade() -> None:
    # Indexes go with their tables. Drop children before parents.
    for table in (
        "ingest_jobs",
        "table_rows",
        "extracted_tables",
        "chunks",
        "pages",
        "documents",
        "companies",
    ):
        op.drop_table(table)
    # The vector extension is left in place on purpose: upgrade uses IF NOT EXISTS, so it may
    # have existed before this migration, and other schemas may depend on it.
