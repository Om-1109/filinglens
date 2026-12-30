"""Titles, units, bases, values and the checks of section 14, on hand-made tables.

The company and all its figures are made up. `printed` lays a table out as a PDF would, with
words in the same places; `moved` then puts a cell where docling would wrongly put it.
"""

import dataclasses
from decimal import Decimal

import pytest

from filinglens.errors import InvalidTableError
from filinglens.quality import check_document
from filinglens.tables import InterpretedTable, InterpretedValue, interpret_tables
from filinglens.types import (
    BBox,
    ParsedDocument,
    ParsedPage,
    TableBlock,
    TableCell,
    TextBlock,
    Word,
)

ROW_PT, COL_PT, CHAR_PT = 20, 100, 4
LEFT, TOP = 50, 200
INDENT = "  "  # two spaces move a label to the right

HEADER = ["Particulars", "2026", "2025"]


def printed(
    rows: list[list[str]], *, headers: int = 1, top: float = TOP, label: str = "table"
) -> TableBlock:
    """Labels on the left edge of their column, everything else on its right edge."""
    cells = []
    for row, texts in enumerate(rows):
        for col, text in enumerate(texts):
            if not text:
                continue
            width = CHAR_PT * len(text.strip())
            left = LEFT + COL_PT * col
            left += CHAR_PT * (len(text) - len(text.lstrip())) if col == 0 else 90 - width
            y = top + ROW_PT * row
            box = BBox(left, y, left + width, y + 8)
            cells.append(TableCell(row, col, 1, 1, text.strip(), row < headers, False, box))
    n_rows, n_cols = len(rows), max(map(len, rows))
    box = BBox(LEFT - 5, top - 5, LEFT + COL_PT * n_cols, top + ROW_PT * n_rows)
    return TableBlock(label, box, n_rows, n_cols, tuple(cells))


def changed(table: TableBlock, text: str, /, **changes: object) -> TableBlock:
    """The table with other fields for the one cell that has this text."""
    assert [cell.text for cell in table.cells].count(text) == 1
    return dataclasses.replace(
        table,
        cells=tuple(
            dataclasses.replace(cell, **changes) if cell.text == text else cell  # type: ignore[arg-type]
            for cell in table.cells
        ),
    )


def joined(table: TableBlock, first: str, second: str) -> TableBlock:
    """docling put the text of the second cell into the first one."""
    a = next(cell for cell in table.cells if cell.text == first)
    b = next(cell for cell in table.cells if cell.text == second)
    assert a.bbox
    assert b.bbox
    box = BBox(
        min(a.bbox.l, b.bbox.l),
        min(a.bbox.t, b.bbox.t),
        max(a.bbox.r, b.bbox.r),
        max(a.bbox.b, b.bbox.b),
    )
    cell = dataclasses.replace(a, text=f"{a.text} {b.text}", bbox=box)
    kept = tuple(cell if other is a else other for other in table.cells if other is not b)
    return dataclasses.replace(table, cells=kept)


def centred(table: TableBlock, text: str) -> TableBlock:
    """The title is printed in the middle of the table, across all columns from its own on."""
    (cell,) = [cell for cell in table.cells if cell.text == text]
    assert cell.bbox
    middle, half = (table.bbox.l + table.bbox.r) / 2, CHAR_PT * len(text) / 2
    box = dataclasses.replace(cell.bbox, l=middle - half, r=middle + half)
    return changed(table, text, bbox=box, col_span=table.n_cols - cell.col)


def words_of(text: str, box: BBox) -> list[Word]:
    words = []
    left = box.l
    for word in text.split(" "):
        words.append(Word(word, BBox(left, box.t, left + CHAR_PT * len(word), box.b)))
        left += CHAR_PT * (len(word) + 1)
    return words


def text(content: str, top: float, *, left: float = LEFT, label: str = "text") -> TextBlock:
    box = BBox(left, top, left + CHAR_PT * len(content), top + 8)
    return TextBlock(label, content, box, is_furniture=label.startswith("page_"))


def heading(content: str, top: float) -> TextBlock:
    return text(content, top, label="section_header")


def page(
    *blocks: TextBlock | TableBlock, as_printed: TableBlock | None = None, has_text: bool = True
) -> ParsedPage:
    """A page whose words come from its blocks, or from `as_printed` for the table."""
    words = []
    for block in blocks:
        if isinstance(block, TextBlock):
            words += words_of(block.text, block.bbox)
        else:
            for cell in (as_printed or block).cells:
                if cell.bbox:
                    words += words_of(cell.text, cell.bbox)
    raw_text = " ".join(word.text for word in words) if has_text else ""
    return ParsedPage(
        page_no=1,
        width_pt=1000,
        height_pt=1000,
        blocks=blocks,
        raw_text=raw_text,
        words=tuple(words) if has_text else (),
        dropped_repeats=0,
        flags=(),
    )


def only(parsed: ParsedPage) -> InterpretedTable:
    (table,) = interpret_tables(parsed)
    return table


def at(table: InterpretedTable, row: int, col: int) -> InterpretedValue:
    (value,) = [v for v in table.values if (v.row_index, v.col_index) == (row, col)]
    return value


# Values, headers and labels


def test_a_plain_table() -> None:
    table = printed(
        [HEADER, ["Revenue", "1,23,456", "1,234.50"], ["Loss", "(12)", "-"], ["Tax", "NA", ""]]
    )

    result = only(page(table))

    first = at(result, 1, 1)
    assert (first.row_label, first.column_header) == ("Revenue", "2026")
    assert (first.value, first.value_kind, first.raw_value) == (
        Decimal(123456),
        "number",
        "1,23,456",
    )
    assert at(result, 1, 2).value == Decimal("1234.50")
    assert at(result, 2, 1).value == Decimal(-12)
    assert (at(result, 2, 2).value_kind, at(result, 2, 2).value) == ("dash", None)
    assert (at(result, 3, 1).value_kind, at(result, 3, 1).value) == ("not_available", None)
    assert len(result.values) == 5  # an empty place is no value
    assert result.unchecked_numbers == 0
    assert result.block.cells == table.cells  # the cells stay as docling returned them


def test_period_restated_and_audited_stay_in_the_header() -> None:
    table = printed(
        [
            ["", "Quarter ended", ""],
            ["Particulars", "June 30, 2025", "June 30, 2024"],
            ["", "(Audited)", "(Restated)"],
            ["Revenue", "500", "400"],
        ],
        headers=3,
    )
    table = changed(table, "Quarter ended", col_span=2)

    result = only(page(table))

    assert at(result, 3, 1).column_header == "Quarter ended June 30, 2025 (Audited)"
    assert at(result, 3, 2).column_header == "Quarter ended June 30, 2024 (Restated)"


def test_a_year_line_without_a_header_mark_is_still_a_header() -> None:
    table = printed([["Particulars", "As at March 31,"], ["", "2026"], ["Cash", "500"]])

    result = only(page(table))

    assert [value.raw_value for value in result.values] == ["500"]
    assert at(result, 2, 1).column_header == "As at March 31, 2026"


def test_a_second_header_in_the_table_replaces_the_first() -> None:
    second = ["Fair value", "Level 1", "Level 2"]
    table = printed([HEADER, ["Cash", "5", "6"], second, ["Bonds", "7", "8"]])
    table = changed(table, "Level 1", is_column_header=True)
    table = changed(table, "Level 2", is_column_header=True)

    result = only(page(table))

    assert at(result, 1, 1).column_header == "2026"
    assert at(result, 3, 1).column_header == "Level 1"
    assert at(result, 3, 1).row_path == ()


@pytest.mark.parametrize("col", [0, 1])
def test_a_section_title_marked_as_a_header_is_a_section(col: int) -> None:
    title = ["", "", ""]
    title[col] = "Workers"
    table = printed([HEADER, ["Cash", "5", "6"], title, ["Bonds", "7", "8"]])
    table = changed(centred(table, "Workers"), "Workers", is_column_header=True)

    result = only(page(table))

    assert at(result, 3, 1).row_path == ("Workers",)
    assert at(result, 3, 1).column_header == "2026"


def test_a_piece_of_the_header_in_the_first_row_is_not_part_of_its_label() -> None:
    table = printed(
        [
            ["Particulars", "Shares", "Exchange"],
            ["Mango bonds (Refer to", "", "differences"],
            ["Note 9)", "5", "6"],
        ]
    )
    table = changed(table, "differences", is_column_header=True)
    table = changed(table, "Mango bonds (Refer to", is_row_header=True)

    result = only(page(table))

    assert at(result, 2, 2).row_label == "Mango bonds (Refer to Note 9)"
    assert at(result, 2, 2).column_header == "Exchange differences"


def test_a_footnote_mark_in_a_header_row_is_no_value() -> None:
    table = printed([["Particulars", "Shares", "Total"], ["", "(1)", "equity"], ["Cash", "5", "6"]])
    table = changed(table, "equity", is_column_header=True)

    result = only(page(table))

    assert [value.raw_value for value in result.values] == ["5", "6"]
    assert at(result, 2, 1).column_header == "Shares (1)"


@pytest.mark.parametrize("name", ["Note", "Notes", "Note No.", "NOTE NO"])
def test_the_note_column_is_a_reference_and_never_money(name: str) -> None:
    table = printed(
        [
            ["Particulars", name, "2026"],
            ["Goodwill", "2.4", "12,117"],
            ["Taxes", "7", "50"],
            ["Tools", "2.2 and 2.3", "60"],
        ]
    )

    result = only(page(table))
    margin = only(page(printed([["Particulars", name, "2026"], ["Margin (%)", "2.4", "20.3"]])))

    assert [value.unit_override for value in margin.values] == [None, "%"]

    for row, raw in ((1, "2.4"), (2, "7"), (3, "2.2 and 2.3")):
        note = at(result, row, 1)
        assert (note.value_kind, note.value, note.raw_value) == ("reference", None, raw)
    assert at(result, 3, 2).row_label == "Tools"  # without the note
    assert {value.unit_override for value in result.values} == {None}
    assert at(result, 1, 2).value == Decimal(12117)


