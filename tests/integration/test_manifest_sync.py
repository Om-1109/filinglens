"""The manifest sync: companies and documents match the manifest, and nothing is ever deleted."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from filinglens.db.models import Company, Document
from filinglens.errors import ManifestError
from filinglens.manifest import ManifestRow, sync


def fake_row(doc_key: str = "fakeco-ar-fy2024", **over: Any) -> ManifestRow:
    values: dict[str, Any] = {
        "doc_key": doc_key,
        "symbol": "FAKECO",
        "company_name": "Fake Widgets Ltd",
        "sector": "Widgets",
        "doc_type": "annual_report",
        "fiscal_year": "2024",
        "period_end": "2024-03-31",
        "published_on": "2024-05-20",
        "source_url": "https://example.com/fake.pdf",
        "sha256": "a" * 64,
        "ocr_enabled": "false",
    }
    return ManifestRow.model_validate(values | over)


def run_sync(conn: Connection, *rows: ManifestRow) -> list[str]:
    # A new session each time, as in two separate runs.
    with Session(conn, join_transaction_mode="create_savepoint") as session, session.begin():
        return sync(session, rows)


def snapshot(conn: Connection) -> list[Any]:
    """Every row with its physical position (ctid), which any UPDATE changes."""
    return [
        conn.execute(text(f"SELECT ctid::text, * FROM {table} ORDER BY id")).all()  # noqa: S608
        for table in ("companies", "documents")
    ]


def test_first_sync_adds_companies_and_documents(conn: Connection) -> None:
    orphaned = run_sync(
        conn,
        # Supersedes a later line, so its target has no id yet.
        fake_row("fakeco-ar-fy2024-r1", sha256="b" * 64, supersedes="fakeco-ar-fy2024"),
        fake_row(),
        fake_row(
            "shamco-q1-fy2025",
            symbol="SHAMCO",
            company_name="Sham Motors",
            sector="Autos",
            doc_type="quarterly_results",
            fiscal_year="2025",
            fiscal_quarter="1",
            period_end="2024-06-30",
            published_on="2024-07-15",
            source_url="https://example.com/sham.pdf",
            sha256="c" * 64,
            # The manifest rejects true until OCR exists, but sync must still copy the column.
        ).model_copy(update={"ocr_enabled": True}),
    )

    assert orphaned == []
    with Session(conn) as session:
        companies = {c.symbol: c for c in session.query(Company)}
        documents = {d.doc_key: d for d in session.query(Document)}
        assert {(c.symbol, c.name, c.sector) for c in companies.values()} == {
            ("FAKECO", "Fake Widgets Ltd", "Widgets"),
            ("SHAMCO", "Sham Motors", "Autos"),
        }
        assert len(documents) == 3
        original, revised = documents["fakeco-ar-fy2024"], documents["fakeco-ar-fy2024-r1"]
        assert original.supersedes_id is None
        assert revised.supersedes_id == original.id
        assert original.company_id == revised.company_id == companies["FAKECO"].id
        sham = documents["shamco-q1-fy2025"]
        assert sham.company_id == companies["SHAMCO"].id
        assert sham.doc_type == "quarterly_results"
        assert (sham.fiscal_year, sham.fiscal_quarter) == (2025, 1)
        assert (sham.period_end, sham.published_on) == (date(2024, 6, 30), date(2024, 7, 15))
        assert sham.source_url == "https://example.com/sham.pdf"
        assert sham.sha256 == "c" * 64
        assert sham.ocr_enabled is True


def test_second_sync_changes_nothing(conn: Connection) -> None:
    rows = [
        fake_row(),
        fake_row("fakeco-ar-fy2024-r1", sha256="b" * 64, supersedes="fakeco-ar-fy2024"),
    ]
    run_sync(conn, *rows)
    before = snapshot(conn)

    assert run_sync(conn, *rows) == []

    assert snapshot(conn) == before


def test_corrected_metadata_is_updated_in_place(conn: Connection) -> None:
    run_sync(conn, fake_row(), fake_row("fakeco-ar-fy2023", sha256="b" * 64))
    indexed = {"n": 12, "at": datetime(2024, 6, 1, tzinfo=UTC)}
    conn.execute(
        text("UPDATE documents SET page_count = :n, index_fingerprint = 'fake', indexed_at = :at"),
        indexed,
    )
    ids = conn.execute(text("SELECT doc_key, id FROM documents ORDER BY id")).all()

    renamed = {"company_name": "Fake Widgets India Ltd", "sector": "Gadgets"}
    run_sync(
        conn,
        fake_row(period_end="2024-03-30", supersedes="fakeco-ar-fy2023", **renamed),
        fake_row("fakeco-ar-fy2023", sha256="b" * 64, **renamed),
    )

    assert conn.execute(text("SELECT doc_key, id FROM documents ORDER BY id")).all() == ids
    with Session(conn) as session:
        company = session.query(Company).one()
        assert (company.name, company.sector) == ("Fake Widgets India Ltd", "Gadgets")
        document = session.query(Document).filter_by(doc_key="fakeco-ar-fy2024").one()
        assert document.period_end == date(2024, 3, 30)
        assert document.supersedes_id == {key: id_ for key, id_ in ids}["fakeco-ar-fy2023"]
        # What ingestion wrote is not the manifest's to change.
        assert (document.page_count, document.index_fingerprint) == (12, "fake")


def test_orphaned_documents_are_reported_and_kept(conn: Connection) -> None:
    gone = fake_row("shamco-ar-fy2024", symbol="SHAMCO", company_name="Sham Motors")
    run_sync(conn, fake_row(), gone)
    before = snapshot(conn)

    assert run_sync(conn, fake_row()) == ["shamco-ar-fy2024"]
    assert snapshot(conn) == before
    # Putting the line back is not a new document.
    assert run_sync(conn, fake_row(), gone) == []
    assert snapshot(conn) == before


def test_changed_hash_is_refused_and_nothing_is_written(conn: Connection) -> None:
    run_sync(conn, fake_row())
    before = snapshot(conn)

    with pytest.raises(ManifestError, match="fakeco-ar-fy2024: sha256 differs"):
        run_sync(
            conn,
            fake_row("newco-ar-fy2024", symbol="NEWCO", company_name="Newly Fake"),
            fake_row(sha256="b" * 64, company_name="Renamed Fake"),
        )

    assert snapshot(conn) == before
