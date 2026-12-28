"""Initial schema: companies, documents, pages, tables, table values, chunks, ingestion jobs.

Revision ID: 0001
Revises:
Create Date: 2026-12-28

Implements docs/phase1-spec.md section 4. Conventions:
- bigint identity primary keys, except the natural keys of document_pages and table_values.
- Enum-like columns are text + CHECK (not PG ENUM), so adding a value is a one-line migration.
- Every constraint is named, so errors and later migrations can refer to it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE_JOB = "status IN ('queued', 'running')"


def _id() -> sa.Column[int]:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False)


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _text_array(name: str) -> sa.Column[object]:
    return sa.Column(name, ARRAY(sa.Text), nullable=False, server_default="{}")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "companies",
        _id(),
        sa.Column("symbol", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("sector", sa.Text, nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="pk_companies"),
        sa.UniqueConstraint("symbol", name="uq_companies_symbol"),
    )

    op.create_table(
        "documents",
        _id(),
        sa.Column("company_id", sa.BigInteger, nullable=False),
        sa.Column("doc_key", sa.Text, nullable=False),
        sa.Column("doc_type", sa.Text, nullable=False),
        sa.Column("fiscal_year", sa.SmallInteger, nullable=False),
        sa.Column("fiscal_quarter", sa.SmallInteger, nullable=True),
        # From the manifest; never derived from fiscal_year.
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("published_on", sa.Date, nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("ocr_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("supersedes_id", sa.BigInteger, nullable=True),
        sa.Column("page_count", sa.Integer, nullable=True),
        sa.Column("index_fingerprint", sa.Text, nullable=True),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("doc_key", name="uq_documents_doc_key"),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name="fk_documents_company_id", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_id"],
            ["documents.id"],
            name="fk_documents_supersedes_id",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("doc_key ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_documents_doc_key"),
        sa.CheckConstraint(
            "doc_type IN ('annual_report', 'quarterly_results', 'call_transcript')",
            name="ck_documents_doc_type",
        ),
        sa.CheckConstraint("fiscal_year BETWEEN 2000 AND 2100", name="ck_documents_fiscal_year"),
        sa.CheckConstraint("fiscal_quarter BETWEEN 1 AND 4", name="ck_documents_fiscal_quarter"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256"),
        sa.CheckConstraint("page_count > 0", name="ck_documents_page_count"),
        sa.CheckConstraint(
            "(doc_type = 'annual_report') = (fiscal_quarter IS NULL)",
            name="ck_documents_annual_has_no_quarter",
        ),
        sa.CheckConstraint(
            "(index_fingerprint IS NULL) = (indexed_at IS NULL)",
            name="ck_documents_indexed_together",
        ),
        sa.CheckConstraint(
            "index_fingerprint IS NULL OR page_count IS NOT NULL",
            name="ck_documents_indexed_has_page_count",
        ),
        sa.CheckConstraint("supersedes_id <> id", name="ck_documents_not_self_superseding"),
    )
    op.create_index(
        "ix_documents_company_id_fiscal_year", "documents", ["company_id", "fiscal_year"]
    )
    # Not unique: the same PDF under two doc_keys is allowed with a warning.
    op.create_index("ix_documents_sha256", "documents", ["sha256"])

    op.create_table(
        "document_pages",
        sa.Column("document_id", sa.BigInteger, nullable=False),
        # 1-based PDF page index, not the printed page number.
        sa.Column("page_no", sa.Integer, nullable=False),
        # Page text with tables rendered in place, NUL-free. Chunk offsets index into it.
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("raw_text", sa.Text, nullable=False),
        # NULL only when parsing failed and no library could read the page size.
        sa.Column("width_pt", sa.REAL, nullable=True),
        sa.Column("height_pt", sa.REAL, nullable=True),
        sa.Column("numeric_recall", sa.REAL, nullable=True),
        _text_array("flags"),
        sa.PrimaryKeyConstraint("document_id", "page_no", name="pk_document_pages"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_pages_document_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("page_no >= 1", name="ck_document_pages_page_no"),
        # Postgres sorts NaN above Infinity, so the upper bound rejects both.
        sa.CheckConstraint(
            "width_pt > 0 AND width_pt < 'Infinity'", name="ck_document_pages_width_pt"
        ),
        sa.CheckConstraint(
            "height_pt > 0 AND height_pt < 'Infinity'", name="ck_document_pages_height_pt"
        ),
        sa.CheckConstraint(
            "(width_pt IS NULL) = (height_pt IS NULL)",
            name="ck_document_pages_size_both_or_neither",
        ),
        # Not "= ANY": that is NULL when flags contains a NULL, and a CHECK lets NULL pass.
        sa.CheckConstraint(
            "(width_pt IS NOT NULL AND height_pt IS NOT NULL)"
            " OR flags @> ARRAY['parse_failed']::text[]",
            name="ck_document_pages_size_known_unless_failed",
        ),
        sa.CheckConstraint(
            "numeric_recall BETWEEN 0 AND 1", name="ck_document_pages_numeric_recall"
        ),
    )

    op.create_table(
        "extracted_tables",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("table_index", sa.Integer, nullable=False),
        sa.Column("title", sa.Text, nullable=True),
        sa.Column("bbox", JSONB, nullable=False),
        sa.Column("n_rows", sa.Integer, nullable=False),
        sa.Column("n_cols", sa.Integer, nullable=False),
        # Source of truth for the table; table_values is only an interpretation.
        sa.Column("cells", JSONB, nullable=False),
        sa.Column("unit_raw", sa.Text, nullable=True),
        # Never guessed: NULL if the unit is not stated.
        sa.Column("unit_multiplier", sa.Numeric, nullable=True),
        sa.Column("basis", sa.Text, nullable=False, server_default="unknown"),
        sa.Column("basis_raw", sa.Text, nullable=True),
        _text_array("flags"),
        sa.PrimaryKeyConstraint("id", name="pk_extracted_tables"),
        sa.UniqueConstraint(
            "document_id", "table_index", name="uq_extracted_tables_document_id_table_index"
        ),
        # Only the target of fk_chunks_table; id alone is already unique.
        sa.UniqueConstraint(
            "id", "document_id", "page_no", name="uq_extracted_tables_id_document_id_page_no"
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["document_pages.document_id", "document_pages.page_no"],
            name="fk_extracted_tables_page",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("table_index >= 0", name="ck_extracted_tables_table_index"),
        sa.CheckConstraint("n_rows > 0", name="ck_extracted_tables_n_rows"),
        sa.CheckConstraint("n_cols > 0", name="ck_extracted_tables_n_cols"),
        sa.CheckConstraint("jsonb_typeof(bbox) = 'object'", name="ck_extracted_tables_bbox_object"),
        sa.CheckConstraint("jsonb_typeof(cells) = 'array'", name="ck_extracted_tables_cells_array"),
        sa.CheckConstraint(
            "unit_multiplier > 0 AND unit_multiplier < 'Infinity'",
            name="ck_extracted_tables_unit_multiplier",
        ),
        sa.CheckConstraint(
            "basis IN ('consolidated', 'standalone', 'unknown')", name="ck_extracted_tables_basis"
        ),
    )
    op.create_index(
        "ix_extracted_tables_document_id_page_no", "extracted_tables", ["document_id", "page_no"]
    )

    op.create_table(
        "table_values",
        sa.Column("table_id", sa.BigInteger, nullable=False),
        sa.Column("row_index", sa.Integer, nullable=False),
        sa.Column("col_index", sa.Integer, nullable=False),
        sa.Column("row_label", sa.Text, nullable=False),
        _text_array("row_path"),
        sa.Column("column_header", sa.Text, nullable=False),
        sa.Column("raw_value", sa.Text, nullable=False),
        # As printed, never scaled by the unit.
        sa.Column("value", sa.Numeric, nullable=True),
        sa.Column("value_kind", sa.Text, nullable=False),
        sa.Column("unit_override", sa.Text, nullable=True),
        sa.PrimaryKeyConstraint("table_id", "row_index", "col_index", name="pk_table_values"),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["extracted_tables.id"],
            name="fk_table_values_table_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("row_index >= 0", name="ck_table_values_row_index"),
        sa.CheckConstraint("col_index >= 0", name="ck_table_values_col_index"),
        sa.CheckConstraint(
            "value_kind IN ('number', 'dash', 'not_available', 'reference', 'unparsed')",
            name="ck_table_values_value_kind",
        ),
        sa.CheckConstraint(
            "(value IS NOT NULL) = (value_kind = 'number')", name="ck_table_values_value_iff_number"
        ),
        sa.CheckConstraint(
            "value > '-Infinity' AND value < 'Infinity'", name="ck_table_values_value_finite"
        ),
    )

    op.create_table(
        "chunks",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("chunk_index", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("table_id", sa.BigInteger, nullable=True),
        # Exactly document_pages.text[char_start:char_end]; the prefix is kept apart.
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("context_prefix", sa.Text, nullable=False, server_default=""),
        sa.Column("char_start", sa.Integer, nullable=False),
        sa.Column("char_end", sa.Integer, nullable=False),
        sa.Column("bboxes", JSONB, nullable=False),
        sa.Column("token_count", sa.Integer, nullable=False),
        sa.Column("embedding", VECTOR(384), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_chunks_document_id_chunk_index"),
        sa.ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["document_pages.document_id", "document_pages.page_no"],
            name="fk_chunks_page",
            ondelete="CASCADE",
        ),
        # A table chunk sits on its table's page. Not checked when table_id is null (text chunks).
        sa.ForeignKeyConstraint(
            ["table_id", "document_id", "page_no"],
            ["extracted_tables.id", "extracted_tables.document_id", "extracted_tables.page_no"],
            name="fk_chunks_table",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index"),
        sa.CheckConstraint("kind IN ('text', 'table')", name="ck_chunks_kind"),
        sa.CheckConstraint("char_start >= 0", name="ck_chunks_char_start"),
        sa.CheckConstraint("char_end > char_start", name="ck_chunks_char_end_after_start"),
        sa.CheckConstraint(
            "length(content) = char_end - char_start", name="ck_chunks_content_matches_span"
        ),
        sa.CheckConstraint("jsonb_typeof(bboxes) = 'array'", name="ck_chunks_bboxes_array"),
        sa.CheckConstraint("token_count BETWEEN 1 AND 512", name="ck_chunks_token_count"),
        sa.CheckConstraint(
            "(kind = 'table') = (table_id IS NOT NULL)", name="ck_chunks_table_iff_table_id"
        ),
    )
    op.create_index("ix_chunks_document_id_page_no", "chunks", ["document_id", "page_no"])
    op.create_index(
        "ix_chunks_table_id",
        "chunks",
        ["table_id"],
        postgresql_where=sa.text("table_id IS NOT NULL"),
    )

    op.create_table(
        "ingestion_jobs",
        _id(),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("index_fingerprint", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="queued"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.SmallInteger, nullable=False, server_default="3"),
        sa.Column(
            "run_after", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        # A fresh token for each claim; a worker holding an old one must write nothing.
        sa.Column("lease_token", sa.Uuid, nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("metrics", JSONB, nullable=False, server_default="{}"),
        _created_at(),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_jobs"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_ingestion_jobs_document_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_ingestion_jobs_status",
        ),
        sa.CheckConstraint("max_attempts > 0", name="ck_ingestion_jobs_max_attempts"),
        sa.CheckConstraint(
            "attempts BETWEEN 0 AND max_attempts", name="ck_ingestion_jobs_attempts"
        ),
        sa.CheckConstraint(
            "(status = 'running') = (lease_token IS NOT NULL)"
            " AND (status = 'running') = (lease_expires_at IS NOT NULL)",
            name="ck_ingestion_jobs_lease_iff_running",
        ),
        sa.CheckConstraint(
            "(status IN ('succeeded', 'failed')) = (finished_at IS NOT NULL)",
            name="ck_ingestion_jobs_finished_at_iff_done",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(metrics) = 'object'", name="ck_ingestion_jobs_metrics_object"
        ),
    )
    # At most one active (queued or running) job per document.
    op.create_index(
        "uq_ingestion_jobs_active_document",
        "ingestion_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_JOB),
    )
    # Used by the claim query.
    op.create_index(
        "ix_ingestion_jobs_active_run_after",
        "ingestion_jobs",
        ["run_after"],
        postgresql_where=sa.text(ACTIVE_JOB),
    )


def downgrade() -> None:
    # Indexes go with their tables. Drop children before parents.
    for table in (
        "ingestion_jobs",
        "chunks",
        "table_values",
        "extracted_tables",
        "document_pages",
        "documents",
        "companies",
    ):
        op.drop_table(table)
    # The vector extension is left in place on purpose: upgrade uses IF NOT EXISTS, so it may
    # have existed before this migration, and other schemas may depend on it.