def test_serial_numbers_are_neither_a_value_nor_the_label() -> None:
    table = printed([["Sl. No.", "Unit", "Staff"], ["1", "Mango Works", "400"]])

    result = only(page(table))

    assert [(value.row_label, value.raw_value) for value in result.values] == [
        ("Mango Works", "400")
    ]


def test_centred_section_titles_that_start_in_the_column_of_serial_numbers() -> None:
    table = printed(
        [
            ["S. No.", "Particulars", "Staff"],
            ["Mango pickers", "", ""],
            ["1.", "Permanent", "40"],
            ["2.", "", ""],  # a number alone is no section
            ["Papaya pickers", "", ""],
            ["3.", "Total", "45"],
        ]
    )
    table = centred(centred(table, "Mango pickers"), "Papaya pickers")

    result = only(page(table))

    assert [(value.row_path, value.row_label) for value in result.values] == [
        (("Mango pickers",), "Permanent"),
        (("Papaya pickers",), "Total"),
    ]


def test_an_indented_label_that_is_centred_by_chance_keeps_its_indentation() -> None:
    rows = [["Particulars", "2026"], ["Assets", ""], [f"{INDENT}Loans", "5"], ["Total", "5"]]
    table = printed(rows)
    loans = next(cell for cell in table.cells if cell.text == "Loans")
    assert loans.bbox
    middle = (loans.bbox.l + loans.bbox.r) / 2
    narrow = dataclasses.replace(table.bbox, l=middle - 100, r=middle + 100)

    result = only(page(dataclasses.replace(table, bbox=narrow), as_printed=table))

    assert at(result, 2, 1).row_path == ("Assets",)
    assert at(result, 3, 1).row_path == ()  # it ends the section


def test_section_rows_become_the_path_by_indentation() -> None:
    table = printed(
        [
            HEADER,
            ["Assets", "", ""],
            ["Non-current assets", "", ""],
            [f"{INDENT}Goodwill", "1", "2"],
            [f"{INDENT}Financial assets", "", ""],
            [f"{INDENT * 2}Loans", "3", "4"],
            [f"{INDENT}Other assets", "5", "6"],
            ["Total assets", "9", "12"],
            ["Current assets", "", ""],
            [f"{INDENT}Cash", "7", "8"],
        ]
    )

    result = only(page(table))

    paths = {value.row_label: value.row_path for value in result.values}
    assert paths == {
        "Goodwill": ("Assets", "Non-current assets"),
        "Loans": ("Assets", "Non-current assets", "Financial assets"),
        "Other assets": ("Assets", "Non-current assets"),
        "Total assets": (),
        "Cash": ("Current assets",),
    }


def test_a_label_cut_in_two_rows_is_no_section() -> None:
    table = printed(
        [HEADER, ["Gains on bonds (Refer to", "", ""], ["Note 9)", "5", "6"], ["Tax", "1", "2"]]
    )

    result = only(page(table))

    assert at(result, 2, 1).row_label == "Gains on bonds (Refer to Note 9)"
    assert at(result, 3, 1).row_path == ()


# Per-share, share count and percentage rows


def test_eps_and_share_counts_do_not_use_the_unit_of_the_table() -> None:
    table = printed(
        [
            HEADER,
            ["Profit for the year", "29,474", "26,750"],
            ["Earnings per equity share", "", ""],
            ["Equity shares of par value ₹5 each", "", ""],
            [f"{INDENT}Basic (₹)", "71.58", "64.50"],
            [f"{INDENT}Diluted (₹)", "71.46", "64.34"],
            ["Weighted average equity shares used in computing earnings per equity share", "", ""],
            [f"{INDENT}Basic (in shares)", "411,28,14,745", "414,16,11,738"],
            ["Total comprehensive income", "32,811", "27,209"],
        ]
    )
    unit = text("(In ₹ crore, except equity share and per equity share data)", 180)

    result = only(page(unit, table))

    assert result.unit_multiplier == Decimal(10_000_000)
    assert at(result, 1, 1).unit_override is None
    assert at(result, 4, 1).unit_override == "per share"
    assert at(result, 5, 2).unit_override == "per share"
    assert at(result, 7, 1).unit_override == "shares"
    assert at(result, 8, 1).unit_override is None
    assert at(result, 4, 1).value == Decimal("71.58")  # never multiplied


@pytest.mark.parametrize(
    ("label", "raw", "override"),
    [
        ("Operating margin (%)", "20.3", "%"),
        ("Tax rate (in %)", "25", "%"),
        ("Growth", "9.6%", "%"),
        ("Return in per cent", "12", "%"),
        ("Basic EPS (₹)", "70.87", "per share"),
        ("Dividend per share (₹)", "48.00", "per share"),
        ("7.5% bonds", "300", None),
        ("8 per cent debentures", "300", None),
        # Money invested in shares, or paid for them
        ("10,000 shares of ₹10 per share, fully paid up", "15", None),
        ("Buyback at ₹1,800 per share", "18,000", None),
        ("Revenue", "300", None),
    ],
)
def test_unit_override_of_a_row(label: str, raw: str, override: str | None) -> None:
    result = only(page(printed([["Particulars", "2026"], [label.replace(",", ""), raw]])))

    assert at(result, 1, 1).unit_override == override


@pytest.mark.parametrize(
    ("header", "override"),
    [
        ("% change", "%"),
        ("Number of shares", "shares"),
        ("Dividend per share", "per share"),
        # The unit line of the whole table, cut by the columns
        ("crore, except % Profit", None),
    ],
)
def test_unit_override_of_a_column(header: str, override: str | None) -> None:
    result = only(page(printed([["Particulars", header], ["Mango Works", "300"]])))

    assert at(result, 1, 1).unit_override == override


# Unit


@pytest.mark.parametrize(
    ("line", "multiplier"),
    [
        ("(In ₹ crore)", 10_000_000),
        ("(In ` crore)", 10_000_000),
        ("(₹ in lakhs)", 100_000),
        ("(Rs. in Lacs)", 100_000),
        ("(₹ crore)", 10_000_000),
        ("(Amounts in INR million)", 1_000_000),
        ("In US$ millions, except per share data", 1_000_000),
        ("(In ₹ thousands)", None),
        ("(In US$ billion)", None),
        ("(In %)", None),
        ("(In ₹)", None),
    ],
)
def test_reads_the_unit_line(line: str, multiplier: int | None) -> None:
    # The unit comes after the table in the text, but above it on the page.
    result = only(page(printed([HEADER, ["Revenue", "5", "6"]]), text(line, 180, left=200)))

    assert result.unit_raw == line
    assert result.unit_multiplier == (None if multiplier is None else Decimal(multiplier))


@pytest.mark.parametrize(
    "line",
    [
        "1 crore = 10 million",
        "Revenue rose by ₹5 crore",
        "In addition, sales rose",
        "₹ 5 crore",
        "Incomplete",
    ],
)
def test_other_text_with_a_unit_word_is_no_unit(line: str) -> None:
    result = only(page(text(line, 180), printed([HEADER, ["Revenue", "5", "6"]])))

    assert (result.unit_raw, result.unit_multiplier) == (None, None)


def test_a_unit_printed_across_two_header_cells() -> None:
    as_printed = printed([["", "", "(In ₹ crore)"], HEADER, ["Cash", "5", "6"]], headers=2)
    cell = next(cell for cell in as_printed.cells if cell.text == "(In ₹ crore)")
    halves = (
        dataclasses.replace(cell, col=1, col_span=2, text="(In ₹"),
        dataclasses.replace(cell, row=1, text="crore)"),
    )
    table = dataclasses.replace(
        as_printed, cells=(*halves, *(c for c in as_printed.cells if c is not cell))
    )

    result = only(page(table, as_printed=as_printed))

    assert (result.unit_raw, result.unit_multiplier) == ("(In ₹ crore)", Decimal(10_000_000))


def test_the_unit_of_one_column_is_not_the_unit_of_the_table() -> None:
    table = printed(
        [
            ["Particulars", "Dividend", "Payout"],
            ["", "per share", "(in ₹ crore)"],
            ["Interim", "23.00", "9,000"],
        ],
        headers=2,
    )

    result = only(page(table))

    assert (result.unit_raw, result.unit_multiplier) == (None, None)


def test_two_units_in_one_table_leave_it_unknown() -> None:
    table = printed(
        [
            ["In ₹ crore", "2026", "2025"],
            ["Revenue", "500", "400"],
            ["In US$ million", "", ""],
            ["Revenue", "50", "40"],
        ]
    )

    result = only(page(table))

    assert (result.unit_raw, result.unit_multiplier) == (None, None)


def test_the_unit_of_the_table_above_is_not_used() -> None:
    first = printed([HEADER, ["Revenue", "5", "6"]], top=200)
    second = printed([HEADER, ["Employees", "7", "8"]], top=250)

    tables = interpret_tables(page(text("(In ₹ crore)", 180), first, second))

    assert [table.unit_raw for table in tables] == ["(In ₹ crore)", None]


def test_the_unit_of_a_very_small_table_above_is_not_used() -> None:
    first = printed([["Cash", "5"]], headers=0, top=190)
    second = printed([HEADER, ["Employees", "7", "8"]], top=214)

    tables = interpret_tables(page(text("(In ₹ crore)", 175), first, second))

    assert [table.unit_raw for table in tables] == ["(In ₹ crore)", None]


def test_a_unit_far_above_counts_only_if_it_speaks_for_the_page() -> None:
    table = printed([HEADER, ["Revenue", "5", "6"]])

    near = only(page(text("(In ₹ crore)", 20), table))
    page_wide = only(page(text("(In ₹ crore, except as otherwise stated)", 20), table))

    assert near.unit_raw is None
    assert page_wide.unit_multiplier == Decimal(10_000_000)


