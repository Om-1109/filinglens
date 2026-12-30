"""What the cells of a table mean: title, unit, basis and values. Pure functions.

The cells stay as docling returned them; the values are only an interpretation. A value is
unchecked until the words that the PDF prints prove every part of it: its characters, its row,
column and section, and its unit. Each part without proof is one of its `unchecked_reasons`. A
number that the page contradicts is unparsed. No number is moved or repaired. Section 14 of
docs/phase1-spec.md has the rules.
"""

import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import reduce
from itertools import accumulate, combinations, pairwise, takewhile, zip_longest
from math import inf
from typing import Literal

from filinglens.numbers import CURRENCY, PrintedValue, ValueKind, joined_values, parse_value
from filinglens.printed import (
    SAME_LINE_PT,
    WORD_GAP_PT,
    PrintedTable,
    PrintedWord,
    Segment,
    gap,
    is_above,
    join,
    middle,
    printed_lines,
    same_line,
    segments,
    share_columns,
    union,
)
from filinglens.quality import distance, fold
from filinglens.types import BBox, ParsedPage, TableBlock, TableCell, TextBlock, Word
from filinglens.units import UNKNOWN, Unit, named_unit, read_unit, unit_of_value

type Basis = Literal["consolidated", "standalone", "unknown"]
# What the page does not prove. "sign" is for all characters of the value. "duplicate" means that
# another value in the table has the same description, so that a reader cannot tell them apart.
type Reason = Literal["row", "column", "section", "unit", "sign", "duplicate", "no_text_layer"]
type _Proof = Literal["proven", "unproven", "contradicted"]

INDENT_PT = 3.0
CLOSER_PT = 0.5  # the lines of one label are closer to each other than to others by more than this
CENTRE_PT = 5.0  # from the middle of a centred title to the middle of its table
SPACE_PT = 2.0  # between two words
UNIT_ABOVE_PT = 30.0  # from a unit line to the table below it
SIGNATURE_CHARS = 150  # a longer cell is a sentence that only mentions a director

_PAGE_WIDE = re.compile(r"otherwise", re.IGNORECASE)
_BASIS = re.compile(r"(?<![\w-])(consolidated|standalone)\b", re.IGNORECASE)
# Printed under each statement: "The accompanying notes form an integral part of the ..."
_STATEMENT_NOTE = re.compile(r"integral part of (?:the|these)\b", re.IGNORECASE)
_CONTINUED = re.compile(r"\(?\bcont(?:d\b|inued\b)", re.IGNORECASE)

# Note and serial numbers point at something; they are never amounts.
_REFERENCE = re.compile(
    r"(?:notes?(?: nos?\.?)?|(?:s|sr|sl)\.? ?no\.?)(?: ?\([0-9]+\))?", re.IGNORECASE
)
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
# 2026, FY2026, FY26, 2025-26
_FISCAL_YEAR = re.compile(
    r"(?<![0-9,.])(?:FY ?)?(20[0-9]{2})(?:-([0-9]{2}))?(?![0-9,])|\bFY ?([0-9]{2})\b", re.IGNORECASE
)
_FROM_YEAR_TO_YEAR = re.compile(
    r"\b(?:to|vs|versus|over|from|against|compared)\b|[-\u2010-\u2015\u2212]", re.IGNORECASE
)
_PERIOD = re.compile(
    r"(?:as (?:at|of|on)|for the|(?:half[- ]|financial )?(?:year|quarter)s?|(?:three|six|nine)"
    r" months|fiscal|FY)\b.*|(?:(?:[0-9]{1,2}, ?)?(?:19|20)[0-9]{2}\s*)+|[0-9]{1,2},",
    re.IGNORECASE,
)
# An amount for sure. A header may hold a year, the "31," of a date or a footnote mark.
_CLEAR_AMOUNT = re.compile(r"[0-9],[0-9]{2}|[0-9]\.[0-9]|\([0-9]{3}")

_IDENTITY = re.compile(r"\bDIN\s*:|\bMembership (?:No|Number)\b", re.IGNORECASE)
# A date such as 23.04.2026, or a director's number such as 00099999
_NO_AMOUNT = re.compile(r"[0-9]{1,2}([./-])[0-9]{1,2}\1[0-9]{2,4}|0[0-9]+")
_JOB_TITLE = re.compile(r"\b(?:Director|Chairman|Chairperson|Partner|Officer|Secretary)\b")

