"""A number is checked only if the page proves every part of it.

Every case here once gave a wrong number that was stored as checked, or a value that was lost.
The companies, laws and figures are made up. A test names the finding that it comes from.
"""

import dataclasses
import random
import time
from decimal import Decimal
from typing import Any

import pytest
from tableutil import (
    CHAR_PT,
    COL_PT,
    CRORE,
    HEADER,
    INDENT,
    LEFT,
    ROW_PT,
    TOP,
    at,
    centred,
    changed,
    checked,
    heading,
    joined,
    kinds,
    only,
    overrides,
    page,
    printed,
    reasons,
    text,
    with_unit,
    without,
    words_of,
)

from filinglens.printed import segments
from filinglens.tables import InterpretedTable, interpret_tables
from filinglens.types import BBox, ParsedPage, TableBlock, TableCell, TextBlock, Word

PAGE_WIDE = text("(All amounts in \u20b9 lakhs, unless otherwise stated)", 60)
EXPENSES = printed(
    [HEADER, ["Expenses", "", ""], [INDENT + "Salaries", "51", "62"], ["Total", "73", "84"]]
)


def moved(table: TableBlock, text: str, by: float) -> TableBlock:
    """The cell stands further to the right."""
    (box,) = [cell.bbox for cell in table.cells if cell.text == text]
    assert box
    return changed(table, text, bbox=dataclasses.replace(box, l=box.l + by, r=box.r + by))


def over_columns(table: TableBlock, text: str, count: int) -> TableBlock:
    """The heading is printed over so many columns, from its own on."""
    (cell,) = [cell for cell in table.cells if cell.text == text]
    assert cell.bbox
    left = LEFT + COL_PT * cell.col + 60
    box = dataclasses.replace(cell.bbox, l=left, r=left + COL_PT * (count - 1) + 30)
    return changed(table, text, col_span=count, bbox=box)


def with_words(table: TableBlock, *words: Word) -> InterpretedTable:
    """The table with a unit, on a page that also prints these words."""
    parsed = page(text(CRORE, 180), table)
    return only(dataclasses.replace(parsed, words=(*parsed.words, *words)))


def word(content: str, left: float, row: int) -> Word:
    top = TOP + ROW_PT * row
    return Word(content, BBox(left, top, left + CHAR_PT * len(content), top + 8))


# Every part needs its own proof


def test_a_number_is_checked_when_the_page_proves_every_part_of_it() -> None:
    result = with_unit(EXPENSES)

    assert set(reasons(result).values()) == {()}
    assert result.block.flags == ()


@pytest.mark.parametrize(
    ("table", "number", "missing"),
    [
        (changed(EXPENSES, "Salaries", text="Salaries paid"), "51", ("row",)),
        (changed(EXPENSES, "2026", text="2026 restated"), "51", ("column",)),
        (without(EXPENSES, "Expenses"), "51", ("column", "section")),  # or a lost heading
        (changed(EXPENSES, "51", text="5"), "5", ("sign",)),
        (changed(EXPENSES, "Total", text="Salaries paid"), "73", ("row",)),
    ],
)
def test_each_part_without_proof_is_a_reason(
    table: TableBlock, number: str, missing: tuple[str, ...]
) -> None:
    result = with_unit(table, as_printed=EXPENSES)

    assert reasons(result)[number] == missing
    assert result.block.flags == ("unchecked_numbers",)


def test_a_number_without_a_unit_is_unchecked() -> None:
    # R10: "Revenue 51" is no fact if nobody knows whether it is crores.
    result = only(page(EXPENSES))

    assert set(reasons(result).values()) == {("unit",)}
    assert result.unchecked_numbers == 4


def test_a_dash_needs_no_unit() -> None:
    result = only(page(printed([HEADER, ["Loans", "-", "NA"]])))

    assert reasons(result) == {"-": (), "NA": ()}


def test_a_dash_on_the_line_of_another_row_stays_a_dash_with_a_reason() -> None:
    # R8
    table = printed([HEADER, ["Loans", "-", "5"], ["Bonds", "7", "8"]])

    result = with_unit(changed(table, "-", row=2, col=1, text="-"), as_printed=table)

    dash = next(value for value in result.values if value.raw_value.startswith("-"))
    assert dash.value_kind in ("dash", "unparsed")


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (["Deposits", "7", "8"], {("duplicate",)}),
        (["Deposits", "5", "6"], {()}),  # the same numbers: nobody can take the wrong one
        (["Deposits", "5.00", "6.0"], {()}),
    ],
)
def test_different_numbers_with_one_description(
    second: list[str], expected: set[tuple[str, ...]]
) -> None:
    # R5: the report itself may print a label twice.
    result = with_unit(printed([HEADER, ["Deposits", "5", "6"], second]))

    assert {value.unchecked_reasons for value in result.values} == expected


def test_a_zero_is_the_same_number_in_any_spelling() -> None:
    result = with_unit(printed([HEADER, ["Deposits", "0", "6"], ["Deposits", "0.00", "6"]]))

    assert {value.unchecked_reasons for value in result.values} == {()}


# The unit


@pytest.mark.parametrize(
    ("label", "unit"),
    [
        ("Number of employees", "number"),
        ("Current ratio (times)", "ratio"),
        ("Trade receivable days", "days"),
        ("Sales volume (MT)", "MT"),
        ("Average price (\u20b9 per tonne)", "\u20b9 per tonne"),
        ("Net margin (bps)", "bps"),
        ("Earning per share", "per share"),
        ("Revenue (\u20b9 in '000)", "(\u20b9 in '000)"),
        ("Revenue (US$ mn.)", "(US$ mn.)"),
        ("Permanent employees", "unknown"),
        ("Coal burnt (in sacks)", "unknown"),
        ("Water per rupee of turnover", "unknown"),
        ("Profit for basic earnings per share (\u20b9 crore)", None),
        ("Buyback of shares (price per share \u20b91,800)", "unknown"),
    ],
)
def test_a_label_that_names_its_own_unit(label: str, unit: str | None) -> None:
    # U1: all of these were stored in crores, or per share.
    result = with_unit(printed([["Particulars", "", "", "2026"], [label, "", "", "105"]]))

    assert overrides(result) == {"105": unit}
    assert reasons(result) == {"105": ("unit",) if unit == "unknown" else ()}


@pytest.mark.parametrize(
    ("over", "first", "unit"),
    [
        (heading("Revenue by area (US$ in million)", 170), "Area", "(US$ in million)"),  # U2
        (text("(\u20b9 in '000)", 180), "Area", "(\u20b9 in '000)"),  # U3
        (text("Areas", 180), "Area (\u20b9 in crore)", "(\u20b9 in crore)"),  # U4
    ],
)
def test_the_unit_of_the_table_wins_over_the_unit_of_the_page(
    over: TextBlock, first: str, unit: str
) -> None:
    result = only(page(PAGE_WIDE, over, printed([[first, "", "2026"], ["North", "", "5,120"]])))

    assert (result.unit_raw, reasons(result)) == (unit, {"5,120": ()})


def test_the_unit_of_the_page_is_not_used_below_another_table() -> None:
    # U13: the line may speak for the first table only.
    first, second = printed(EXPENSES_ROWS, top=100), printed(EXPENSES_ROWS, top=300)

    upper, lower = interpret_tables(page(PAGE_WIDE, first, second))

    assert upper.unit_multiplier == Decimal(100_000)
    assert (lower.unit_raw, lower.unchecked_numbers) == (None, 4)


EXPENSES_ROWS = [HEADER, ["Salaries", "51", "62"], ["Rent", "73", "84"]]


@pytest.mark.parametrize("line", [CRORE, "Sales by area"])
def test_a_unit_printed_over_one_column_is_not_the_unit_of_the_others(line: str) -> None:
    # U5
    rows = [["", "", "", "US$ million"], [*HEADER, "2026"], ["Revenue", "178", "162", "19"]]

    result = with_unit(printed(rows, headers=2), line)

    assert overrides(result) == {"178": None, "162": None, "19": "US$ million"}
    missing = () if line == CRORE else ("unit",)
    assert reasons(result) == {"178": missing, "162": missing, "19": ()}


@pytest.mark.parametrize(
    ("line", "rows"),
    [
        (
            "(\u20b9 in crore, US$ in million)",
            [["Area", "\u20b9", "US$"], ["North", "178", "19"]],
        ),  # U6
        (CRORE, [["Loan", "", "Amount"], ["Term loan", "", "$120"]]),  # U7
        (CRORE, [["Loan", "", "Amount"], ["Term loan", "", "\u20ac 20"]]),
        (CRORE, [["Loan", "", "Amount"], ["Term loan", "", "US$450"]]),
        ("(\u20b9 in", [["Area", "", "2026"], ["North", "", "178"]]),  # U15
    ],
)
def test_two_units_or_half_a_unit_are_no_unit(line: str, rows: list[list[str]]) -> None:
    result = with_unit(printed(rows), line)

    assert {value.unchecked_reasons for value in result.values} == {("unit",)}


def test_a_unit_cut_over_two_heading_rows() -> None:
    # U8
    rows = [["Particulars", "Dividend", "Number of"], ["", "per share", "shares"]]

    result = with_unit(printed([*rows, ["Interim", "23.00", "4,15,32,634"]], headers=2))

    assert overrides(result) == {"23.00": "per share", "4,15,32,634": "number"}


def test_a_profit_in_the_section_earnings_per_share() -> None:
    # U9
    rows = [HEADER, ["Earnings per share", "", ""], [INDENT + "Profit for the year", "29", "26"]]

    result = with_unit(printed([*rows, [INDENT + "Basic", "71.58", "64.50"]]))

    assert overrides(result) == {
        "29": "unknown",
        "26": "unknown",
        "71.58": "per share",
        "64.50": "per share",
    }


