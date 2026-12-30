"""Which unit a text names. Pure functions: no files, no database.

A label, a heading or a unit line may name a unit. UNKNOWN means that the text speaks of a unit
but does not say clearly that it is the unit of the value.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from filinglens.numbers import CURRENCY, SCALE

_MULTIPLIERS = {"lakh": 100_000, "lac": 100_000, "cr": 10_000_000, "m": 1_000_000}
_RUPEES = re.compile(r"₹|`|Rs\.?|INR|rupees", re.IGNORECASE)
_DOLLARS = re.compile(r"US\$|USD|\$", re.IGNORECASE)

# "(In ₹ crore, except per share data)". Only the main part names the unit.
_UNIT = re.compile(
    r"\(?\s*(?:(?:all )?(?:amounts?|figures)(?: are)? )?(?P<main>"
    rf"(?:{CURRENCY}\s*)?(?<![a-z])in\s+(?:{CURRENCY}\s*{SCALE}?|{SCALE}|rupees|%)"
    rf"|(?<![a-z]){CURRENCY}\s*{SCALE})"
    r"\s*(?:$|\)|(?:[,;]|except|unless)[^()]*\)?)",
    re.IGNORECASE,
)
_ONLY_CURRENCY = re.compile(rf"\(\s*(?P<main>{CURRENCY})\s*\)", re.IGNORECASE)

# Not "5% bonds", and not the "%" of "(In ₹ crore, except %)".
_PERCENT = r"(?<![0-9])(?<![0-9]\s)(?<!except )(?:%|\bper ?cent(?:age)?\b)"
_IS_PERCENT = re.compile(
    rf"(?:(?:^|[(\[,;:)\]-])\s*|\b(?:in|as|as an?)\s+){_PERCENT}"
    r"|(?<![0-9])(?<![0-9]\s)(?<!except )(?:%|\bpercentage\b)\s*(?:$|[()\[\],;:*#])",
    re.IGNORECASE,
)
_HAS_PERCENT = re.compile(_PERCENT, re.IGNORECASE)
_SHARE = r"(?:equity |ordinary )?share"
_SHARE_COUNT = re.compile(
    rf"\(in shares\)|\b(?:number|nos?\.?) of {_SHARE}s\b"
    rf"|\bweighted average (?:number|{_SHARE}s)\b.*\bshares\b|\bweighted average {_SHARE}s\b",
    re.IGNORECASE,
)
_PER_SHARE = re.compile(
    r"\bEPS\b|\b(?:earnings|profit|loss|dividends?|(?:book|face|nominal|par) value|price)\)?"
    rf" per {_SHARE}\b|\((?:in\s+)?{CURRENCY}\s*per {_SHARE}\)",
    re.IGNORECASE,
)
_FACE_VALUE = re.compile(r"\W*(?:[a-z0-9]\)\s*)?(?:face|nominal|par) value\b", re.IGNORECASE)
_BASIC_OR_DILUTED = re.compile(r"\W*(?:[a-z0-9]\)\s*)?(?:basic|diluted)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Unit:
    raw: str  # as printed, or "%", "per share", "shares" or "unknown"
    is_money: bool = False
    currency: str | None = None  # None if the text names none
    scale: str | None = None  # a key of _MULTIPLIERS, or a word such as thousand

    @property
    def multiplier(self) -> Decimal | None:
        multiplier = _MULTIPLIERS.get(self.scale or "")
        return None if multiplier is None else Decimal(multiplier)

    @property
    def is_cut(self) -> bool:
        """Such as "(In ₹", with "crore)" in the next heading."""
        return self.is_money and "(" in self.raw and ")" not in self.raw

    def differs_from(self, other: "Unit") -> bool:
        """Whether two units of money cannot be the same."""
        if not (self.is_money and other.is_money):
            return False
        currencies = {self.currency, other.currency} - {None}
        return self.scale != other.scale or len(currencies) > 1


PERCENT = Unit("%")
UNKNOWN = Unit("unknown")


def read_unit(line: str) -> Unit | None:
    """The unit of a line that starts with one, such as "(In ₹ crore)"."""
    match = _UNIT.match(line)
    return None if match is None else _to_unit(match)


def unit_of_value(
    raw: str,
    label: str,
    sections: Sequence[tuple[str, bool]],
    headings: Sequence[str],
    table_unit: Unit | None,
) -> str | None:
    """The unit_override: the unit of a value whose row or column names its own.

    `sections` has the titles over the row, outermost first, and whether each surely applies.
    """
    if "%" in raw:
        return PERCENT.raw
    row = _named(label)
    # A row "Basic (₹)" can only mean what the title says is basic.
    is_basic = _BASIC_OR_DILUTED.match(label) is not None
    if row is None or (is_basic and row.is_money):
        for title, is_sure in reversed(sections):
            if unit := _named(title):
                row = unit if is_sure or is_basic else UNKNOWN
                break
    column = next((unit for text in reversed(headings) if (unit := _named(text))), None)
    if column is not None and column.is_cut:
        rest = _named(" ".join(headings))
        is_of_table = table_unit is not None and _close(table_unit.raw).startswith(
            _close(column.raw)
        )
        column = rest if rest and not rest.is_cut else None if is_of_table else UNKNOWN
    own = [
        unit
        for unit in (row, column)
        if unit is not None
        and not (table_unit and unit.is_money and not unit.differs_from(table_unit))
    ]
    if PERCENT in own:
        return PERCENT.raw
    if len(own) == 2 and own[0] != own[1]:
        # A row such as "Dividend per share" may stand in a column of money.
        return own[0].raw if own[1].is_money and not own[0].is_money else UNKNOWN.raw
    return own[0].raw if own else None


def _named(text: str) -> Unit | None:
    """The unit that a label, a section title or a heading gives to its values."""
    text = " ".join(text.split())
    units = [
        match
        for match in _UNIT.finditer(text)
        if match["main"][-1] != "%"
        # "Loans in rupees" may be about the loans, not about the unit.
        and (_is_apart(text, match) or re.search(SCALE, match["main"], re.IGNORECASE))
    ]
    words = text
    for match in reversed(units):
        words = f"{words[: match.start()]}, {words[match.end() :]}"
    words = words.strip(" ,")
    if _IS_PERCENT.search(words):
        return PERCENT
    if _HAS_PERCENT.search(words):
        return UNKNOWN
    if _SHARE_COUNT.search(words):
        return Unit("shares")
    if _PER_SHARE.search(words):
        return Unit("per share")
    if _FACE_VALUE.match(words):
        return UNKNOWN
    named = [_to_unit(match) for match in units or _ONLY_CURRENCY.finditer(words)]
    currencies = {_currency(name) for name in re.findall(CURRENCY, text, re.IGNORECASE)}
    if named and (len(currencies) > 1 or any(named[0].differs_from(unit) for unit in named)):
        return UNKNOWN
    return named[0] if named else None


def _close(text: str) -> str:
    return "".join(text.split())


def _currency(name: str) -> str:
    return "INR" if _RUPEES.fullmatch(name) else "USD" if _DOLLARS.fullmatch(name) else name


def _is_apart(text: str, match: re.Match[str]) -> bool:
    before = text[: match.start()].rstrip()
    return match[0].startswith("(") or not before or before[-1] in "(,;:-"


def _to_unit(match: re.Match[str]) -> Unit:
    main = match["main"]
    if "%" in main:
        return Unit(match[0].strip())
    scale = re.search(rf"(?<![a-z]){SCALE}(?![a-z])", main, re.IGNORECASE)
    word = scale[0].lower() if scale else None
    if word:
        word = next((key for key in ("lakh", "lac", "cr", "m") if word.startswith(key)), word)
    currency = re.search(rf"{CURRENCY}|rupees", main, re.IGNORECASE)
    name = _currency(currency[0]) if currency else None
    return Unit(match[0].strip(), is_money=True, currency=name, scale=word)