# Title and basis


def test_title_and_basis_come_from_the_place_on_the_page() -> None:
    table = printed([HEADER, ["Cash", "5", "6"]])

    # In the text the headings come after the table, as on infy-ar-fy2026 page 285.
    result = only(
        page(table, heading("Consolidated Balance Sheet", 150), heading("Next chapter", 400))
    )

    assert result.title == "Consolidated Balance Sheet"
    assert (result.basis, result.basis_raw) == ("consolidated", "Consolidated Balance Sheet")


def test_a_heading_above_another_table_is_not_the_title() -> None:
    first = printed([HEADER, ["Cash", "5", "6"]], top=200)
    second = printed([HEADER, ["Loans", "7", "8"]], top=300)

    tables = interpret_tables(page(heading("Cash", 180), first, second))

    assert [table.title for table in tables] == ["Cash", None]


def test_both_bases_on_one_page_are_unknown() -> None:
    first = printed([HEADER, ["Cash", "5", "6"]], top=200)
    second = printed([HEADER, ["Cash", "7", "8"]], top=400)

    tables = interpret_tables(
        page(
            heading("Standalone Balance Sheet", 180),
            first,
            heading("Consolidated Balance Sheet", 380),
            second,
        )
    )

    assert [(table.basis, table.basis_raw) for table in tables] == [("unknown", None)] * 2


def test_both_bases_as_columns_are_unknown_but_stay_in_the_header() -> None:
    table = printed([["Particulars", "Standalone", "Consolidated"], ["Cash", "5", "6"]])

    result = only(page(table))

    assert result.basis == "unknown"
    assert at(result, 1, 2).column_header == "Consolidated"


@pytest.mark.parametrize(
    ("block", "basis"),
    [
        (heading("STANDALONE STATEMENT OF PROFIT AND LOSS", 150), "standalone"),
        (text("Consolidated financial statements", 10, label="page_header"), "consolidated"),
        (
            text("The accompanying notes form an integral part of the Standalone statements.", 500),
            "standalone",
        ),
        # None of these says what the table is
        (text("Mango Works is part of the consolidated accounts.", 150), "unknown"),
        (heading("Consolidated Balance Sheet", 400), "unknown"),
        (heading("Unconsolidated entities", 150), "unknown"),
        (heading("Balance Sheet", 150), "unknown"),
    ],
)
def test_evidence_for_the_basis(block: TextBlock, basis: str) -> None:
    result = only(page(block, printed([HEADER, ["Cash", "5", "6"]])))

    assert result.basis == basis
    assert result.basis_raw == (None if basis == "unknown" else block.text)


def test_the_other_basis_anywhere_on_the_page_makes_it_unknown() -> None:
    table = printed([HEADER, ["Cash", "5", "6"]])
    parsed = page(heading("Consolidated Balance Sheet", 150), table)
    # Only the PDF's own text has the word: docling lost it.
    parsed = dataclasses.replace(parsed, raw_text=f"{parsed.raw_text} Standalone")

    assert only(parsed).basis == "unknown"


# Misplaced and unchecked numbers

ROWS = [HEADER, ["Revenue", "500", "400"], ["Finance cost", "41", "42"], ["Tax", "7", "8"]]


@pytest.mark.parametrize(("row", "replaced"), [(1, "400"), (3, "8")])
def test_rule_1_the_label_on_the_line_is_in_another_row(row: int, replaced: str) -> None:
    as_printed = printed(ROWS)
    table = dataclasses.replace(
        as_printed, cells=tuple(c for c in as_printed.cells if c.text != replaced)
    )
    table = changed(table, "42", row=row)

    result = only(page(table, as_printed=as_printed))

    wrong = at(result, row, 2)
    assert (wrong.value_kind, wrong.value, wrong.raw_value) == ("unparsed", None, "42")
    assert "misplaced_number" in result.block.flags
    assert at(result, 2, 1).value == Decimal(41)


def test_rule_2_the_label_of_the_row_starts_below_the_number() -> None:
    # 3,600 has no label of its own; docling puts it beside the label printed below it.
    as_printed = printed([["Particulars", "2026"], ["", "3,600"], ["Finance cost", "416"]])
    table = changed(as_printed, "3,600", row=2)
    table = dataclasses.replace(table, cells=tuple(c for c in table.cells if c.text != "416"))

    result = only(page(table, as_printed=as_printed))

    assert (at(result, 2, 1).value_kind, at(result, 2, 1).raw_value) == ("unparsed", "3,600")
    assert "misplaced_number" in result.block.flags


def test_rule_2_allows_a_label_that_spans_rows() -> None:
    table = printed([["Particulars", "2026"], ["", "51"], ["Employees", "52"], ["", "53"]])
    table = changed(table, "Employees", row=1, row_span=3)

    result = only(page(table))

    assert at(result, 1, 1).value == Decimal(51)
    assert "misplaced_number" not in result.block.flags


def test_rule_3_the_year_above_is_not_the_year_of_the_column() -> None:
    as_printed = printed([[*HEADER, "2024"], ["Revenue", "500", "400", "300"]])
    table = changed(as_printed, "2025", col=3)
    table = dataclasses.replace(table, cells=tuple(c for c in table.cells if c.text != "2024"))
    table = changed(table, "2026", col_span=2)

    result = only(page(table, as_printed=as_printed))

    assert at(result, 1, 1).value == Decimal(500)
    assert [at(result, 1, col).value_kind for col in (2, 3)] == ["unparsed", "unparsed"]
    assert "misplaced_number" in result.block.flags


def test_rule_3_also_reads_a_year_centred_over_its_column() -> None:
    as_printed = printed([HEADER, ["Revenue", "1,50,000", "1,40,000"]])
    cells = []
    for cell in as_printed.cells:
        assert cell.bbox
        if cell.text in ("2026", "2025"):
            box = dataclasses.replace(cell.bbox, l=cell.bbox.l - 8, r=cell.bbox.r - 8)
            cell = dataclasses.replace(cell, bbox=box)
        cells.append(cell)
    as_printed = dataclasses.replace(as_printed, cells=tuple(cells))
    # Each place has the text of the other, so the cells themselves are in the right columns.
    table = changed(
        changed(changed(as_printed, "2026", text="x"), "2025", text="2026"), "x", text="2025"
    )

    assert at(only(page(as_printed)), 1, 1).value_kind == "number"
    assert at(only(page(table, as_printed=as_printed)), 1, 1).value_kind == "unparsed"


def test_rule_4_a_row_of_values_marked_as_a_header() -> None:
    # The small number is an amount too, because it stands on the line of the others.
    table = printed([HEADER, ["Balance", "68,405", "54"], ["Profit", "26,713", "37"]], headers=2)

    result = only(page(table))

    assert [(v.raw_value, v.value_kind) for v in result.values] == [
        ("68,405", "unparsed"),
        ("54", "unparsed"),
        ("26,713", "number"),
        ("37", "number"),
    ]
    assert at(result, 2, 1).column_header == "2026"
    assert "misplaced_number" in result.block.flags


def test_a_label_on_another_line_does_not_confirm_the_row() -> None:
    as_printed = printed([HEADER, ["Leased land", "40", "30"], ["", "50", "60"]])
    # docling put the second line of numbers in the row of the first, and the first below it.
    table = changed(changed(as_printed, "40", row=2), "50", row=1)

    result = only(page(table, as_printed=as_printed))

    assert at(result, 1, 1).row_label == "Leased land"
    assert (at(result, 1, 1).raw_value, at(result, 1, 1).value_kind) == ("50", "number")
    assert at(result, 2, 1).value_kind == "unparsed"  # its label is in another row
    assert at(result, 1, 2).value_kind == "number"
    assert result.unchecked_numbers == 2  # the 50, and the 60 that has no label at all


@pytest.mark.parametrize("neighbour", ["NA", "Nil", "2.4 and 2.5"])
def test_only_a_label_confirms_the_row(neighbour: str) -> None:
    rows = [["Particulars", "Note", "2026"], ["Tax", "2.3", "40"], ["", neighbour, "50"]]

    result = only(page(printed(rows)))

    assert at(result, 1, 2).value_kind == "number"
    assert at(result, 2, 2).value_kind == "number"
    assert result.unchecked_numbers == 1


def swapped(table: TableBlock, first: str, second: str) -> TableBlock:
    """docling put each of the two cells in the column of the other. The page stays the same."""
    a = next(cell for cell in table.cells if cell.text == first)
    b = next(cell for cell in table.cells if cell.text == second)
    return changed(changed(table, first, col=b.col), second, col=a.col)


STAFF = [["Office", "Number", "Median pay"], ["Pune", "47,630", "0.04"], ["Goa", "71,368", "0.10"]]


def kinds(table: InterpretedTable) -> dict[str, str]:
    return {value.raw_value: value.value_kind for value in table.values}


def test_rule_5_a_number_printed_under_the_heading_of_another_column() -> None:
    as_printed = printed(STAFF)

    result = only(page(swapped(as_printed, "47,630", "0.04"), as_printed=as_printed))

    assert kinds(result) == {
        "47,630": "unparsed",
        "0.04": "unparsed",
        "71,368": "number",
        "0.10": "number",
    }
    assert "misplaced_number" in result.block.flags
    assert result.unchecked_numbers == 0


def test_rule_5_the_headings_are_in_the_wrong_columns() -> None:
    # As on infy-ar-fy2026 page 168: the numbers are right, but would get the wrong heading.
    as_printed = printed(STAFF)

    result = only(page(swapped(as_printed, "Number", "Median pay"), as_printed=as_printed))

    assert set(kinds(result).values()) == {"unparsed"}


def test_rule_5_uses_every_header_row_over_the_number() -> None:
    # Column 2 has a heading only in the second row; the number belongs under the first one.
    as_printed = printed(
        [["", "Mango", ""], ["Office", "", "Papaya"], ["Pune", "500", ""], ["Goa", "40", "41"]],
        headers=2,
    )

    result = only(page(changed(as_printed, "500", col=2), as_printed=as_printed))

    assert kinds(result) == {"500": "unparsed", "40": "number", "41": "number"}