def test_a_heading_with_percent_over_a_column_of_people() -> None:
    # U10 and R1
    rows = [["Workers", "% of people covered by", ""], ["", "Number (B)", "% (B / A)"]]
    table = changed(printed([*rows, ["Male", "1,989", "100"]], headers=2), rows[0][1], col_span=2)

    result = with_unit(table, "(In %)")

    assert at(result, 2, 1).unit_override == "unknown"
    assert "unit" in at(result, 2, 1).unchecked_reasons


def test_a_lost_heading_with_another_unit() -> None:
    # U11
    rows = [["Particulars", "2026", "2026"], ["", "", "(US$ million)"], ["Revenue", "178", "19"]]
    as_printed = printed(rows, headers=2)

    result = with_unit(without(as_printed, "(US$ million)"), as_printed=as_printed)

    assert all("column" in value.unchecked_reasons for value in result.values)


def test_a_row_of_money_in_a_table_of_percentages() -> None:
    # U12
    rows = [
        ["Particulars", "", "2026"],
        ["Margin", "", "20.3"],
        ["Revenue (\u20b9 crore)", "", "178"],
    ]

    assert overrides(with_unit(printed(rows), "(In %)")) == {"20.3": None, "178": "(\u20b9 crore)"}


@pytest.mark.parametrize("right", [LEFT + CHAR_PT * 6, LEFT + CHAR_PT * 10])
def test_a_label_that_lost_its_percent_sign(right: float) -> None:
    # U14: docling's box may be as long as the printed label, or as short as its own text.
    as_printed = printed([HEADER, ["Growth (%)", "5", "7"]])
    box = BBox(LEFT, TOP + ROW_PT, right, TOP + ROW_PT + 8)

    result = with_unit(
        changed(as_printed, "Growth (%)", text="Growth", bbox=box), as_printed=as_printed
    )

    assert result.unchecked_numbers == 2


# The row


def test_two_tables_side_by_side() -> None:
    # P1: "Share capital 900" is really "Fixed assets 900".
    rows = [["Funds", "2026", "Assets", "2026"], ["Share capital", "500", "Fixed assets", "900"]]

    assert "row" in at(with_unit(printed(rows)), 1, 3).unchecked_reasons


LAWS = [
    ["Law", "Court", "Amount"],
    ["Mango Act", "Officer", "1,308"],
    ["", "Commissioner", "423"],
    ["", "High", "91"],
    ["Papaya Act", "Supreme", "68"],
    ["", "Tribunal", "15"],
]


@pytest.mark.parametrize(
    ("mango", "papaya"),
    [
        ({"row_span": 3}, {"row_span": 2}),  # right, but nothing shows it
        ({"row_span": 2}, {"row": 3, "row_span": 3}),  # P4a: one row too early
        ({"row_span": 4}, {"row_span": 2}),  # P4b: one row too long
        ({"row_span": 2}, {"row_span": 2}),  # P4c: one row too short
        ({}, {}),
    ],
)
def test_a_label_over_several_rows(mango: dict[str, int], papaya: dict[str, int]) -> None:
    as_printed = printed(LAWS)
    table = changed(changed(as_printed, "Mango Act", **mango), "Papaya Act", **papaya)

    result = with_unit(table, as_printed=as_printed)

    # Only a law that stands in one row is printed beside its number.
    alone = {"1,308", "68"} if not mango else set()
    assert {raw for raw, missing in reasons(result).items() if not missing} == alone


def test_numbers_on_one_line_that_are_stored_in_two_rows() -> None:
    # D2: the 7 stands on the line of Loans. Which of the two rows is wrong is not known.
    table = printed([HEADER, ["Loans", "5", "7"], ["Bonds", "6", ""]])

    result = with_unit(changed(table, "7", row=2), as_printed=table)

    assert "row" in at(result, 1, 1).unchecked_reasons
    assert kinds(result)["7"] == "unparsed"


def test_a_label_with_a_lost_word_beside_it() -> None:
    # R6 and R7: the word may belong to the label or name another row.
    result = with_words(printed([HEADER, ["Loans", "5", "7"]]), word("given", 72, 1))

    assert reasons(result) == {"5": ("row", "sign"), "7": ("row",)}


def test_a_label_that_goes_on_below_its_numbers() -> None:
    table = printed([HEADER, ["Loans given to the", "5", "7"], ["other companies", "", ""]])

    result = with_unit(table)

    assert all("row" in value.unchecked_reasons for value in result.values)


# The column


@pytest.mark.parametrize(
    "second",
    [
        ["Balance sheet", "FY 2024", "FY 2023"],
        ["Fair value", "Level 1", "Level 2"],
    ],
)
def test_a_second_header_that_docling_did_not_mark(second: list[str]) -> None:
    # P2: the rows below it keep the first headings.
    rows = [["Particulars", "FY 2026", "FY 2025"], ["Revenue", "1,234", "1,111"], second]

    result = with_unit(printed([*rows, ["Loans", "500", "400"]]))

    assert reasons(result)["1,234"] == ()
    for value in result.values[2:]:
        assert value.value_kind == "unparsed" or "column" in value.unchecked_reasons


def test_a_second_header_with_another_unit() -> None:
    # R4: both rows were "Revenue, FY 2026", and nothing said which one is in dollars.
    first, second = ("In \u20b9 crore", "FY 2026", ""), ("In US$ million", "FY 2026", "")
    rows = [[*first], ["Revenue", "1,234", ""], [*second], ["Revenue", "150", ""]]

    result = with_unit(printed(rows))

    assert result.unchecked_numbers == 2


def test_a_second_line_of_the_header_that_docling_did_not_mark() -> None:
    # P3
    table = printed([HEADER, ["", "(Audited)", "(Restated)"], ["Revenue", "500", "400"]])

    assert reasons(with_unit(table)) == {"500": ("column",), "400": ("column",)}


GROUPED = printed(
    [
        ["", "Standalone", "", "Consolidated", ""],
        ["Particulars", "2026", "2025", "2026", "2025"],
        ["Revenue", "500", "41", "400", "42"],
    ],
    headers=2,
)


def test_two_group_headings_joined_to_one() -> None:
    # P5: every column says "Standalone Consolidated".
    table = joined(GROUPED, "Standalone", "Consolidated")
    table = changed(table, "Standalone Consolidated", col_span=4)

    result = with_unit(table, as_printed=GROUPED)

    assert all("column" in value.unchecked_reasons for value in result.values)


def test_a_group_heading_over_its_first_column_only() -> None:
    # P6: "Revenue 2025" does not say which of the two it is.
    result = reasons(with_unit(GROUPED))

    assert "column" in result["41"]
    assert "column" in result["42"]


def test_a_year_that_is_missing_beside_a_share_of_revenue() -> None:
    # R5
    rows = [["Particulars", "2026", "Share", "2025", "Share"], ["Cost", "68", "6.1", "59", "5.2"]]

    result = reasons(with_unit(printed(rows)))

    assert result["68"] == ()
    assert "duplicate" in result["6.1"]
    assert "duplicate" in result["5.2"]


@pytest.mark.parametrize(
    ("kept", "lost"), [("Furniture and", "fixtures"), ("As at March 2026", "31,")]
)
def test_a_heading_that_lost_a_word(kept: str, lost: str) -> None:
    # R7
    rows = [["Particulars", "", "", "2025"], ["Cost", "", "5", "7"]]
    rows[0][2] = kept
    table = printed(rows)
    box = next(cell.bbox for cell in table.cells if cell.text == kept)
    assert box

    result = with_words(table, word(lost, box.r + CHAR_PT, 0))

    assert "column" in reasons(result)["5"]


def test_a_lost_heading_concerns_the_columns_without_a_heading_on_its_line() -> None:
    result = reasons(with_unit(without(GROUPED, "Consolidated"), as_printed=GROUPED))

    assert "column" in result["400"]
    assert "column" in result["42"]
    assert result["500"] == ()


def test_a_word_lost_from_a_date_over_two_columns() -> None:
    # R7: "As at March 31," stands over both years. docling kept it for the first year only.
    rows = [["Particulars", "As at March", ""], ["", "2026", "2025"], ["Loans", "5", "7"]]
    as_printed = printed(rows, headers=2)
    table = joined(as_printed, "As at March", "2026")
    table = dataclasses.replace(
        table,
        cells=tuple(dataclasses.replace(c, row=max(c.row - 1, 0)) for c in table.cells),
    )
    parsed = page(text(CRORE, 180), table, as_printed=as_printed)

    result = only(dataclasses.replace(parsed, words=(*parsed.words, word("31,", 244, 0))))

    assert at(result, 1, 2).column_header == "2025"
    assert "column" in at(result, 1, 2).unchecked_reasons


# The section


def test_a_section_title_marked_as_a_header() -> None:
    # P7: "Officers" stays in the heading of the Workers rows.
    rows = [["No.", "People", "Paid"], ["", "", "Officers"], ["", "Permanent", "32"]]
    table = printed([*rows, ["", "Workers", ""], ["", "Seasonal", "70"]])
    table = changed(
        changed(table, "Officers", is_column_header=True), "Workers", is_column_header=True
    )

    assert with_unit(table).unchecked_numbers == 2


SOURCES = [
    HEADER,
    ["From the sun", "", ""],
    ["Power (A)", "5", "6"],
    ["From coal", "", ""],
    ["Power (B)", "1", "2"],
    ["Total of coal", "1", "2"],
    ["Total power (A + B)", "11", "12"],
    ["Power per person", "13", "14"],
]


@pytest.mark.parametrize("in_the_middle", [False, True])
def test_rows_for_the_whole_table_below_the_last_section(in_the_middle: bool) -> None:
    # R2 and M2: the total of both sources was stored under "From coal".
    table = printed(SOURCES)
    if in_the_middle:
        table = centred(centred(table, "From the sun"), "From coal")

    result = with_unit(table)

    after = [value for value in result.values if value.row_index >= 6]
    assert {value.row_path for value in after} == {()}
    assert all("section" in value.unchecked_reasons for value in after)


