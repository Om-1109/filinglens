"""Indexing one filing: what is stored, and that readers and failures never see half of it."""

import dataclasses
import hashlib
from collections.abc import Callable, Sequence
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from dbutil import Rows
from pdfutil import write_pdf
from sqlalchemy import Engine, Table, text
from sqlalchemy.exc import IntegrityError

from filinglens import chunking
from filinglens.config import ParseOptions, Settings
from filinglens.pipeline import Beat, Prepared, index_document, index_fingerprint, prepare
from filinglens.safe_parsing import parse_document
from filinglens.types import (
    BBox,
    ParsedDocument,
    ParsedPage,
    TableBlock,
    TableCell,
    TextBlock,
    Word,
)

STORED = ("documents", "document_pages", "extracted_tables", "table_values", "chunks")


def box(left: float, top: float, width: float = 100) -> BBox:
    return BBox(left, top, left + width, top + 10)


def fake_page(page_no: int, year: int) -> ParsedPage:
    """A heading, a sentence and a table with two rows, all of them also printed."""
    blocks = [
        TextBlock("section_header", f"Mango sales {year}", box(50, 50), is_furniture=False),
        TextBlock("text", f"We sold {year} mangoes.", box(50, 70), is_furniture=False),
        TextBlock("text", "(In ₹ crore)", box(50, 90), is_furniture=False),
    ]
    rows = [["Particulars", str(year)], ["Mangoes", "1,234.50"], ["Pears", "-"]]
    cells = tuple(
        TableCell(
            row,
            col,
            1,
            1,
            content,
            row == 0,
            row > 0 and col == 0,
            box(50 + 200 * col, 110 + 20 * row),
        )
        for row, line in enumerate(rows)
        for col, content in enumerate(line)
    )
    printed = [(block.text, block.bbox) for block in blocks]
    printed += [(cell.text, cell.bbox) for cell in cells if cell.bbox]
    words = tuple(
        Word(word, BBox(place.l + 25 * i, place.t, place.l + 25 * i + 20, place.b))
        for content, place in printed
        for i, word in enumerate(content.split())
    )
    table = TableBlock("table", box(50, 110, 300), len(rows), 2, cells)
    return ParsedPage(
        page_no=page_no,
        width_pt=600.0,
        height_pt=800.0,
        blocks=(*blocks, dataclasses.replace(table, bbox=BBox(50, 110, 350, 160))),
        raw_text=" ".join(word.text for word in words),
        words=words,
        dropped_repeats=0,
        flags=(),
    )


FAILED_PAGE = ParsedPage(2, None, None, (), "", (), 0, ("parse_failed",))


def filing(year: int = 2026) -> ParsedDocument:
    # Long enough for one failed page to be less than 5%.
    pages = [fake_page(number, year) for number in range(1, 22)]
    return ParsedDocument((pages[0], FAILED_PAGE, *pages[2:]))


