"""The evaluation questions. Every rule has a case that passes and one that fails."""

import json
from typing import Any

import pytest

from filinglens.evalset import QUESTIONS_PATH, EvalCheck, Filing, check_questions

# (text, raw_text) of the pages of one made-up filing. Page 3 lost a sentence and a hyphen at the
# end of a line when it was parsed. U+FFFE is how pdfium marks that hyphen.
PAGES = {
    1: ("Fakeco sold 1,234 widgets in fiscal 2024.", ""),
    2: (
        "Revenue\t1,234\t1,111\nIt grew 5 \u2013 6%, the \u201cbest\u201d year. A 12\u2033 pipe.\n"
        "Fakeco\u2019s \u2018own\u2019 loss \u2212 7 \u2014 small.\n\u00b7 No. 8.5, page 9.",
        "",
    ),
    3: ("A longterm plan.", "\x07The board met\r\nfour times. A long\ufffeterm plan."),
}


def find_filing(doc_key: str) -> Filing | None:
    return {"fakeco-ar-fy2024": Filing("FAKECO", 3), "shamco-ar-fy2024": Filing("SHAMCO", 1)}.get(
        doc_key
    )


def read_page(doc_key: str, page: int) -> tuple[str, str]:
    return PAGES[page]


def check(*questions: dict[str, Any] | str, encoding: str = "utf-8") -> EvalCheck:
    lines = [q if isinstance(q, str) else json.dumps(q, ensure_ascii=False) for q in questions]
    return check_questions("\n".join(lines).encode(encoding), find_filing, read_page)


def evidence(**changes: Any) -> dict[str, Any]:
    return {"doc_key": "fakeco-ar-fy2024", "page": 1, "quote": "sold 1,234 widgets"} | changes


def question(**changes: Any) -> dict[str, Any]:
    return {
        "id": "q001",
        "question": "How many widgets did Fakeco sell in fiscal 2024?",
        "type": "single_fact",
        "split": "dev",
        "expected_answer": "1,234 widgets",
        "numeric": {"value": "1234", "unit": "widgets", "basis": "unknown"},
        "evidence": [evidence()],
        "unanswerable_reason": None,
        "notes": None,
    } | changes


def unanswerable(**changes: Any) -> dict[str, Any]:
    return (
        question(
            id="q002",
            type="unanswerable",
            expected_answer=None,
            numeric=None,
            evidence=[],
            unanswerable_reason="The filing gives no forecast.",
        )
        | changes
    )


def test_valid_questions_are_counted() -> None:
    both = [evidence(), evidence(doc_key="shamco-ar-fy2024")]
    result = check(
        question(),
        unanswerable(split="test"),
        question(id="q003", type="comparison", numeric=None, evidence=both, notes="two filings"),
    )

    assert (result.errors, result.warnings, len(result.questions)) == ([], [], 3)
    assert result.counts == {
        "type": {"single_fact": 1, "unanswerable": 1, "comparison": 1},
        "split": {"dev": 2, "test": 1},
        "company": {"FAKECO": 2, "SHAMCO": 1, "no evidence": 1},
    }


def test_an_empty_file_is_valid() -> None:
    assert check("").errors == check("", "  ").errors == []


def test_every_error_is_reported_with_its_line() -> None:
    wrong_quote = question(id="q005", evidence=[evidence(page=2)])
    result = check(
        question(), "", "{not json", question(id="q004", type="guess", split="train"), wrong_quote
    )

    lines = [error.split(":")[0] for error in result.errors]
    assert lines == ["line 3", "line 4", "line 4", "line 5"]
    assert len(result.questions) == 1
    assert result.counts == {
        "type": {"single_fact": 1},
        "split": {"dev": 1},
        "company": {"FAKECO": 1},
    }


def test_a_line_in_another_encoding_is_an_error_of_that_line() -> None:
    result = check(question(), question(id="q002", notes="5 \u2013 6"), encoding="cp1252")

    assert [error[:21] for error in result.errors] == ["line 2: Invalid JSON:"]


def test_a_byte_order_mark_is_no_error() -> None:
    # Some editors write one at the start of the file.
    assert check(question(), encoding="utf-8-sig").errors == []


def without(name: str) -> dict[str, Any]:
    return {key: value for key, value in question().items() if key != name}


@pytest.mark.parametrize("name", question())
def test_every_field_must_be_there(name: str) -> None:
    assert check(without(name)).errors == [f"line 1: {name}: Field required"]


@pytest.mark.parametrize(
    ("wrong", "expected"),
    [
        ("[]", "Input should be an object"),
        (question(answer="?"), "answer: Extra inputs"),
        (question(id="Q001"), "id: String should match"),
        (question(id="q1"), "id: String should match"),
        (question(id="q0001"), "id: String should match"),
        (question(id="xq001"), "id: String should match"),
        (question(id="q001\n"), "id: String should match"),
        (question(question="  "), "question: must not be blank"),
        (question(expected_answer=""), "expected_answer: must not be blank"),
        (question(expected_answer="\u200b"), "expected_answer: must not be blank"),
        (question(type="opinion"), "type: Input should be"),
        (question(split="train"), "split: Input should be"),
        (question(numeric={"value": 1234, "unit": "x", "basis": "unknown"}), "numeric.value"),
        *(
            (question(numeric={"value": value, "unit": "x", "basis": "unknown"}), "numeric.value")
            for value in ("1,234", "1e3", "", "-", ".5", "5.", "+5", "\u0663", "1234\n", "NaN")
        ),
        (question(numeric={"value": "1", "unit": "", "basis": "unknown"}), "numeric.unit"),
        (question(numeric={"value": "1", "unit": "x", "basis": "both"}), "numeric.basis"),
        (question(numeric={"value": "1", "unit": "x"}), "numeric.basis: Field required"),
        (question(numeric=question()["numeric"] | {"scale": "x"}), "numeric.scale: Extra inputs"),
        (question(evidence=[evidence(page=0)]), "evidence.0.page"),
        (question(evidence=[evidence(page="1")]), "evidence.0.page"),
        (question(evidence=[evidence(quote=" ")]), "evidence.0.quote: must not be blank"),
        (question(evidence=[evidence(quote="\x07")]), "evidence.0.quote: must not be blank"),
        (question(evidence=[evidence(line=3)]), "evidence.0.line: Extra inputs"),
        # Postgres takes no NUL, and nothing in the file may write a line of its own.
        (question(evidence=[evidence(doc_key="fakeco\0")]), "evidence.0.doc_key: String should"),
        (question(**{"a\nerror: line 9": 1}), r"line 1: a\nerror: line 9: Extra inputs"),
    ],
)
def test_a_wrong_field_is_an_error(wrong: dict[str, Any] | str, expected: str) -> None:
    result = check(wrong)

    assert [expected in error for error in result.errors] == [True], result.errors
    assert result.questions == []