def test_the_printed_edge_of_a_label_shows_its_section() -> None:
    # R3: docling's box starts further right than the printed label, as if it were indented.
    rows = [HEADER, ["Mango Ltd", "5", "6"], ["10 shares of Mango Ltd", "", ""]]
    as_printed = printed([*rows, ["Papaya Ltd", "7", "8"]])

    result = with_unit(moved(as_printed, "Papaya Ltd", 12), as_printed=as_printed)

    assert at(result, 3, 1).row_path == ()
    assert "section" in at(result, 3, 1).unchecked_reasons


def test_a_lost_section_title() -> None:
    # M1
    result = with_unit(without(EXPENSES, "Expenses"), as_printed=EXPENSES)

    assert all("section" in value.unchecked_reasons for value in result.values)


# The characters


@pytest.mark.parametrize("mark", ["-", "-\u20b9", "(\u20b9", "\u2212"])
def test_a_sign_at_the_left_edge_of_the_column_that_docling_lost(mark: str) -> None:
    # V1, V3 and V4
    result = with_words(printed([HEADER, ["Net gain", "1,234", "77"]]), word(mark, 152, 1))

    assert "sign" in reasons(result)["1,234"]


def test_a_sign_at_the_left_edge_that_docling_put_into_the_label() -> None:
    # V2
    as_printed = printed([HEADER, ["Net gain", "1,234", "77"]])
    box = BBox(LEFT, TOP + ROW_PT, 156, TOP + ROW_PT + 8)
    table = changed(as_printed, "Net gain", text="Net gain -", bbox=box)
    parsed = page(text(CRORE, 180), table, as_printed=as_printed)

    result = only(dataclasses.replace(parsed, words=(*parsed.words, word("-", 152, 1))))

    assert "sign" in reasons(result)["1,234"]


@pytest.mark.parametrize(
    ("as_printed", "kept"),
    [
        ("\u25bc 5%", "5%"),
        ("< 5", "5"),
        ("5 *", "5"),
        ("1 1,234", "1,234"),
        ("5 (1)", "(1)"),
        ("Loss 5", "5"),
        ("- 5", "5"),
    ],
)
def test_a_value_that_lost_a_mark_or_word(as_printed: str, kept: str) -> None:
    # V5
    whole = printed([HEADER, ["Revenue", as_printed, "77"]])
    (cell,) = [cell for cell in whole.cells if cell.text == as_printed]
    assert cell.bbox
    left = cell.bbox.l + CHAR_PT * as_printed.index(kept)
    box = dataclasses.replace(cell.bbox, l=left, r=left + CHAR_PT * len(kept))

    result = with_unit(changed(whole, as_printed, text=kept, bbox=box), as_printed=whole)

    value = at(result, 1, 1)
    assert value.value_kind == "unparsed" or "sign" in value.unchecked_reasons


@pytest.mark.parametrize("raw", ["45 days", "2.5x", "1,234 Dr", "1OO", "5 bps"])
def test_a_value_that_is_no_plain_number_is_kept_as_unparsed(raw: str) -> None:
    # V7: its text went into the label of the row, and the value was lost.
    result = with_unit(printed([HEADER, ["Revenue", raw, "77"], ["Tax", "7", "8"]]))

    assert kinds(result)[raw] == "unparsed"
    assert at(result, 1, 1).row_label == "Revenue"


def test_a_dash_after_a_currency_sign_is_a_dash() -> None:
    # V7
    result = with_unit(printed([HEADER, ["Revenue", "\u20b9 -", "77"], ["Tax", "7", "8"]]))

    assert kinds(result)["\u20b9 -"] == "dash"


# Any table must be read in reasonable time, and always in the same way


def tall(rows: list[list[str]]) -> InterpretedTable:
    return with_unit(printed(rows))


def test_many_titles_in_a_row() -> None:
    # C1 and C2: 200 titles took 6 seconds, and 1,100 were too deep for Python.
    started = time.perf_counter()

    result = tall([HEADER, *([f"Title {i}", "", ""] for i in range(1100)), ["Cash", "5", "6"]])

    assert len(result.values) == 2
    assert time.perf_counter() - started < 10


def test_a_large_table() -> None:
    started = time.perf_counter()

    result = tall([HEADER, *([f"Item {i}x", str(i), str(i + 1)] for i in range(300))])

    assert len(result.values) == 600
    assert time.perf_counter() - started < 10


def test_the_order_of_the_cells_does_not_matter() -> None:
    # L4: overlapping cells of one row were read in the order in which docling listed them.
    table = changed(printed([*LAWS, ["Papaya", "Bench", "7"]]), "Officer", col=0, row=1)
    backwards = dataclasses.replace(table, cells=tuple(reversed(table.cells)))

    assert with_unit(table).values == with_unit(backwards).values


def test_a_cell_without_a_place_in_the_pdf() -> None:
    cells = (*EXPENSES.cells, TableCell(3, 3, 1, 1, "9", False, False, None))
    table = dataclasses.replace(EXPENSES, cells=cells, n_cols=4)

    assert "row" in reasons(with_unit(table, as_printed=EXPENSES))["9"]


# One test for each condition that no other test needs. Found by changing the code on purpose.


def test_only_numbers_count_as_unchecked_numbers() -> None:
    result = with_unit(printed([HEADER, ["Loans", "-", "NA"], ["Loans", "NA", "-"]]))

    assert {value.unchecked_reasons for value in result.values} == {("duplicate",)}
    assert (result.unchecked_numbers, result.block.flags) == (0, ())


def test_values_that_are_no_amount_have_no_reasons() -> None:
    # The database rejects a reason for them.
    table = printed(
        [["Particulars", "Note", "2026"], ["Loans", "2.1", "1,2,34"], ["Loans", "", "5"]]
    )

    result = with_unit(table)

    assert kinds(result) == {"2.1": "reference", "1,2,34": "unparsed", "5": "number"}
    assert reasons(result) == {"2.1": (), "1,2,34": (), "5": ("duplicate",)}


def test_a_page_without_a_text_layer_proves_nothing() -> None:
    result = only(page(text(CRORE, 180), EXPENSES, has_text=False))

    assert {value.unchecked_reasons for value in result.values} == {("no_text_layer", "unit")}


def test_an_empty_cell_changes_nothing() -> None:
    cells = (*EXPENSES.cells, TableCell(1, 1, 1, 1, " ", False, False, None))

    with_empty_cell = with_unit(dataclasses.replace(EXPENSES, cells=cells))

    assert with_empty_cell.values == with_unit(EXPENSES).values


def test_the_last_section_in_the_middle_of_the_table_has_no_sure_end() -> None:
    rows = [HEADER, ["Oil", "", ""], ["Bought", "5", "6"], ["Sold", "7", "8"]]
    table = centred(printed([*rows, ["All goods", "12", "14"]]), "Oil")

    result = with_unit(table)

    paths = {value.row_label: (value.row_path, value.unchecked_reasons) for value in result.values}
    assert paths["Bought"] == (("Oil",), ())
    assert paths["Sold"] == paths["All goods"] == ((), ("section",))


def test_a_section_in_the_middle_of_the_table_ends_at_the_next() -> None:
    rows = [HEADER, ["Oil", "", ""], ["Bought", "5", "6"], ["Sold", "7", "8"], ["Coal", "", ""]]
    table = centred(centred(printed([*rows, ["Burnt", "12", "14"]]), "Oil"), "Coal")

    result = with_unit(table)

    assert {value.row_path for value in result.values if value.row_label == "Sold"} == {("Oil",)}
    assert result.unchecked_numbers == 0


def test_a_lost_mark_is_no_lost_title() -> None:
    result = with_words(EXPENSES, word("\u2022", 40, 2), word("-", 300, 1))

    assert result.unchecked_numbers == 0


def test_a_lost_line_below_a_number_does_not_concern_it() -> None:
    table = printed([HEADER, ["Loans", "5", "7"], ["Bonds", "6", "8"]])
    without_bonds = dataclasses.replace(
        table, cells=tuple(cell for cell in table.cells if cell.row < 2)
    )

    result = with_unit(without_bonds, as_printed=table)

    assert result.unchecked_numbers == 0


@pytest.mark.parametrize(
    ("sign", "before", "expected"),
    [("-", 2, "unparsed"), ("(", 2, "unparsed"), ("-", 12, "number")],
)
def test_a_lost_sign_beside_a_number(sign: str, before: float, expected: str) -> None:
    # Right beside it the page contradicts the number. Further away it may be another column's.
    table = printed([HEADER, ["Loans", "5,000", "7"]])
    (box,) = [cell.bbox for cell in table.cells if cell.text == "5,000"]
    assert box

    result = with_words(table, word(sign, box.l - before - CHAR_PT, 1))

    value = at(result, 1, 1)
    assert value.value_kind == expected
    assert ("changed_number" in result.block.flags) == (expected == "unparsed")
    assert value.unchecked_reasons == (() if expected == "unparsed" else ("sign",))


def test_a_value_on_two_printed_lines() -> None:
    table = printed([HEADER, ["Loans", "5,000 7", "8"]])
    (cell,) = [cell for cell in table.cells if cell.text == "5,000 7"]
    assert cell.bbox
    box = dataclasses.replace(cell.bbox, b=cell.bbox.b + 12)
    changed_table = changed(table, "5,000 7", text="5,000", bbox=box)
    parsed = page(text(CRORE, 180), changed_table, as_printed=table)
    lower = Word("000", BBox(box.l, box.b - 8, box.l + 12, box.b))

    result = only(dataclasses.replace(parsed, words=(*parsed.words, lower)))

    assert at(result, 1, 1).value_kind == "unparsed" or at(result, 1, 1).unchecked_reasons


