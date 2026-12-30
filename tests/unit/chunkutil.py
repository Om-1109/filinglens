"""Made-up filings to cut into chunks, and a tokenizer that counts words."""

import dataclasses
import random
import re

from tableutil import CRORE, heading, page, printed, text

from filinglens.chunking import Chunk, TokenSpans, chunk_document
from filinglens.quality import CheckedPage, check_document
from filinglens.tables import interpret_tables
from filinglens.types import ParsedDocument, ParsedPage, TableBlock, TextBlock


def spans(content: str) -> list[tuple[int, int]]:
    """One token for each word and each other sign."""
    return [match.span() for match in re.finditer(r"\w+|[^\w\s]", content)]


def chunked(
    *parsed: ParsedPage, token_spans: TokenSpans = spans
) -> tuple[tuple[CheckedPage, ...], list[Chunk]]:
    # Tall enough for tables of 200 rows.
    numbered = [
        dataclasses.replace(each, page_no=no, width_pt=9000, height_pt=9000)
        for no, each in enumerate(parsed, 1)
    ]
    pages = check_document(ParsedDocument(tuple(numbered)), 20)
    tables = [
        interpret_tables(each.page, before.page if before else None)
        for before, each in zip([None, *pages], pages, strict=False)
    ]
    return pages, chunk_document(pages, tables, token_spans)


def grid(rows: list[list[str]], *, headers: int = 1, top: float = 200) -> TableBlock:
    """A table with long texts. Their boxes are not as wide as the texts, or they left the page."""
    table = printed([[content[:9] for content in row] for row in rows], headers=headers, top=top)
    cells = (dataclasses.replace(cell, text=rows[cell.row][cell.col]) for cell in table.cells)
    return dataclasses.replace(table, cells=tuple(cells))


WORDS = [
    "Mangoes",
    "sold",
    "5%",
    "₹",
    "1,234.50",
    "(12)",
    "Mr. Fakename",
    "e.g.",
    ".",
    "-",
    "\ufffd",
]


def random_page(rng: random.Random) -> ParsedPage:
    blocks: list[TextBlock | TableBlock] = []
    top = 50.0
    for _ in range(rng.randint(0, 8)):
        kind = rng.choice(["text", "heading", "table", "unit"])
        words = " ".join(rng.choices(WORDS, k=rng.choice([1, 5, 60, 700])))
        if kind == "table":
            columns, count = rng.choice([1, 3, 12]), rng.choice([1, 5, 60])
            rows = [
                [" ".join(rng.choices(WORDS, k=rng.randint(0, 3))) for _ in range(columns)]
                for _ in range(count)
            ]
            for _ in range(rng.randint(0, 3)):  # a few long cells
                words = " ".join(rng.choices(WORDS, k=rng.choice([60, 400])))
                rows[rng.randrange(count)][rng.randrange(columns)] = words
            blocks.append(grid(rows, headers=rng.choice([0, 1, 2]), top=top))
            top += 20 * len(rows)
        elif kind == "heading":
            blocks.append(heading(words, top))
        else:
            blocks.append(text(CRORE if kind == "unit" else words, top))
        top += 30
    return page(*blocks)
