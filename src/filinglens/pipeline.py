"""From one PDF to the rows of the database.

All slow work happens before a transaction is opened. The whole filing is then replaced in one
short transaction, so readers see the old version or the new one, never a mix.
"""

import hashlib
import json
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from importlib.metadata import version
from typing import Any

from sqlalchemy import Engine, Insert, delete, func, insert, select, update
from sqlalchemy.orm import Session

from filinglens import chunking, printed, quality, tables
from filinglens.chunking import Chunk, TokenSpans, chunk_document
from filinglens.config import EMBEDDING_MODEL, ParseOptions, parse_fingerprint
from filinglens.db import models
from filinglens.quality import CheckedPage, check_document
from filinglens.tables import InterpretedTable, interpret_tables
from filinglens.types import ParsedDocument

# Raise it when a code change alters what is stored for a parsed page: every filing is then
# indexed again, from its cached pages.
INDEX_CODE_VERSION = 1

# Called every few seconds during slow work. An exception from it must stop the work.
type Beat = Callable[[], None]
type Embed = Callable[[Sequence[str], Beat], Sequence[Sequence[float]]]


@dataclass(frozen=True, slots=True)
class Prepared:
    pages: Sequence[CheckedPage]
    tables: Sequence[Sequence[InterpretedTable]]  # of each page
    chunks: Sequence[Chunk]
    vectors: Sequence[Sequence[float]]  # one for each chunk
    metrics: dict[str, Any]


def index_fingerprint(options: ParseOptions) -> str:
    """Identify everything that decides what is stored for a filing."""
    # Read from the modules, so that no limit can be forgotten here.
    limits = {
        f"{module.__name__}.{name}": value
        for module in (chunking, printed, quality, tables)
        for name, value in vars(module).items()
        if name.isupper() and not name.startswith("_") and isinstance(value, int | float)
    }
    parts = {
        "parse": parse_fingerprint(options),
        "code": INDEX_CODE_VERSION,
        "limits": limits,
        "model": EMBEDDING_MODEL,
        # torch and transformers are in the parse fingerprint already.
        "packages": {name: version(name) for name in ("sentence-transformers", "tokenizers")},
    }
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def index_document(
    engine: Engine,
    document_id: int,
    fingerprint: str,
    work: Callable[[], Prepared],
    finish: Callable[[Session, dict[str, Any]], None],
) -> bool:
    """Store the filing, unless it is already stored with this fingerprint.

    `finish` gets the metrics. It runs in the final transaction, before anything is written: if
    it raises an error, nothing changes.
    """
    with Session(engine) as session:
        stored = session.scalars(
            select(models.Document.index_fingerprint).where(models.Document.id == document_id)
        ).one()
    # Takes minutes, so no transaction is open here.
    prepared = None if stored == fingerprint else work()
    with Session(engine) as session, session.begin():
        finish(session, prepared.metrics if prepared else {})
        if prepared:
            store(session, document_id, prepared, fingerprint)
    return prepared is not None


def prepare(
    parse: Callable[[], ParsedDocument],
    window_pages: int,
    token_spans: TokenSpans,
    embed: Embed,
    beat: Beat,
) -> Prepared:
    seconds: dict[str, float] = {}
    start = time.monotonic()

    def done(stage: str) -> None:
        nonlocal start
        seconds[stage] = round(time.monotonic() - start, 1)
        start = time.monotonic()
        beat()

    document = parse()
    done("parse")
    pages = check_document(document, window_pages)
    tables = []
    previous = None
    for checked in pages:
        beat()
        tables.append(interpret_tables(checked.page, previous))
        previous = checked.page
    done("tables")
    chunks = tuple(chunk_document(pages, tables, token_spans))
    done("chunks")
    vectors = embed([chunk.embedded_text for chunk in chunks], beat)
    done("embed")
    flags = Counter(flag for checked in pages for flag in checked.page.flags)
    flags += Counter(flag for found in tables for table in found for flag in table.block.flags)
    metrics = {
        "seconds": seconds,
        "pages": len(pages),
        "tables": sum(map(len, tables)),
        "values": sum(len(table.values) for found in tables for table in found),
        "unchecked_numbers": sum(table.unchecked_numbers for found in tables for table in found),
        "chunks": len(chunks),
        "flags": dict(flags),
    }
    return Prepared(pages, tables, chunks, vectors, metrics)


