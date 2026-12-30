"""Cutting the text of a filing into chunks: made-up pages and a tokenizer that counts words."""

import dataclasses
import random
import re

import pytest
from chunkutil import chunked, grid, random_page, spans
from tableutil import CRORE, HEADER, changed, heading, joined, page, printed, swapped, text

from filinglens.chunking import MAX_TOKENS, Chunk, ChunkTooLongError
from filinglens.quality import CheckedPage
from filinglens.types import TableBlock, TextBlock

SENTENCE = "The made-up company sold many ripe mangoes last year. "


def chunks_of(*blocks: TextBlock | TableBlock) -> list[Chunk]:
    return chunked(page(*blocks))[1]


def contents(chunks: list[Chunk]) -> list[str]:
    return [chunk.content for chunk in chunks]


def assert_sound(pages: tuple[CheckedPage, ...], chunks: list[Chunk]) -> None:
    """The rules that hold for every filing."""
    by_no = {each.page.page_no: each for each in pages}
    for chunk in chunks:
        assert by_no[chunk.page_no].text[chunk.char_start : chunk.char_end] == chunk.content
        assert 0 < chunk.token_count <= MAX_TOKENS
        assert chunk.token_count == len(spans(chunk.embedded_text)) + 2
        assert chunk.bboxes
    for number, each in by_no.items():
        mine = [chunk for chunk in chunks if chunk.page_no == number]
        # In the order of the text, no overlap, and every token is in a chunk.
        ends = [0, *(chunk.char_end for chunk in mine)]
        assert all(end <= chunk.char_start for end, chunk in zip(ends, mine, strict=False))
        found = [t for chunk in mine for t in spans(chunk.content)]
        assert len(found) == len(spans(each.text))


def test_blocks_under_one_heading_are_one_chunk() -> None:
    chunks = chunks_of(
        heading("Mango sales", 50),
        text("They grew.", 70),
        text("Prices fell.", 90),
        heading("Staff", 110),
        text("Nobody left.", 130),
    )

    assert contents(chunks) == ["Mango sales\nThey grew.\nPrices fell.", "Staff\nNobody left."]
    assert [chunk.context_prefix for chunk in chunks] == ["Mango sales", "Staff"]
    assert [len(chunk.bboxes) for chunk in chunks] == [3, 2]
    assert [chunk.table_no for chunk in chunks] == [None, None]


def test_headings_printed_together_are_one_path_that_goes_on_on_the_next_page() -> None:
    _, chunks = chunked(
        page(heading("Report", 50), heading("Staff", 70), text("Nobody left.", 90)),
        page(text("Nobody came.", 50), heading("Sales", 70), text("They grew.", 90)),
    )

    assert [(chunk.page_no, chunk.context_prefix) for chunk in chunks] == [
        (1, "Report > Staff"),
        (2, "Report > Staff"),
        (2, "Sales"),
    ]


def test_a_heading_does_not_go_on_over_a_page_that_could_not_be_read() -> None:
    failed = dataclasses.replace(page(), flags=("parse_failed",))

    _, chunks = chunked(
        page(heading("Staff", 50), text("Nobody left.", 70)), failed, page(text("A fine.", 50))
    )

    assert [chunk.context_prefix for chunk in chunks] == ["Staff", ""]


def test_long_text_is_cut_at_the_end_of_a_sentence() -> None:
    chunks = chunks_of(heading("Sales", 50), text((SENTENCE * 100).strip(), 70))

    assert len(chunks) > 1
    assert all(chunk.content.endswith("year.") for chunk in chunks)
    assert all(chunk.context_prefix == "Sales" for chunk in chunks)
    # As full as whole sentences allow.
    assert all(chunk.token_count > MAX_TOKENS - 12 for chunk in chunks[:-1])


@pytest.mark.parametrize(
    "short", ["Mr.", "Rs.", "No.", "Ltd.", "Dr. A.", "e.g.", "Rs. 5.50"], ids=str
)
def test_a_dot_inside_a_sentence_is_no_end(short: str) -> None:
    sentence = f"Mangoes cost {short} Fakename a lot of money in the last month"
    content = ". ".join([sentence] * 60) + "."

    for chunk in chunks_of(text(content, 70))[:-1]:
        assert chunk.content.endswith("last month.")


def test_the_number_of_a_list_item_stays_with_its_text() -> None:
    items = [f"{number}. Mangoes {'and pears ' * 30}" for number in range(1, 30)]

    chunks = chunks_of(*(text(item.strip(), 50 + 20 * i) for i, item in enumerate(items)))

    assert len(chunks) > 1
    assert all(re.match(r"\d+\. Mangoes", chunk.content) for chunk in chunks)


def test_one_endless_word_is_cut_between_tokens() -> None:
    # No spaces and no sentences: the piece must still fit.
    pages, chunks = chunked(page(text("a-" * 1000, 70)))

    assert_sound(pages, chunks)
    assert len(chunks) == 5


