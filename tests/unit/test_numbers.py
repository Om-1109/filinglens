"""Every number format and trap of docs/phase1-spec.md section 5."""

from decimal import Decimal

import pytest

from filinglens.numbers import joined_values, parse_value


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("0", "0"),
        ("7", "7"),
        ("1234", "1234"),
        ("0.50", "0.50"),
        ("1,234", "1234"),
        # Indian and western grouping
        ("1,23,456.78", "123456.78"),
        ("1,234,567.89", "1234567.89"),
        ("12,34,56,789", "123456789"),
        ("4,15,32,63,455", "4153263455"),
        ("411,28,14,745", "4112814745"),  # 411 crore: only the crores may have three digits
        # currency
        ("₹1,234", "1234"),
        ("` 1,234", "1234"),  # the rupee sign of many Indian PDFs
        ("Rs. 1,23,456", "123456"),
        ("US$ 5.25", "5.25"),
        # negative
        ("(123)", "-123"),
        ("( 1,23,456 )", "-123456"),
        ("₹ (45)", "-45"),
        ("(₹45)", "-45"),
        ("-45.5", "-45.5"),
        ("\u22121,234", "-1234"),  # a real minus sign
        ("-₹45", "-45"),
        ("₹-45", "-45"),
        ("+45", "45"),
        # percentages keep the printed number
        ("51.6%", "51.6"),
        ("51.6 %", "51.6"),
        ("(3.6)%", "-3.6"),
        ("(3.6%)", "-3.6"),
    ],
)
def test_reads_a_number(text: str, value: str) -> None:
    result = parse_value(text)

    assert result is not None
    assert result.kind == "number"
    assert isinstance(result.value, Decimal)  # never a float
    assert result.value == Decimal(value)
    assert str(result.value) == value  # with every printed decimal


@pytest.mark.parametrize("text", ["-", "\u2013", "\u2014", "\u2212", "--", " - "])
def test_a_dash_is_never_zero(text: str) -> None:
    result = parse_value(text)

    assert result is not None
    assert (result.kind, result.value) == ("dash", None)


@pytest.mark.parametrize(
    "text",
    [
        *("NA", "N.A.", "N.A", "N/A", "n.a.", "Nil", "NIL", "nil"),
        *("Not available", "Not applicable"),
    ],
)
def test_not_available(text: str) -> None:
    result = parse_value(text)

    assert result is not None
    assert (result.kind, result.value) == ("not_available", None)


@pytest.mark.parametrize(
    "text",
    [
        # bad grouping
        "1,2,34",
        "12,34",
        "1,23,45",
        "1234,567",
        "1,23,4567",
        "1,23,456,789",
        "123,45,678",
        "0,123",
        "1,,234",
        # footnote marks, also a raised one: 123 with mark 1 is not 1231
        "123*",
        "123¹",
        "10,117 (1)",
        "10,117(1)",
        "123 #",
        "-*",
        "NA*",
        # joined values
        "31 -",
        "- 9",  # a dash and a 9, not minus 9
        "12.9 13.2",
        "- -",
        # incomplete or not an amount
        "(123",
        "123)",
        "-(5)",
        "-₹-5",
        "12.",
        ".5",
        "1.2.3",
        "2018-19",
        "1-1,000",
        "00041245",  # a director's number
        "31,",
        # its own unit would be lost
        "0.15 crore",
        "1 EUR = 105.47",
        "१२३",
        # only a mark, often for an amount that is too small to print
        "*",
        "#",
        "(-)",
    ],
)
def test_a_doubtful_value_is_unparsed(text: str) -> None:
    result = parse_value(text)

    assert result is not None
    assert (result.kind, result.value) == ("unparsed", None)


@pytest.mark.parametrize(
    "text",
    [
        *("", "  ", "Revenue", "5 years", "May 22, 2026", "CIN L99999", "=", "%", "₹", "crore)"),
        *("1e5", "mango@fruit.example"),
    ],
)
def test_text_is_no_value(text: str) -> None:
    assert parse_value(text) is None


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("12.9 13.2", 2),
        ("31 -", 2),
        ("- -", 2),
        ("(271) (346)", 2),
        ("(13) -", 2),
        ("₹ 1,330 crore 52.2%", 2),
        ("1,234", 1),
        ("₹ 1,234", 1),
        ("10,117 (1)", 1),  # a footnote mark is no second value
        ("Bengaluru 560 100", 0),
        ("1 EUR = 105.47", 0),
        ("1, 1", 0),
        ("", 0),
    ],
)
def test_counts_values_that_share_a_cell(text: str, count: int) -> None:
    assert joined_values(text) == count