def test_rule_5_also_judges_a_number_without_a_label() -> None:
    as_printed = printed([*STAFF, ["", "1,18,998", "0.07"]])

    result = only(page(swapped(as_printed, "1,18,998", "0.07"), as_printed=as_printed))

    assert (kinds(result)["1,18,998"], kinds(result)["0.07"]) == ("unparsed", "unparsed")


def test_a_heading_printed_below_the_number_does_not_confirm_it() -> None:
    rows = [["Kind", "Cost"], ["Cash", "4"], ["Bonds", "5"], ["", "Level 1"], ["", "7"]]
    as_printed = printed(rows)
    as_printed = changed(changed(as_printed, "Level 1", is_column_header=True), "Bonds", row_span=3)
    second = TableCell(3, 0, 1, 1, "Fair value", True, False, None)
    as_printed = dataclasses.replace(as_printed, cells=(*as_printed.cells, second))
    # docling put the 5 below the second heading, in the place of the 7.
    cells = tuple(cell for cell in as_printed.cells if cell.text != "7")
    table = changed(dataclasses.replace(as_printed, cells=cells), "5", row=4)

    result = only(page(table, as_printed=as_printed))

    assert at(result, 4, 1).column_header == "Level 1"
    assert at(result, 4, 1).raw_value == "5"
    assert result.unchecked_numbers == 1


def test_a_column_without_a_heading_cannot_be_confirmed() -> None:
    result = only(page(printed([["Revenue", "500"], ["Tax", "7"]], headers=0)))

    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 2


def test_a_heading_over_two_columns_with_values_confirms_neither() -> None:
    table = printed([["Office", "", "Staff"], ["Pune", "500", "400"]])
    wide = next(cell for cell in table.cells if cell.text == "Staff")
    assert wide.bbox
    box = dataclasses.replace(wide.bbox, l=wide.bbox.l - 100)
    table = changed(table, "Staff", text="Staff of the two sites", col=1, col_span=2, bbox=box)

    result = only(page(table))

    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 2


def test_a_heading_printed_beside_the_number_does_not_confirm_it() -> None:
    table = printed(STAFF)
    number = next(cell for cell in table.cells if cell.text == "Number")
    assert number.bbox
    box = dataclasses.replace(number.bbox, l=number.bbox.l - 40, r=number.bbox.r - 40)

    result = only(page(changed(table, "Number", bbox=box)))

    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 2


def test_two_headings_over_one_number_do_not_confirm_it() -> None:
    table = printed(STAFF)
    pay = next(cell for cell in table.cells if cell.text == "Median pay")
    assert pay.bbox
    # A second line of the next heading reaches over the numbers of the first column.
    line = dataclasses.replace(pay.bbox, l=200, t=pay.bbox.t - 9, b=pay.bbox.b - 9)
    longer = "Yearly pay of all the people there"
    words = [*words_of("Yearly pay of all the people there", line)]
    both = dataclasses.replace(pay.bbox, l=200, t=line.t)
    parsed = page(
        changed(table, "Median pay", text=f"{longer} Median pay", bbox=both), as_printed=table
    )
    parsed = dataclasses.replace(parsed, words=(*parsed.words, *words))

    result = only(parsed)

    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 2


def test_heading_words_that_docling_lost_confirm_nothing() -> None:
    table = printed(STAFF)

    result = only(page(changed(table, "Number", text="Nmbr"), as_printed=table))

    assert result.unchecked_numbers == 2


GROUPS = [
    ["", "FY 2026", "", "FY 2025", ""],
    ["Office", "Staff", "Pay", "Staff count", "Pay"],
    ["Pune", "500", "41", "400", "42"],
]


def grouped(spans: tuple[int, int]) -> tuple[TableBlock, TableBlock]:
    """Each year is printed in the middle over two columns; docling may see other widths."""
    as_printed = printed(GROUPS, headers=2)
    table = as_printed
    for year, left, col, span in (
        ("FY 2026", 226, 1, spans[0]),
        ("FY 2025", 426, 1 + spans[0], spans[1]),
    ):
        box = BBox(left, TOP, left + CHAR_PT * len(year), TOP + 8)
        as_printed = changed(as_printed, year, bbox=box)
        table = changed(table, year, bbox=box, col=col, col_span=span)
    return table, as_printed


def test_a_year_over_two_columns_is_confirmed_beside_the_number() -> None:
    table, as_printed = grouped((2, 2))

    result = only(page(table, as_printed=as_printed))

    assert at(result, 2, 2).column_header == "FY 2026 Pay"
    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 0


def test_a_year_whose_words_are_not_on_the_page_is_not_confirmed() -> None:
    table, as_printed = grouped((2, 2))

    result = only(page(changed(table, "FY 2026", text="Audited"), as_printed=as_printed))

    assert at(result, 2, 2).column_header == "Audited Pay"
    assert at(result, 2, 2).value_kind == "number"
    assert result.unchecked_numbers == 1


def test_a_year_that_docling_gave_to_too_many_columns_is_not_confirmed() -> None:
    table, as_printed = grouped((1, 3))

    result = only(page(table, as_printed=as_printed))

    # The page prints 41 under 2026, and nothing stands over it but "Pay".
    assert at(result, 2, 2).column_header == "FY 2025 Pay"
    assert at(result, 2, 2).value_kind == "number"
    assert result.unchecked_numbers == 1


def test_a_number_without_any_label_is_unchecked_and_kept() -> None:
    result = only(page(printed([HEADER, ["Owners", "29,440", "26,713"], ["", "29,474", "26,750"]])))

    assert at(result, 2, 1).value == Decimal(29474)
    assert result.unchecked_numbers == 2
    assert "unchecked_numbers" in result.block.flags
    assert "misplaced_number" not in result.block.flags


def test_numbers_on_a_page_without_a_text_layer_are_unchecked() -> None:
    result = only(page(printed(ROWS), has_text=False))

    assert [value.value_kind for value in result.values] == ["number"] * 6
    assert result.unchecked_numbers == 6
    assert "unchecked_numbers" in result.block.flags


def test_a_number_that_the_pdf_does_not_print_there_is_unchecked() -> None:
    table = printed(ROWS)

    result = only(page(changed(table, "500", text="800"), as_printed=table))

    assert at(result, 1, 1).value == Decimal(800)
    assert result.unchecked_numbers == 1


@pytest.mark.parametrize(("other", "unchecked"), [("7", 0), ("500", 1)])
def test_a_number_without_a_box_is_checked_only_if_it_is_printed_once(
    other: str, unchecked: int
) -> None:
    as_printed = printed([["Particulars", "2026"], ["Revenue", "500"], ["Tax", other]])
    revenue = next(cell for cell in as_printed.cells if cell.row == 1 and cell.col == 1)
    without_box = dataclasses.replace(revenue, bbox=None)
    cells = tuple(without_box if cell is revenue else cell for cell in as_printed.cells)

    result = only(page(dataclasses.replace(as_printed, cells=cells), as_printed=as_printed))

    assert at(result, 1, 1).value == Decimal(500)
    assert result.unchecked_numbers == unchecked


# Merged, overlapping and special tables


def test_two_numbers_in_one_cell() -> None:
    as_printed = printed(ROWS)
    table = joined(as_printed, "41", "42")

    result = only(page(table, as_printed=as_printed))

    merged = at(result, 2, 1)
    assert (merged.value_kind, merged.value, merged.raw_value) == ("unparsed", None, "41 42")
    assert "merged_values" in result.block.flags


def test_two_years_in_one_header_cell_leave_the_year_unknown() -> None:
    as_printed = printed(ROWS)
    table = changed(joined(as_printed, "2026", "2025"), "2026 2025", col_span=2)

    result = only(page(table, as_printed=as_printed))

    assert {value.value_kind for value in result.values} == {"unparsed"}
    assert "merged_values" in result.block.flags


@pytest.mark.parametrize(
    "header",
    ["July 1, 2025 to June 30, 2026", "2025-26", "3 July 16, 2025", "2026 vs 2025"],
)
def test_other_headers_with_numbers_are_not_merged(header: str) -> None:
    result = only(page(printed([["Particulars", header], ["Revenue", "5"]])))

    assert "merged_values" not in result.block.flags
    assert at(result, 1, 1).value == Decimal(5)


def test_an_amount_that_shares_its_cell_with_header_words() -> None:
    as_printed = printed(
        [["", "", "and surplus)"], HEADER, ["Mango", "34", "2,326"], ["Papaya", "15", "7,313"]],
        headers=2,
    )
    table = joined(as_printed, "2,326", "and surplus)")

    result = only(page(table, as_printed=as_printed))

    mixed = at(result, 2, 2)
    assert (mixed.value_kind, mixed.raw_value) == ("unparsed", "2,326 and surplus)")
    assert "merged_values" in result.block.flags


def test_numbers_in_running_text_are_no_values() -> None:
    table = printed(
        [["Office", "Staff"], ["Pune", "40"], ["Goa", "Road 5 near 1,200 trees"], ["Diu", "7"]]
    )

    result = only(page(table))

    assert [value.raw_value for value in result.values] == ["40", "7"]
    assert "merged_values" not in result.block.flags


def test_overlapping_header_cells_are_read_from_top_to_bottom() -> None:
    table = printed([["", "Total equity"], ["Particulars", "of the owners"], ["Cash", "5"]])
    table = changed(table, "of the owners", row=0, is_column_header=True)

    result = only(page(table))

    assert at(result, 2, 1).column_header == "Total equity of the owners"
    assert at(result, 2, 1).value == Decimal(5)
    assert "overlapping_cells" in result.block.flags


