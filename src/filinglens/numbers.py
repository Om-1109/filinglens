"""Read one printed value. Pure functions: no files, no database.

A doubtful value is unparsed, never repaired. Nothing here knows the unit: a number is
returned as printed, without "crore" or "%".
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

type ValueKind = Literal["number", "dash", "not_available", "reference", "unparsed"]

# In many Indian PDFs the rupee sign is a backtick shown in a special font.
CURRENCY = r"(?:₹|`|US\$|\$|€|£|(?<![A-Za-z])(?:Rs\.?|INR|USD|EUR|GBP)(?![A-Za-z]))"
SCALE = r"(?:crores?|crs?|lakhs?|lacs?|millions?|mn|billions?|bn|thousands?)"

_DASHES = str.maketrans("\u2010\u2011\u2012\u2013\u2014\u2212", "------")
# [0-9] and not \d, which also accepts the digits of other scripts.
_WESTERN = r"[1-9][0-9]{0,2}(?:,[0-9]{3})+"
# The first group counts crores, so it may have three digits: 411,28,14,745.
_INDIAN = r"(?:[1-9][0-9]?(?:,[0-9]{2})+|[1-9][0-9]{2},[0-9]{2},[0-9]{2}),[0-9]{3}"
# No leading zero: 00041245 is a director's number, not an amount.
_DIGITS = rf"(?:{_INDIAN}|{_WESTERN}|0|[1-9][0-9]*)(?:\.[0-9]+)?"
_NUMBER = re.compile(
    rf"(?P<sign>[-+])?(?:{CURRENCY}\s*)?(?P<minus>-)?(?P<plain>{_DIGITS})\s*%?"
    rf"|(?:{CURRENCY}\s*)?\(\s*(?:{CURRENCY}\s*)?(?P<negative>{_DIGITS})\s*%?\s*\)\s*%?",
    re.IGNORECASE,
)
_DASH = re.compile(rf"(?:{CURRENCY}\s*)?-{{1,3}}")
_NOT_AVAILABLE = re.compile(r"N\.?\s?/?\s?A\.?|Nil|Not (?:available|applicable)", re.IGNORECASE)
_ABSENT = re.compile(r"-|N\.?\s?/?\s?A\b|Nil\b", re.IGNORECASE)
_FOOTNOTE = re.compile(r"\([0-9]{1,2}\)|[*#^@†‡]+")
# Alone in a cell, it may stand for an amount that is too small to print.
_ONLY_A_MARK = re.compile(r"[*#^@†‡]+|\(-\)")
_NOT_WORDS = re.compile(rf"{CURRENCY}|\b(?:{SCALE}|N\.?/?A|Nil)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class PrintedValue:
    kind: ValueKind
    value: Decimal | None = None  # set only for a number


def parse_value(text: str) -> PrintedValue | None:
    """None if the text is empty or has words in it, so that it is no value at all."""
    text = _plain(text)
    if number := _NUMBER.fullmatch(text):
        if number["negative"]:
            return PrintedValue("number", -_decimal(number["negative"]))
        if number["sign"] and number["minus"]:
            return PrintedValue("unparsed")
        value = _decimal(number["plain"])
        return PrintedValue("number", -value if "-" in (number["sign"], number["minus"]) else value)
    if _DASH.fullmatch(text):
        return PrintedValue("dash")
    if _NOT_AVAILABLE.fullmatch(text):
        return PrintedValue("not_available")
    if _ONLY_A_MARK.fullmatch(text):
        return PrintedValue("unparsed")
    if any(map(str.isalpha, _NOT_WORDS.sub("", text))):
        return None
    # isdigit is also true for a raised digit, as in 123 with a footnote mark.
    is_value = any(map(str.isdigit, text)) or _ABSENT.match(text)
    return PrintedValue("unparsed") if is_value else None


def joined_values(text: str) -> int:
    """How many values stand side by side in the text; 0 if anything else is in it.

    A footnote mark after a value is not a second value: "10,117 (1)" is one.
    """
    text = re.sub(rf"({CURRENCY})\s+", r"\1", _plain(text), flags=re.IGNORECASE)
    count = 0
    for token in text.split():
        if re.fullmatch(SCALE, token, re.IGNORECASE) or (count and _FOOTNOTE.fullmatch(token)):
            continue
        value = parse_value(token)
        if value is None or value.kind == "unparsed":
            return 0
        count += 1
    return count


def _plain(text: str) -> str:
    # Not NFKC: it would turn a raised footnote mark into a digit of the number.
    return " ".join(text.translate(_DASHES).split())


def _decimal(digits: str) -> Decimal:
    return Decimal(digits.replace(",", ""))