def store(session: Session, document_id: int, prepared: Prepared, fingerprint: str) -> None:
    """Replace everything that is stored for the filing. The caller commits."""
    # The tables, values and chunks of the old pages go with them.
    session.execute(
        delete(models.DocumentPage).where(models.DocumentPage.document_id == document_id)
    )
    pages = [
        {
            "document_id": document_id,
            "page_no": checked.page.page_no,
            "text": checked.text,
            "raw_text": checked.page.raw_text,
            "width_pt": checked.page.width_pt,
            "height_pt": checked.page.height_pt,
            "numeric_recall": checked.numeric_recall,
            "flags": list(checked.page.flags),
        }
        for checked in prepared.pages
    ]
    session.execute(_insert(models.DocumentPage), pages)
    placed = [
        ((checked.page.page_no, table_no), table)
        for checked, found in zip(prepared.pages, prepared.tables, strict=True)
        for table_no, table in enumerate(found)
    ]
    table_ids: dict[tuple[int, int | None], int] = {}
    if placed:
        ids = session.scalars(
            _insert(models.ExtractedTable).returning(
                models.ExtractedTable.id, sort_by_parameter_order=True
            ),
            [
                _table_row(document_id, index, page_no, table)
                for index, ((page_no, _), table) in enumerate(placed)
            ],
        )
        table_ids = dict(zip((place for place, _ in placed), ids, strict=True))
    values = [
        {
            "table_id": table_ids[place],
            **asdict(value),
            "row_path": list(value.row_path),
            "unchecked_reasons": list(value.unchecked_reasons),
        }
        for place, table in placed
        for value in table.values
    ]
    if values:
        session.execute(_insert(models.TableValue), values)
    chunks = [
        {
            "document_id": document_id,
            "page_no": chunk.page_no,
            "chunk_index": index,
            "kind": "text" if chunk.table_no is None else "table",
            "table_id": table_ids.get((chunk.page_no, chunk.table_no)),
            "content": chunk.content,
            "context_prefix": chunk.context_prefix,
            "char_start": chunk.char_start,
            "char_end": chunk.char_end,
            "bboxes": [asdict(box) for box in chunk.bboxes],
            "token_count": chunk.token_count,
            "embedding": vector,
        }
        for index, (chunk, vector) in enumerate(zip(prepared.chunks, prepared.vectors, strict=True))
    ]
    if chunks:
        session.execute(_insert(models.Chunk), chunks)
    session.execute(
        update(models.Document)
        .where(models.Document.id == document_id)
        .values(
            page_count=len(prepared.pages), index_fingerprint=fingerprint, indexed_at=func.now()
        )
    )


def _insert(model: type[models.Base]) -> Insert:
    """One statement for all rows, also if they have other empty fields.

    By default SQLAlchemy leaves empty fields out, and needs about 5,000 statements for an annual
    report. The transaction then takes twice as long.
    """
    return insert(model).execution_options(render_nulls=True)


def _table_row(
    document_id: int, index: int, page_no: int, table: InterpretedTable
) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "page_no": page_no,
        "table_index": index,
        "title": table.title,
        "bbox": asdict(table.block.bbox),
        "n_rows": table.block.n_rows,
        "n_cols": table.block.n_cols,
        "cells": [asdict(cell) for cell in table.block.cells],
        "unit_raw": table.unit_raw,
        "unit_multiplier": table.unit_multiplier,
        "basis": table.basis,
        "basis_raw": table.basis_raw,
        "flags": list(table.block.flags),
    }