def test_the_total_of_another_level_does_not_end_a_section() -> None:
    rows = [
        HEADER,
        ["Level 1 goods", "", ""],
        ["Mango", "5", "6"],
        ["Level 2 goods", "", ""],
        ["Papaya", "7", "8"],
        ["Total level 2 goods", "7", "8"],
    ]

    papaya = at(with_unit(printed(rows)), 4, 1)

    assert "Level 1 goods" not in papaya.row_path


def test_a_number_that_docling_put_into_the_text_after_it() -> None:
    rows = [["Kind", "2026", "Remark"], ["Loans", "5", "good"], ["Bonds", "6", "sold"]]
    table = printed(rows)

    result = with_unit(joined(table, "sold", "6"), as_printed=table)

    assert kinds(result) == {"5": "number", "sold 6": "unparsed"}
    assert "merged_values" in result.block.flags


def test_two_titles_over_the_same_rows() -> None:
    dealings, sold = ["Dealings", "", ""], ["Sold goods", "", ""]
    same_edge = [HEADER, dealings, sold, ["Mango Ltd", "5", "7"], ["Papaya Ltd", "6", "8"]]
    indented = [*same_edge[:3], [INDENT + "Mango Ltd", "5", "7"], same_edge[4]]

    unsure, sure = with_unit(printed(same_edge)), with_unit(printed(indented))

    assert {value.row_path for value in unsure.values} == {()}
    assert reasons(unsure) == dict.fromkeys(("5", "7", "6", "8"), ("section",))
    assert at(sure, 3, 1).row_path == ("Dealings", "Sold goods")
    assert at(sure, 4, 1).row_path == ()
    assert sure.unchecked_numbers == 0


def in_each_others_row(table: TableBlock, first: int, second: int) -> TableBlock:
    """docling put each of the two printed lines in the row of the other."""
    rows = {first: second, second: first}
    cells = (dataclasses.replace(cell, row=rows.get(cell.row, cell.row)) for cell in table.cells)
    return dataclasses.replace(table, cells=tuple(cells))


SECTIONS = [
    HEADER,
    ["Assets", "", ""],
    ["Fixed", "", ""],
    ["  Land", "5", "6"],
    ["  House", "7", "8"],
    ["Current", "", ""],
    ["  Cash", "1", "2"],
]


@pytest.mark.parametrize("rows", [(2, 3), (4, 5), (5, 6)])
def test_a_title_that_is_not_printed_between_its_neighbours(rows: tuple[int, int]) -> None:
    # The rows below it can lose the title "Assets", and nothing said so.
    table = printed(SECTIONS)

    result = with_unit(in_each_others_row(table, *rows), as_printed=table)

    from_there = [value for value in result.values if value.row_index >= min(rows)]
    assert from_there
    assert all("section" in value.unchecked_reasons for value in from_there)


def test_titles_printed_between_their_neighbours() -> None:
    result = with_unit(printed([*SECTIONS, ["Total assets", "9", "3"]]))

    assert result.unchecked_numbers == 0
    assert at(result, 4, 1).row_path == ("Assets", "Fixed")


def test_a_label_with_the_first_half_of_another() -> None:
    rows = [["Oil bank (owner of", "", ""], ["Ships)", "5", "6"], ["Life fund", "7", "8"]]
    table = printed([HEADER, *rows])
    halves = in_each_others_row(table, 1, 2)

    result = with_unit(halves, as_printed=table)

    assert at(result, 3, 1).row_label == "Oil bank (owner of Life fund"
    assert {value.unchecked_reasons for value in result.values} == {("row",)}


@pytest.mark.parametrize("label", ["Owner of ships)", "(a) ships) of others", "Ships (owned by"])
def test_a_label_that_lost_its_beginning_or_end(label: str) -> None:
    result = with_unit(printed([HEADER, ["Loans", "5", "6"], [label, "7", "8"]]))

    assert reasons(result) == {"5": (), "6": (), "7": ("row",), "8": ("row",)}


@pytest.mark.parametrize("title", ["Owned by others)", "Goods (owned by"])
def test_a_title_that_lost_its_beginning_or_end(title: str) -> None:
    result = with_unit(
        printed([HEADER, ["Fees", "5", "6"], [title, "", ""], ["  Loans", "7", "8"]])
    )

    assert checked(result) == {"5", "6"}


@pytest.mark.parametrize(
    "label",
    [
        "a) loans",
        "(ii) loans",
        "1. loans (net)",
        "- of which mangoes",
        "Loans (net) (1)",
        "Oil (A) ltd",
    ],
)
def test_a_label_that_closes_its_brackets_is_whole(label: str) -> None:
    assert (
        with_unit(printed([HEADER, ["Fees", "5", "6"], [label, "7", "8"]])).unchecked_numbers == 0
    )


def test_the_total_of_a_section_with_a_bracket_in_its_title() -> None:
    # Once the "t) " of "(net) " was taken for a list mark, as in "a) Loans".
    rows = [["Loans (net) given", "", ""], ["Oil", "5", "6"], ["Total loans given", "5", "6"]]

    result = with_unit(printed([HEADER, *rows, ["Tax", "7", "8"]]))

    assert result.unchecked_numbers == 0
    assert at(result, 4, 1).row_path == ()


def in_one_cell(table: TableBlock, kept: str, *others: str) -> TableBlock:
    """docling put several cells of the first column into one, in the order of the page."""
    cells = [cell for cell in table.cells if cell.text in (kept, *others)]
    boxes = [cell.bbox for cell in cells if cell.bbox]
    whole = BBox(
        min(b.l for b in boxes), boxes[0].t, max(b.r for b in boxes), max(b.b for b in boxes)
    )
    for other in others:
        table = without(table, other)
    return changed(table, kept, text=" ".join(cell.text for cell in cells), bbox=whole)


STAFF = [
    HEADER,
    ["Staff cost", "5", "6"],
    ["Loans", "", ""],
    ["Mangoes", "7", "8"],
    ["Rent", "1", "2"],
]


@pytest.mark.parametrize("title", ["Loans", "Loans (net)", "Loans in 2026"])
def test_a_title_in_the_label_above_it(title: str) -> None:
    # Once "Staff cost Loans" was checked, and Mangoes had lost its title without a word.
    table = printed([[title, "", ""] if row[0] == "Loans" else row for row in STAFF])

    result = with_unit(in_one_cell(table, "Staff cost", title), as_printed=table)

    assert at(result, 1, 1).row_label == f"Staff cost {title}"
    assert at(result, 1, 1).unchecked_reasons == ("row",)
    assert at(result, 3, 1).unchecked_reasons == ("section",)


def test_a_title_in_the_label_below_it() -> None:
    table = printed(STAFF)

    result = with_unit(in_one_cell(table, "Mangoes", "Loans"), as_printed=table)

    assert at(result, 3, 1).row_label == "Loans Mangoes"
    assert reasons(result)["5"] == ()
    assert reasons(result)["7"] == ("row", "section")
    assert reasons(result)["1"] == ("section",)


def test_two_titles_in_one_cell() -> None:
    table = printed(SECTIONS)

    result = with_unit(in_one_cell(table, "Fixed", "Assets"), as_printed=table)

    assert at(result, 3, 1).row_path == ()
    assert checked(result) == set()


def test_a_title_in_the_heading_of_the_labels() -> None:
    table = printed([HEADER, *STAFF[2:]])

    result = with_unit(in_one_cell(table, "Particulars", "Loans"), as_printed=table)

    assert checked(result) == set()


def test_a_label_of_two_rows_with_the_value_of_the_first() -> None:
    # The second row lost its label.
    table = printed([HEADER, ["Staff cost", "5", "6"], ["of which bonus", "7", "8"]])

    result = with_unit(in_one_cell(table, "Staff cost", "of which bonus"), as_printed=table)

    assert checked(result) == set()


def on_two_lines(
    first: str, second: str, *, apart: float = 10, shift: float = 0, wider: float = 0
) -> ParsedPage:
    """A label of two lines, and Rent 15 points below its second line.

    The column of the labels is as wide as the 15 letters of "Land and houses", or wider.
    """
    rows = [["Land and houses", "5", "6"], [first, "7", "8"], ["", "", ""], ["Rent", "1", "2"]]
    table = printed([HEADER, *rows])
    down = apart + 15 - 2 * ROW_PT
    cells = []
    for cell in table.cells:
        assert cell.bbox
        box = cell.bbox
        if cell.row == 4:
            box = dataclasses.replace(box, t=box.t + down, b=box.b + down)
        if cell.text == "Land and houses":
            box = dataclasses.replace(box, l=box.l + wider, r=box.r + wider)
        cells.append(dataclasses.replace(cell, bbox=box))
    as_printed = dataclasses.replace(table, cells=tuple(cells))
    (label,) = [cell for cell in cells if cell.text == first]
    assert label.bbox
    left, top = label.bbox.l + shift, label.bbox.t + apart
    rest = BBox(left, top, left + CHAR_PT * len(second), top + 8)
    whole = dataclasses.replace(label.bbox, r=max(label.bbox.r, rest.r), b=rest.b)
    joined_table = changed(as_printed, first, text=f"{first} {second}", bbox=whole)
    parsed = page(text(CRORE, 180), joined_table, as_printed=as_printed)
    return dataclasses.replace(parsed, words=(*parsed.words, *words_of(second, rest)))