def test_a_number_that_overlaps_another_cell_is_unparsed() -> None:
    table = changed(printed(ROWS), "42", col=1)

    result = only(page(table, as_printed=printed(ROWS)))

    # One place can hold one value only, so both texts are kept together.
    assert (at(result, 2, 1).value_kind, at(result, 2, 1).value) == ("unparsed", None)
    assert at(result, 2, 1).raw_value == "41 42"
    assert "overlapping_cells" in result.block.flags


def test_a_number_under_a_wide_cell_is_unparsed() -> None:
    table = changed(printed(ROWS), "41", col_span=2)

    result = only(page(table))

    assert [at(result, 2, col).value_kind for col in (1, 2)] == ["unparsed", "unparsed"]
    assert at(result, 1, 1).value == Decimal(500)


def test_an_exchange_rate_on_two_lines_is_not_a_merged_value() -> None:
    as_printed = printed(
        [
            ["Unit", "Capital", "Rate"],
            ["Mango", "34", "1 AUD ="],
            ["", "", "60.07"],
            ["Papaya", "15", "2.5"],
            ["Guava", "16", "3.5"],
        ]
    )
    table = joined(as_printed, "1 AUD =", "60.07")

    result = only(page(table, as_printed=as_printed))

    assert "merged_values" not in result.block.flags
    assert [value.raw_value for value in result.values] == ["34", "15", "2.5", "16", "3.5"]


SIGNATURES = [
    ["Asha Mango", "Ravi Papaya"],
    ["Chairman", "Partner"],
    ["DIN: 00099999", "Membership No. 099999"],
]


def test_a_signature_block_has_no_values() -> None:
    result = only(page(printed([*SIGNATURES, ["Pune", "2026"]], headers=0)))

    assert result.values == ()
    assert result.block.flags == ("signature_block",)


@pytest.mark.parametrize(
    "rows",
    [
        [["Director", "DIN", "Pay"], ["Asha Mango", "DIN: 00099999", "11"]],
        [
            ["Date", "Resolution"],
            ["May 1", "Asha (DIN: 00099999), Director, " + "is elected " * 12],
        ],
    ],
)
def test_a_table_that_names_directors_is_no_signature_block(rows: list[list[str]]) -> None:
    assert "signature_block" not in only(page(printed(rows))).block.flags


def test_a_table_of_contents_has_no_values() -> None:
    contents = printed([["1.1 Overview", "250"], ["1.2 Taxes", "264"]], label="document_index")

    result = only(page(contents))

    assert result.values == ()
    assert result.block.flags == ("document_index",)


def test_a_table_without_a_header() -> None:
    result = only(page(printed([["Revenue", "500"], ["Tax", "7"]], headers=0)))

    assert "no_header" in result.block.flags
    assert [value.column_header for value in result.values] == ["", ""]


def test_rows_with_different_numbers_of_values_are_ragged() -> None:
    assert "ragged_grid" not in only(page(printed(ROWS))).block.flags
    assert "ragged_grid" in only(page(printed([*ROWS, ["Other", "5", ""]]))).block.flags


def test_a_table_that_may_go_on_from_the_page_before() -> None:
    def flags(current: ParsedPage, previous: ParsedPage | None) -> tuple[str, ...]:
        return interpret_tables(current, previous)[0].block.flags

    table = page(printed(ROWS))
    contd = page(heading("Balance Sheet (contd.)", 150), printed(ROWS))

    assert "possible_continuation" in flags(table, table)
    assert "possible_continuation" in flags(contd, None)
    # A page number and a unit line do not come between the two tables
    footer = text("Page 7", 950, label="page_footer")
    unit = text("(In ₹ crore)", 180)
    assert "possible_continuation" in flags(page(unit, printed(ROWS)), page(printed(ROWS), footer))
    assert "possible_continuation" not in flags(table, None)
    # Another heading, text after the last table, or another number of columns
    assert "possible_continuation" not in flags(page(heading("Taxes", 150), printed(ROWS)), table)
    assert "possible_continuation" not in flags(table, page(printed(ROWS), text("The end.", 900)))
    assert "possible_continuation" not in flags(table, page(printed([["A", "2026"], ["B", "5"]])))


def test_the_flags_of_the_quality_checks_stay() -> None:
    table = dataclasses.replace(printed(ROWS), flags=("window_edge",))

    assert only(page(table)).block.flags == ("window_edge",)


# Cells that cannot be stored


@pytest.mark.parametrize(
    "changes",
    [
        {"row": 4},
        {"row": -1},
        {"col": 3},
        {"row_span": 0},
        {"row_span": 5},
        {"col_span": 3},
        {"bbox": BBox(50, 100, 40, 110)},
        {"bbox": BBox(50, 100, 2000, 110)},
        {"bbox": BBox(50, float("nan"), 60, 110)},
    ],
)
def test_tables_with_an_impossible_cell_are_rejected(changes: dict[str, object]) -> None:
    broken = page(changed(printed(ROWS), "500", **changes))

    with pytest.raises(InvalidTableError, match="page 1: the "):
        check_document(ParsedDocument((broken,)), window_pages=20)


def test_tables_with_a_cell_without_a_box_are_accepted() -> None:
    parsed = page(changed(printed(ROWS), "500", bbox=None))

    (checked,) = check_document(ParsedDocument((parsed,)), window_pages=20)

    assert "missing_cell_bbox" in interpret_tables(checked.page)[0].block.flags


# Found by the code review of 2026-12-28. When unsure: unknown, unchecked or unparsed.

CRORE = "(In ₹ crore)"


def with_unit(table: TableBlock, line: str = CRORE) -> InterpretedTable:
    return only(page(text(line, 180), table))


def overrides(table: InterpretedTable) -> dict[str, str | None]:
    return {value.raw_value: value.unit_override for value in table.values}


def test_review_01_another_row_has_a_label_on_the_line() -> None:
    as_printed = printed(
        [["Party", "Kind", "Amount"], ["Mango", "Loan", "500"], ["Papaya", "Deposit", "400"]]
    )
    # docling swapped the two parties; "Loan" alone must not confirm the row.
    table = changed(changed(as_printed, "Mango", row=2), "Papaya", row=1)

    assert only(page(as_printed)).unchecked_numbers == 0
    assert only(page(table, as_printed=as_printed)).unchecked_numbers == 2


def test_review_01_a_label_over_several_rows_confirms_none_of_them() -> None:
    as_printed = printed([["Law", "Tax", "Due"], ["Fruit Act", "Mango", "5"], ["", "Papaya", "6"]])
    as_printed = changed(as_printed, "Fruit Act", row_span=2)
    table = changed(changed(as_printed, "5", row=2), "6", row=1)

    assert only(page(as_printed)).unchecked_numbers == 0
    assert set(kinds(only(page(table, as_printed=as_printed))).values()) == {"unparsed"}


@pytest.mark.parametrize("first", ["In ₹ million", "(In ₹ million, except %)"])
def test_review_02_two_currencies_leave_the_unit_unknown(first: str) -> None:
    rows = [HEADER, ["Revenue", "500", "400"], ["In US$ million", "", ""], ["Revenue ", "50", "40"]]

    result = with_unit(printed(rows), first)

    assert (result.unit_raw, result.unit_multiplier) == (None, None)
    # Where the dollar rows end is not certain, so neither is the unit of a row.
    assert overrides(result) == {"500": None, "400": None, "50": "unknown", "40": "unknown"}


def test_review_03_the_unit_of_one_column_in_a_header_of_one_line() -> None:
    result = only(page(printed([["Office", "Staff", CRORE], ["Pune", "400", "30"]])))

    assert (result.unit_raw, result.unit_multiplier) == (None, None)
    assert overrides(result) == {"400": None, "30": CRORE}


def test_review_03_a_column_with_another_unit_than_the_table() -> None:
    rows = [["Particulars", "2026", "(In US$ million)"], ["Revenue", "500", "60"]]

    result = with_unit(printed(rows))

    assert result.unit_multiplier == Decimal(10_000_000)
    assert overrides(result) == {"500": None, "60": "(In US$ million)"}


def test_review_03_a_row_with_another_unit_than_the_table() -> None:
    rows = [["Particulars", "2026"], ["Revenue", "500"], ["Loans (US$ million)", "60"]]

    result = with_unit(printed(rows))

    assert result.unit_multiplier == Decimal(10_000_000)
    assert overrides(result) == {"500": None, "60": "(US$ million)"}


def test_review_03_a_row_and_a_column_with_different_units() -> None:
    rows = [["Particulars", "2026", "(In lakhs)"], ["Loans (US$ million)", "60", "70"]]

    assert overrides(with_unit(printed(rows))) == {"60": "(US$ million)", "70": "unknown"}


@pytest.mark.parametrize(
    ("section", "override"),
    [("Operating margin (%)", "%"), ("Earnings per share", "per share"), ("Mangoes", None)],
)
def test_review_04_the_section_names_the_unit(section: str, override: str | None) -> None:
    indented = printed([HEADER, [section, "", ""], [f"{INDENT}Pune", "25.3", "22.1"]])
    flat = printed([HEADER, [section, "", ""], ["Pune", "25.3", "22.1"]])

    assert set(overrides(with_unit(indented)).values()) == {override}
    # Nothing shows that the row belongs to the section, so its unit is not certain either.
    unsure = None if override is None else "unknown"
    assert set(overrides(with_unit(flat)).values()) == {unsure}


@pytest.mark.parametrize(
    ("on_the_page", "from_docling"),
    [
        ("(123)", "123"),
        ("( 123 )", "123"),
        ("(123)", "123)"),
        ("-123", "123"),
        ("\u2212 123", "123"),
        ("123", "(123)"),
    ],
)
def test_review_05_a_number_that_reads_differently_on_the_page(
    on_the_page: str, from_docling: str
) -> None:
    as_printed = printed([HEADER, ["Loss", on_the_page, "5"]])

    result = only(page(changed(as_printed, on_the_page, text=from_docling), as_printed=as_printed))

    assert (at(result, 1, 1).value_kind, at(result, 1, 1).value) == ("unparsed", None)
    assert at(result, 1, 1).raw_value == from_docling
    assert at(result, 1, 2).value_kind == "number"


