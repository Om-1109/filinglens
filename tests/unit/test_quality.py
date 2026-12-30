"""Page text, number recall, boxes and flags, on hand-made pages."""

import math

import pytest

from filinglens.quality import check_document, dropped_words, is_valid_box
from filinglens.types import (
    BBox,
    ParsedDocument,
    ParsedPage,
    TableBlock,
    TableCell,
    TextBlock,
    Word,
)

LONG = "This made-up sentence is long enough not to count as a page with little text."


def text(content: str, top: float = 10, *, furniture: bool = False) -> TextBlock:
    return TextBlock("text", content, BBox(10, top, 300, top + 10), furniture)


def cell(row: int, col: int, content: str, *, box: bool = True) -> TableCell:
    left, top = 100 + 100 * col, 100 + 20 * row
    bbox = BBox(left, top, left + 80, top + 10) if box else None
    return TableCell(row, col, 1, 1, content, False, False, bbox)


def table(*cells: TableCell) -> TableBlock:
    """Two rows and two columns, at 100-300 points from the left and 100-140 from the top."""
    return TableBlock("table", BBox(100, 100, 300, 140), 2, 2, cells)


def word(content: str, left: float = 10, top: float = 10) -> Word:
    return Word(content, BBox(left, top, left + 20, top + 10))


def page(
    *blocks: TextBlock | TableBlock,
    page_no: int = 1,
    raw_text: str = "",
    words: tuple[Word, ...] = (),
) -> ParsedPage:
    words = words or tuple(word(content) for content in raw_text.split())
    return ParsedPage(page_no, 600, 800, blocks, raw_text, words, 0, ())


def body_text(*pages: ParsedPage) -> str:
    """The text of the first page."""
    return check_document(ParsedDocument(pages), 20)[0].text


def page_flags(parsed: ParsedPage) -> tuple[str, ...]:
    (checked,) = check_document(ParsedDocument((parsed,)), 20)
    return checked.page.flags


def table_flags(*pages: ParsedPage, window_pages: int = 20) -> list[tuple[str, ...]]:
    return [
        block.flags
        for checked in check_document(ParsedDocument(pages), window_pages)
        for block in checked.page.blocks
        if isinstance(block, TableBlock)
    ]


def test_page_text_has_tables_in_place_and_no_running_headers() -> None:
    header = text("Fakeco Annual Report", furniture=True)
    parsed = page(
        header,
        text("Before"),
        # Out of order, one position without a cell, and one cell with a line break and a TAB.
        table(cell(1, 1, "1,234"), cell(0, 0, "Fake\nrevenue\tnet")),
        text("After", 200),
    )

    assert body_text(parsed, page(header)) == "Before\nFake revenue net\t\n\t1,234\nAfter"


def test_two_cells_in_one_position_are_both_kept() -> None:
    assert body_text(page(table(cell(0, 0, "one"), cell(0, 0, "two")))) == "one two\t\n\t"


def box(
    content: str, left: float, top: float, bottom: float, label: str = "text", width: float = 250
) -> TextBlock:
    return TextBlock(label, content, BBox(left, top, left + width, bottom), False)


def test_the_top_of_the_right_column_comes_before_its_bottom() -> None:
    # docling can return the bottom of a page before the top of its right column.
    left = box("Left", 10, 50, 700)
    title, below = box("Leases", 300, 400, 420, "section_header"), box("Rent", 300, 430, 700)
    above = box("Sales go on here", 300, 50, 390)

    assert body_text(page(left, title, below, above)) == "Left\nSales go on here\nLeases\nRent"


def test_blocks_that_are_not_wrongly_ordered_stay_where_docling_put_them() -> None:
    # Side by side, or a little over each other.
    blocks = [box("One", 300, 400, 500), box("Two", 10, 50, 90), box("Three", 10, 85, 120)]

    assert body_text(page(*blocks)) == "One\nTwo\nThree"


@pytest.mark.parametrize(
    ("label", "expected"),
    [("section_header", "Total 5\nLeases\nRent"), ("text", "Leases\nTotal 5\nRent")],
)
def test_a_heading_stays_with_the_block_right_below_it(label: str, expected: str) -> None:
    # The total is above the heading, but only the wide block below shares its columns.
    title = box("Leases", 300, 400, 420, label, width=50)
    below, total = box("Rent", 300, 430, 700), box("Total 5", 500, 380, 390, width=50)

    assert body_text(page(title, below, total)) == expected