@pytest.mark.parametrize(
    "parsed",
    [
        on_two_lines("Ships and boats", "Machines"),
        on_two_lines("Ships and boats", "Machines", apart=14.4),
        on_two_lines("Ships and boats", "Machines", shift=2.9),
        on_two_lines("Ships and so", "Old boats"),  # no room for "Old" and the space before it
        on_two_lines("Ships and so", "Old boats", wider=1.9),
        on_two_lines("Ships, oil", "Machines sold"),  # room for "sold", but not for "Machines"
        on_two_lines("a) Ships and oil", "Machines", shift=3 * CHAR_PT),  # below "Ships"
        on_two_lines("Ships", "and machines", apart=19),
        on_two_lines("Ships", "and machines (net) of tax", apart=19),
        on_two_lines("Ships (all", "Indian) or not", apart=19),
        on_two_lines("Ships as at", "April 1, 2025"),
        on_two_lines("Ships", "(Note 2)"),
        on_two_lines("Ships", "& Sons"),
        on_two_lines("31", "March 2026"),  # a date is one text
    ],
)
def test_two_printed_lines_that_are_one_label(parsed: ParsedPage) -> None:
    assert only(parsed).unchecked_numbers == 0


MONTHS = "Jan Feb Mar April May June July Aug Sept Oct Nov Dec"
SMALL_WORDS = "and as at by ended for from in of on or per than the to with &"


@pytest.mark.parametrize("month", MONTHS.split(" "))
def test_a_date_on_two_lines_is_one_label(month: str) -> None:
    assert only(on_two_lines(f"{month} 30,", "2025")).unchecked_numbers == 0


@pytest.mark.parametrize("word", SMALL_WORDS.split(" "))
def test_a_line_that_ends_with_a_small_word_goes_on(word: str) -> None:
    result = only(on_two_lines(f"Oil {word}", "Old boats"))

    # "Oil per old boats" may be a ratio.
    assert set(reasons(result).values()) <= {(), ("unit",)}


@pytest.mark.parametrize("mark", ["a)", "(a)", "a.", "(iv)", "xi.", "1.", "(2)", "12)"])
def test_a_second_line_below_the_text_after_a_list_mark(mark: str) -> None:
    below = CHAR_PT * (len(mark) + 1)

    parsed = on_two_lines(f"{mark} Ships oil", "Machines", shift=below)

    assert only(parsed).unchecked_numbers == 0


@pytest.mark.parametrize(("mark_at", "down"), [("Machines", 2), ("Ships and boats", -2)])
def test_a_footnote_mark_a_little_higher_or_lower_than_its_line(mark_at: str, down: int) -> None:
    # The distance of the lines is that of their first words.
    parsed = on_two_lines("Ships and boats", "Machines", apart=14.4)
    line = next(word for word in parsed.words if word.text == mark_at.split()[-1])
    assert line.bbox
    box = line.bbox
    mark = Word("*", BBox(box.r + 1, box.t + down, box.r + 3, box.b + down))
    (note, table) = parsed.blocks
    assert isinstance(table, TableBlock)
    whole = "Ships and boats Machines"
    table = changed(table, whole, text=whole.replace(mark_at, f"{mark_at} *"))

    result = only(dataclasses.replace(parsed, blocks=(note, table), words=(*parsed.words, mark)))

    assert "*" in at(result, 2, 1).row_label
    assert result.unchecked_numbers == 0


@pytest.mark.parametrize(
    "parsed",
    [
        on_two_lines("Ships and boats", "Machines", apart=14.6),  # as far apart as the rows
        on_two_lines("Ships and boats", "Machines", shift=3.1),  # as a row under its title
        on_two_lines("Ships and boats", "Machines", shift=-3.1),
        on_two_lines("Ships", "and machines", shift=3.1),
        on_two_lines("Ships", "Old machines"),  # "Old" had room on the line above
        on_two_lines("Ships and so", "Old boats", wider=2.1),
        on_two_lines("Ships oil", "Old machines"),  # no room for "machines", but for "Old"
        on_two_lines("Ships", "(Net) Oil"),
        on_two_lines("Ships", "April 1, 2025"),
        on_two_lines("Ships as at", "April 1, 2025", apart=14.6),
        on_two_lines("Ships", "(a) Oil"),
        on_two_lines("Ships", "(ii)"),
        on_two_lines("Dec 31,", "July 2024"),
    ],
)
def test_two_printed_lines_that_may_be_a_title_and_a_label(parsed: ParsedPage) -> None:
    # Once a title that stood close to its first row was a part of the label.
    result = only(parsed)

    assert checked(result) == {"5", "6"}
    assert reasons(result)["7"] == ("row",)
    assert reasons(result)["1"] == ("section",)


def test_a_loose_line_that_is_only_a_period_is_no_title() -> None:
    parsed = on_two_lines("Ships", "As at 2025")

    result = only(parsed)

    assert reasons(result) == {"5": (), "6": (), "7": ("row",), "8": ("row",), "1": (), "2": ()}


def test_a_loose_line_beside_one_of_two_values_is_no_title() -> None:
    parsed = on_two_lines("Ships", "As at 2025")
    note, table = parsed.blocks
    assert isinstance(table, TableBlock)
    # The PDF prints the second value on the second line.
    lower = [lowered(table, "8", 10)]
    words = [
        dataclasses.replace(word, bbox=next(c.bbox for c in lower[0].cells if c.text == "8"))
        if word.text == "8"
        else word
        for word in parsed.words
    ]

    result = only(dataclasses.replace(parsed, blocks=(note, *lower), words=tuple(words)))

    assert (reasons(result)["1"], reasons(result)["2"]) == ((), ())


def test_a_label_in_two_cells_of_which_one_holds_a_title() -> None:
    rows = [["Kind", "Item", "2026"], ["Cost", "Oil", "5"], ["", "Loans", ""], ["Fees", "Tax", "7"]]
    table = printed(rows)

    result = with_unit(in_one_cell(table, "Oil", "Loans"), as_printed=table)

    assert at(result, 1, 2).row_label == "Cost Oil Loans"
    assert "row" in reasons(result)["5"]


def test_a_part_of_a_label_on_another_line_than_its_number() -> None:
    table = printed([["Kind", "Item", "2026"], ["Cost", "Oil", "5"], ["Fees", "Tax", "7"]])

    result = with_unit(lowered(table, "Oil", 8))

    # "Oil" may be the label of a number that is lost.
    assert reasons(result) == {"5": ("row",), "7": ()}


def test_a_section_with_a_label_that_is_not_whole_may_go_on() -> None:
    rows = [["Assets", "", ""], ["Land", "5", "6"], ["Ships (old", "7", "8"]]
    rows += [["Current", "", ""], ["  Cash", "1", "2"]]

    result = with_unit(printed([HEADER, *rows]))

    # The total that ends "Assets" may be in the lost part of the label.
    assert at(result, 5, 1).row_path == ("Current",)
    assert at(result, 5, 1).unchecked_reasons == ("section",)


def test_a_title_that_ends_with_a_small_word_is_over_all_its_rows() -> None:
    # As on infy-ar-fy2026 page 229: it does not belong to the first row only.
    rows = [["Net gain on", "", ""], ["  Bonds", "5", "6"], ["  Ships", "7", "8"]]

    result = with_unit(printed([HEADER, *rows, ["Rent", "1", "2"]]))

    assert [at(result, row, 1).row_label for row in (2, 3)] == ["Bonds", "Ships"]
    assert [at(result, row, 1).row_path for row in (2, 3, 4)] == [("Net gain on",)] * 2 + [()]
    assert result.unchecked_numbers == 0


def test_a_label_with_a_value_that_ends_with_a_small_word_lost_the_rest() -> None:
    result = with_unit(printed([HEADER, ["Loans to", "5", "6"], ["Nordic Ships AS", "7", "8"]]))

    assert checked(result) == {"7", "8"}
    assert reasons(result)["5"] == ("row",)


def test_a_total_in_the_cell_of_another_label() -> None:
    # Without the total, "Assets" seemed to end at the title "Current".
    rows = [["Assets", "", ""], ["Fixed", "", ""], ["Land", "5", "6"], ["Total fixed", "5", "6"]]
    rows += [["Current", "", ""], ["Cash", "1", "2"], ["Total current", "1", "2"]]
    table = printed([HEADER, *rows, ["Total assets", "6", "8"]])
    complete = with_unit(table)

    result = with_unit(in_one_cell(table, "Total current", "Total assets"), as_printed=table)

    assert at(complete, 6, 1).row_path == ("Assets", "Current")
    assert complete.unchecked_numbers == 0
    assert "section" in at(result, 6, 1).unchecked_reasons


def test_a_section_in_the_middle_ends_with_its_own_total() -> None:
    rows = [HEADER, ["Oil", "", ""], ["Bought", "5", "6"], ["Sold", "7", "8"]]
    table = printed([*rows, ["Total oil", "12", "14"], ["All goods", "1", "2"]])

    result = with_unit(centred(table, "Oil"))

    assert [at(result, row, 1).row_path for row in range(2, 6)] == [("Oil",)] * 3 + [()]
    assert [at(result, row, 1).unchecked_reasons for row in range(2, 6)] == [()] * 3 + [
        ("section",)
    ]


def test_a_title_that_is_called_total_itself() -> None:
    rows = [HEADER, ["Total oil", "", ""], ["Bought", "5", "6"], ["Total oil", "12", "14"]]

    result = with_unit(printed(rows))

    assert (at(result, 2, 1).row_path, at(result, 3, 1).row_path) == (("Total oil",), ())
    assert result.unchecked_numbers == 0


def test_a_title_in_two_cells_beside_its_number() -> None:
    rows = [["S. No.", "Kind", "2026"], ["1", "Fruit", ""], ["2", "Mango", "5"]]

    assert reasons(with_unit(printed(rows))) == {"5": ("section",)}


def test_a_title_left_of_the_labels() -> None:
    rows = [["", "Staff", "2026"], ["Permanent", "", ""], ["", "Men", "5"]]

    result = with_unit(printed(rows))

    assert at(result, 2, 2).row_path == ("Permanent",)
    assert reasons(result) == {"5": ()}