def test_review_05_a_number_that_lost_its_decimals_or_percent_sign_is_unchecked() -> None:
    as_printed = printed([HEADER, ["Margin", "1,234.5", "5%"]])
    table = changed(changed(as_printed, "1,234.5", text="1,234"), "5%", text="5")

    assert only(page(table, as_printed=as_printed)).unchecked_numbers == 2


def test_review_05_a_minus_sign_far_from_its_number() -> None:
    # Accounting style: the sign stands at the left edge of the column.
    table = printed([HEADER, ["Loss", "123", "5"], ["Tax", "7", "8"]])
    parsed = page(table)
    sign = Word("(", BBox(170, TOP + ROW_PT, 174, TOP + ROW_PT + 8))

    result = only(dataclasses.replace(parsed, words=(*parsed.words, sign)))

    assert at(result, 1, 1).value_kind == "number"
    assert result.unchecked_numbers == 1


def test_review_05_the_dash_of_the_next_column_is_no_minus_sign() -> None:
    result = only(page(printed([HEADER, ["Loss", "-", "5"], ["Tax", "7", "8"]])))

    assert at(result, 1, 2).value == Decimal(5)
    assert result.unchecked_numbers == 0


@pytest.mark.parametrize(
    ("header", "kind"),
    [
        ("March 31, 2026 March 31, 2025", "unparsed"),
        ("FY2026 FY2025", "unparsed"),
        ("FY26 FY25", "unparsed"),
        ("FY 2025-26 FY 2024-25", "unparsed"),
        ("March 31, 2026 and 2025", "unparsed"),
        ("July 1, 2025 to June 30, 2026", "number"),
        ("2024-2025", "number"),
        ("FY 2025-26", "number"),
        ("Growth, 2026 compared to 2025", "number"),
        ("2026 vs 2025", "number"),
        ("FY2026 2025-26", "number"),  # one year, written twice
    ],
)
def test_review_06_two_years_in_a_header(header: str, kind: str) -> None:
    result = only(page(printed([["Particulars", header], ["Cash", "5"]])))

    assert at(result, 1, 1).value_kind == kind
    assert ("merged_values" in result.block.flags) == (kind == "unparsed")


def test_review_07_columns_with_different_bases() -> None:
    table = printed([["Particulars", "Mango Ltd", "Consolidated"], ["Cash", "5", "6"]])

    assert only(page(table)).basis == "unknown"
    assert only(page(heading("Consolidated accounts", 150), table)).basis == "unknown"


def test_review_07_a_basis_over_all_columns() -> None:
    table = printed([["", "Consolidated", ""], HEADER, ["Cash", "5", "6"]], headers=2)

    assert only(page(changed(table, "Consolidated", col_span=2))).basis == "consolidated"


def test_review_08_a_row_of_small_values_marked_as_a_header() -> None:
    rows = [["Office", "Men", "Women"], ["Board", "9", "-"], ["Staff", "400", "300"]]

    result = only(page(printed(rows, headers=2)))

    assert kinds(result) == {"9": "unparsed", "-": "unparsed", "400": "number", "300": "number"}
    assert at(result, 2, 1).column_header == "Men"
    assert "misplaced_number" in result.block.flags


def test_review_08_joined_values_marked_as_a_header() -> None:
    result = only(page(printed([["Office", "₹1,218 crore 47.8%"], ["Pune", "Goa"]])))

    assert kinds(result) == {"₹1,218 crore 47.8%": "unparsed"}


def test_review_09_a_first_row_of_values_that_look_like_years() -> None:
    rows = [["Office", "Pune", "Goa"], ["Staff", "2015", "1998"], ["Board", "9", "8"]]

    result = only(page(printed(rows)))

    # They may be years, so they are kept but not read as numbers.
    assert kinds(result) == {"2015": "unparsed", "1998": "unparsed", "9": "number", "8": "number"}
    assert at(result, 2, 1).column_header == "Pune"


@pytest.mark.parametrize("second", [["", "Level 1", "Level 2"], ["", "2025", "2024"]])
def test_review_10_numbers_below_a_second_header(second: list[str]) -> None:
    table = printed(
        [["Particulars", "2026", "2025 "], ["Cash", "5", "6"], second, ["Bonds", "7", "8"]]
    )
    for title in second[1:]:
        table = changed(table, title, is_column_header=True) if "Level" in title else table
    if "Level 1" not in second:
        cells = [dataclasses.replace(c, is_column_header=c.row in (0, 2)) for c in table.cells]
        table = dataclasses.replace(table, cells=tuple(cells))

    result = only(page(table))

    assert set(kinds(result).values()) == {"number"}
    assert result.unchecked_numbers == 0


def test_review_11_a_note_column_starts_only_at_its_own_heading() -> None:
    table = printed(
        [HEADER, ["Cash", "500", "600"], ["Other", "Note", "FY 2025"], ["Tax", "2.1", "7"]]
    )
    table = changed(changed(table, "Note", is_column_header=True), "FY 2025", is_column_header=True)

    result = only(page(table))

    assert kinds(result) == {"500": "number", "600": "number", "2.1": "reference", "7": "number"}


def test_review_12_fees_with_a_footnote_mark_are_no_signature_block() -> None:
    rows = [["Name", "Role", "DIN", "Fees"], ["Asha Mango", "Director", "DIN: 00099999", "12.5*"]]

    result = only(page(printed(rows)))

    assert "signature_block" not in result.block.flags
    assert kinds(result) == {"12.5*": "unparsed"}


def test_review_13_an_amount_joined_to_the_row_label() -> None:
    as_printed = printed(ROWS)
    table = joined(as_printed, "Finance cost", "41")

    result = only(page(table, as_printed=as_printed))

    assert at(result, 2, 0).value_kind == "unparsed"
    assert at(result, 2, 0).raw_value == "Finance cost 41"
    assert "merged_values" in result.block.flags
    assert at(result, 2, 2).value == Decimal(42)
    assert result.unchecked_numbers == 1  # the label of the 42 is not certain


def test_review_13_a_number_that_belongs_to_the_label() -> None:
    result = only(page(printed([HEADER, ["Balance as at April 1, 2025", "5", "6"]])))

    assert at(result, 1, 1).row_label == "Balance as at April 1, 2025"
    assert result.block.flags == ()


def test_review_14_a_label_reaches_every_row_that_it_covers() -> None:
    table = printed([["", "", "2026"], ["Staff", "Men", "51"], ["", "Women", "52"]])

    result = only(page(changed(table, "Staff", row_span=2)))

    assert [value.row_label for value in result.values] == ["Staff Men", "Staff Women"]


def test_review_14_a_label_in_the_middle_of_its_rows() -> None:
    table = printed([["Particulars", "2026"], ["", "51"], ["Employees", "52"], ["", "53"]])

    result = only(page(changed(table, "Employees", row=1, row_span=3)))

    assert [value.row_label for value in result.values] == ["Employees"] * 3
    assert result.unchecked_numbers == 3  # nothing tells the three rows apart


def test_review_15_the_exceptions_of_a_unit_line_are_not_the_unit() -> None:
    header = "(₹ in lakhs, except number of shares) 2026"

    result = only(page(printed([["Item", header], ["Revenue", "500"]])))

    assert result.unit_multiplier == Decimal(100_000)
    assert overrides(result) == {"500": None}


@pytest.mark.parametrize(
    ("label", "override"),
    [
        ("Revenue by percentage of completion", "unknown"),
        ("Two percent of the average profit", "unknown"),
        ("Shares and % to equity", "unknown"),
        ("Fees as a % of revenue", "%"),
        ("Holding percentage", "%"),
        ("% held", "%"),
        ("Wage % (B/A)", "%"),
        ("7.5% bonds", None),
    ],
)
def test_review_15_a_percent_word_must_describe_the_value(label: str, override: str | None) -> None:
    result = with_unit(printed([["Particulars", "2026"], [label, "50"]]))

    assert at(result, 1, 1).unit_override == override


def test_review_16_list_marks_start_a_label() -> None:
    table = printed(
        [
            ["Particulars", "2026"],
            ["Non-current assets", ""],
            [f"{INDENT}a) Land", "5"],
            [f"{INDENT}b) Financial assets", ""],
            [f"{INDENT * 2}i) Loans", "3"],
            [f"{INDENT * 2}ii) Bonds", "1"],
        ]
    )

    result = only(page(table))

    assert [(value.row_label, value.row_path) for value in result.values] == [
        ("a) Land", ("Non-current assets",)),
        ("i) Loans", ("Non-current assets", "b) Financial assets")),
        ("ii) Bonds", ("Non-current assets", "b) Financial assets")),
    ]


def test_review_16_a_section_with_a_list_mark_after_a_value() -> None:
    rows = [
        ["Particulars", "2026"],
        ["Equity", "5"],
        ["b) Borrowings", ""],
        [f"{INDENT}Loans", "3"],
    ]

    assert at(only(page(printed(rows))), 3, 1).row_path == ("b) Borrowings",)


def test_review_17_the_first_section_title_marked_as_a_header() -> None:
    table = printed(
        [
            HEADER,
            ["Employees", "", ""],
            [f"{INDENT}Men", "50", "60"],
            ["Workers", "", ""],
            [f"{INDENT}Men ", "7", "8"],
        ]
    )
    table = changed(table, "Employees", is_column_header=True)
    table = changed(table, "Workers", is_column_header=True)

    result = only(page(table))

    assert at(result, 2, 1).row_path == ("Employees",)
    assert at(result, 4, 1).row_path == ("Workers",)
    assert at(result, 2, 1).column_header == "2026"