def token_spans(content: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for word in content.split():
        start = content.index(word, start)
        spans.append((start, start + len(word)))
        start += len(word)
    return spans


def fake_embed(texts: Sequence[str], beat: Beat) -> list[list[float]]:
    beat()
    return [[float(len(content))] + [0.0] * 383 for content in texts]


def no_download() -> None:
    pass


def prepared(year: int = 2026) -> Prepared:
    return prepare(lambda: filing(year), 20, token_spans, fake_embed, lambda: None)


@pytest.fixture
def db(own_engine: Engine) -> Engine:
    return own_engine


@pytest.fixture
def document_id(db: Engine, tables: dict[str, Table]) -> int:
    with db.begin() as conn:
        rows = Rows(conn, tables)
        return rows.document(rows.company())


def stored(db: Engine) -> dict[str, list[Any]]:
    """Every row with its physical position, which any new or changed row changes."""
    with db.connect() as conn:
        return {
            name: conn.execute(
                text(f"SELECT ctid::text, xmin::text, t.* FROM {name} t ORDER BY ctid")  # noqa: S608
            ).all()  # type: ignore[misc]
            for name in STORED
        }


def query(db: Engine, statement: str) -> list[Any]:
    with db.connect() as conn:
        return list(conn.execute(text(statement)))


def test_the_whole_filing_is_stored(db: Engine, document_id: int) -> None:
    assert index_document(db, document_id, "f1", prepared)

    ((pages, fingerprint, is_dated),) = query(
        db, "SELECT page_count, index_fingerprint, indexed_at IS NOT NULL FROM documents"
    )
    assert (pages, fingerprint, is_dated) == (21, "f1", True)
    failed = query(db, "SELECT page_no, text, width_pt FROM document_pages WHERE flags <> '{}'")
    assert failed == [(2, "", None)]
    assert query(db, "SELECT count(*), max(table_index) FROM extracted_tables") == [(20, 19)]
    first = query(
        db,
        "SELECT row_label, column_header, value, value_kind, unchecked_reasons, title, unit_raw,"
        " unit_multiplier, v.row_index"
        " FROM table_values v JOIN extracted_tables t ON t.id = table_id"
        " WHERE page_no = 1 ORDER BY v.row_index",
    )
    assert first == [
        (
            "Mangoes",
            "2026",
            Decimal("1234.50"),
            "number",
            [],
            "Mango sales 2026",
            "(In ₹ crore)",
            10**7,
            1,
        ),
        ("Pears", "2026", None, "dash", [], "Mango sales 2026", "(In ₹ crore)", 10**7, 2),
    ]


def test_every_chunk_is_a_piece_of_its_page(db: Engine, document_id: int) -> None:
    index_document(db, document_id, "f1", prepared)

    wrong = (
        "SELECT count(*) FROM chunks c JOIN document_pages p USING (document_id, page_no)"
        " WHERE substr(p.text, char_start + 1, char_end - char_start) <> content"
    )
    assert query(db, wrong) == [(0,)]
    order = query(db, "SELECT chunk_index, page_no, kind, table_id FROM chunks ORDER BY 1")
    assert [row[0] for row in order] == list(range(len(order)))
    assert [row[1] for row in order] == sorted(row[1] for row in order)
    assert {row[1] for row in order} == {1, *range(3, 22)}
    places = "SELECT c.page_no = t.page_no FROM chunks c JOIN extracted_tables t ON t.id = table_id"
    assert query(db, places) == [(True,)] * 20


def test_each_chunk_has_its_own_vector(db: Engine, document_id: int) -> None:
    index_document(db, document_id, "f1", prepared)

    rows = query(
        db,
        "SELECT context_prefix || E'\\n' || content, (embedding::real[])[1],"
        " vector_dims(embedding) FROM chunks",
    )
    assert rows
    assert all((len(content), 384) == (first, size) for content, first, size in rows)


def test_a_filing_that_is_already_stored_is_skipped(db: Engine, document_id: int) -> None:
    index_document(db, document_id, "f1", prepared)
    before = stored(db)

    def never() -> Prepared:
        raise AssertionError("the filing was read again")

    assert not index_document(db, document_id, "f1", never)
    assert stored(db) == before


class LoggedParser:
    """Stands in for docling and writes down the pages it is asked for."""

    def __init__(self, log: Path, options: ParseOptions) -> None:
        self._log = log

    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument:
        with self._log.open("a") as file:
            file.write(f"{first_page}-{last_page}\n")
        return ParsedDocument(
            tuple(fake_page(number, 2026) for number in range(first_page, last_page + 1))
        )


def test_a_new_chunk_setting_is_used_without_parsing_again(
    db: Engine, document_id: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "One", "Two", "Three")
    log = tmp_path / "parsed.log"
    options = ParseOptions(window_pages=2)

    def index() -> bool:
        parse = partial(
            parse_document,
            pdf,
            hashlib.sha256(pdf.read_bytes()).hexdigest(),
            options,
            Settings.model_validate({}),
            cache_dir=tmp_path / "cache",
            download=no_download,
            load_parser=partial(LoggedParser, log),
        )
        work = partial(prepare, parse, 2, token_spans, fake_embed, lambda: None)
        return index_document(db, document_id, index_fingerprint(options), work)

    assert index()
    assert query(db, "SELECT count(*) FROM chunks") == [(3,)]
    assert not index()

    # The short text before a table is now a chunk of its own.
    monkeypatch.setattr(chunking, "LEAD_TOKENS", 0)

    assert index()
    assert query(db, "SELECT count(*) FROM chunks") == [(6,)]
    assert log.read_text() == "1-2\n3-3\n"


def test_a_new_version_replaces_the_old_one(db: Engine, document_id: int) -> None:
    index_document(db, document_id, "f1", prepared)
    counts = {name: len(rows) for name, rows in stored(db).items()}

    assert index_document(db, document_id, "f2", lambda: prepared(2027))

    assert {name: len(rows) for name, rows in stored(db).items()} == counts
    assert query(db, "SELECT DISTINCT title FROM extracted_tables") == [("Mango sales 2027",)]
    assert query(db, "SELECT count(*) FROM chunks WHERE content LIKE '%2026%'") == [(0,)]


def broken_parse() -> Prepared:
    raise RuntimeError("fake fault")


def broken_embedding() -> Prepared:
    def embed(texts: Sequence[str], beat: Beat) -> list[list[float]]:
        raise RuntimeError("fake fault")

    return prepare(filing, 20, token_spans, embed, lambda: None)


def broken_last_chunk() -> Prepared:
    # The database refuses the last row of the last table, when all others are written.
    whole = prepared(2027)
    *others, last = whole.chunks
    return dataclasses.replace(whole, chunks=[*others, dataclasses.replace(last, token_count=513)])


def broken_value() -> Prepared:
    whole = prepared(2027)
    *others, (table,) = whole.tables
    values = (*table.values[:-1], dataclasses.replace(table.values[-1], value_kind="number"))
    return dataclasses.replace(
        whole, tables=[*others, (dataclasses.replace(table, values=values),)]
    )


@pytest.mark.parametrize("fault", [broken_parse, broken_embedding, broken_value, broken_last_chunk])
def test_a_failure_halfway_keeps_the_old_version(
    db: Engine, document_id: int, fault: Callable[[], Prepared]
) -> None:
    index_document(db, document_id, "f1", prepared)
    before = stored(db)

    with pytest.raises((RuntimeError, IntegrityError)):
        index_document(db, document_id, "f2", fault)

    assert stored(db) == before


def test_a_failure_of_the_first_run_stores_nothing(db: Engine, document_id: int) -> None:
    with pytest.raises(IntegrityError):
        index_document(db, document_id, "f1", broken_last_chunk)

    rows = stored(db)
    assert [len(rows[name]) for name in STORED] == [1, 0, 0, 0, 0]


def test_no_transaction_is_open_during_the_slow_work(db: Engine, document_id: int) -> None:
    seen = []

    def look() -> None:
        seen.extend(
            query(
                db,
                "SELECT state FROM pg_stat_activity WHERE pid <> pg_backend_pid()"
                " AND datname = current_database() AND xact_start IS NOT NULL",
            )
        )
        seen.append("looked")

    def parse() -> ParsedDocument:
        look()
        return filing()

    def embed(texts: Sequence[str], beat: Beat) -> list[list[float]]:
        look()
        return fake_embed(texts, beat)

    index_document(
        db, document_id, "f1", lambda: prepare(parse, 20, token_spans, embed, lambda: None)
    )

    assert seen == ["looked", "looked"]


def test_readers_see_the_old_version_until_the_new_one_is_complete(
    db: Engine, document_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = (
        "SELECT (SELECT index_fingerprint FROM documents),"
        " (SELECT string_agg(DISTINCT substring(text, 'sales (....)'), ' ') FROM document_pages),"
        " (SELECT string_agg(DISTINCT right(title, 4), ' ') FROM extracted_tables),"
        " (SELECT string_agg(DISTINCT column_header, ' ') FROM table_values),"
        " (SELECT string_agg(DISTINCT substring(context_prefix, 'sales (....)'), ' ') FROM chunks)"
    )
    index_document(db, document_id, "f1", prepared)
    seen = []

    from filinglens import pipeline

    real_store = pipeline.store

    def watched_store(*args: Any) -> None:
        seen.extend(query(db, versions))
        real_store(*args)
        seen.extend(query(db, versions))  # every row is written, but not committed

    monkeypatch.setattr(pipeline, "store", watched_store)
    index_document(db, document_id, "f2", lambda: prepared(2027))
    seen.extend(query(db, versions))

    old, new = ("f1", *["2026"] * 4), ("f2", *["2027"] * 4)
    assert seen == [old, old, new]


def test_another_filing_is_not_touched(
    db: Engine, document_id: int, tables: dict[str, Table]
) -> None:
    index_document(db, document_id, "f1", prepared)
    with db.begin() as conn:
        rows = Rows(conn, tables)
        other = rows.document(rows.company(symbol="SHAMCO"), doc_key="shamco-ar-fy2024")
    before = stored(db)

    index_document(db, other, "f1", lambda: prepared(2027))

    after = stored(db)
    for name in STORED[1:]:
        assert set(map(str, before[name])) < set(map(str, after[name]))


def test_the_work_is_measured_and_gives_signs_of_life() -> None:
    beats = []

    whole = prepare(filing, 20, token_spans, fake_embed, lambda: beats.append(1))

    assert len(beats) >= 4
    assert set(whole.metrics["seconds"]) == {"parse", "tables", "chunks", "embed"}
    assert whole.metrics["pages"] == 21
    assert whole.metrics["tables"] == 20
    assert whole.metrics["values"] == 40
    assert whole.metrics["chunks"] == len(whole.chunks) == len(whole.vectors)
    assert whole.metrics["flags"]["parse_failed"] == 1
