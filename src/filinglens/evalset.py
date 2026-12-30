"""The evaluation questions in evals/questions.jsonl: their format and their checks.

Pure functions: the caller gives access to the stored filings. A wrong quote or page would make
every later measurement wrong, so each quote must be found on its page.
"""

import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from filinglens.quality import without_invisible

QUESTIONS_PATH = Path("evals/questions.jsonl")

# What people type differently from what the PDF holds.
_SAME_SIGNS = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032", "'"),
        # NFKC has already made two single ones of the sign for inches.
        **dict.fromkeys('"\u201c\u201d\u201e\u201f', "''"),
    }
)


def _not_blank(value: str) -> str:
    if not without_invisible(value).strip():
        raise ValueError("must not be blank")
    return value


type _Text = Annotated[str, AfterValidator(_not_blank)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Numeric(_Strict):
    # A string, because JSON numbers lose digits: "1234.50", without commas.
    value: Annotated[str, StringConstraints(pattern=r"^-?[0-9]+(\.[0-9]+)?$")]
    unit: _Text
    basis: Literal["consolidated", "standalone", "unknown"]


class Evidence(_Strict):
    doc_key: _Text
    page: Annotated[int, Field(ge=1)]  # the PDF page index, not the printed number
    quote: _Text


class Question(_Strict):
    """One line. Every field must be there; the ones that can be empty are null."""

    id: Annotated[str, StringConstraints(pattern=r"^q[0-9]{3}$")]
    question: _Text
    type: Literal["single_fact", "table_lookup", "comparison", "management_said", "unanswerable"]
    split: Literal["dev", "test"]
    expected_answer: _Text | None
    numeric: Numeric | None
    evidence: list[Evidence]
    unanswerable_reason: _Text | None
    notes: str | None


@dataclass(frozen=True, slots=True)
class Filing:
    company: str  # its symbol
    page_count: int


@dataclass(slots=True)
class EvalCheck:
    questions: list[Question] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    counts: dict[str, Counter[str]] = field(
        default_factory=lambda: {"type": Counter(), "split": Counter(), "company": Counter()}
    )


def check_questions(
    content: bytes,
    find_filing: Callable[[str], Filing | None],
    read_page: Callable[[str, int], tuple[str, str]],
) -> EvalCheck:
    """Check every line and report every error. Only valid questions are counted.

    `find_filing` returns None for a doc_key that is not stored. `read_page` returns the text and
    the raw_text of a page.
    """
    result = EvalCheck()
    first_line: dict[str, int] = {}
    # Bytes, so that a line in another encoding is an error of that line only.
    for number, line in enumerate(content.split(b"\n"), start=1):
        if not line.strip():
            continue
        try:
            question = Question.model_validate_json(line)
        except ValidationError as error:
            result.errors += [f"line {number}: {message}" for message in _messages(error)]
            continue
        errors = _answer_errors(question)
        if first_line.setdefault(question.id, number) != number:
            errors.append(f"id {question.id} is already on line {first_line[question.id]}")
        companies = set()
        for item in question.evidence:
            filing = find_filing(item.doc_key)
            if filing is None:
                errors.append(f"{item.doc_key} is not an indexed filing")
            elif item.page > filing.page_count:
                errors.append(f"{item.doc_key} has {filing.page_count} pages, not {item.page}")
            else:
                companies.add(filing.company)
                text, raw_text = read_page(item.doc_key, item.page)
                place = f"on page {item.page} of {item.doc_key}: {item.quote[:60]!r}"
                if _normalized(item.quote) in _normalized(text):
                    continue
                if _normalized(item.quote) in _normalized(raw_text):
                    result.warnings.append(f"line {number}: the parser lost this text {place}")
                else:
                    errors.append(f"the quote is not {place}")
        result.errors += [f"line {number}: {error}" for error in errors]
        if not errors:
            result.questions.append(question)
            result.counts["type"][question.type] += 1
            result.counts["split"][question.split] += 1
            result.counts["company"].update(companies or {"no evidence"})
    return result


def _answer_errors(question: Question) -> list[str]:
    if question.type != "unanswerable":
        return [
            *(["expected_answer is missing"] if question.expected_answer is None else []),
            *([] if question.evidence else ["evidence is missing"]),
        ]
    given = {
        "evidence": bool(question.evidence),
        "expected_answer": question.expected_answer is not None,
        "numeric": question.numeric is not None,
    }
    errors = [f"an unanswerable question has no {name}" for name, has in given.items() if has]
    if question.unanswerable_reason is None:
        errors.append("unanswerable_reason is missing")
    return errors


def _normalized(text: str) -> str:
    """The same text for every way to type dashes, quotes and spaces."""
    text = unicodedata.normalize("NFKC", without_invisible(text))
    return " ".join(text.translate(_SAME_SIGNS).split())


def _messages(error: ValidationError) -> Sequence[str]:
    messages = []
    for item in error.errors(include_url=False):
        place = ".".join(map(str, item["loc"]))
        text = item["msg"].removeprefix("Value error, ")
        messages.append(f"{place}: {text}" if place else text)
    return messages