def test_review_18_a_section_ends_at_its_own_total() -> None:
    table = printed(
        [
            ["Particulars", "2026"],
            ["Expenses", ""],
            ["Staff cost", "5"],
            [f"{INDENT}of which bonus", "1"],
            ["Rent", "2"],
            ["Total expenses", "7"],
            ["Profit before tax", "8"],
        ]
    )

    result = only(page(table))

    assert [(value.row_label, value.row_path) for value in result.values] == [
        ("Staff cost", ("Expenses",)),
        ("of which bonus", ("Expenses",)),
        ("Rent", ("Expenses",)),
        ("Total expenses", ()),
        ("Profit before tax", ()),
    ]
    assert result.unchecked_numbers == 0


def test_review_18_a_section_without_a_visible_end_is_not_guessed() -> None:
    # As on infy-ar-fy2026 page 33: nothing shows which rows belong to the title.
    table = printed(
        [
            HEADER,
            ["Revenue", "9", "8"],
            ["Exceptional items", "", ""],
            ["Fines", "1", "2"],
            ["Profit", "7", "6"],
        ]
    )

    result = only(page(table))

    assert {value.row_path for value in result.values} == {()}
    assert result.unchecked_numbers == 4


def test_review_19_a_section_title_in_the_note_column() -> None:
    table = printed([["Particulars", "Note", "2026"], ["", "Workers", ""], ["Cash", "2.1", "5"]])

    result = only(page(centred(table, "Workers")))

    assert kinds(result) == {"2.1": "reference", "5": "number"}
    assert at(result, 2, 2).row_path == ("Workers",)


def test_review_20_item_numbers_with_a_point_are_part_of_the_label() -> None:
    result = only(page(printed([["#", "Particulars", "2026"], ["1.1", "Revenue", "500"]])))

    assert [(value.row_label, value.raw_value) for value in result.values] == [
        ("1.1 Revenue", "500")
    ]


@pytest.mark.parametrize(
    ("label", "override"),
    [
        ("Face value per share (₹)", "per share"),
        ("Nominal value per equity share", "per share"),
        ("Dividend (in ₹ per share)", "per share"),
        # The value of one share or of all of them
        ("Nominal value of equity shares", "unknown"),
        ("Face value (₹)", "unknown"),
        # An amount of money; the par value only describes the shares
        ("Equity shares ₹5 par value", None),
    ],
)
def test_review_21_the_value_of_a_share(label: str, override: str | None) -> None:
    result = with_unit(printed([["Particulars", "2026"], [label, "10"]]))

    assert at(result, 1, 1).unit_override == override


@pytest.mark.parametrize("mark", ["*", "(-)", "#"])
def test_review_22_a_cell_with_only_a_mark_is_kept(mark: str) -> None:
    result = only(page(printed([HEADER, ["Tax", mark, "5"]])))

    assert (at(result, 1, 1).value_kind, at(result, 1, 1).raw_value) == ("unparsed", mark)
    assert at(result, 1, 2).row_label == "Tax"


def test_review_23_the_scale_of_the_exceptions_is_not_the_scale() -> None:
    result = with_unit(
        printed([HEADER, ["Revenue", "5", "6"]]), "(In ₹, except shares in millions)"
    )

    assert result.unit_raw == "(In ₹, except shares in millions)"
    assert result.unit_multiplier is None


# Labels, headings and section titles that do not match the page


def test_a_label_or_heading_that_lost_a_word_confirms_nothing() -> None:
    as_printed = printed([["Particulars", "Fair value", "Cost"], ["Loans (%)", "5", "6"]])

    heading_lost = changed(as_printed, "Fair value", text="value")
    label_lost = changed(as_printed, "Loans (%)", text="Loans")
    label_gained = changed(as_printed, "Loans (%)", text="Loans (%) in shares")

    assert only(page(heading_lost, as_printed=as_printed)).unchecked_numbers == 1
    assert only(page(label_lost, as_printed=as_printed)).unchecked_numbers == 2
    assert only(page(label_gained, as_printed=as_printed)).unchecked_numbers == 2


def test_a_section_title_in_the_wrong_row_is_not_used() -> None:
    rows = [HEADER, ["Cash", "5", "6"], ["Loans", "", ""], [f"{INDENT}Banks", "7", "8"]]
    as_printed = printed(rows)
    # docling put the title below the row that it stands over.
    table = changed(as_printed, "Loans", row=3)
    for name in ("Banks", "7", "8"):
        table = changed(table, name, row=2)

    result = only(page(table, as_printed=as_printed))

    assert at(only(page(as_printed)), 3, 1).row_path == ("Loans",)
    assert at(result, 2, 1).row_path == ()
    assert result.unchecked_numbers == 2


def test_two_titles_over_the_same_rows() -> None:
    table = printed(
        [
            HEADER,
            ["Mangoes", "", ""],
            ["Sold in 2026", "", ""],
            [f"{INDENT}Pune", "5", "6"],
            ["Given away", "", ""],
            [f"{INDENT}Goa", "7", "8"],
        ]
    )

    result = only(page(table))

    assert at(result, 3, 1).row_path == ("Mangoes", "Sold in 2026")
    # "Mangoes" may be over both or only over the first.
    assert at(result, 5, 1).row_path == ("Given away",)
    assert result.unchecked_numbers == 2


def test_text_in_a_column_of_values_is_no_section() -> None:
    rows = [HEADER, ["Cash", "5", "6"], ["Auditor", "Mango & Co", ""], ["Fees", "7", "8"]]

    result = only(page(printed(rows)))

    assert at(result, 3, 1).row_path == ()
    assert result.unchecked_numbers == 0


def test_a_unit_cut_over_two_headings() -> None:
    rows = [["Particulars", "2026", "2025"], ["Revenue", "5", "6"]]

    def cut(first: str, second: str) -> TableBlock:
        table = printed([["", first, second], *rows], headers=2)
        return changed(table, first, text=f"{first} ") if first == second else table

    # docling put "(In ₹" over one column and "crore)" over the next.
    assert overrides(with_unit(cut("(In ₹", "crore)"))) == {"5": None, "6": None}
    assert overrides(with_unit(cut("(In US$", "crore)"))) == {"5": "unknown", "6": None}
    # One heading over the other
    stacked = printed(
        [["", "(In US$", ""], ["Item", "million)", "2025"], ["Revenue", "5", "6"]], headers=2
    )
    assert overrides(with_unit(stacked)) == {"5": "(In US$ million)", "6": None}


def test_a_label_with_two_currencies_has_no_clear_unit() -> None:
    rows = [["Particulars", "Mango", "ADS"], ["Exercise price (₹) / ($ ADS)", "5", "6"]]

    assert set(overrides(with_unit(printed(rows))).values()) == {"unknown"}


def test_words_after_the_unit_of_a_heading_still_count() -> None:
    header = ["Particulars", "2026", "(In ₹ crore) % change"]

    result = with_unit(printed([header, ["Revenue", "500", "9.6"]]))

    assert overrides(result) == {"500": None, "9.6": "%"}


def test_section_titles_in_another_order_than_printed_are_not_used() -> None:
    as_printed = printed(
        [
            HEADER,
            ["Loans", "", ""],
            [f"{INDENT}Banks", "5", "6"],
            ["Bonds", "", ""],
            [f"{INDENT}Funds", "7", "8"],
        ]
    )
    table = changed(changed(as_printed, "Loans", row=3), "Bonds", row=1)

    result = only(page(table, as_printed=as_printed))

    assert only(page(as_printed)).unchecked_numbers == 0
    assert {value.row_path for value in result.values} == {()}
    assert result.unchecked_numbers == 4


def test_after_a_title_in_the_wrong_place_no_section_is_certain() -> None:
    as_printed = printed(
        [
            HEADER,
            ["Assets", "", ""],
            [f"{INDENT}Loans", "", ""],
            [f"{INDENT * 2}Banks", "5", "6"],
            [f"{INDENT}Cash", "7", "8"],
        ]
    )
    table = changed(changed(as_printed, "Assets", row=2), "Loans", row=1)

    assert at(only(page(as_printed)), 4, 1).row_path == ("Assets",)
    assert only(page(table, as_printed=as_printed)).unchecked_numbers == 4


def test_a_word_of_the_next_heading_does_not_confirm_a_heading() -> None:
    as_printed = printed([["Particulars", "Growth", "%"], ["Mango", "5", "6"]])
    growth = next(cell for cell in as_printed.cells if cell.text == "Growth")
    assert growth.bbox
    # The next heading starts just behind this one.
    box = BBox(growth.bbox.r + 1, growth.bbox.t, growth.bbox.r + 4, growth.bbox.b)
    as_printed = changed(as_printed, "%", bbox=box)

    result = only(page(changed(as_printed, "Growth", text="Growth %"), as_printed=as_printed))

    assert result.unchecked_numbers == 2


# One test for each part of the rules above that no other test needs


def test_a_line_without_a_label_marked_as_a_header_has_values() -> None:
    rows = [["Office", "Men", "Women"], ["", "9", "1,234"], ["Staff", "400", "300"]]

    result = only(page(printed(rows, headers=2)))

    assert kinds(result)["9"] == "unparsed"
    assert at(result, 2, 1).column_header == "Men"

    joined_only = only(page(printed([["", "₹1,218 crore 47.8%"], ["Pune", "Goa"]])))
    assert kinds(joined_only) == {"₹1,218 crore 47.8%": "unparsed"}


def test_a_second_header_is_no_part_of_the_next_label() -> None:
    rows = [HEADER, ["Cash", "5", "6"], ["Item", "FY 2024", "FY 2023"], ["land", "7", "8"]]
    cells = [dataclasses.replace(c, is_column_header=c.row in (0, 2)) for c in printed(rows).cells]

    result = only(page(dataclasses.replace(printed(rows), cells=tuple(cells))))

    assert at(result, 3, 1).row_label == "land"
    assert at(result, 3, 1).column_header == "FY 2024"