def test_text_without_tokens_has_no_chunk() -> None:
    assert chunks_of(text(" \t ", 50)) == []


SALES = [HEADER, ["Mangoes", "5", "6"], ["Pears", "7", "8"]]


def test_the_prefix_of_a_table() -> None:
    (chunk,) = chunks_of(heading("Fruit sales", 150), text(CRORE, 180), printed(SALES))[-1:]

    assert chunk.table_no == 0
    assert chunk.context_prefix.split("\n") == [
        "Fruit sales",
        f"Unit: {CRORE}",
        "Columns: Particulars | 2026 | 2025",
    ]


def test_the_title_found_on_the_page_wins_over_the_last_heading_of_the_text() -> None:
    # The last heading stands over another column of the page.
    other = text("Staff", 190, left=600, label="section_header")

    (chunk,) = chunks_of(heading("Fruit sales", 150), other, printed(SALES))[-1:]

    assert chunk.context_prefix.split("\n")[0] == "Fruit sales"


def test_the_heading_of_the_sentence_that_names_a_table_wins_over_a_nearer_one() -> None:
    # Two columns of text over a wide table. The left one ends lower but is about something else.
    left = [heading("Staff", 170), text("Nobody left.", 180)]
    right = [
        text("Fruit sales", 120, left=200, label="section_header"),
        text("The sales are as follows:", 140, left=200),
    ]

    chunks = chunks_of(*left, *right, printed(SALES))

    assert chunks[-1].table_no == 0
    assert chunks[-1].context_prefix.split("\n")[0] == "Fruit sales"


def test_invisible_characters_of_the_layout_program_do_not_hide_that_two_titles_are_one() -> None:
    title = heading("Mango\x07 sales", 100)

    _, (chunk,) = chunked(page(heading("Report", 80), title, printed(SALES)))

    assert chunk.content.startswith("Report\nMango sales\nParticulars\t")
    assert chunk.context_prefix.startswith("Report > Mango sales\n")


def test_what_introduces_a_table_is_in_its_first_chunk() -> None:
    chunks = chunks_of(
        heading("Notes", 50),
        text("Mangoes are fruit. " * 20 + "The sales are as follows:", 70),
        text(CRORE, 180),
        printed(SALES),
    )

    assert [chunk.table_no for chunk in chunks] == [None, 0]
    assert chunks[0].content.endswith("are fruit.")
    assert chunks[1].content.startswith(f"The sales are as follows:\n{CRORE}\nParticulars\t2026")


def test_a_long_table_is_cut_between_rows_and_every_chunk_has_the_context() -> None:
    rows = [[f"Mangoes of kind {i}", f"{i},000", f"{i},500"] for i in range(1, 200)]
    named = text("The sales are as follows:", 170)

    pages, chunks = chunked(
        page(heading("Fruit", 100), named, text(CRORE, 185), printed([HEADER, *rows]))
    )

    assert_sound(pages, chunks)
    assert len(chunks) > 2
    lines = [line for chunk in chunks for line in chunk.content.split("\n")]
    assert lines[-199:] == ["\t".join(row) for row in rows]
    for chunk in chunks[1:]:
        assert chunk.context_prefix.split("\n") == [
            "Fruit",
            "The sales are as follows:",
            f"Unit: {CRORE}",
            "Columns: Particulars | 2026 | 2025",
        ]


def test_a_later_chunk_begins_with_the_title_of_its_rows() -> None:
    first = [[f"Mangoes {i}", str(i), str(i)] for i in range(75)]
    second = [[f"  Pears {i}", str(i), str(i)] for i in range(75)]
    table = printed([HEADER, *first, ["Pears", "", ""], *second])

    chunks = chunks_of(table)

    assert [chunk.content.split("\t")[0] for chunk in chunks][1] == "Pears"


def test_rows_under_one_label_are_not_cut_apart() -> None:
    rows = [[f"Mangoes {i // 5}" if i % 5 == 0 else "", f"kind {i}", str(i)] for i in range(200)]
    table = printed([["Fruit", "Kind", "2026"], *rows])
    for i in range(0, 200, 5):
        table = changed(table, f"Mangoes {i // 5}", row_span=5)

    chunks = chunks_of(table)

    assert len(chunks) > 1
    assert all(chunk.content.startswith("Mangoes") for chunk in chunks[1:])


def test_a_column_without_a_sure_heading_has_an_empty_entry() -> None:
    table = printed([["Particulars", "2026", ""], ["Mangoes", "5", "6"]])

    (chunk,) = chunks_of(table)

    assert chunk.context_prefix == "Columns: Particulars | 2026 | "