def test_a_label_over_two_rows_is_no_title() -> None:
    rows = [["Kind", "Staff", "2026"], ["Injuries", "Men", "5"], ["", "Women", "7"]]

    result = with_unit(changed(printed(rows), "Injuries", row_span=2))

    assert reasons(result) == {"5": ("row",), "7": ("row",)}


# Limits on the page: how far apart two words may be printed


def lowered(table: TableBlock, text: str, by: float) -> TableBlock:
    """The cell is printed a little lower, and docling knows it."""
    (box,) = [cell.bbox for cell in table.cells if cell.text == text]
    assert box
    return changed(table, text, bbox=dataclasses.replace(box, t=box.t + by, b=box.b + by))


@pytest.mark.parametrize(
    ("by", "expected"), [(2.9, ()), (-2.9, ()), (3.5, ("row",)), (-3.5, ("row",))]
)
def test_a_number_a_little_lower_or_higher_than_its_label(
    by: float, expected: tuple[str, ...]
) -> None:
    result = with_unit(lowered(printed([HEADER, ["Loans", "5", "7"]]), "5", by))

    assert reasons(result) == {"5": expected, "7": ()}


def test_a_unit_line_whose_words_are_not_at_one_height() -> None:
    first, second, third = words_of(CRORE, BBox(LEFT, 180, LEFT + 48, 188))
    higher = dataclasses.replace(third, bbox=BBox(LEFT + 24, 179, LEFT + 48, 187))
    parsed = page(EXPENSES)

    result = only(dataclasses.replace(parsed, words=(first, second, higher, *parsed.words)))

    assert (result.unit_raw, result.unchecked_numbers) == (CRORE, 0)


def test_a_lost_sign_printed_a_little_lower_than_its_number() -> None:
    table = printed([HEADER, ["Loans", "5,000", "7"]])
    (box,) = [cell.bbox for cell in table.cells if cell.text == "5,000"]
    assert box
    sign = Word("-", BBox(box.l - 16, box.t + 1, box.l - 12, box.b + 1))

    assert reasons(with_words(table, sign)) == {"5,000": ("sign",), "7": ()}


@pytest.mark.parametrize(("by", "is_sure"), [(2.5, False), (3.5, True)])
def test_how_far_a_row_must_be_indented(by: float, is_sure: bool) -> None:
    table = printed([HEADER, ["Oil", "", ""], ["Bought", "5", "6"], ["All goods", "12", "14"]])

    result = with_unit(moved(table, "Bought", by))

    path, reason = (("Oil",), ()) if is_sure else ((), ("section",))
    assert at(result, 2, 1).row_path == path
    assert at(result, 2, 1).unchecked_reasons == reason


@pytest.mark.parametrize(("off", "is_centred"), [(4.5, True), (5.5, False)])
def test_how_far_a_title_may_be_from_the_middle(off: float, is_centred: bool) -> None:
    rows = [HEADER, ["Oil", "", ""], ["Bought", "5", "6"], ["Coal", "", ""], ["Burnt", "7", "8"]]
    table = centred(centred(printed(rows), "Oil"), "Coal")

    result = with_unit(moved(table, "Oil", off))

    assert at(result, 2, 1).unchecked_reasons == (() if is_centred else ("section",))


def test_a_title_over_all_columns_at_the_left_edge() -> None:
    assert with_unit(changed(EXPENSES, "Expenses", col_span=3)).unchecked_numbers == 0


@pytest.mark.parametrize("number", ["ii)", "vii)", "(xi)"])
def test_a_small_roman_number_begins_a_new_label(number: str) -> None:
    rows = [HEADER, ["i) Grants", "", ""], [f"{number} Gifts", "5", "7"]]

    assert at(with_unit(printed(rows)), 2, 1).row_label == f"{number} Gifts"


def test_a_label_that_goes_on_in_the_row_of_its_number() -> None:
    result = with_unit(printed([HEADER, ["Paid to the", "", ""], ["owners", "5", "7"]]))

    assert (at(result, 2, 1).row_label, checked(result)) == ("Paid to the owners", {"5", "7"})


def test_a_title_alone_in_a_column_in_the_middle() -> None:
    # Its rows start further left, but that does not show that the title has no rows.
    rows = [HEADER, ["", "Oil", ""], ["Bought", "5", "6"], ["Sold", "7", "8"]]

    result = with_unit(printed(rows))

    # Over the first column it may also be a heading.
    assert reasons(result) == {
        **{"5": ("column", "section"), "6": ("section",)},
        **{"7": ("column", "section"), "8": ("section",)},
    }


def test_a_label_without_values_may_end_right_away() -> None:
    rows = [HEADER, ["Water", "5", "6"], [INDENT + "- clean", "", ""], ["Air", "7", "8"]]

    assert with_unit(printed(rows)).unchecked_numbers == 0


# The unit of a table


def test_a_table_with_a_unit_and_no_numbers() -> None:
    result = only(page(printed([["(In \u20b9 crore)", ""], ["Mango", "Papaya"]])))

    assert (result.unit_raw, result.values) == ("(In \u20b9 crore)", ())


def test_a_title_with_another_measure_than_the_unit_of_the_page() -> None:
    title = heading("Sales volume (MT)", 170)

    result = only(page(PAGE_WIDE, title, printed([["Area", "", "2026"], ["North", "", "51"]])))

    assert (result.unit_raw, reasons(result)) == (None, {"51": ("unit",)})


def test_a_unit_over_a_column_in_the_middle() -> None:
    rows = [["", "", "(US$ million)", ""], [*HEADER, "2024"], ["Revenue", "178", "19", "162"]]

    result = only(page(printed(rows, headers=2)))

    assert overrides(result) == {"178": None, "19": "(US$ million)", "162": None}
    assert result.unit_raw is None


def test_a_unit_below_another_heading_is_the_unit_of_that_column() -> None:
    rows = [["", "Sales", "Exports"], ["Area", "2026", "(US$ million)"], ["North", "178", "19"]]

    result = only(page(printed(rows, headers=2)))

    assert result.unit_raw is None
    assert reasons(result) == {"178": ("unit",), "19": ()}


@pytest.mark.parametrize("left", [LEFT, 310])
def test_a_unit_on_top_of_the_table(left: float) -> None:
    # On the left or right edge, inside the box of the table but in none of its cells.
    table = printed([["", "", ""], HEADER, ["Revenue", "178", "19"]], headers=2)

    result = only(page(text("(In \u20b9 crore)", TOP, left=left), table))

    assert (result.unit_raw, result.unchecked_numbers) == ("(In \u20b9 crore)", 0)


def test_a_measure_over_the_labels_is_not_the_unit_of_the_table() -> None:
    result = only(page(printed([["Bonds (%)", "", "2026"], ["Series A", "", "51"]])))

    assert (result.unit_raw, reasons(result)) == (None, {"51": ("unit",)})


def test_a_unit_over_labels_that_are_amounts_is_their_own() -> None:
    # Once "1.2" years were checked as rupees.
    header = ["Range of prices (\u20b9)", "Years left", "Price (\u20b9)"]
    rows = [header, ["0 - 5", "1.2", "5"], ["450 - 640", "0.6", "499"]]

    result = only(page(printed(rows)))

    assert result.unit_raw is None
    assert reasons(result) == {"1.2": ("unit",), "5": (), "0.6": ("unit",), "499": ()}


def test_a_unit_over_the_labels_is_the_unit_of_the_table() -> None:
    rows = [["Particulars (\u20b9 in crore)", "2026", "2025"], ["Loans", "178", "19"]]

    result = only(page(printed(rows)))

    assert (result.unit_raw, result.unchecked_numbers) == ("(\u20b9 in crore)", 0)


@pytest.mark.parametrize(("top", "unit"), [(162, CRORE), (158, None)])
def test_how_far_a_unit_line_may_be_from_its_table(top: float, unit: str | None) -> None:
    assert only(page(text(CRORE, top), EXPENSES)).unit_raw == unit


def test_a_unit_line_beside_the_table_is_not_its_unit() -> None:
    assert only(page(text(CRORE, 180, left=900), EXPENSES)).unit_raw is None


def test_a_unit_without_brackets() -> None:
    # Over all columns it is the unit of the table, over some of them only their heading.
    one = printed([["Project", "\u20b9 crore"], ["Mango farm", "5"]])
    last = printed([["", "", "US$ million"], HEADER, ["Revenue", "178", "19"]], headers=2)
    line = printed([["", "", "In \u20b9 crore"], HEADER, ["Revenue", "178", "19"]], headers=2)

    results = [only(page(table)) for table in (one, last, line)]

    assert [result.unit_raw for result in results] == ["\u20b9 crore", None, "In \u20b9 crore"]
    assert overrides(results[1]) == {"178": None, "19": "US$ million"}


def test_a_unit_below_the_heading_of_its_column() -> None:
    rows = [["Area", "", "Exports"], ["", "", "(US$ million)"], ["North", "178", "19"]]

    result = only(page(printed(rows, headers=2)))

    assert (result.unit_raw, overrides(result)["19"]) == (None, "(US$ million)")


def test_text_that_does_not_take_the_unit_from_the_table() -> None:
    # A line over the table, and a heading beside the unit over a column without numbers.
    rows = [["", "Place", CRORE], ["Particulars", "", "2026"], ["Revenue", "North", "19"]]
    line = text("Sales of the last year", 100, left=300)

    assert only(page(line, printed(rows, headers=2))).unit_raw == CRORE