@pytest.mark.parametrize(
    ("once", "twice", "name"),
    [
        ('"split": "dev"', '"split": "test", "split": "dev"', "split"),
        ('"page": 1', '"page": 9, "page": 1', "page"),
        ('"value": "1234"', '"value": "9", "value": "1234"', "value"),
    ],
)
def test_a_field_that_is_there_twice_is_an_error(once: str, twice: str, name: str) -> None:
    line = json.dumps(question())
    assert once in line

    result = check(line.replace(once, twice))

    assert (result.errors, result.questions) == ([f"line 1: {name} is there twice"], [])


@pytest.mark.parametrize("value", ["0", "-12.50", "1234567890123456789.01"])
def test_a_number_is_a_decimal_string(value: str) -> None:
    numeric = {"value": value, "unit": "\u20b9 crore", "basis": "consolidated"}

    assert check(question(numeric=numeric)).errors == []


def test_an_id_is_used_once() -> None:
    assert check(question(), question(id="q002")).errors == []
    assert check(question(), question()).errors == ["line 2: id q001 is already on line 1"]


@pytest.mark.parametrize(
    ("wrong", "expected"),
    [
        (question(expected_answer=None), "expected_answer is missing"),
        (question(evidence=[]), "evidence is missing"),
        (question(unanswerable_reason="?"), "only an unanswerable question has a reason"),
        (unanswerable(evidence=[evidence()]), "an unanswerable question has no evidence"),
        (unanswerable(expected_answer="?"), "an unanswerable question has no expected_answer"),
        (unanswerable(numeric=question()["numeric"]), "an unanswerable question has no numeric"),
        (unanswerable(unanswerable_reason=None), "unanswerable_reason is missing"),
    ],
)
def test_the_answer_fits_the_type(wrong: dict[str, Any], expected: str) -> None:
    assert check(wrong).errors == [f"line 1: {expected}"]


def test_the_filing_and_the_page_exist() -> None:
    assert check(question(evidence=[evidence(doc_key="noco-ar-fy2024")])).errors == [
        "line 1: noco-ar-fy2024 is not an indexed filing"
    ]
    assert check(question(evidence=[evidence(page=4)])).errors == [
        "line 1: fakeco-ar-fy2024 has 3 pages, not 4"
    ]


@pytest.mark.parametrize(
    "quote",
    [
        "Revenue 1,234 1,111",  # a table: the cells are separated by tabs
        "Revenue 1,234 1,111 It grew",  # over a line break
        "5 - 6%",  # another dash
        'the "best" year',  # other quotation marks
        'A 12" pipe',  # the sign for inches
        "\uff11,\uff12\uff13\uff14",  # wide digits: NFKC makes them normal ones
        "Fakeco's 'own' loss - 7 - small",  # apostrophe, minus and long dash
        "\u2022No. 8.5",  # docling writes another bullet, and a space after it
        "8.5, page 9",  # the comma and the last point are not part of a number
    ],
)
def test_a_quote_may_be_typed_differently(quote: str) -> None:
    result = check(question(evidence=[evidence(page=2, quote=quote)]))

    assert (result.errors, result.warnings) == ([], [])


@pytest.mark.parametrize(
    "quote",
    [
        "1,235",
        "revenue 1,234",
        "Revenue1,234",
        "sold 1,234 widgets",
        # Its first or last number goes on.
        "Revenue 1,23",
        "Revenue 1",
        "234 1,111",
        "No. 8",
        "No. 8.",
        "5, page",
        ".5, page",
    ],
)
def test_a_quote_must_be_on_its_page(quote: str) -> None:
    result = check(question(evidence=[evidence(page=2, quote=quote)]))

    assert result.errors == [f"line 1: the quote is not on page 2 of fakeco-ar-fy2024: {quote!r}"]


@pytest.mark.parametrize(
    "quote",
    ["The board met four times.", "A long-term plan.", "A long-\nterm plan."],  # typed or copied
)
def test_a_quote_that_only_the_pdf_has_is_a_warning(quote: str) -> None:
    result = check(question(evidence=[evidence(page=3, quote=quote)]))

    assert result.errors == []
    assert result.warnings == [
        f"line 1: the parser lost this text on page 3 of fakeco-ar-fy2024: {quote!r}"
    ]


def test_a_line_separator_inside_a_string_is_no_new_line() -> None:
    assert check(question(notes="a\u2028b"), question(id="q002")).errors == []


def test_no_fake_question_is_in_the_real_file() -> None:
    # Only the owner writes questions, and the example in docs/evals.md is easy to copy.
    assert "fakeco" not in QUESTIONS_PATH.read_text(encoding="utf-8").casefold()
