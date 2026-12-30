"""Which unit a text names. Pure functions: no files, no database.

A label, a heading or a unit line may name a unit. UNKNOWN means that the text speaks of a unit
but does not say clearly that it is the unit of the value.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from filinglens.numbers import CURRENCY, SCALE

_SCALES = {"c": "crore", "l": "lakh", "m": "million", "b": "billion", "t": "thousand"}
_MULTIPLIERS = {"lakh": 100_000, "crore": 10_000_000, "million": 1_000_000}
_SCALE = rf"(?:{SCALE}(?![a-z])\.?|['\u2018\u2019]?000['\u2019]?s?(?![a-z0-9]))"
_RUPEES = re.compile(r"₹|`|Rs\.?|INR|rupees", re.IGNORECASE)
_DOLLARS = re.compile(r"US\$|USD|\$", re.IGNORECASE)

# "(In ₹ crore, except per share data)". Only the main part names the unit.
_UNIT = re.compile(
    r"\(?\s*(?:(?:all )?(?:amounts?|figures)(?: are)? )?(?P<main>"
    rf"(?:{CURRENCY}\s*)?(?<![a-z])in\s+(?:{CURRENCY}\s*{_SCALE}?|{_SCALE}|rupees|%)"
    rf"|(?<![a-z]){CURRENCY}\s*{_SCALE})"
    r"\s*(?:$|\)|(?P<rest>(?:[,;]|except|unless)[^()]*)\)?)",
    re.IGNORECASE,
)
# A line with nothing but such words is about a unit, also if it is cut or not understood.
_UNIT_WORDS = re.compile(
    rf"\W*(?:(?:in|all|amounts?|figures|are|and|rupees|dollars|{CURRENCY}|{_SCALE}|%)"
    r"[\s(),;:/&.]*)+(?:(?:except|unless)\b.*)?",
    re.IGNORECASE,
)
_ONLY_CURRENCY = re.compile(
    rf"\(\s*(?P<main>{CURRENCY})\s*\)|^\s*(?P<bare>{CURRENCY})\s*$", re.IGNORECASE
)
_AMOUNT = rf"{CURRENCY}\s*[0-9][0-9,.]*(?:/-)?"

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
    r"\bEPS\b|\b(?:earnings?|profit|loss|dividends?|(?:book|face|nominal|par) value|price)\)?"
    rf" per {_SHARE}\b|\((?:in\s+)?{CURRENCY}\s*per {_SHARE}\)",
    re.IGNORECASE,
)
_PER_OTHER = re.compile(rf"\(\s*(?:in\s+)?({CURRENCY}[^()0-9]*\bper\b[^()]*)\)", re.IGNORECASE)
# "₹10 per share" describes the shares, not the value.
_PRICE = re.compile(rf"{_AMOUNT}(?:\s+per\s+{_SHARE})?", re.IGNORECASE)
_FACE_VALUE = re.compile(r"\W*(?:[a-z0-9]\)\s*)?(?:face|nominal|par) value\b", re.IGNORECASE)
_BASIC_OR_DILUTED = re.compile(r"\W*(?:[a-z0-9]\)\s*)?(?:basic|diluted)\b", re.IGNORECASE)

_COUNT = re.compile(
    r"^\W*(?:(?:total|average|aggregate|net)\s+)*(?:number|nos?\.?|count)\s+of\b"
    r"|^\W*(?:number|nos?\.?)\W*(?:\([^()]*\)\W*)?$|\bhead-?\s?count\b"
    r"|\(\s*(?:in\s+)?(?:numbers?|nos?\.?)\s*\)",
    re.IGNORECASE,
)
_MEASURE = (
    r"days|months|years|hours|hrs|times|x|bps|basis points|units"
    r"|(?:million |metric )?tonnes|MTPA|MT|kgs?|kms?|kilolit(?:re|er)s|lit(?:re|er)s|KL"
    r"|[kMG]Wh?|[GTM]J|(?:giga|tera)?joules|acres|sq\.? ?(?:ft|feet|m|metres|meters)\.?"
)
# Not "Due in 12 months": that is a time, and the value is money.
_IS_MEASURE = re.compile(
    rf"\(\s*(?:in\s+)?(?P<unit>{_MEASURE})\s*\)|\bin\s+(?P<end>{_MEASURE})\W*$"
    r"|(?<![0-9])(?<![0-9][\s-])\b(?P<word>ratio|bps|basis points)\b"
    r"|\b(?:receivables?|payables?|inventory|sales|capital)\s+(?P<time>days)\W*$",
    re.IGNORECASE,
)
# It may count people or shares, or be a rate: no unit for certain.
_MAYBE_COUNT = re.compile(
    r"\b(?:number|nos?\.)\s+of\b|^\W*shares\W*$|\(\s*in\s+[^()0-9]+\)"
    r"|(?<!as )\bper\s+(?!cent\b|annum\b|the\b)[a-z]"
    r"|^\W*(?:(?!(?:to|from|of|for|by|with|on|and|or)\b)[\w'-]+\s+){0,4}(?:employees|workers"
    r"|staff|persons|people|customers|clients|shareholders|branches|offices|stores|outlets)"
    r"\W*(?:\([^()]*\)\W*)?$",
    re.IGNORECASE,
)
_MONEY_WORDS = re.compile(
    r"\b(?:profit|loss|revenues?|income|expenses?|costs?|sales|tax(?:es)?|assets|amount|cash"
    r"|liabilit(?:y|ies))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Unit:
    raw: str  # as printed, or "%", "per share", "shares", "number" or "unknown"
    is_money: bool = False
    currency: str | None = None  # None if the text names none
    scale: str | None = None  # crore, lakh, million, billion or thousand

    @property
    def multiplier(self) -> Decimal | None:
        multiplier = _MULTIPLIERS.get(self.scale or "")
        return None if multiplier is None else Decimal(multiplier)

    @property
    def is_cut(self) -> bool:
        """Such as "(In ₹", with "crore)" in the next heading."""
        return self.is_money and "(" in self.raw and ")" not in self.raw

    def differs_from(self, other: "Unit") -> bool:
        """Whether the two cannot be the same unit."""
        if not (self.is_money and other.is_money):
            return self != other
        currencies = {self.currency, other.currency} - {None}
        return self.scale != other.scale or len(currencies) > 1


PERCENT = Unit("%")
PER_SHARE = Unit("per share")
UNKNOWN = Unit("unknown")


def read_unit(line: str) -> Unit | None:
    """The unit of a line that starts with one, such as "(In ₹ crore)"."""
    if match := _UNIT.match(line):
        unit = _to_unit(match)
        return UNKNOWN if unit.is_cut else unit
    if _IS_MEASURE.fullmatch(line.strip()) or re.fullmatch(
        r"\(in (?:numbers|nos\.?)\)", line, re.I
    ):
        return Unit(line.strip())
    has_unit = re.search(_SCALE, line, re.IGNORECASE) or (
        re.search(r"\bin\b", line, re.IGNORECASE) and re.search(rf"{CURRENCY}|%", line)
    )
    return UNKNOWN if has_unit and _UNIT_WORDS.fullmatch(line) else None


def unit_of_value(
    raw: str,
    label: str,
    sections: Sequence[tuple[str, bool]],
    headings: Sequence[tuple[str, Unit | None]],
    table_unit: Unit | None,
) -> Unit | None:
    """The own unit of a value; None if it has none, so that the unit of the table applies.

    `sections` has the titles over the row, outermost first, and whether each surely applies.
    `headings` has the headings over the column from top to bottom, and the unit of each.
    """
    if "%" in raw:
        return PERCENT
    row, column = _unit_of_row(label, sections), _unit_of_column(headings, table_unit)
    if row is None or column is None or not row.differs_from(column):
        own = column or row
    elif column == PERCENT:
        own = PERCENT  # a column of percentages stays one
    elif column.is_money and not row.is_money:
        own = row  # "Dividend per share" may stand in a column of money
    else:
        own = UNKNOWN
    texts = (label, *(title for title, _ in sections), *(heading for heading, _ in headings))
    if own is None and table_unit and table_unit.is_money and any(map(_may_count, texts)):
        own = UNKNOWN
    elif own and own.is_money and table_unit:
        if not own.differs_from(table_unit):
            own = None
        elif own.scale is None and (table_unit == UNKNOWN or "(" not in own.raw):
            own = UNKNOWN  # "₹" over a column does not say whether crores are meant
    mark = re.search(CURRENCY, raw, re.IGNORECASE)
    return UNKNOWN if mark and not _fits(_currency(mark[0]), own or table_unit) else own


def _unit_of_row(label: str, sections: Sequence[tuple[str, bool]]) -> Unit | None:
    row = named_unit(label)
    # A row "Basic (₹)" can only mean what the title says is basic.
    is_basic = _BASIC_OR_DILUTED.match(label) is not None
    if row is None or (is_basic and row.is_money):
        for title, is_sure in reversed(sections):
            if unit := named_unit(title):
                # "Profit" under the title "Earnings per share" is no amount per share.
                is_other = not unit.is_money and _MONEY_WORDS.search(label)
                return unit if is_basic or (is_sure and not is_other) else UNKNOWN
    return row


def _unit_of_column(
    headings: Sequence[tuple[str, Unit | None]], table_unit: Unit | None
) -> Unit | None:
    units = [unit for _, unit in headings if unit]
    joined = named_unit(" ".join(text for text, _ in headings))
    if not units:
        return joined  # such as "Dividend" over "per share"
    nearest = units[-1]
    if nearest.is_cut:
        if joined and not joined.is_cut:
            return joined
        is_of_table = table_unit and _close(table_unit.raw).startswith(_close(nearest.raw))
        return None if is_of_table else UNKNOWN
    if nearest != PERCENT and any(not unit.is_money and unit != nearest for unit in units):
        return UNKNOWN
    return nearest


def named_unit(text: str) -> Unit | None:
    """The unit that a label, a section title or a heading gives to its values."""
    text = " ".join(text.split())
    matches = [
        match
        for match in _UNIT.finditer(text)
        if match["main"][-1] != "%"
        # "Loans in rupees" may be about the loans, not about the unit.
        and (_is_apart(text, match) or re.search(_SCALE, match["main"], re.IGNORECASE))
    ]
    words = text
    for match in reversed(matches):
        words = f"{words[: match.start()]}, {words[match.end() :]}"
    words = words.strip(" ,")
    if _IS_PERCENT.search(words):
        return PERCENT
    units = [_to_unit(match) for match in matches]
    counted = _counted(words)
    if counted and any(unit.scale for unit in units):
        # "Profit for basic earnings per share (₹ crore)" is money. "Shares (in lakhs)" are not.
        counted = None if counted == PER_SHARE else UNKNOWN
    if counted:
        return counted
    words = _PRICE.sub(" ", words)
    units = units or [_to_unit(match) for match in _ONLY_CURRENCY.finditer(words)]
    currencies = {_currency(name) for name in re.findall(CURRENCY, text, re.IGNORECASE)}
    if units:
        is_clear = len(currencies) < 2 and not any(map(units[0].differs_from, units))
        return units[0] if is_clear else UNKNOWN
    return UNKNOWN if re.search(CURRENCY, words, re.IGNORECASE) else None


def _counted(words: str) -> Unit | None:
    """The unit of a text that counts or measures something else than money."""
    if _HAS_PERCENT.search(words):
        return UNKNOWN
    if _SHARE_COUNT.search(words):
        return Unit("shares")
    if per_share := _PER_SHARE.search(words):
        is_price = re.match(rf"\W*{_AMOUNT}", words[per_share.end() :], re.IGNORECASE)
        return UNKNOWN if is_price else PER_SHARE
    if per_other := _PER_OTHER.search(words):
        return Unit(per_other[1].strip())
    if _FACE_VALUE.match(words):
        return UNKNOWN
    if _COUNT.search(words):
        return Unit("number")
    measure = _IS_MEASURE.search(words)
    return Unit(next(filter(None, measure.groups()))) if measure else None


def _may_count(text: str) -> bool:
    words = _PRICE.sub(" ", _UNIT.sub(" ", " ".join(text.split())))
    return _MAYBE_COUNT.search(words) is not None


def _fits(currency: str, unit: Unit | None) -> bool:
    if unit is None or unit == UNKNOWN:
        return False
    return unit.currency in (None, currency) if unit.is_money else "per " in unit.raw


def _close(text: str) -> str:
    return "".join(text.split())


def _currency(name: str) -> str:
    return "INR" if _RUPEES.fullmatch(name) else "USD" if _DOLLARS.fullmatch(name) else name


def _is_apart(text: str, match: re.Match[str]) -> bool:
    before = text[: match.start()].rstrip()
    return match[0].startswith("(") or not before or before[-1] in "(,;:-"


def _to_unit(match: re.Match[str]) -> Unit:
    main, raw = match["main"] or match[0], match[0].strip()
    if "%" in main:
        return Unit(raw)
    # "(₹ in crore, US$ in million)" names two units; what follows "except" is none.
    rest = match.groupdict().get("rest") or ""
    if not re.search("except|unless", rest) and re.search(rf"{CURRENCY}|{_SCALE}", rest):
        return UNKNOWN
    scale = re.search(rf"(?<![a-z]){_SCALE}", main, re.IGNORECASE)
    currency = re.search(rf"{CURRENCY}|rupees", main, re.IGNORECASE)
    return Unit(
        raw,
        is_money=True,
        currency=_currency(currency[0]) if currency else None,
        scale=_SCALES.get(scale[0][0].lower(), "thousand") if scale else None,
    )