def test_a_heading_at_the_end_of_the_left_column_goes_on_at_the_top_of_the_right_one() -> None:
    title = box("Leases", 10, 600, 610, "section_header")
    bottom, top = box("Sales", 300, 430, 700), box("Rent goes on here", 300, 50, 390)

    assert body_text(page(title, bottom, top)) == "Leases\nRent goes on here\nSales"


def test_a_third_column_does_not_stop_the_repair_of_the_second() -> None:
    bottom, top = box("Bottom", 300, 400, 700), box("Top", 300, 50, 390)

    assert body_text(page(bottom, top, box("Right", 600, 50, 100))) == "Top\nBottom\nRight"


def test_a_unit_line_between_a_heading_and_its_table_stays_there() -> None:
    title = box("Leases", 300, 400, 420, "section_header", width=50)
    below, unit = box("Rent", 300, 430, 700), box("(In crore)", 500, 420, 430, width=50)

    assert body_text(page(title, below, unit)) == "Leases\n(In crore)\nRent"


def test_a_list_is_not_torn_apart() -> None:
    # The note reaches below the first column of the list only.
    note = box("Note", 10, 700, 710, width=310)
    fruits = [
        box("Fruit and price", 300, 80, 90),
        box("Mangoes", 300, 100, 110, width=50),
        box("five", 400, 100, 110, width=50),
        box("Pears", 300, 120, 130, width=50),
        box("six", 400, 120, 130, width=50),
    ]

    assert body_text(page(note, *fruits)) == "Note\nFruit and price\nMangoes\nfive\nPears\nsix"


def test_a_page_printed_sideways_keeps_the_order_of_docling() -> None:
    # Read from the bottom to the top, so the number stands above its label.
    label, number = box("Mangoes", 100, 500, 540, width=8), box("1,234", 100, 100, 130, width=8)
    words = tuple(Word(each.text, each.bbox) for each in (label, number))

    assert body_text(page(label, number, words=words)) == "Mangoes\n1,234"


def test_a_header_or_footer_on_one_page_only_stays_in_the_text() -> None:
    # docling took a question at the top of a page for a header. Page numbers may differ.
    question = text("6. How many complaints were there?", furniture=True)
    pages = [
        page(text(f"Fakeco report {number}", furniture=True), text(str(number), furniture=True))
        for number in (2, 3)
    ]
    first = page(question, text("Fakeco report 1", furniture=True), text("Five.", 40))

    assert body_text(first, *pages) == "6. How many complaints were there?\nFive."


def test_a_page_number_on_one_page_only_is_no_text() -> None:
    assert body_text(page(text("Body"), text("- 7 -", 700, furniture=True))) == "Body"


def test_characters_without_width_are_not_in_the_text() -> None:
    # The mark for "indent to here" and a soft hyphen. A quote typed from the page has neither.
    fruit = table(cell(0, 0, "\x07(i) \x07Mangoes"), cell(0, 1, "5"))

    assert body_text(page(text("\x07Net in\xadcome"), fruit)).startswith(
        "Net income\n(i) Mangoes\t5\n"
    )


def test_a_line_of_dots_is_shortened() -> None:
    contents = table(cell(0, 0, "Mango" + "." * 500), cell(0, 1, "12"), cell(1, 0, "Etc... x.y"))

    assert body_text(page(contents, text("Sum .... 5", 200))) == (
        "Mango...\t12\nEtc... x.y\t\nSum ... 5"
    )


def test_the_place_of_every_block_in_the_text() -> None:
    sales = table(cell(0, 0, "Sales"), cell(1, 1, "5"))
    blocks: list[TextBlock | TableBlock] = [text("Before"), sales, text("After", 200)]

    (checked,) = check_document(ParsedDocument((page(*blocks),)), 20)

    texts = [checked.text[placed.start : placed.end] for placed in checked.blocks]
    assert texts == ["Before", "Sales\t\n\t5", "After"]
    assert [placed.block for placed in checked.blocks] == list(checked.page.blocks)