def test_a_row_moved_below_a_second_header() -> None:
    as_printed = printed([HEADER, ["Cash", "5", "6"], ["", "Pune", "Goa"], ["Bonds", "7", "8"]])
    for name in ("Pune", "Goa"):
        as_printed = changed(as_printed, name, is_column_header=True)
    table = as_printed
    for name, row in (("Cash", 2), ("5", 2), ("6", 2), ("Pune", 1), ("Goa", 1)):
        table = changed(table, name, row=row)

    assert only(page(as_printed)).unchecked_numbers == 0
    assert only(page(table, as_printed=as_printed)).unchecked_numbers == 2


def test_the_years_of_a_second_header_are_checked() -> None:
    rows = [HEADER, ["Cash", "5", "6"], ["", "2024", "2023"], ["Bonds", "7", "8"]]
    cells = [dataclasses.replace(c, is_column_header=c.row in (0, 2)) for c in printed(rows).cells]
    as_printed = dataclasses.replace(printed(rows), cells=tuple(cells))
    table = changed(as_printed, "2024", text="2022")

    assert kinds(only(page(table, as_printed=as_printed)))["7"] == "unparsed"
    assert kinds(only(page(table, as_printed=as_printed)))["5"] == "number"


def test_a_wide_heading_does_not_take_the_words_of_the_next() -> None:
    table = printed(ROWS)
    first, second = (cell.bbox for cell in table.cells if cell.text in ("2026", "2025"))
    assert first
    assert second
    wide = changed(table, "2026", bbox=dataclasses.replace(first, r=second.r))

    assert only(page(wide, as_printed=table)).unchecked_numbers == 0


def test_every_label_of_the_row_must_be_on_the_line_of_the_number() -> None:
    as_printed = printed(
        [["Party", "Kind", "Amount"], ["Mango", "Loan", "500"], ["", "Deposit", "400"]]
    )

    result = only(page(changed(as_printed, "Mango", row=2), as_printed=as_printed))

    assert only(page(as_printed)).unchecked_numbers == 0
    assert result.unchecked_numbers == 2  # one lost its party, the other has a wrong one


def test_a_footnote_mark_just_outside_its_label() -> None:
    table = printed([HEADER, ["Cash (5)", "5", "6"]])
    label = next(cell for cell in table.cells if cell.text == "Cash (5)")
    assert label.bbox
    narrow = changed(table, "Cash (5)", bbox=dataclasses.replace(label.bbox, r=label.bbox.r - 8))

    assert only(page(narrow, as_printed=table)).unchecked_numbers == 0


def test_a_header_with_only_a_title_keeps_it() -> None:
    table = printed([["Company details", ""], ["Capital", "2,024"]])

    result = only(page(changed(table, "Company details", col_span=2)))

    assert at(result, 1, 1).column_header == "Company details"


@pytest.mark.parametrize("line", [CRORE, "As at March 31, 2026"])
def test_a_unit_or_date_below_the_headings_is_no_section(line: str) -> None:
    rows = [["Particulars", "Mango", "Papaya"], [line, "", ""], ["Cash", "5", "6"]]

    assert only(page(printed(rows, headers=2))).unchecked_numbers == 0


def test_only_the_column_where_the_note_heading_starts_has_references() -> None:
    table = printed([["Particulars", "Note", ""], ["Cash", "2.1", "500"]])

    result = only(page(changed(table, "Note", col_span=2)))

    assert kinds(result) == {"2.1": "reference", "500": "number"}


def test_titles_that_start_in_the_note_column() -> None:
    rows = [["Particulars", "Note", "2026"], ["", "Workers", ""], ["Cash", "2.1", "5"]]
    assert "Workers" not in kinds(only(page(printed(rows))))

    rows[1][0] = "A."
    table = printed(rows)
    assert "Workers" not in kinds(only(page(changed(table, "Workers", col_span=2))))


def test_a_number_on_the_second_line_of_a_label() -> None:
    table = printed([HEADER, ["Cash", "5", "6"], ["Tax", "40", "30"]])
    label = next(cell for cell in table.cells if cell.text == "Tax")
    assert label.bbox
    box = dataclasses.replace(label.bbox, r=240, b=label.bbox.b + 9)
    second_line = Word("7", BBox(236, label.bbox.b + 1, 240, label.bbox.b + 9))
    parsed = page(changed(table, "Tax", text="Tax 7", bbox=box), as_printed=table)

    result = only(dataclasses.replace(parsed, words=(*parsed.words, second_line)))

    # The place under the heading is taken, so the 7 is a word of the label.
    assert at(result, 2, 1).row_label == "Tax 7"
    assert "merged_values" not in result.block.flags


def test_a_long_label_that_ends_with_a_number() -> None:
    label = "Loans given by the company to all its mangoes 2026"

    result = only(page(printed([HEADER, ["Cash", "5", "6"], [label, "", "8"]])))

    assert at(result, 2, 2).row_label == label
    assert "merged_values" not in result.block.flags


def test_a_heading_that_reaches_into_the_first_row_is_no_label() -> None:
    table = changed(printed([HEADER, ["Cash", "5", "6"]]), "Particulars", row_span=2)

    assert at(only(page(table)), 1, 1).row_label == "Cash"


def test_a_date_cut_over_two_cells_is_a_heading() -> None:
    rows = [["Particulars", "As at March", "31,"], ["", "2026", "2025"], ["Cash", "5", "6"]]

    # docling marked only the second line of the header.
    cells = [dataclasses.replace(c, is_column_header=c.row == 1) for c in printed(rows).cells]
    result = only(page(dataclasses.replace(printed(rows), cells=tuple(cells))))

    assert kinds(result) == {"5": "number", "6": "number"}
    assert at(result, 2, 2).column_header == "31, 2025"


def test_only_its_own_total_ends_a_section() -> None:
    rows = [
        ["Particulars", "2026"],
        ["Assets", ""],
        ["Cash", "5"],
        ["Total current assets", "5"],
        ["Land", "7"],
        ["Total assets", "12"],
    ]
    result = only(page(printed(rows)))
    assert at(result, 4, 1).row_path == ("Assets",)
    assert result.unchecked_numbers == 0

    # A row with the name of the title is not its total.
    rows = [["Particulars", "2026"], ["Loans", ""], ["Banks", "5"], ["Loans ", "7"]]
    assert only(page(printed(rows))).unchecked_numbers == 2


def test_where_a_doubtful_section_ends() -> None:
    rows = [HEADER, ["Fines", "", ""], ["Mango", "1", "2"], ["Loans", "", ""]]
    next_title = only(page(printed([*rows, [f"{INDENT}Banks", "5", "6"]])))
    assert at(next_title, 4, 1).row_path == ("Loans",)
    assert next_title.unchecked_numbers == 2

    rows = [HEADER, [f"{INDENT}Loans", "", ""], [f"{INDENT}Banks", "5", "6"], ["Cash", "7", "8"]]
    assert only(page(printed(rows))).unchecked_numbers == 2

    rows = [HEADER, ["Assets", "", ""], ["Loans", "", ""], ["Banks", "5", "6"]]
    rows += [["Total loans", "5", "6"], ["Cash", "7", "8"]]
    two_titles = only(page(printed(rows)))
    assert at(two_titles, 3, 1).row_path == ("Assets", "Loans")
    assert two_titles.unchecked_numbers == 4  # they may be assets or not


def test_a_section_title_that_lost_a_word_is_not_used() -> None:
    as_printed = printed([HEADER, ["Margin (%)", "", ""], [f"{INDENT}Pune", "5", "6"]])

    result = only(page(changed(as_printed, "Margin (%)", text="Margin"), as_printed=as_printed))

    assert at(result, 2, 1).row_path == ()
    assert result.unchecked_numbers == 2


def test_swapped_titles_leave_the_row_after_them_unchecked() -> None:
    as_printed = printed(
        [
            HEADER,
            ["Equity and loans", "", ""],
            ["Equity", "", ""],
            [f"{INDENT}Shares", "5", "6"],
            ["Total equity", "5", "6"],
            ["Total equity and loans", "9", "9"],
        ]
    )
    table = changed(changed(as_printed, "Equity", row=1), "Equity and loans", row=2)

    assert at(only(page(as_printed)), 4, 1).row_path == ("Equity and loans",)
    assert only(page(table, as_printed=as_printed)).unchecked_numbers == 6


def test_dates_and_numbers_of_directors_are_no_amounts() -> None:
    rows = [["Asha Mango", "DIN: 00099999"], ["Director", "00099998"], ["Pune", "23.04.2026"]]

    assert "signature_block" in only(page(printed(rows, headers=0))).block.flags


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        # What "Basic" means is clear even if the end of the section is not.
        ([HEADER[:2], ["Earnings per share", ""], ["Basic (₹)", "7"]], "per share"),
        # A column of percentages stays one.
        ([["Item", "% change"], ["Earnings per share", ""], ["Mango", "7"]], "%"),
        ([HEADER[:2], ["Loans in rupees", "7"]], None),
        ([HEADER[:2], ["Loans (In ₹ crore) and bonds (In ₹ lakhs)", "7"]], "unknown"),
    ],
)
def test_the_unit_of_a_row(rows: list[list[str]], expected: str | None) -> None:
    assert overrides(with_unit(printed(rows))) == {"7": expected}


def test_the_nearest_heading_names_the_unit() -> None:
    rows = [["", "Number and % of women", ""], ["Office", "Number", "%"], ["Pune", "4", "7"]]
    table = changed(printed(rows, headers=2), "Number and % of women", col_span=2)

    assert overrides(only(page(table))) == {"4": "unknown", "7": "%"}


def test_a_unit_line_without_a_comma() -> None:
    result = with_unit(printed(ROWS), "(In ₹ crore except per share data)")

    assert result.unit_multiplier == Decimal(10_000_000)


def test_a_row_per_share_in_a_column_of_money() -> None:
    rows = [["Item", "2026", "(In US$ million)"], ["Dividend per share", "5", "7"]]

    assert overrides(with_unit(printed(rows))) == {"5": "per share", "7": "per share"}