def test_a_unit_over_columns_with_different_measures() -> None:
    money = [["", CRORE, ""], ["Kind", "Number of shares", "Amount"], ["Men", "5", "6"]]
    share = [["", "Staff (%)", "", ""], ["Kind", "All", "Number", "%"], ["Men", "5", "6", "7"]]

    results = [
        only(page(over_columns(printed(money, headers=2), CRORE, 2))),
        with_unit(over_columns(printed(share, headers=2), "Staff (%)", 3)),
    ]

    assert overrides(results[0]) == {"5": "shares", "6": CRORE}
    assert overrides(results[1]) == {"5": "unknown", "6": "unknown", "7": "%"}


# The title of a table


def test_the_nearest_heading_over_the_table_is_its_title() -> None:
    beside = dataclasses.replace(heading("Notes", 185), bbox=BBox(900, 185, 920, 193))
    unit = heading(CRORE, 180)

    result = only(page(heading("Money", 100), heading("Loans", 150), unit, beside, EXPENSES))

    assert result.title == "Loans"


@pytest.mark.parametrize(
    ("left", "top", "title"), [(50, 120, None), (700, 120, "Loans"), (50, 40, "Loans")]
)
def test_a_table_between_the_heading_and_the_table(left: float, top: float, title: str) -> None:
    # Only one that stands between them in the same columns.
    other = TableBlock("table", BBox(left, top, left + 100, top + 30), 1, 1, ())

    first, second = interpret_tables(page(heading("Loans", 100), other, EXPENSES))

    assert (first.block.bbox.l, second.title) == (left, title)


# The basis and the signature blocks


def test_a_row_label_is_no_evidence_for_the_basis() -> None:
    result = with_unit(printed([HEADER, ["Standalone profit", "5", "6"]]))

    assert result.basis == "unknown"


@pytest.mark.parametrize(
    "words", [["DIN: 00000001", "Mango Rao"], ["Director", "Mango Rao"], ["DIN", "Director"]]
)
def test_a_signature_block_names_a_person_and_a_job(words: list[str]) -> None:
    result = with_unit(printed([words]))

    assert "signature_block" not in result.block.flags


@pytest.mark.parametrize("job", ["Chairperson", "Whole-time Director", "Company Secretary"])
def test_a_signature_block(job: str) -> None:
    result = with_unit(printed([["Mango Rao", "Fig Iyer"], [job, "DIN: 00000001"]], headers=0))

    assert (result.block.flags, result.values) == (("signature_block",), ())


# Headers


def test_a_line_with_the_numbers_of_the_columns_is_a_header() -> None:
    rows = [HEADER, ["(1)", "(2)", "(3)"], ["Revenue", "178", "19"]]

    result = with_unit(printed(rows, headers=2))

    assert kinds(result) == {"178": "number", "19": "number"}


def test_a_note_number_alone_in_its_row_is_a_reference() -> None:
    rows = [["Particulars", "Note", "2026"], ["", "2.1", ""], ["Loans", "2.2", "5"]]

    assert kinds(with_unit(printed(rows))) == {
        "2.1": "reference",
        "2.2": "reference",
        "5": "number",
    }


@pytest.mark.parametrize("name", ["S. No.", "S.No.", "Sr. No", "Sl No.", "Note"])
def test_the_number_of_a_row_is_no_part_of_its_label(name: str) -> None:
    result = with_unit(printed([[name, "Kind", "2026"], ["1", "Mango", "5"], ["NA", "Fig", "6"]]))

    assert [value.row_label for value in result.values] == ["Mango", "Fig"]
    assert result.unchecked_numbers == 0


def test_a_heading_that_only_mentions_notes_has_no_references() -> None:
    rows = [["Kind", "Reason / Notes", "2026"], ["Mango", "5", "7"]]

    assert kinds(with_unit(printed(rows))) == {"5": "number", "7": "number"}


def test_a_note_number_with_a_word() -> None:
    rows = [["Kind", "Note", "2026"], ["Mango", "see 2.1", "5"], ["Fig", "2.3", ""]]

    result = with_unit(printed(rows))

    assert kinds(result) == {"see 2.1": "reference", "5": "number", "2.3": "reference"}
    assert result.block.flags == ()


def test_the_flags_have_a_fixed_order() -> None:
    rows = [["Loans", "5 6", "7"], ["Bonds", "", "8"]]

    flags = with_unit(printed(rows, headers=0)).block.flags

    assert flags == ("merged_values", "no_header", "ragged_grid", "unchecked_numbers")


def test_a_label_that_is_a_range_of_numbers() -> None:
    result = with_unit(printed([["Holding", "2026", "2025"], ["1,001-5,000", "5", "7"]]))

    assert {value.row_label for value in result.values} == {"1,001-5,000"}


def test_a_table_without_labels_loses_no_number() -> None:
    result = with_unit(printed([["1,234", "NA"], ["5,678", "8"]], headers=0))

    assert set(kinds(result)) == {"1,234", "NA", "5,678", "8"}


def test_a_header_without_a_mark_is_not_guessed() -> None:
    place, title = [["Event", "2026", "Place"], ["Mango day", "5", "7"]], [["Loans", "", ""]]

    assert "no_header" in with_unit(printed(place, headers=0)).block.flags
    result = with_unit(printed([*title, ["Bonds", "5", "7"]], headers=0))
    assert "section" in reasons(result)["5"]


def test_a_number_in_a_row_marked_as_a_header_is_not_lost() -> None:
    result = with_unit(printed([HEADER, ["", "3.2", "4.5"], ["Loans", "5", "7"]], headers=2))

    assert kinds(result) == {"3.2": "unparsed", "4.5": "unparsed", "5": "number", "7": "number"}


def test_the_second_line_of_a_header() -> None:
    dates = ["", "31, 2026", "(\u20b9) 31, 2025"]
    marked = printed([["Kind", "March", "March"], dates, ["Loans", "5", "7"]], headers=2)
    years = ["Particulars", "As at March 31, 2026", "2025"]
    unmarked = printed([["", "Audited", "Audited"], years, ["Loans", "5", "7"]])

    headers = [[value.column_header for value in with_unit(t).values] for t in (marked, unmarked)]

    assert headers == [
        ["March 31, 2026", "March (\u20b9) 31, 2025"],
        ["Audited As at March 31, 2026", "Audited 2025"],
    ]


def test_a_heading_that_is_only_a_number() -> None:
    result = with_unit(printed([["Particulars", "Sales", "5"], ["Loans", "6", "7"]]))

    assert kinds(result) == {"6": "number", "7": "number"}


def test_a_text_alone_in_the_second_line_of_the_header() -> None:
    # It may be a heading of one column or the title of the rows below.
    result = with_unit(printed([HEADER, ["", "Audited", ""], ["Loans", "5", "7"]], headers=2))

    assert at(result, 2, 1).column_header == "2026 Audited"
    assert reasons(result) == {"5": ("column", "section"), "7": ("section",)}


def test_a_heading_over_two_columns_in_the_first_of_three_lines() -> None:
    rows = [["", "Group", ""], ["", "As at", "As at"], HEADER, ["Loans", "5", "7"]]
    table = printed(rows, headers=3)
    middle = BBox(265, TOP, 285, TOP + 8)

    result = with_unit(changed(table, "Group", col_span=2, bbox=middle))

    assert result.unchecked_numbers == 0


@pytest.mark.parametrize("is_marked", [True, False])
def test_a_part_of_a_heading_in_the_row_of_a_number(is_marked: bool) -> None:
    # The last line of a heading, printed right over the first number of its column.
    table = printed([HEADER, ["Loans", "5,000", "7,000"], ["Bonds", "6,000", "8,000"]])
    box = BBox(312, 210, 340, 228)
    both = changed(table, "7,000", text="reserve 7,000", bbox=box, is_column_header=is_marked)
    parsed = page(text(CRORE, 180), both, as_printed=table)
    lost = Word("reserve", BBox(312, 210, 340, 218))

    result = only(dataclasses.replace(parsed, words=(*parsed.words, lost)))

    assert (at(result, 1, 2).value_kind, at(result, 1, 2).column_header) == ("unparsed", "2025")
    assert reasons(result)["8,000"] == ("column",)


def test_a_second_header_over_one_column_only() -> None:
    rows = [HEADER, ["Loans", "5", "7"], ["Kind", "Sold", ""], ["Bonds", "6", "8"]]
    table = changed(printed(rows), "Kind", is_column_header=True)

    result = with_unit(changed(table, "Sold", is_column_header=True))

    assert at(result, 3, 1).column_header == "Sold"
    assert (at(result, 3, 2).column_header, reasons(result)["8"]) == ("2025", ("column",))


def test_a_heading_that_begins_over_the_labels() -> None:
    name = "Sales in the last year of our farm and of all shops"

    result = with_unit(changed(printed([[name, ""], ["North", "5"]]), name, col_span=2))

    assert checked(result) == {"5"}


def test_one_heading_over_two_columns_does_not_tell_them_apart() -> None:
    name = "Sales of all fruit in the last year"
    table = printed([["Particulars", name, ""], ["Loans", "5", "7"]])

    result = with_unit(over_columns(table, name, 2))

    assert reasons(result) == dict.fromkeys(("5", "7"), ("column", "duplicate"))


def test_overlapping_headings_are_read_from_top_to_bottom() -> None:
    table = printed([HEADER, ["Loans", "5", "7"]])
    upper = TableCell(0, 1, 1, 1, "As at March 31,", True, False, BBox(200, 190, 260, 198))

    result = with_unit(dataclasses.replace(table, cells=(*table.cells, upper)))

    assert at(result, 1, 1).column_header == "As at March 31, 2026"


# Values that share a cell with a text, and texts that are no value