@pytest.mark.parametrize(
    ("raw_text", "recall"),
    [
        ("no digits here", None),
        ("1,234 and 56.7 and 2026", 1),
        ("1,234 and 1,234", 0.5),  # repeats count
        ("1,234 and 1,235 and 56.7 and 99", 0.5),
        ("12", 0),  # a part of 1,234, but not a number on the page
    ],
)
def test_numeric_recall(raw_text: str, recall: float | None) -> None:
    parsed = page(
        text("Year 2026", furniture=True),
        table(cell(0, 0, "1,234")),
        text("56.7"),
        raw_text=raw_text,
    )

    (checked,) = check_document(ParsedDocument((parsed,)), 20)

    assert checked.numeric_recall == recall


@pytest.mark.parametrize(
    ("box", "recall"),
    [
        (BBox(10, 790, 60, 799), 0.5),  # visible, and docling does not have it: a loss
        (None, 0.5),  # an unknown position is no reason to leave it out
        (BBox(10, 795, 60, 805), 0.5),  # half visible
        (BBox(10, 800, 60, 810), 1),  # below the visible page
        (BBox(10, -20, 60, -10), 1),
        (BBox(600, 10, 650, 20), 1),
        (BBox(-60, 10, -10, 20), 1),
    ],
)
def test_a_number_is_left_out_only_if_it_is_known_to_be_outside(
    box: BBox | None, recall: float
) -> None:
    parsed = page(text("1,234"), words=(word("1,234"), Word("56.7", box)))

    (checked,) = check_document(ParsedDocument((parsed,)), 20)

    assert checked.numeric_recall == recall


def test_every_number_counts_on_a_page_of_unknown_size() -> None:
    far_away = Word("56.7", BBox(5000, 5000, 5050, 5010))
    parsed = ParsedPage(1, None, None, (), "56.7", (far_away,), 0, ("parse_failed",))

    (checked,) = check_document(ParsedDocument((parsed,)), 20)

    assert checked.numeric_recall == 0


def test_numeric_loss_starts_below_95_percent() -> None:
    kept = " ".join(str(n) for n in range(100, 119))  # 19 numbers

    assert page_flags(page(text(LONG), text(kept), raw_text=f"{kept} 999")) == ()
    assert page_flags(page(text(LONG), text(kept), raw_text=f"{kept} 998 999")) == ("numeric_loss",)


def test_a_page_with_little_text_is_flagged() -> None:
    assert page_flags(page()) == ("low_text",)
    assert page_flags(page(text("x " * 49))) == ("low_text",)
    assert page_flags(page(text("x " * 50))) == ()


@pytest.mark.parametrize(
    ("box", "valid"),
    [
        (BBox(0, 0, 600, 800), True),
        (BBox(-1, -1, 601, 801), True),  # 1 point of tolerance
        (BBox(-1.1, 0, 600, 800), False),
        (BBox(0, -1.1, 600, 800), False),
        (BBox(0, 0, 601.1, 800), False),
        (BBox(0, 0, 600, 801.1), False),
        (BBox(10, 10, 10, 20), False),  # no width
        (BBox(10, 20, 20, 20), False),  # no height
        (BBox(20, 10, 10, 20), False),
        (BBox(10, 20, 20, 10), False),  # as if the origin were at the bottom
        (BBox(math.nan, 0, 10, 10), False),
        (BBox(0, 0, math.inf, 10), False),
    ],
)
def test_box_rule(box: BBox, valid: bool) -> None:
    assert is_valid_box(box, 600, 800) is valid


def test_a_word_docling_lost_flags_its_table() -> None:
    found = table(cell(0, 1, "March"), cell(1, 0, "Costs"), cell(1, 1, "1,234"))
    kept = (word("March", 200, 100), word("Costs", 100, 120), word("1,234", 200, 120))

    def flags(*lost: Word) -> list[tuple[str, ...]]:
        return table_flags(page(found, words=(*kept, *lost)))

    assert flags() == [()]
    assert flags(word("Fair", 100, 100)) == [("dropped_words",)]
    assert flags(word("31,", 230, 100)) == [("dropped_words", "dropped_number")]
    # "234" is part of "1,234", but it is printed in another place.
    assert flags(word("234", 100, 100)) == [("dropped_words", "dropped_number")]
    assert flags(word("31,", 230, 300)) == [()]  # below the table


