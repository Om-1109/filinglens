"""Cut one filing into chunks and show what comes out: counts, sizes and what is in no chunk.

uv run python scripts/chunk_report.py infy-ar-fy2026
"""

import argparse
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from statistics import mean, median, quantiles

from value_audit import load_checked_pages

from filinglens.chunking import MAX_TOKENS, Chunk, chunk_document
from filinglens.embedding import Embedder, local_model
from filinglens.quality import CheckedPage, without_invisible
from filinglens.tables import InterpretedTable, InterpretedValue, interpret_tables
from filinglens.types import TableBlock


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("doc_key")
    args = parser.parse_args()

    pages = load_checked_pages(args.doc_key)
    tables = [
        interpret_tables(each.page, before.page if before else None)
        for before, each in zip([None, *pages], pages, strict=False)
    ]
    embedder = Embedder(local_model())
    started = time.perf_counter()
    chunks = chunk_document(pages, tables, embedder.token_spans)
    seconds = time.perf_counter() - started
    print(f"{len(pages)} pages, {len(chunks):,} chunks in {seconds:.1f} s")
    print_sizes(chunks)
    print_proofs(pages, chunks, embedder)
    print_lost_titles(pages, tables, chunks)
    return 0


def print_sizes(chunks: Sequence[Chunk]) -> None:
    print("| Kind | Chunks | Tokens: median | mean | 10% | 90% | most |")
    print("|---" * 7 + "|")
    for kind in ("text", "table"):
        sizes = [c.token_count for c in chunks if (c.table_no is None) == (kind == "text")]
        tenths = quantiles(sizes, n=10)
        numbers = [median(sizes), mean(sizes), tenths[0], tenths[-1], max(sizes)]
        print(f"| {kind} | {len(sizes):,} | {' | '.join(f'{number:,.0f}' for number in numbers)} |")
    longest = max(chunks, key=lambda chunk: chunk.token_count)
    kind = "text" if longest.table_no is None else "table"
    print(f"longest: {longest.token_count} tokens, a {kind} chunk on page {longest.page_no}")


def print_proofs(pages: Sequence[CheckedPage], chunks: Sequence[Chunk], embedder: Embedder) -> None:
    texts = {each.page.page_no: each.text for each in pages}
    same = sum(texts[c.page_no][c.char_start : c.char_end] == c.content for c in chunks)
    print(f"page.text[char_start:char_end] == content: {same:,} of {len(chunks):,} chunks")
    counts = [len(embedder.token_spans(c.embedded_text)) + 2 for c in chunks]
    right = sum(
        count == c.token_count <= MAX_TOKENS for count, c in zip(counts, chunks, strict=True)
    )
    print(f"token count right and at most {MAX_TOKENS}: {right:,} of {len(chunks):,} chunks")
    in_text = {no: len(embedder.token_spans(text)) for no, text in texts.items()}
    in_chunks: Counter[int] = Counter()
    for chunk in chunks:
        in_chunks[chunk.page_no] += len(embedder.token_spans(chunk.content))
    wrong = [no for no, count in in_text.items() if in_chunks[no] != count]
    print(
        f"tokens of the body text: {sum(in_text.values()):,}, in chunks: {in_chunks.total():,};"
        f" pages where they differ: {wrong or 'none'}"
    )
    empty = [no for no, count in in_text.items() if not count]
    print(f"pages without text, so without a chunk: {empty or 'none'}")


def print_lost_titles(
    pages: Sequence[CheckedPage],
    tables: Sequence[Sequence[InterpretedTable]],
    chunks: Sequence[Chunk],
) -> None:
    """Later chunks of a table with a row whose section title is only in a chunk before them."""
    values: dict[tuple[int, int | None, int], list[InterpretedValue]] = defaultdict(list)
    starts: dict[tuple[int, int | None], int] = {}
    for each, of_page in zip(pages, tables, strict=True):
        placed = {id(block.block): block.start for block in each.blocks}
        blocks = (block for block in each.page.blocks if isinstance(block, TableBlock))
        for number, (block, table) in enumerate(zip(blocks, of_page, strict=True)):
            starts[each.page.page_no, number] = placed[id(block)]
            for value in table.values:
                values[each.page.page_no, number, value.row_index].append(value)
    texts = {each.page.page_no: each.text for each in pages}
    counts: Counter[str] = Counter()
    for chunk in chunks:
        table_key = (chunk.page_no, chunk.table_no)
        if table_key not in starts or chunk.char_start <= starts[table_key]:
            continue
        first, last = (
            texts[chunk.page_no].count("\n", starts[table_key], end)
            for end in (chunk.char_start, chunk.char_end)
        )
        mine = [value for row in range(first, last + 1) for value in values[*table_key, row]]
        titles = {" ".join(without_invisible(t).split()) for value in mine for t in value.row_path}
        counts["later"] += 1
        counts["lost"] += any(title not in chunk.content for title in titles)
        counts["maybe"] += bool(mine) and "section" in mine[0].unchecked_reasons
    print(
        f"table chunks after the first one of their table: {counts['later']}, without a known"
        f" section title of their rows: {counts['lost']}, may be without one: {counts['maybe']}"
    )


if __name__ == "__main__":
    sys.exit(main())
