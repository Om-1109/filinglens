"""SQLAlchemy models for the schema in docs/phase1-spec.md section 4.

Migrations are written by hand. `alembic check` compares these models with the migrated
database, but only the names of CHECK constraints and no partial-index conditions: change both
places together.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    REAL,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Send None as SQL NULL. By default it becomes the JSON value null, which NOT NULL accepts.
_JSONB = JSONB(none_as_null=True)
_ACTIVE_JOB = text("status IN ('queued', 'running')")


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012  (SQLAlchemy declares this attribute)
        str: Text,
        datetime: DateTime(timezone=True),
        list[str]: ARRAY(Text),
    }


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_companies"),
        UniqueConstraint("symbol", name="uq_companies_symbol"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    symbol: Mapped[str]
    name: Mapped[str]
    sector: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_documents"),
        UniqueConstraint("doc_key", name="uq_documents_doc_key"),
        ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name="fk_documents_company_id", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["supersedes_id"],
            ["documents.id"],
            name="fk_documents_supersedes_id",
            ondelete="RESTRICT",
        ),
        CheckConstraint("doc_key ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_documents_doc_key"),
        CheckConstraint(
            "doc_type IN ('annual_report', 'quarterly_results', 'call_transcript')",
            name="ck_documents_doc_type",
        ),
        CheckConstraint("fiscal_year BETWEEN 2000 AND 2100", name="ck_documents_fiscal_year"),
        CheckConstraint("fiscal_quarter BETWEEN 1 AND 4", name="ck_documents_fiscal_quarter"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256"),
        CheckConstraint("page_count > 0", name="ck_documents_page_count"),
        CheckConstraint(
            "(doc_type = 'annual_report') = (fiscal_quarter IS NULL)",
            name="ck_documents_annual_has_no_quarter",
        ),
        CheckConstraint(
            "(index_fingerprint IS NULL) = (indexed_at IS NULL)",
            name="ck_documents_indexed_together",
        ),
        CheckConstraint(
            "index_fingerprint IS NULL OR page_count IS NOT NULL",
            name="ck_documents_indexed_has_page_count",
        ),
        CheckConstraint("supersedes_id <> id", name="ck_documents_not_self_superseding"),
        Index("ix_documents_company_id_fiscal_year", "company_id", "fiscal_year"),
        Index("ix_documents_sha256", "sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    company_id: Mapped[int] = mapped_column(BigInteger)
    doc_key: Mapped[str]
    doc_type: Mapped[str]
    fiscal_year: Mapped[int] = mapped_column(SmallInteger)
    fiscal_quarter: Mapped[int | None] = mapped_column(SmallInteger)
    period_end: Mapped[date]
    published_on: Mapped[date]
    source_url: Mapped[str]
    sha256: Mapped[str]
    ocr_enabled: Mapped[bool] = mapped_column(server_default=false())
    supersedes_id: Mapped[int | None] = mapped_column(BigInteger)
    page_count: Mapped[int | None]
    index_fingerprint: Mapped[str | None]
    indexed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DocumentPage(Base):
    __tablename__ = "document_pages"
    __table_args__ = (
        PrimaryKeyConstraint("document_id", "page_no", name="pk_document_pages"),
        ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_pages_document_id",
            ondelete="CASCADE",
        ),
        CheckConstraint("page_no >= 1", name="ck_document_pages_page_no"),
        # Postgres sorts NaN above Infinity, so the upper bound rejects both.
        CheckConstraint(
            "width_pt > 0 AND width_pt < 'Infinity'", name="ck_document_pages_width_pt"
        ),
        CheckConstraint(
            "height_pt > 0 AND height_pt < 'Infinity'", name="ck_document_pages_height_pt"
        ),
        CheckConstraint(
            "(width_pt IS NULL) = (height_pt IS NULL)",
            name="ck_document_pages_size_both_or_neither",
        ),
        # Not "= ANY": that is NULL when flags contains a NULL, and a CHECK lets NULL pass.
        CheckConstraint(
            "(width_pt IS NOT NULL AND height_pt IS NOT NULL)"
            " OR flags @> ARRAY['parse_failed']::text[]",
            name="ck_document_pages_size_known_unless_failed",
        ),
        CheckConstraint("numeric_recall BETWEEN 0 AND 1", name="ck_document_pages_numeric_recall"),
    )

    document_id: Mapped[int] = mapped_column(BigInteger)
    page_no: Mapped[int]
    text: Mapped[str]
    raw_text: Mapped[str]
    width_pt: Mapped[float | None] = mapped_column(REAL)
    height_pt: Mapped[float | None] = mapped_column(REAL)
    numeric_recall: Mapped[float | None] = mapped_column(REAL)
    flags: Mapped[list[str]] = mapped_column(server_default="{}")


class ExtractedTable(Base):
    __tablename__ = "extracted_tables"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_extracted_tables"),
        UniqueConstraint(
            "document_id", "table_index", name="uq_extracted_tables_document_id_table_index"
        ),
        # Only the target of fk_chunks_table; id alone is already unique.
        UniqueConstraint(
            "id", "document_id", "page_no", name="uq_extracted_tables_id_document_id_page_no"
        ),
        ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["document_pages.document_id", "document_pages.page_no"],
            name="fk_extracted_tables_page",
            ondelete="CASCADE",
        ),
        CheckConstraint("table_index >= 0", name="ck_extracted_tables_table_index"),
        CheckConstraint("n_rows > 0", name="ck_extracted_tables_n_rows"),
        CheckConstraint("n_cols > 0", name="ck_extracted_tables_n_cols"),
        CheckConstraint("jsonb_typeof(bbox) = 'object'", name="ck_extracted_tables_bbox_object"),
        CheckConstraint("jsonb_typeof(cells) = 'array'", name="ck_extracted_tables_cells_array"),
        CheckConstraint(
            "unit_multiplier > 0 AND unit_multiplier < 'Infinity'",
            name="ck_extracted_tables_unit_multiplier",
        ),
        CheckConstraint(
            "basis IN ('consolidated', 'standalone', 'unknown')", name="ck_extracted_tables_basis"
        ),
        Index("ix_extracted_tables_document_id_page_no", "document_id", "page_no"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    document_id: Mapped[int] = mapped_column(BigInteger)
    page_no: Mapped[int]
    table_index: Mapped[int]
    title: Mapped[str | None]
    bbox: Mapped[Any] = mapped_column(_JSONB, nullable=False)
    n_rows: Mapped[int]
    n_cols: Mapped[int]
    cells: Mapped[list[dict[str, Any]]] = mapped_column(_JSONB)
    unit_raw: Mapped[str | None]
    unit_multiplier: Mapped[Decimal | None]
    basis: Mapped[str] = mapped_column(server_default="unknown")
    basis_raw: Mapped[str | None]
    flags: Mapped[list[str]] = mapped_column(server_default="{}")


class TableValue(Base):
    __tablename__ = "table_values"
    __table_args__ = (
        PrimaryKeyConstraint("table_id", "row_index", "col_index", name="pk_table_values"),
        ForeignKeyConstraint(
            ["table_id"],
            ["extracted_tables.id"],
            name="fk_table_values_table_id",
            ondelete="CASCADE",
        ),
        CheckConstraint("row_index >= 0", name="ck_table_values_row_index"),
        CheckConstraint("col_index >= 0", name="ck_table_values_col_index"),
        CheckConstraint(
            "value_kind IN ('number', 'dash', 'not_available', 'reference', 'unparsed')",
            name="ck_table_values_value_kind",
        ),
        CheckConstraint(
            "(value IS NOT NULL) = (value_kind = 'number')", name="ck_table_values_value_iff_number"
        ),
        CheckConstraint(
            "value > '-Infinity' AND value < 'Infinity'", name="ck_table_values_value_finite"
        ),
        CheckConstraint(
            "unchecked_reasons <@ ARRAY['row', 'column', 'section', 'unit', 'sign', 'duplicate',"
            " 'no_text_layer']::text[]",
            name="ck_table_values_unchecked_reasons",
        ),
        CheckConstraint(
            "cardinality(unchecked_reasons) = 0"
            " OR value_kind IN ('number', 'dash', 'not_available')",
            name="ck_table_values_unchecked_only_if_read",
        ),
    )

    table_id: Mapped[int] = mapped_column(BigInteger)
    row_index: Mapped[int]
    col_index: Mapped[int]
    row_label: Mapped[str]
    row_path: Mapped[list[str]] = mapped_column(server_default="{}")
    column_header: Mapped[str]
    raw_value: Mapped[str]
    value: Mapped[Decimal | None]
    value_kind: Mapped[str]
    unit_override: Mapped[str | None]
    unchecked_reasons: Mapped[list[str]] = mapped_column(server_default="{}")


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_chunks"),
        UniqueConstraint("document_id", "chunk_index", name="uq_chunks_document_id_chunk_index"),
        ForeignKeyConstraint(
            ["document_id", "page_no"],
            ["document_pages.document_id", "document_pages.page_no"],
            name="fk_chunks_page",
            ondelete="CASCADE",
        ),
        # A table chunk sits on its table's page. Not checked when table_id is null (text chunks).
        ForeignKeyConstraint(
            ["table_id", "document_id", "page_no"],
            ["extracted_tables.id", "extracted_tables.document_id", "extracted_tables.page_no"],
            name="fk_chunks_table",
            ondelete="CASCADE",
        ),
        CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index"),
        CheckConstraint("kind IN ('text', 'table')", name="ck_chunks_kind"),
        CheckConstraint("char_start >= 0", name="ck_chunks_char_start"),
        CheckConstraint("char_end > char_start", name="ck_chunks_char_end_after_start"),
        CheckConstraint(
            "length(content) = char_end - char_start", name="ck_chunks_content_matches_span"
        ),
        CheckConstraint("jsonb_typeof(bboxes) = 'array'", name="ck_chunks_bboxes_array"),
        CheckConstraint("token_count BETWEEN 1 AND 512", name="ck_chunks_token_count"),
        CheckConstraint(
            "(kind = 'table') = (table_id IS NOT NULL)", name="ck_chunks_table_iff_table_id"
        ),
        Index("ix_chunks_document_id_page_no", "document_id", "page_no"),
        Index("ix_chunks_table_id", "table_id", postgresql_where=text("table_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    document_id: Mapped[int] = mapped_column(BigInteger)
    page_no: Mapped[int]
    chunk_index: Mapped[int]
    kind: Mapped[str]
    table_id: Mapped[int | None] = mapped_column(BigInteger)
    content: Mapped[str]
    context_prefix: Mapped[str] = mapped_column(server_default="")
    char_start: Mapped[int]
    char_end: Mapped[int]
    bboxes: Mapped[list[Any]] = mapped_column(_JSONB)
    token_count: Mapped[int]
    embedding: Mapped[Any] = mapped_column(VECTOR(384), nullable=False)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_ingestion_jobs"),
        ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_ingestion_jobs_document_id",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_ingestion_jobs_status",
        ),
        CheckConstraint("max_attempts > 0", name="ck_ingestion_jobs_max_attempts"),
        CheckConstraint("attempts BETWEEN 0 AND max_attempts", name="ck_ingestion_jobs_attempts"),
        CheckConstraint(
            "(status = 'running') = (lease_token IS NOT NULL)"
            " AND (status = 'running') = (lease_expires_at IS NOT NULL)",
            name="ck_ingestion_jobs_lease_iff_running",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'failed')) = (finished_at IS NOT NULL)",
            name="ck_ingestion_jobs_finished_at_iff_done",
        ),
        CheckConstraint(
            "jsonb_typeof(metrics) = 'object'", name="ck_ingestion_jobs_metrics_object"
        ),
        Index(
            "uq_ingestion_jobs_active_document",
            "document_id",
            unique=True,
            postgresql_where=_ACTIVE_JOB,
        ),
        Index("ix_ingestion_jobs_active_run_after", "run_after", postgresql_where=_ACTIVE_JOB),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    document_id: Mapped[int] = mapped_column(BigInteger)
    index_fingerprint: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="queued")
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="3")
    run_after: Mapped[datetime] = mapped_column(server_default=func.now())
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None]
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    metrics: Mapped[dict[str, Any]] = mapped_column(_JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]