def test_words_that_are_not_lost() -> None:
    found = table(cell(0, 0, "Costs"), cell(1, 1, "\u201chigh\u201d \u2013 1,234"))
    parsed = page(
        found,
        TextBlock("text", "Note 5", BBox(100, 118, 140, 130), False),
        words=(
            word("Costs", 270, 100),  # in the wrong cell, which is another problem
            word('"high"', 200, 120),  # docling changed the quotes and the dash
            word("-", 230, 120),
            word("5", 100, 120),  # in a text block over the table
            word("\u2022", 150, 100),  # a bullet is not a word
        ),
    )

    assert table_flags(parsed) == [()]


def test_a_second_copy_of_a_word_can_be_lost() -> None:
    found = table(cell(0, 0, "2026"))

    parsed = page(found, words=(word("2026", 100, 100), word("2026", 270, 120)))

    assert table_flags(parsed) == [("dropped_words", "dropped_number")]


@pytest.mark.parametrize(
    ("content", "printed", "lost"),
    [
        ("1,500", ["1,500", "500"], ["500"]),  # the digits of a longer number are no copy
        ("500", ["500", "500"], ["500"]),  # printed twice and returned once
        ("Note 2 15", ["Note", "21", "2", "15"], ["21"]),  # nor are those of two numbers
        ("1,500 500", ["1,500", "500"], []),
        # docling and pdfium end some words in other places. Nothing is lost here.
        ("Note2", ["Note", "2"], []),
        ("Note 2", ["Note2"], []),
        ("Policy (1) , Policy", ["Policy(1),", "Policy"], []),
        ("by-law by-law", ["by-law", "by\ufffe", "law"], []),  # one copy is broken over two lines
        ("Loans......261", ["Loans", "261"], []),
        # The same, but here one of the words is lost as well.
        ("Note2", ["Note", "2", "2"], ["2"]),
        ("Policy (1) ,", ["Policy(1),", "Policy"], ["Policy"]),
    ],
)
def test_each_word_docling_returned_excuses_only_one_printed_word(
    content: str, printed: list[str], lost: list[str]
) -> None:
    found = table(cell(0, 0, content))
    words = tuple(word(content, 100 + 15 * index, 100) for index, content in enumerate(printed))

    assert [w.text for w in dropped_words(found, page(found, words=words))] == lost


def test_a_word_goes_to_the_place_it_is_in_before_one_beside_it() -> None:
    # A text block lies 2 points below the cell, and both hold a "5". The one in the block
    # comes first in the PDF and is near the cell, but must not use up the cell's copy.
    found = table(TableCell(0, 0, 1, 1, "5", False, False, BBox(100, 100, 180, 110)))
    note = TextBlock("text", "5", BBox(100, 112, 180, 122), False)
    words = (word("5", 100, 107.5), word("5", 100, 98))

    assert dropped_words(found, page(found, note, words=words)) == []


def test_text_elsewhere_on_the_page_does_not_excuse_a_lost_word() -> None:
    found = table(cell(0, 0, "Costs"))

    (lost,) = dropped_words(
        found, page(found, text("500", top=500), words=(word("500", 100, 120),))
    )

    assert lost.text == "500"


def test_a_word_without_a_position_is_not_searched_in_tables() -> None:
    found = table(cell(0, 0, "Costs"))

    assert dropped_words(found, page(found, words=(Word("99", None),))) == []


def test_a_number_without_a_box_flags_its_table() -> None:
    assert table_flags(page(table(cell(0, 0, "Costs", box=False)))) == [()]
    assert table_flags(page(table(cell(0, 0, "1,234", box=False)))) == [("missing_cell_bbox",)]


def test_tables_at_a_window_edge_are_flagged() -> None:
    header, footer = text("Fakeco", furniture=True), text("Page 2", furniture=True)
    found = table(cell(0, 0, "Costs"))
    edge = [("window_edge",)]

    def flags(*pages: ParsedPage) -> list[tuple[str, ...]]:
        return table_flags(*pages, window_pages=2)

    first, last = page(text(LONG)), page(text(LONG), page_no=5)
    # Page 2 ends a window and page 3 begins one. Headers and footers do not count.
    assert flags(first, page(text(LONG), found, footer, page_no=2), last) == edge
    assert flags(first, page(header, found, text(LONG), page_no=3), last) == edge
    # Other text lies between the table and the edge.
    assert flags(first, page(found, text(LONG), page_no=2), last) == [()]
    assert flags(first, page(text(LONG), found, page_no=3), last) == [()]
    # The document's own start and end are not window edges.
    assert flags(page(found), last) == [()]
    assert flags(first, page(found, page_no=2)) == [()]