_DATE = re.compile(
    r"[\W\d]*\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b[\W\d]*", re.IGNORECASE
)
# A line that can only go on from the one above it: "(Refer to Note 2)" or "& Co."
_REMARK = re.compile(r"&.*|\((?!(?:[a-z]|[ivx]+|[0-9]+)\))[^()]*\)\W*", re.IGNORECASE)
# "Balance as at" goes on in the next line.
_OPEN_END = re.compile(
    r"(?:\b(?:and|as|at|by|ended|for|from|in|of|on|or|per|than|the|to|with)|&)\s*$"
)
_LIST_MARK = re.compile(r"\(?(?:[a-z]|[ivx]+|[0-9]{1,2})[).]\s", re.IGNORECASE)
_SIGNS = re.compile(r"[-()%\u2010-\u2015\u2212\u20b9`$\u20ac\u00a3]+")
# "45 days", "2.5x" or "1OO" in a column of values
_LIKE_A_NUMBER = re.compile(rf"[-(]?\s*(?:{CURRENCY}\s*)?[0-9]", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class InterpretedValue:
    row_index: int
    col_index: int
    row_label: str
    row_path: tuple[str, ...]  # the section rows above it that surely apply
    column_header: str
    raw_value: str
    value: Decimal | None  # set only for a number, as printed: never multiplied by the unit
    value_kind: ValueKind
    # The unit of its own row or column: the table's unit does not apply. "%", "per share",
    # "shares", "number", a unit as printed, or "unknown" if it is not clear.
    unit_override: str | None
    unchecked_reasons: tuple[Reason, ...] = ()  # empty: the page proves every part of it


@dataclass(frozen=True, slots=True)
class InterpretedTable:
    block: TableBlock  # with the flags of quality.py and of this module
    title: str | None
    unit_raw: str | None  # as printed; None if unknown
    unit_multiplier: Decimal | None
    basis: Basis
    basis_raw: str | None
    header_rows: frozenset[int]
    values: tuple[InterpretedValue, ...]

    @property
    def unchecked_numbers(self) -> int:
        return sum(v.value_kind == "number" and bool(v.unchecked_reasons) for v in self.values)


def interpret_tables(
    page: ParsedPage, previous: ParsedPage | None = None
) -> tuple[InterpretedTable, ...]:
    """The tables of the page in reading order. `previous` is the page before it, if any."""
    tables = [block for block in page.blocks if isinstance(block, TableBlock)]
    lines = segments(page.words)
    result = []
    for table in tables:
        reader = _TableReader(table, page.words)
        title = _title(table, tables, page)
        unit = _unit(table, tables, title, lines, reader)
        basis, basis_raw = _basis(table, page, reader.numbers)
        may_continue = _CONTINUED.search(title or "") or _follows_a_table(table, page, previous)
        flags = ["possible_continuation"] if may_continue else []
        values: list[InterpretedValue] = []
        if table.label == "document_index":
            flags.append("document_index")
        elif _is_signature_block(table):
            flags.append("signature_block")
        else:
            values = reader.values(unit)
            flags += reader.flags()
        known_unit = None if unit == UNKNOWN else unit
        result.append(
            InterpretedTable(
                block=replace(table, flags=(*table.flags, *flags)),
                title=title,
                unit_raw=known_unit.raw if known_unit else None,
                unit_multiplier=known_unit.multiplier if known_unit else None,
                basis=basis,
                basis_raw=basis_raw,
                header_rows=frozenset(reader.header_rows),
                values=tuple(values),
            )
        )
    return tuple(result)


# Title, unit and basis: found by their place on the page, not by their place in the text.


def _title(table: TableBlock, tables: Sequence[TableBlock], page: ParsedPage) -> str | None:
    """The nearest heading above the table, unless another table stands between them."""
    above = [
        block
        for block in _headings_above(table, page)
        if share_columns(block.bbox, table.bbox) and read_unit(block.text) is None
    ]
    if not above:
        return None
    heading = max(above, key=lambda block: block.bbox.b)
    return None if _table_between(heading.bbox, table, tables) else heading.text


def _headings_above(table: TableBlock, page: ParsedPage) -> list[TextBlock]:
    return [
        block
        for block in page.blocks
        if isinstance(block, TextBlock)
        and block.label in ("section_header", "title", "caption")
        and not block.is_furniture
        and middle(block.bbox) < table.bbox.t
    ]


def _table_between(box: BBox, table: TableBlock, tables: Sequence[TableBlock]) -> bool:
    return any(
        share_columns(other.bbox, table.bbox) and box.t < middle(other.bbox) < table.bbox.t
        for other in tables
    )


def _unit(
    table: TableBlock,
    tables: Sequence[TableBlock],
    title: str | None,
    lines: Sequence[Segment],
    reader: "_TableReader",
) -> Unit | None:
    """The unit printed over the whole table. None if there is none, UNKNOWN if it is not clear.

    A unit over one of several columns says nothing about the others: see unit_of_value.
    """
    units = [(line, unit) for line in lines if (unit := read_unit(line.text))]
    inside = [(at, unit) for at, unit in units if distance(at.bbox, table.bbox) == 0]
    above = [
        (at, unit)
        for at, unit in units
        if middle(at.bbox) < table.bbox.t and not _table_between(at.bbox, table, tables)
    ]
    titled = named_unit(title or "")
    chosen = [unit for at, unit in inside if _is_over_all(at, table, lines, reader.numbers)]
    # A heading over the labels speaks for all columns: "Particulars (₹ in crore)".
    named = [titled, *map(named_unit, reader.label_headings)]
    chosen += [unit for unit in named if unit and unit.is_money]
    chosen += [
        unit
        for at, unit in above
        if share_columns(at.bbox, table.bbox) and table.bbox.t - middle(at.bbox) <= UNIT_ABOVE_PT
    ]
    if not chosen:
        if titled:
            return UNKNOWN
        chosen = [unit for at, unit in above if _PAGE_WIDE.search(at.text)]
    first = min((middle(c.bbox) for c in reader.numbers if c.bbox), default=table.bbox.b)
    between_rows = [unit for at, unit in inside if middle(at.bbox) > first]
    if any(a.differs_from(b) for a, b in combinations([*chosen, *between_rows], 2)):
        return UNKNOWN
    return chosen[0] if chosen else None


def _is_over_all(
    unit: Segment, table: TableBlock, lines: Sequence[Segment], numbers: Sequence[TableCell]
) -> bool:
    """Whether it stands alone on top of the table: "(In ₹ crore)", mostly at the right edge."""
    columns = {cell.col for cell in numbers}
    under = {cell.col for cell in numbers if cell.bbox and share_columns(unit.bbox, cell.bbox)}
    if (
        under
        and under != columns
        # "US$ million" without brackets is the heading of the columns below it.
        and (max(columns) not in under or not unit.text.lower().startswith(("(", "in ")))
    ):
        return False
    return not any(
        share_columns(other.bbox, unit.bbox)
        if is_above(other.bbox, unit.bbox)
        else same_line(other.bbox, unit.bbox)
        and any(cell.bbox and share_columns(other.bbox, cell.bbox) for cell in numbers)
        for other in lines
        if other is not unit and distance(other.bbox, table.bbox) == 0
    )


def _basis(
    table: TableBlock, page: ParsedPage, numbers: Sequence[TableCell]
) -> tuple[Basis, str | None]:
    """Only from a heading, a running header, the table's header or the statement's own note.

    A sentence that only mentions a basis proves nothing about the table. But if both words are
    anywhere on the page, or if the word stands over some of the columns, the basis is unknown.
    """
    if len({name.lower() for name in _BASIS.findall(page.raw_text)}) != 1:
        return "unknown", None
    evidence = sorted(_headings_above(table, page), key=lambda block: -block.bbox.b)
    evidence += [
        block
        for block in page.blocks
        if isinstance(block, TextBlock)
        and (block.is_furniture or _STATEMENT_NOTE.search(block.text))
    ]
    headers = [cell for cell in table.cells if cell.is_column_header and _BASIS.search(cell.text)]
    covered = {cell.col for cell in numbers if any(_covers_column(head, cell) for head in headers)}
    if covered and covered != {cell.col for cell in numbers}:
        return "unknown", None
    for text in [*(head.text for head in headers), *(block.text for block in evidence)]:
        if match := _BASIS.search(text):
            return ("consolidated" if match[0].lower() == "consolidated" else "standalone"), text
    return "unknown", None


def _follows_a_table(table: TableBlock, page: ParsedPage, previous: ParsedPage | None) -> bool:
    """Whether it opens the page, and the page before ends with a table of as many columns."""
    if previous is None:
        return False
    last = max(_body(previous), key=lambda block: block.bbox.b, default=None)
    first = min(_body(page), key=lambda block: block.bbox.t, default=None)
    return isinstance(last, TableBlock) and first is table and last.n_cols == table.n_cols


def _body(page: ParsedPage) -> list[TextBlock | TableBlock]:
    return [
        block
        for block in page.blocks
        if isinstance(block, TableBlock) or not (block.is_furniture or read_unit(block.text))
    ]


def _is_signature_block(table: TableBlock) -> bool:
    text = " ".join(cell.text for cell in table.cells)
    if not (_IDENTITY.search(text) and _JOB_TITLE.search(text)):
        return False
    for cell in table.cells:
        # Also a doubtful one, such as fees with a footnote mark.
        is_amount = parse_value(cell.text) is not None
        is_other = _is_period(cell.text) or _NO_AMOUNT.fullmatch(cell.text.strip())
        if (is_amount and not is_other) or len(cell.text) > SIGNATURE_CHARS:
            return False
    return True


# Rows, columns and values.


class _TableReader:
    def __init__(self, table: TableBlock, words: Sequence[Word]) -> None:
        self._table = table
        self._printed = PrintedTable(table, words)
        self._has_text = any(word.bbox for word in words)
        self._cells = sorted((c for c in table.cells if c.text.strip()), key=_reading_order)
        self._rows: defaultdict[int, list[TableCell]] = defaultdict(list)
        self._at: defaultdict[tuple[int, int], list[TableCell]] = defaultdict(list)
        self._in_column: defaultdict[int, list[TableCell]] = defaultdict(list)
        for cell in self._cells:
            self._rows[cell.row].append(cell)
            self._in_column[cell.col].append(cell)
            for place in _places(cell):
                self._at[place].append(cell)
        self._flags: set[str] = set()
        self._amounts = self._find_amounts()
        self._maybe_years: set[int] = set()
        self.header_rows = self._find_header_rows()
        self._headings = {row: found for row in self._rows if (found := self._headings_in(row))}
        self._headers: dict[tuple[int, int, int], list[TableCell]] = {}
        # The amounts of the table; the first column has labels.
        self.numbers = [cell for cell in self._cells if cell in self._amounts and cell.col]
        self._values_in = {row: self._find_value_cells(row) for row in self._rows}
        columns = {cell.col for cells in self._values_in.values() for cell in cells if cell.col}
        self._first_value = min(columns, default=table.n_cols)
        # How far to the right the labels of each column go
        self._right_edges: defaultdict[int, float] = defaultdict(float)
        for row in self._rows:
            for label in self._label_cells(row) if self._values_in[row] else []:
                for word in self._printed.of(label):
                    self._right_edges[label.col] = max(self._right_edges[label.col], word.bbox.r)
        self._lines = self._find_lines()
        self._value_columns = {cell.col for cell in self.numbers}
        labels = [label for line in self._lines if line.has_values for label in line.cells]
        self._first_label = min((label.col for label in labels), default=0)
        titles = {cell: line.row for line in self._lines if line.is_title for cell in line.cells}
        self._title_places = [
            (at, row) for c, row in titles.items() for at in self._printed.pieces(c)
        ]
        self._value_places = [
            (at, row)
            for row, cells in self._values_in.items()
            for cell in cells
            for at in self._printed.pieces(cell)
        ]
        # Text over a number. docling may have left out the mark of a header.
        texts = [
            cell
            for cell in self._cells
            if self._is_heading(cell)
            or (
                cell.col >= self._first_value
                and (cell not in self._values_in[cell.row] or self._hides_an_amount(cell))
            )
        ]
        self._texts = [(at, cell) for cell in texts for at in self._printed.pieces(cell)]
        headings = [word for head in texts for word in self._printed.of(head)]
        self._years = [
            word for word in (*self._printed.lost, *headings) if _YEAR.fullmatch(word.text)
        ]
        self._lost_titles: list[BBox] = []
        self._lost_headings: list[tuple[BBox, set[int]]] = []  # and the header rows beside it

    @property
    def label_headings(self) -> list[str]:
        """The headings over labels only. One over labels such as "0 - 5" is about the labels."""
        if any(_LIKE_A_NUMBER.match(line.text) for line in self._lines):
            return []
        return [
            _one_line(head.text)
            for heads in self._headings.values()
            for head in heads
            if self._is_over_labels(head)
        ]

    def _is_over_labels(self, head: TableCell) -> bool:
        return head.col + head.col_span <= self._first_value

    def flags(self) -> list[str]:
        """Complete only after values()."""
        return sorted(self._flags)

    def values(self, table_unit: Unit | None) -> list[InterpretedValue]:
        if not any(cell.col for row in self.header_rows for cell in self._rows[row]):
            self._flags.add("no_header")
        if any(len(cells) > 1 for cells in self._at.values()):
            self._flags.add("overlapping_cells")
        self._find_lost_lines(table_unit)
        values: dict[tuple[int, int], InterpretedValue] = {}
        filled = []
        for line, sections in self._lines_with_sections():
            count = 0
            for cell in self._values_in[line.row]:
                value = self._interpret(cell, line, sections, table_unit)
                place = line.row, cell.col
                if place in values:  # one of two overlapping cells: keep both texts
                    raw = f"{values[place].raw_value} {value.raw_value}"
                    value = _unparsed(replace(value, raw_value=raw))
                values[place] = value
                count += value.value_kind != "reference"
            if count:
                filled.append(count)
        if len(set(filled)) > 1:
            self._flags.add("ragged_grid")
        result = _mark_duplicates(values.values())
        if any(value.value_kind == "number" and value.unchecked_reasons for value in result):
            self._flags.add("unchecked_numbers")
        return result

    def _interpret(
        self,
        cell: TableCell,
        line: "_Line",
        sections: Sequence[tuple[str, bool]],
        table_unit: Unit | None,
    ) -> InterpretedValue:
        headers = self._headers_of(cell)
        titles = {_one_line(head.text): self._unit_of_heading(head) for head in headers}
        value = InterpretedValue(
            row_index=cell.row,
            col_index=cell.col,
            row_label=line.text,
            row_path=tuple(title for title, is_sure in sections if is_sure),
            column_header=" ".join(titles),
            raw_value=cell.text,
            value=None,
            value_kind="unparsed",
            unit_override=None,
        )
        if self._is_reference(cell):
            return replace(value, value_kind="reference")
        unit = unit_of_value(cell.text, line.text, sections, list(titles.items()), table_unit)
        value = replace(value, unit_override=unit.raw if unit else None)
        printed = parse_value(cell.text) or PrintedValue("unparsed")
        has_two_years = any(_has_two_years(head.text) for head in headers)
        if (
            joined_values(cell.text) > 1
            or self._hides_an_amount(cell)
            or has_two_years  # which of the two is unknown
        ):
            self._flags.add("merged_values")
            return value
        if cell.is_column_header:
            self._flags.add("misplaced_number")
            return value
        if any(len(self._at[place]) > 1 for place in _places(cell)):
            return value
        if printed.kind == "unparsed" or cell.row in self._maybe_years:
            return value
        proofs = self._prove(cell, line, sections, headers)
        if printed.kind == "number":
            if "contradicted" in proofs.values():
                is_changed = proofs.get("sign") == "contradicted"
                self._flags.add("changed_number" if is_changed else "misplaced_number")
                return value
            unit = unit or table_unit
            proofs["unit"] = "unproven" if unit is None or unit == UNKNOWN else "proven"
        return replace(
            value,
            value=printed.value,
            value_kind=printed.kind,
            unchecked_reasons=tuple(part for part, proof in proofs.items() if proof != "proven"),
        )

    # Which rows are headers

    def _find_amounts(self) -> set[TableCell]:
        """Cells with a value in it that is no year, date or footnote mark of a header."""
        marked_rows = {cell.row for cell in self._cells if cell.is_column_header}
        amounts = {
            cell
            for row in marked_rows
            if self._is_row_of_values(row)
            for cell in self._rows[row]
            if cell.col
        }
        unclear = []
        for cell in self._cells:
            value = parse_value(cell.text)
            if value is None or _is_period(cell.text) or self._is_item_number(cell):
                continue
            is_number = value.kind == "number" or joined_values(cell.text) > 1
            if is_number and _CLEAR_AMOUNT.search(cell.text):
                amounts.add(cell)
            elif cell.is_column_header or (is_number and cell.row in marked_rows):
                unclear.append(cell)
            elif cell.col:
                amounts.add(cell)
        # docling can mark a row of values as a header. Its small numbers are amounts too.
        lines = sorted(middle(cell.bbox) for cell in amounts if cell.bbox)
        return amounts | {
            cell for cell in unclear if cell.bbox and _is_near(lines, middle(cell.bbox))
        }

    def _is_row_of_values(self, row: int) -> bool:
        """A label in the first column and nothing but values after it."""
        first, *others = sorted(self._rows[row], key=lambda cell: cell.col)
        return (
            first.col == 0
            and _is_words(first.text)
            and all(parse_value(cell.text) and not _is_period(cell.text) for cell in others)
        )

    def _is_item_number(self, cell: TableCell) -> bool:
        """Such as 1.1 in the first column, with the label after it."""
        return cell.col == 0 and any(_is_words(other.text) for other in self._rows[cell.row])

    def _find_header_rows(self) -> set[int]:
        marked = {
            row
            for row, cells in self._rows.items()
            if any(cell.is_column_header for cell in cells)
            and not any(cell.is_row_header for cell in cells)
            and not self._has_amount(row)
        }
        rows = sorted(self._rows)
        lead = list(takewhile(lambda row: not self._has_amount(row), rows))
        last_marked = max((row for row in lead if row in marked), default=-1)
        header = {row for row in lead if row <= last_marked}
        # docling sometimes leaves out the mark on the line with the years.
        for row in lead[len(header) :]:
            if not all(_is_period(cell.text) for cell in self._rows[row] if cell.col):
                break
            if self._is_labelled_line_of_years(row):
                self._maybe_years.add(row)  # or a row of values that look like years
                break
            header.add(row)
        # A title alone in the first column, below the headings of the values, is a section.
        while header and self._is_lone_title(last := max(header)):
            if not any(cell.col for row in header - {last} for cell in self._rows[row]):
                break
            header.remove(last)
        # A single marked cell between two rows of values is a section, not a header.
        return header | {
            row for row in rows[len(lead) :] if row in marked and len(self._rows[row]) > 1
        }

    def _is_labelled_line_of_years(self, row: int) -> bool:
        texts = [cell.text.strip() for cell in self._rows[row]]
        return _is_words(texts[0]) and all(map(_YEAR.fullmatch, texts[1:]))

    def _is_lone_title(self, row: int) -> bool:
        cell, *others = self._rows[row]
        return not others and cell.col == 0 and not self._is_unit_or_period(cell)

    @staticmethod
    def _is_unit_or_period(cell: TableCell) -> bool:
        return _is_period(cell.text) or read_unit(_one_line(cell.text)) is not None

    def _has_amount(self, row: int) -> bool:
        return any(cell in self._amounts for cell in self._rows[row])

    def _headings_in(self, row: int) -> list[TableCell]:
        return [
            head
            for head in self._rows[row]
            # A marked cell beside a label is a lost piece of the header; alone, a section.
            if (row in self.header_rows or (head.is_column_header and len(self._rows[row]) > 1))
            and head not in self._amounts
        ]

    def _headers_of(self, cell: TableCell) -> list[TableCell]:
        """The header cells over a cell, from top to bottom. Only the nearest block of rows."""
        rows = [row for row in self._headings if row < cell.row]
        key = max(rows, default=-1), cell.col, cell.col_span
        if key not in self._headers:
            found: list[TableCell] = []
            last = 0
            for row in reversed(rows):
                over = [head for head in self._headings[row] if _covers_column(head, cell)]
                if found and row < last - 1:
                    break
                found, last = over + found, row
            self._headers[key] = found
        return self._headers[key]

    def _header_block(self, row: int) -> list[int]:
        """The nearest header rows above a row that follow each other."""
        block: list[int] = []
        for above in range(row - 1, -1, -1):
            if above in self.header_rows:
                block.insert(0, above)
            elif block:
                break
        return block

    def _is_reference(self, cell: TableCell) -> bool:
        """Whether it stands under a heading such as Note; a title may start there too."""
        is_title = cell.col_span > 1 or (
            len(self._rows[cell.row]) == 1 and not any(map(str.isdigit, cell.text))
        )
        return not is_title and any(
            head.col == cell.col and _REFERENCE.fullmatch(_one_line(head.text))
            for head in self._headers_of(cell)
        )

    def _unit_of_heading(self, head: TableCell) -> Unit | None:
        """UNKNOWN if it stands over several columns, and another heading under it disagrees."""
        unit = named_unit(head.text)
        if unit is None or unit.is_money:
            return unit
        below = [
            named_unit(other.text)
            for row, heads in self._headings.items()
            for other in heads
            if row > head.row and _covers_column(other, head)
        ]
        return UNKNOWN if any(other and other != unit for other in below) else unit

    # Labels and sections

    def _find_lines(self) -> list["_Line"]:
        """The rows below the header. A label that docling cut in two is one line."""
        result: list[_Line] = []
        rows = [row for row in sorted(self._rows) if row not in self.header_rows]
        pending: tuple[TableCell, ...] = ()  # the first line of a label that is cut
        for row, below in zip_longest(rows, rows[1:]):
            cells = (*pending, *self._label_cells(row))
            has_values = bool(self._values_in[row])
            text = _one_line(" ".join(cell.text for cell in cells))
            following = "" if below is None else self._label_text(below)
            if not (text or has_values):
                continue
            if _is_cut(text, following) and not has_values:
                pending = cells
                continue
            pending = ()
            edges = [word.bbox.l for cell in cells[:1] for word in self._printed.of(cell)]
            starts = self._rows[row]
            # Text in the columns of values is a value of its own, not a title.
            is_title = not has_values and (
                len(starts) == 1 or all(cell.col < self._first_value for cell in starts)
            )
            result.append(
                _Line(
                    row=row,
                    text=text,
                    cells=cells,
                    left=min(edges, default=None),
                    has_values=has_values,
                    is_title=is_title,
                    is_centred=is_title and self._is_centred(cells[0]),
                    is_whole=_closes_its_brackets(text)
                    and not any(map(self._loose_lines, cells))
                    # The rest of its label may stand in the next row, or that is a new title.
                    and not (_is_cut(text, following) and not self._values_in.get(below))
                    and not (has_values and _OPEN_END.search(text)),
                    words=_words_of_label(text),
                )
            )
        return result

    def _lines_with_sections(self) -> Iterable[tuple["_Line", list[tuple[str, bool]]]]:
        """Every row with values, and the titles over it: whether each surely applies."""
        ends: dict[int, tuple[int, int]] = {}
        # From the last title to the first: two titles over the same rows end together.
        for index in reversed(range(len(self._lines))):
            title = self._lines[index]
            if title.is_title:
                inner = ends[index + 1][1] if index + 1 in ends else 0
                is_placed = title.is_whole and all(
                    self._printed.reads_as_printed(cell, title.cells)
                    and self._is_between_its_rows(cell)
                    and all(self._is_in_order(title.row, at) for at in self._printed.pieces(cell))
                    for cell in title.cells
                )
                # A title in the wrong place may belong anywhere.
                ends[index] = (
                    _section_end(self._lines, index, inner)
                    if is_placed
                    else (len(self._lines), index)
                )
        titles: list[int] = []
        for index, line in enumerate(self._lines):
            titles = [title for title in titles if index < ends[title][0]]
            if line.is_title:
                titles.append(index)
            else:
                yield line, [(self._lines[t].text, index < ends[t][1]) for t in titles]

    def _loose_lines(self, label: TableCell) -> list[Segment]:
        """The printed lines of a label, if one of them may be another label.

        docling can join a title to the label above or below it.
        """
        lines = printed_lines(self._printed.of(label))
        if len(lines) < 2 or _DATE.fullmatch(_one_line(label.text)):
            return []
        room = min(
            (
                abs(middle(word.bbox) - middle(line[0].bbox))
                for word in self._printed.words
                if not (word.cell and _share_rows(word.cell, label))
                for line in lines
            ),
            default=0.0,
        )
        parts = [reduce(join, line) for line in lines]
        is_one = room >= SAME_LINE_PT
        for index, (above, below) in enumerate(pairwise(lines), 1):
            text = " ".join(part.text for part in parts[:index])
            is_closer = middle(below[0].bbox) - middle(above[0].bbox) < room - CLOSER_PT
            # A line ends where the next word has no room, or in the middle of a sentence.
            next_end = above[-1].bbox.r + SPACE_PT + _width(below[0].bbox)
            is_broken = next_end > self._right_edges[label.col] or _OPEN_END.search(text)
            is_one &= _starts_below(lines[0], below[0]) and bool(
                _is_cut(text, parts[index].text)
                or _REMARK.fullmatch(parts[index].text)
                or (is_closer and is_broken)
            )
        return [] if is_one else parts

    def _is_in_order(self, row: int, box: BBox) -> bool:
        """Whether the PDF too prints the titles of the rows above it over it, the others below."""
        return _is_among(row, box, self._title_places)

    def _is_between_its_rows(self, cell: TableCell) -> bool:
        """The same for the values of the other rows: for a text without values beside it."""
        places = self._printed.pieces(cell)
        return all(_is_among(cell.row, at, self._value_places) for at in places)

    def _is_centred(self, cell: TableCell) -> bool:
        """A title in the middle of the table, across several columns."""
        if cell.bbox is None or cell.col_span == 1:
            return False
        centre = (self._table.bbox.l + self._table.bbox.r) / 2
        return abs((cell.bbox.l + cell.bbox.r) / 2 - centre) <= CENTRE_PT

    def _label_text(self, row: int) -> str:
        return _one_line(" ".join(cell.text for cell in self._label_cells(row)))

    def _label_cells(self, row: int) -> list[TableCell]:
        """The cells left of the row's first value, also one that began in a row above."""
        values = self._values_in[row]
        first = min((cell.col for cell in values), default=self._first_value)
        if not values and len(self._rows[row]) == 1:
            first = self._table.n_cols  # a title may stand anywhere
        cells = [cell for col in range(first) for cell in self._at.get((row, col), [])]
        return [
            cell
            for cell in dict.fromkeys(cells)
            # A wide cell that starts in the column of serial numbers is a section title.
            if cell.row not in self.header_rows and not self._is_reference(cell)
        ]

    def _find_value_cells(self, row: int) -> list[TableCell]:
        return [
            cell
            for cell in self._rows[row]
            if cell in self._amounts
            or self._hides_an_amount(cell)
            or (cell.col and (self._is_reference(cell) or self._is_broken_value(cell)))
        ]

    def _is_broken_value(self, cell: TableCell) -> bool:
        """Such as "45 days" or "1OO" in a column of values."""
        return (
            cell.row not in self.header_rows
            and _LIKE_A_NUMBER.match(cell.text.strip()) is not None
            and len(cell.text.split()) <= 3
            and self._is_in_column_of_values(cell)
        )

    def _hides_an_amount(self, cell: TableCell) -> bool:
        """Whether an amount shares the cell with words from elsewhere, such as a label.

        The amount is printed apart from the words of its cell; a number in running text has a
        neighbour. It is level with the row's other numbers, or under a column of values that
        has no value in this row.
        """
        if parse_value(cell.text) is not None:
            return False
        words = self._printed.of(cell)
        return any(
            joined_values(word.text) == 1
            and any(map(str.isdigit, word.text))
            and not any(
                other is not word
                and same_line(other.bbox, word.bbox)
                and gap(other.bbox, word.bbox) < WORD_GAP_PT
                for other in words
            )
            and (self._is_level_with_values(cell, word) or self._fills_a_gap(cell, word.bbox))
            for word in words
        )

    def _is_level_with_values(self, cell: TableCell, word: PrintedWord) -> bool:
        return (
            _CLEAR_AMOUNT.search(word.text) is not None
            and self._is_in_column_of_values(cell)
            and any(
                other in self._amounts and other.bbox and same_line(word.bbox, other.bbox)
                for other in self._rows[cell.row]
            )
        )

    def _is_in_column_of_values(self, cell: TableCell) -> bool:
        others = [o for o in self._in_column[cell.col] if o is not cell and not o.is_column_header]
        return sum(parse_value(other.text) is not None for other in others) * 2 > len(others)

    def _fills_a_gap(self, cell: TableCell, printed: BBox) -> bool:
        return any(
            other.bbox
            and share_columns(other.bbox, printed)
            and not self._at.get((cell.row, other.col))
            for other in self._amounts
        )

    # What the page proves

    def _prove(
        self,
        cell: TableCell,
        line: "_Line",
        sections: Sequence[tuple[str, bool]],
        headers: Sequence[TableCell],
    ) -> dict[Reason, _Proof]:
        words = self._printed.of(cell)
        if not self._has_text:
            return {"no_text_layer": "unproven"}
        if not words:
            return dict.fromkeys(("row", "column", "section", "sign"), "unproven")
        place = reduce(union, (word.bbox for word in words))
        return {
            "row": self._prove_row(cell, place, line),
            "column": self._prove_column(cell, place, headers),
            "section": self._prove_section(cell, place, sections),
            "sign": self._prove_characters(cell, place),
        }

    def _prove_row(self, cell: TableCell, place: BBox, line: "_Line") -> _Proof:
        """Its whole label is printed on its line, and nothing of another row is."""
        on_line = self._printed.line(place)
        # A label over several rows with values does not show where it ends.
        shared = [label for label in line.cells if self._is_shared(label)]
        own = {word.cell for word in on_line}.intersection(line.cells).difference(shared)
        others = {
            word.cell
            for word in on_line
            if word.cell and _is_words(word.cell.text) and not _covers_row(word.cell, cell.row)
        }
        tops = [word.bbox.t for label in line.cells for word in self._printed.of(label)]
        starts_below = bool(tops) and min(tops) > middle(place) + 1
        if (others and not own) or (starts_below and all(c.row_span == 1 for c in line.cells)):
            return "contradicted"
        is_proven = (
            own
            and line.is_whole
            and not shared
            and all(
                _covers_row(word.cell, cell.row) if word.cell else not word.says for word in on_line
            )
            and all(
                (label in own or (label.row != cell.row and self._is_between_its_rows(label)))
                and self._printed.reads_as_printed(label, (*line.cells, *self._rows[cell.row]))
                for label in line.cells
            )
            # An empty label column: the label above may go on, or it is lost.
            and min(label.col for label in line.cells) == self._first_label
            # Text between the label and the number may be the label of a second table beside it.
            and not any(
                other.col < cell.col and not self._is_reference(other)
                for other in self._rows[cell.row]
                if other not in line.cells and other not in self._values_in[cell.row]
            )
        )
        return "proven" if is_proven else "unproven"

    def _is_shared(self, label: TableCell) -> bool:
        rows = range(label.row, label.row + label.row_span)
        return sum(bool(self._values_in.get(row)) for row in rows) > 1

    def _prove_column(self, cell: TableCell, place: BBox, headers: Sequence[TableCell]) -> _Proof:
        """A whole heading of this column alone is printed over it, and nothing else is."""
        block = self._header_block(cell.row)
        top = min((middle(at) for at, head in self._texts if head.row in block), default=-inf)
        above = [
            (at, head) for at, head in self._texts if top <= middle(at) and is_above(at, place)
        ]
        over = {head for at, head in above if share_columns(at, place)}
        others = over.difference(headers)
        own = {
            head
            for head in over.intersection(headers)
            if self._value_columns.intersection(_columns(head)) <= set(_columns(cell))
        }
        years = [
            (middle(word.bbox), word.text)
            for word in self._years
            if top <= middle(word.bbox) and is_above(word.bbox, place)
            if share_columns(word.bbox, place)
        ]
        is_other_year = years and not any(max(years)[1] in head.text for head in headers)
        if is_other_year or (not own and any(map(self._is_heading, others))):
            return "contradicted"
        is_proven = (
            own
            and not others
            and not self._lost_a_heading(place, [(at, h) for at, h in above if h in headers])
            and not self._lacks_a_heading(cell, block)
            and self._lone_title(block) not in headers
            and all(map(self._printed.reads_as_printed, headers))
            and not any(map(self._hides_an_amount, headers))
            # A heading over several columns, such as a year, may be printed beside the number.
            and all(self._is_nearest(head, cell, place, above) for head in headers)
        )
        return "proven" if is_proven else "unproven"

    def _is_heading(self, cell: TableCell) -> bool:
        return cell in self._headings.get(cell.row, [])

    def _is_nearest(
        self,
        head: TableCell,
        cell: TableCell,
        place: BBox,
        above: Sequence[tuple[BBox, TableCell]],
    ) -> bool:
        """Whether no heading of another column on its line is as near to the number."""
        own = [at for at, other in above if other is head]
        nearest = min(own, key=lambda at: gap(at, place), default=None)
        return nearest is not None and not any(
            same_line(at, nearest)
            and not _covers_column(other, cell)
            and gap(at, place) <= gap(nearest, place)
            for at, other in above
        )

    def _lacks_a_heading(self, cell: TableCell, block: Sequence[int]) -> bool:
        """Whether another column has a heading higher up, which may be over this one too."""
        tops: dict[int, int] = {}
        for row in block:
            for head in self._headings.get(row, []):
                if read_unit(_one_line(head.text)) is None:
                    tops |= {col: row for col in _columns(head) if col not in tops}
        first = min((tops[col] for col in self._value_columns & set(tops)), default=0)
        return min((tops[col] for col in _columns(cell) if col in tops), default=first) > first

    def _lone_title(self, block: Sequence[int]) -> TableCell | None:
        """A text alone in a lower row of the header: it may be the title of a section."""
        for row in block[1:]:
            head, *others = self._rows[row]
            if not (others or self._is_unit_or_period(head)):
                return head
        return None

    def _prove_section(
        self, cell: TableCell, place: BBox, sections: Sequence[tuple[str, bool]]
    ) -> _Proof:
        """Every title over it surely applies, and no title is lost."""
        is_proven = (
            all(is_sure for _, is_sure in sections)
            and not any(is_above(lost, place) for lost in self._lost_titles)
            and self._lone_title(self._header_block(cell.row)) is None
            and self._is_in_order(cell.row, place)
        )
        return "proven" if is_proven else "unproven"

    def _find_lost_lines(self, table_unit: Unit | None) -> None:
        """Printed lines that no cell holds: each may be a title of a section, or a heading.

        So may a line without a value in a label, or in the heading of the labels.
        """
        labels = [cell for line in self._lines if line.has_values for cell in line.cells]
        labels += [h for heads in self._headings.values() for h in heads if self._is_over_labels(h)]
        for label in labels:
            others = [cell for cell in self._rows[label.row] if cell is not label]
            places = [at for cell in others for at in self._printed.pieces(cell)]
            self._lost_titles += [
                line.bbox
                for line in self._loose_lines(label)
                if not any(same_line(line.bbox, at) for at in places)
                and not _is_period(line.text)
                and read_unit(line.text) is None
            ]
        for line in segments(word for word in self._printed.lost if word.says):
            beside = {word.cell for word in self._printed.line(line.bbox) if word.cell}
            if table_unit and read_unit(line.text) == table_unit:
                continue
            if any(self._values_in[cell.row] for cell in beside):
                continue  # it concerns this row only
            rows = {cell.row for cell in beside}
            self._lost_headings.append((line.bbox, rows))
            if not rows:
                self._lost_titles.append(line.bbox)

    def _lost_a_heading(self, place: BBox, own: Sequence[tuple[BBox, TableCell]]) -> bool:
        """Whether a lost heading may be over the number, and not only over other columns.

        `own` has the places of its headings: one in the same row may not start below the lost one.
        """
        return any(
            share_columns(lost, place)
            or not any(head.row in rows and not is_above(lost, at) for at, head in own)
            for lost, rows in self._lost_headings
            if is_above(lost, place)
        )

    def _prove_characters(self, cell: TableCell, place: BBox) -> _Proof:
        """The PDF prints the same characters, and no other sign or word beside them."""
        line = self._printed.line(place)
        own = [index for index, word in enumerate(line) if word.cell is cell]
        if len(own) < len(self._printed.of(cell)):
            return "unproven"  # on more than one line
        first, last = own[0], own[-1]
        while first and _is_lost_sign(line[first - 1], line[first]):
            first -= 1
        while last + 1 < len(line) and _is_lost_sign(line[last + 1], line[last]):
            last += 1
        text = "".join(word.text for word in line[first : last + 1])
        if text != fold(cell.text):
            # Another sign or mark. Other digits may be a fault of the text layer.
            is_read = all(word.is_read for word in self._printed.of(cell) if word.says)
            return "contradicted" if is_read else "unproven"
        beside = [*line[:first][-1:], *line[last + 1 :][:1]]
        return "proven" if all(map(self._belongs_to_its_cell, beside)) else "unproven"

    def _belongs_to_its_cell(self, word: PrintedWord) -> bool:
        """A minus sign or bracket may stand far from its number, at the edge of the column."""
        if word.cell is None or word.says or fold(word.cell.text) == word.text:
            return word.cell is not None
        return any(
            other is not word
            and same_line(other.bbox, word.bbox)
            and gap(other.bbox, word.bbox) <= WORD_GAP_PT
            for other in self._printed.of(word.cell)
        )


def _is_lost_sign(word: PrintedWord, beside: PrintedWord) -> bool:
    return (
        word.cell is None
        and _SIGNS.fullmatch(word.text) is not None
        and gap(word.bbox, beside.bbox) <= WORD_GAP_PT
    )


@dataclass(frozen=True, slots=True)
class _Line:
    """One row below the header."""

    row: int
    text: str  # the label or title
    cells: tuple[TableCell, ...]  # of the label or title
    left: float | None  # where the PDF prints its first word
    has_values: bool
    is_title: bool
    is_centred: bool
    is_whole: bool  # the page shows that this is one label, and all of it
    words: frozenset[str]  # of the label, to find the total of a section


def _section_end(lines: Sequence[_Line], start: int, inner_end: int) -> tuple[int, int]:
    """The first line after the section of a title, and the first line that may be after it.

    The page shows the end by indented rows, by the next title in the middle of the table, or by
    the section's own total. Any other row may as well follow the section. `inner_end` is the
    sure end of the title right below this one, if there is one.
    """
    title = lines[start]
    after = range(start + 1, len(lines))
    centred = next((i for i in after if lines[i].is_centred), len(lines))
    after = range(start + 1, centred)
    if title.is_centred:
        total = next((i for i in after if "total" in lines[i].words), None)
        if total is not None:
            sure_end = total + (title.words <= lines[total].words)
        else:
            sure_end = centred if centred < len(lines) else 0
        return centred, max(sure_end, start + 2)  # the first row below it is surely in it
    if not after:
        return centred, start
    shifts = {i: _shift(title, lines[i]) for i in after}
    if shifts[start + 1] < -INDENT_PT and any(_columns(cell) != range(1) for cell in title.cells):
        return centred, start  # not only over the labels: it may be the title of all these rows
    if shifts[start + 1] > INDENT_PT:
        end = next((i for i in after if shifts[i] <= INDENT_PT), centred)
        return end, end
    outer = next((i for i in after if shifts[i] < -INDENT_PT), centred)
    after = range(start + 1, outer)
    total = next((i for i in after if _is_total_of(lines[i], title)), None)
    if total is not None:
        return total, total
    if not all(lines[i].is_whole for i in after):
        return outer, start  # its total may be in the label of another row
    if lines[start + 1].is_title:  # two titles over the same rows
        if shifts.get(start + 2, 0.0) <= INDENT_PT:
            return outer, inner_end
        rows = (i for i in range(inner_end, outer) if lines[i].has_values)
        return next((i for i in rows if shifts[i] <= INDENT_PT), outer), inner_end
    return next((i for i in after if lines[i].is_title), outer), start


def _shift(title: _Line, line: _Line) -> float:
    """How far a line starts to the right of the title; 0 if unknown."""
    return 0.0 if title.left is None or line.left is None else line.left - title.left


def _is_total_of(line: _Line, title: _Line) -> bool:
    """Such as "Total expenses (A + B)" for the section "II. Expenses:"."""
    return "total" in line.words and line.words - {"total"} == title.words - {"total"}


def _words_of_label(text: str) -> frozenset[str]:
    text = re.sub(r"\([^)]*\)", " ", _without_list_mark(text)).lower()
    words = {word.rstrip("s") for word in re.findall(r"\w+", text)}
    return frozenset(words - {"of", "the", "and"})


def _without_list_mark(text: str) -> str:
    mark = _LIST_MARK.match(text)
    return text[mark.end() :] if mark else text


def _is_cut(first: str, second: str) -> bool:
    """Whether the second text is the rest of the first: an open bracket or a small letter."""
    return bool(second) and (
        first.count("(") > first.count(")")
        or (second[0].islower() and not _LIST_MARK.match(second))
    )


def _starts_below(first: Sequence[Segment], word: Segment) -> bool:
    """Whether a word stands below the start of a line, or of the text after its list mark."""
    has_mark = len(first) > 1 and _LIST_MARK.match(f"{first[0].text} ")
    starts = first[:2] if has_mark else first[:1]
    return any(abs(word.bbox.l - start.bbox.l) <= INDENT_PT for start in starts)


def _width(box: BBox) -> float:
    return box.r - box.l


def _closes_its_brackets(label: str) -> bool:
    """If not, docling lost one of its lines."""
    text = _without_list_mark(label)
    still_open = list(accumulate((char == "(") - (char == ")") for char in text)) or [0]
    return min(still_open) >= 0 and still_open[-1] == 0


def _is_among(row: int, box: BBox, others: Iterable[tuple[BBox, int]]) -> bool:
    """Whether the PDF prints the box below those of the rows above it, and over the others."""
    return all(
        is_above(other, box) if other_row < row else is_above(box, other)
        for other, other_row in others
        if other_row != row
    )


def _mark_duplicates(values: Iterable[InterpretedValue]) -> list[InterpretedValue]:
    """Different values with one description: nothing tells a reader which is which."""
    values = list(values)
    same: defaultdict[tuple[object, ...], set[object]] = defaultdict(set)
    for value in values:
        same[value.row_path, value.row_label, value.column_header].add(
            value.raw_value if value.value is None else value.value
        )
    return [
        replace(value, unchecked_reasons=(*value.unchecked_reasons, "duplicate"))
        if value.value_kind in ("number", "dash", "not_available")
        and len(same[value.row_path, value.row_label, value.column_header]) > 1
        else value
        for value in values
    ]


def _unparsed(value: InterpretedValue) -> InterpretedValue:
    return replace(value, value=None, value_kind="unparsed", unchecked_reasons=())


def _reading_order(cell: TableCell) -> tuple[int, float, float, int, str]:
    # Overlapping header cells of one row are read from top to bottom.
    top, left = (cell.bbox.t, cell.bbox.l) if cell.bbox else (0.0, float(cell.col))
    return cell.row, top, left, cell.col, cell.text


def _places(cell: TableCell) -> Iterable[tuple[int, int]]:
    for row in range(cell.row, cell.row + cell.row_span):
        for col in range(cell.col, cell.col + cell.col_span):
            yield row, col


def _is_near(lines: Sequence[float], at: float) -> bool:
    index = bisect_left(lines, at - SAME_LINE_PT)
    return index < len(lines) and lines[index] < at + SAME_LINE_PT


def _share_rows(a: TableCell, b: TableCell) -> bool:
    return a.row < b.row + b.row_span and b.row < a.row + a.row_span


def _covers_row(cell: TableCell, row: int) -> bool:
    return cell.row <= row < cell.row + cell.row_span


def _columns(cell: TableCell) -> range:
    return range(cell.col, cell.col + cell.col_span)


def _covers_column(head: TableCell, cell: TableCell) -> bool:
    return head.col < cell.col + cell.col_span and head.col + head.col_span > cell.col


def _is_period(text: str) -> bool:
    return _PERIOD.fullmatch(_one_line(text)) is not None


def _has_two_years(header: str) -> bool:
    """Two different years side by side, not a range or a comparison."""
    text = _one_line(header)
    found = list(_FISCAL_YEAR.finditer(text))
    years = [(match[2] or match[3] or match[1])[-2:] for match in found]
    return any(
        years[i] != years[i + 1]
        and not _FROM_YEAR_TO_YEAR.search(text[found[i].end() : found[i + 1].start()])
        for i in range(len(found) - 1)
    )


def _is_words(text: str) -> bool:
    return any(map(str.isalpha, text)) and parse_value(text) is None


def _one_line(text: str) -> str:
    return " ".join(text.split())
