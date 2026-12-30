"""scripts/check_index.py: each check finds a row that breaks its rule, and only that one."""

import check_index
import pytest
from dbutil import Rows
from sqlalchemy import Engine, Table, text
from test_pipeline import FAILED_PAGE, fake_embed, prepared, token_spans

from filinglens.pipeline import index_document, prepare
from filinglens.types import ParsedDocument

NORMALIZE = "UPDATE chunks SET embedding = l2_normalize(embedding)"
# The database is new, so the first chunk and the first table have the id 1.
BREAKS = {
    "pages missing or too many": "UPDATE documents SET page_count = 22",
    "chunks that differ from their place in the page": (
        "UPDATE chunks SET content = overlay(content placing 'x' from 1) WHERE id = 1"
    ),
    "chunks over 450 tokens": "UPDATE chunks SET token_count = 451 WHERE id = 1",
    "chunks that overlap": (
        "INSERT INTO chunks (document_id, page_no, chunk_index, kind, content, char_start,"
        " char_end, bboxes, token_count, embedding) SELECT document_id, page_no, 20, 'text',"
        " left(content, 5), 0, 5, bboxes, 1, embedding FROM chunks WHERE id = 1"
    ),
    "vectors without 384 dimensions or length 1": (
        "UPDATE chunks SET embedding = array_fill(1, ARRAY[384])::vector WHERE id = 1"
    ),
    "numbers in the chunk order that are missing": (
        "UPDATE chunks SET chunk_index = 20 WHERE chunk_index = 19"
    ),
    "tables without a chunk, though they have text": (
        "UPDATE chunks SET kind = 'text', table_id = NULL WHERE id = 1"
    ),
    "pages whose text is not all in their chunks": (
        "UPDATE chunks SET content = left(content, 20), char_end = char_start + 20 WHERE id = 1"
    ),
    "values that differ from their cell": (
        "UPDATE table_values SET raw_value = raw_value || '1' WHERE value_kind = 'dash'"
        " AND table_id = 1"
    ),
}
# An overlap is also text that is in the chunks twice.
ALSO = {
    "chunks that overlap": {"pages whose text is not all in their chunks"},
    "chunks that differ from their place in the page": {
        "pages whose text is not all in their chunks"
    },
}


@pytest.fixture
def document_id(own_engine: Engine, tables: dict[str, Table]) -> int:
    with own_engine.begin() as conn:
        rows = Rows(conn, tables)
        return rows.document(rows.company())


def found(engine: Engine, document_id: int) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            fault: count
            for fault, statement in check_index.FAULTS.items()
            if (count := connection.execute(text(statement), {"id": document_id}).scalar_one())
        }


@pytest.mark.parametrize("fault", check_index.FAULTS)
def test_every_check_finds_its_fault(own_engine: Engine, document_id: int, fault: str) -> None:
    index_document(own_engine, document_id, "f1", prepared)
    with own_engine.begin() as connection:  # the vectors of the other tests have any length
        connection.execute(text(NORMALIZE))
    assert found(own_engine, document_id) == {}

    with own_engine.begin() as connection:
        assert connection.execute(text(BREAKS[fault])).rowcount == 1

    assert found(own_engine, document_id) == dict.fromkeys({fault, *ALSO.get(fault, ())}, 1)


def test_a_filing_without_text_is_checked_too(
    own_engine: Engine,
    document_id: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = ParsedDocument((FAILED_PAGE,))
    whole = prepare(lambda: empty, 20, token_spans, fake_embed, lambda: None)
    index_document(own_engine, document_id, "f1", lambda: whole)
    url = own_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", url)

    assert check_index.main() == 0

    counts = "page_count 1, tables 0, values 0, chunks 0, most_tokens 0"
    assert f"fakeco-ar-fy2024: {counts}" in capsys.readouterr().out