def test_a_heading_that_the_page_does_not_prove_is_not_in_the_prefix() -> None:
    # docling stretched "Group" over the next column, which has no heading.
    table = printed([["Particulars", "Group", "", "Company"], ["Mangoes", "5", "6", "7"]])

    (chunk,) = chunks_of(changed(table, "Group", col_span=2))

    assert chunk.context_prefix == "Columns: Particulars |  |  | Company"


def test_a_table_with_a_misplaced_number_has_no_column_headings_in_its_prefix() -> None:
    (chunk,) = chunks_of(swapped(printed(SALES), "5", "6"))

    assert chunk.context_prefix == ""


def test_a_column_with_the_numbers_of_two_columns_has_no_heading_in_the_prefix() -> None:
    (chunk,) = chunks_of(joined(printed(SALES), "5", "6"))

    assert "Mangoes\t5 6\t" in chunk.content
    assert chunk.context_prefix == "Columns: Particulars |  | 2025"


def test_a_wide_row_is_cut_by_columns_and_each_piece_has_its_label_and_headers() -> None:
    kinds = [f"Kind {i}" for i in range(12)]
    table = grid([["Fruit", *kinds], ["Mangoes", *([" ".join(["ripe fruit"] * 45)] * 12)]])

    pages, chunks = chunked(page(table))

    assert_sound(pages, chunks)
    assert len(chunks) > 2
    assert "\nRow: Mangoes" not in chunks[0].context_prefix
    assert all(chunk.context_prefix.endswith("\nRow: Mangoes") for chunk in chunks[1:])
    # Every piece has the headings of its own cells only, and all of them are in some piece.
    named = [re.findall(r"Kind \d+", chunk.context_prefix) for chunk in chunks]
    assert [name for names in named for name in names] == kinds


def test_every_later_piece_of_the_first_row_has_the_sentence_that_names_the_table() -> None:
    table = grid([["Name", "Risk", "Answer"], ["Fakeco", SENTENCE * 25, SENTENCE * 25]])

    chunks = chunks_of(heading("Risks", 100), text("The risks are as follows:", 150), table)

    assert len(chunks) > 1
    assert chunks[0].content.startswith("Risks\nThe risks are as follows:\nName\tRisk")
    assert "follows:" not in chunks[0].context_prefix
    for chunk in chunks[1:]:
        assert chunk.context_prefix.startswith("Risks\nThe risks are as follows:\nColumns: ")


def test_a_long_row_has_a_shorter_prefix_before_it_is_cut() -> None:
    wide = [f"Heading of column {i}" for i in range(20)]
    row = ["Mangoes " * 380, *["5"] * 19]

    chunks = chunks_of(heading("Fruit", 100), grid([wide, row]))

    assert len(chunks) == 2
    assert chunks[1].context_prefix.startswith("Fruit")
    assert "Row:" not in chunks[1].context_prefix


@pytest.mark.parametrize("repeats", [51, 100])
def test_a_heading_too_long_for_the_prefix_is_left_out_whole(repeats: int) -> None:
    long = "Mangoes and pears " * repeats  # 153 tokens or more

    chunks = chunks_of(heading(long.strip(), 50), heading("Staff", 70), text("Nobody left.", 90))

    assert chunks[-1].context_prefix == "Staff"


def test_the_boxes_of_a_part_of_a_table_are_those_of_its_rows() -> None:
    rows = [[f"Mangoes of kind {i}", f"{i},000", f"{i},500"] for i in range(1, 200)]
    table = printed([HEADER, *rows])

    chunks = chunks_of(table)

    (first,), (second,) = chunks[0].bboxes, chunks[1].bboxes
    assert first.t == table.cells[0].bbox.t  # type: ignore[union-attr]
    assert first.b < second.t


def test_a_table_belongs_to_its_chunk_also_if_the_order_of_the_blocks_changed() -> None:
    # docling returned the lower table first.
    lower, upper = printed(SALES, top=500), printed([HEADER, ["Ships", "1", "2"]], top=200)

    chunks = chunks_of(lower, upper)

    assert [chunk.content.split("\n")[1] for chunk in chunks] == ["Ships\t1\t2", "Mangoes\t5\t6"]
    assert [chunk.table_no for chunk in chunks] == [1, 0]


def test_a_chunk_that_the_model_would_cut_is_an_error() -> None:
    # A tokenizer that finds more tokens in the prefix and the content together than in each alone.
    def odd(content: str) -> list[tuple[int, int]]:
        return spans(content) * (1 + content.startswith("Sales\nSales\nMangoes"))

    with pytest.raises(ChunkTooLongError, match="page 1: 454 tokens from character 0"):
        chunked(page(heading("Sales", 50), text("Mangoes " * 224, 70)), token_spans=odd)


@pytest.mark.parametrize("seed", range(20))
def test_the_rules_hold_for_random_filings(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311
    parsed = [random_page(rng) for _ in range(3)]

    pages, chunks = chunked(*parsed)

    assert_sound(pages, chunks)
    assert chunked(*parsed)[1] == chunks