def test_an_amount_in_a_text_on_another_line_than_the_numbers() -> None:
    # It is no value of the row, even if another text is level with it.
    rows = [["Loans", "house", "5,000", "7,000"], ["Bonds", "none", "6,000", "about"]]
    table = printed([["Kind", "Security", *HEADER[1:]], *rows, ["Fees", "cash", "8,000", "9,000"]])
    table = lowered(table, "none", 9)
    (box,) = [cell.bbox for cell in table.cells if cell.text == "about"]
    assert box
    both = changed(table, "about", text="about 1,234", bbox=dataclasses.replace(box, b=box.b + 9))
    parsed = page(text(CRORE, 180), both, as_printed=table)
    amount = Word("1,234", dataclasses.replace(box, t=box.t + 9, b=box.b + 9))

    result = only(dataclasses.replace(parsed, words=(*parsed.words, amount)))

    assert "about 1,234" not in kinds(result)


def test_a_text_that_looks_like_a_number_in_a_column_of_texts() -> None:
    rows = [["Kind", "Term", "2026"], ["Loans", "12 months", "5"], ["Bonds", "on demand", "6"]]

    half = with_unit(printed([*rows, ["Fees", "9", "7"]]))

    assert set(kinds(with_unit(printed(rows)))) == {"5", "6"}
    assert set(kinds(half)) == {"5", "6", "9", "7"}


@pytest.mark.parametrize("raw", ["45 days", "5 months ago"])
def test_a_broken_value_beside_a_single_other_value(raw: str) -> None:
    result = with_unit(printed([["Kind", "Sold", "Bought"], ["A", raw, "7"], ["B", "5", "8"]]))

    assert kinds(result)[raw] == "unparsed"


def test_an_absent_value_that_docling_put_into_the_label() -> None:
    table = printed([HEADER, ["Loans", "NA", "7"], ["Bonds", "5", "8"]])

    result = with_unit(joined(table, "Loans", "NA"), as_printed=table)

    assert (at(result, 1, 2).row_label, "row" in reasons(result)["7"]) == ("Loans NA", True)


def test_a_small_number_in_a_text_among_values() -> None:
    # Only a clear amount such as 5,000 counts, or one in the place of a missing value.
    header = [*HEADER, "2024"]
    rows = [["Loans", "5,000", "7,000", ""], ["Bonds", "6,000", "see", "2"]]
    table = printed([header, *rows, ["Fees", "8,000", "9,000", ""]])

    result = with_unit(joined(table, "see", "2"), as_printed=table)

    assert set(kinds(result)) == {"5,000", "7,000", "6,000", "8,000", "9,000"}


def test_a_number_apart_from_its_label_but_under_no_column() -> None:
    table = printed([HEADER, ["Bonds  9", "", "7"], ["Loans", "5", "8"]])

    result = with_unit(changed(table, "Bonds  9", text="Bonds 9"), as_printed=table)

    assert at(result, 1, 2).row_label == "Bonds 9"
    assert set(kinds(result)) == {"7", "5", "8"}


# The words on the page


def test_a_number_that_the_page_does_not_print() -> None:
    table = printed([HEADER, ["Loans", "5", "7"]])

    result = with_unit(table, as_printed=without(table, "5"))

    assert reasons(result) == {"5": ("row", "column", "section", "sign"), "7": ()}


@pytest.mark.parametrize("mark", ["(2)", "a.", "iv)", "2.1", "\u2022"])
def test_a_mark_far_from_its_label(mark: str) -> None:
    table = printed([HEADER, [f"{mark}    Loans", "5", "7"]])

    result = with_unit(changed(table, f"{mark}    Loans", text=f"{mark} Loans"), as_printed=table)

    assert result.unchecked_numbers == 0


def test_docling_and_the_pdf_print_another_dash() -> None:
    as_printed = printed([HEADER, ["Loans", "\u20135,000", "7"]])

    result = with_unit(changed(as_printed, "\u20135,000", text="-5,000"), as_printed=as_printed)

    assert checked(result) == {"-5,000", "7"}


@pytest.mark.parametrize("shift", [-5, -3, 3, 5])
def test_a_word_just_outside_the_box_of_its_cell(shift: float) -> None:
    table = printed([HEADER, ["Loans", "5", "7"]])
    (box,) = [cell.bbox for cell in table.cells if cell.text == "5"]
    assert box
    middle = box.t + 4 + shift
    narrow = dataclasses.replace(box, t=middle - 1, b=middle + 1)

    result = with_unit(changed(table, "5", bbox=narrow), as_printed=table)

    assert ("5" in checked(result)) == (abs(shift) == 3)


def test_a_dash_inside_the_box_of_its_label() -> None:
    table = printed([HEADER, ["Loans", "-", "7"]])

    result = with_unit(changed(table, "Loans", bbox=BBox(LEFT, 220, 300, 228)), as_printed=table)

    assert (kinds(result)["-"], reasons(result)["-"]) == ("dash", ())


def test_a_line_that_is_printed_askew() -> None:
    words = [
        Word(name, BBox(20 * i, 100 + 2 * i, 20 * i + 17, 108 + 2 * i))
        for i, name in enumerate("ABC")
    ]

    assert [segment.text for segment in segments(words)] == ["A B C"]


def test_a_year_that_the_pdf_joins_to_its_footnote_mark() -> None:
    # The page's own "2026(1)" is no year that contradicts the heading.
    table = printed([["Particulars", "Fiscal 2026(1)"], ["Loans", "5"]])

    result = with_unit(changed(table, "Fiscal 2026(1)", text="Fiscal 2026 (1)"), as_printed=table)

    assert checked(result) == {"5"}


def test_a_text_after_the_numbers_of_a_row() -> None:
    rows = [["Particulars", "2026", "Remark"], ["Loans", "5", "good"]]

    assert reasons(with_unit(printed(rows))) == {"5": ()}


def test_a_heading_nearer_to_a_number_than_the_one_over_two_columns() -> None:
    rows = [["", "Old", "", "New"], [*HEADER, "2026"], ["Loans", "5", "7", "8"]]

    result = with_unit(changed(printed(rows, headers=2), "Old", col_span=2))

    assert reasons(result) == {"5": (), "7": ("column",), "8": ()}


def test_a_heading_on_two_lines() -> None:
    # The first line stands over the number, so another year beside the second line is no matter.
    table = printed([["Kind", "For the year 2025", "2026"], ["Loans", "5", "7"]])
    table = changed(table, "For the year 2025", bbox=BBox(200, 191, 248, 208))
    table = changed(table, "2026", bbox=BBox(250, 200, 266, 208))
    parsed = page(text(CRORE, 170), table, as_printed=without(table, "For the year 2025"))
    lines = [Word("For the year", BBox(200, 191, 248, 199)), Word("2025", BBox(200, 200, 216, 208))]

    result = only(dataclasses.replace(parsed, words=(*parsed.words, *lines)))

    assert checked(result) == {"5"}


def test_a_lost_word_beside_a_heading_and_over_its_number() -> None:
    table = printed([HEADER, ["Loans", "1,234,567", "7"]])

    assert reasons(with_words(table, word("Net", 204, 0))) == {"1,234,567": ("column",), "7": ()}


def test_a_lost_sign_concerns_only_the_number_beside_it() -> None:
    table = printed([HEADER, ["Loans", "5", "7"]])

    assert reasons(with_words(table, word("-", 346, 1))) == {"5": (), "7": ("sign",)}


def test_a_mark_at_the_end_of_a_label() -> None:
    result = with_unit(printed([HEADER, ["Loans to the staff *", "5", "7"]]))

    assert result.unchecked_numbers == 0


def test_a_dash_on_the_second_line_of_a_label() -> None:
    # It may be the minus sign of the number beside it.
    table = lowered(lowered(printed([HEADER, ["Loans", "5", "7"]]), "5", 9), "7", 9)
    label = changed(table, "Loans", text="Loans -", bbox=BBox(LEFT, 220, LEFT + 20, 237))
    parsed = page(text(CRORE, 180), label, as_printed=table)
    dash = Word("-", BBox(LEFT, 229, LEFT + 4, 237))

    result = only(dataclasses.replace(parsed, words=(*parsed.words, dash)))

    assert reasons(result) == {"5": ("sign",), "7": ()}


ODD_TEXTS = (
    *("", " ", "-", "NA", "5", "1,234", "(3.2)", "5 7", "45 days", "2.1", "1.", "(", "\u2022", "%"),
    *("Loans", "loans and", "Total", "Total oil", "Oil", "II. Expenses:", "Note", "S. No."),
    *("2026", "As at March 31, 2026", "FY 2026 FY 2025", "In \u20b9 crore", "(US$ million)"),
)


def odd(cell: TableCell, rng: random.Random) -> TableCell:
    changes: list[dict[str, Any]] = [
        {"bbox": None},
        {"row_span": 2},
        {"col_span": 3},
        {"is_column_header": not cell.is_column_header},
        {"is_row_header": True},
        {"row": cell.row + 1},
        {"text": rng.choice(ODD_TEXTS)},
    ]
    return dataclasses.replace(cell, **rng.choice(changes)) if rng.random() < 0.2 else cell


def test_odd_tables_never_crash_and_fit_the_rules_of_the_database() -> None:
    rng = random.Random(20261230)  # noqa: S311  (the same made-up tables in every run)
    for _ in range(500):
        width = rng.randint(1, 4)
        rows = [[rng.choice(ODD_TEXTS) for _ in range(width)] for _ in range(rng.randint(1, 6))]
        table = printed(rows, headers=rng.randint(0, 2))
        cells = tuple(odd(cell, rng) for cell in table.cells if rng.random() > 0.05)
        parsed = page(dataclasses.replace(table, cells=cells), as_printed=table)
        words = tuple(word for word in parsed.words if rng.random() > 0.05)

        for result in interpret_tables(dataclasses.replace(parsed, words=words)):
            places = [(value.row_index, value.col_index) for value in result.values]
            assert len(places) == len(set(places))
            for value in result.values:
                assert (value.value is not None) == (value.value_kind == "number")
                can_be_unchecked = value.value_kind in ("number", "dash", "not_available")
                assert can_be_unchecked or not value.unchecked_reasons
