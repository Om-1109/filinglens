"""Which unit a text names. All texts are made up.

Each line needs a part of the rules that no other test needs.
"""

from decimal import Decimal

import pytest
from tableutil import HEADER, INDENT, overrides, printed, with_unit

from filinglens.units import named_unit, read_unit


@pytest.mark.parametrize(
    ("text", "unit"),
    [
        ("(USD)", "(USD)"),
        ("(EUR)", "(EUR)"),
        ("(GBP)", "(GBP)"),
        ("Pay in 2026 (In \u20b9)", "(In \u20b9)"),
        ("Amount \u20b9 crore", "Amount \u20b9 crore"),
        ("Profit (% of sales)", "%"),
        ("at cost) % of holding", "%"),
        ("Assets as % age of all assets", "%"),
        ("No. of shares", "shares"),
        ("Nos of shares", "shares"),
        ("Basic earnings per share - weighted average number of shares", "shares"),
        ("No. of persons helped", "number"),
        ("Total number of lessons", "number"),
        ("Number", "number"),
        ("No. (B)", "number"),
        ("Water used (in kilolitres) (2)", "kilolitres"),
    ],
)
def test_a_text_that_names_a_unit(text: str, unit: str) -> None:
    named = named_unit(text)

    assert named
    assert named.raw == unit


@pytest.mark.parametrize("text", ["Paid in \u20b9 or goods", "Paid in goods or INR"])
def test_a_text_that_speaks_of_money_but_names_no_clear_unit(text: str) -> None:
    named = named_unit(text)

    assert named
    assert named.raw == "unknown"


@pytest.mark.parametrize(
    "text",
    [
        "Rsum of all grants",
        "RSU granted",
        "1% rise",
        "Owned 100%",
        "Taken on account of a merger",
        "Director number (DIN)",
        "500 bonds of \u20b910 per share, fully paid",
    ],
)
def test_a_text_without_a_unit(text: str) -> None:
    assert named_unit(text) is None


@pytest.mark.parametrize("line", ["%", "\u20b9", "(INR)", "All loans in US$ are secured"])
def test_a_line_that_is_no_unit_line(line: str) -> None:
    assert read_unit(line) is None


def test_a_scale_in_the_plural() -> None:
    unit = read_unit("(In \u20b9 crores)")

    assert unit
    assert (unit.scale, unit.multiplier) == ("crore", Decimal(10_000_000))


@pytest.mark.parametrize(
    ("label", "unit"),
    [
        ("Paid for 4,800 equity shares", None),
        ("Shares issued to the staff", None),
        ("Paid as per section 5", None),
        ("Bonds of \u20b910 per share", None),
        ("Pay due to employees", None),
        ("Employees", "unknown"),
    ],
)
def test_a_label_that_may_count_something(label: str, unit: str | None) -> None:
    result = with_unit(printed([HEADER, [label, "5", "7"]]))

    assert overrides(result) == {"5": unit, "7": unit}


def test_a_count_in_a_table_of_percentages_is_a_percentage() -> None:
    result = with_unit(printed([HEADER, ["Employees", "5", "7"]]), "(In %)")

    assert overrides(result) == {"5": None, "7": None}


def test_a_row_and_a_column_with_different_measures() -> None:
    rows = [
        ["Name", "No. of meetings", "2026"],
        ["Number of guests", "5", "6"],
        ["% there", "7", ""],
    ]

    assert overrides(with_unit(printed(rows))) == {"5": "number", "6": "number", "7": "unknown"}


def test_a_row_with_its_own_measure_in_a_section_with_another() -> None:
    rows = [HEADER, ["Energy (in GJ)", "", ""], [INDENT + "Water (in kilolitres)", "5", "7"]]

    assert set(overrides(with_unit(printed(rows))).values()) == {"kilolitres"}


def test_a_currency_after_another_in_a_value() -> None:
    result = with_unit(printed([HEADER, ["Rate", "1 USD = \u20b983", "7"], ["Fee", "5", "6"]]))

    assert overrides(result)["1 USD = \u20b983"] == "unknown"
