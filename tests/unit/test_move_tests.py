"""The script that makes errors on purpose must count every number that an error touches."""

import move_tests
import pytest
from tableutil import CRORE, HEADER, INDENT, joined, page, printed, text

from filinglens.tables import _TableReader
from filinglens.types import ParsedPage

SECTIONS = printed(
    [
        HEADER,
        ["Income", "", ""],
        [INDENT + "Sales", "51", "62"],
        [INDENT + "Rent received", "73", "84"],
        ["Expenses", "", ""],
        [INDENT + "Salaries", "95", "16"],
        [INDENT + "Travel", "27", "38"],
    ]
)
SWAPPED = "Two section titles swapped"
JOINED = "Section title and row label in one cell"


def test_all_rows_of_both_sections_count_when_their_titles_are_swapped() -> None:
    counts, _ = move_tests.try_page(page(text(CRORE, 180), SECTIONS))

    assert counts[SWAPPED, "errors"] == 1
    assert sum(counts[SWAPPED, result] for result in move_tests.RESULTS) == 8
    assert counts[SWAPPED, "missed"] == 0


def test_errors_are_missed_if_no_rule_looks_at_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_TableReader, "_prove", lambda *_: {})

    counts, missed = move_tests.try_page(page(text(CRORE, 180), SECTIONS))

    assert counts[SWAPPED, "missed"] == 8
    assert counts["Section title one row too high", "missed"] == 6
    assert sum(SWAPPED in line for line in missed) == 8


def test_every_row_that_a_joined_title_touches_counts() -> None:
    counts, _ = move_tests.try_page(page(text(CRORE, 180), SECTIONS))

    # Three times a title and a label are neighbours, and the text can end up in either row.
    # "Income" is over all 8 numbers, "Rent received" and "Expenses" are over or beside 6, and
    # "Expenses" is over 4.
    assert counts[JOINED, "errors"] == 6
    assert sum(counts[JOINED, result] for result in move_tests.RESULTS) == 2 * (8 + 6 + 4)
    assert counts[JOINED, "missed"] == 0


def test_a_heading_without_its_unit_is_the_same_if_the_number_keeps_the_unit() -> None:
    rows = [["Share of loans", "5"], ["Share of fees", "7"]]
    as_printed = printed([["", "(In %)"], ["Particulars", "2026"], *rows], headers=2)
    over_it = page(joined(as_printed, "(In %)", "2026"), as_printed=as_printed)
    beside_it = page(printed([["Particulars", "(In %) 2026"], *rows]))

    def lost_unit(parsed: ParsedPage) -> list[int]:
        counts, _ = move_tests.try_page(parsed)
        return [counts["Unit lost in a heading", key] for key in ("errors", "missed", "unchecked")]

    assert lost_unit(over_it) == [1, 0, 0]
    assert lost_unit(beside_it) == [1, 0, 2]
