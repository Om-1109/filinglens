"""What the cells of a table mean: title, unit, basis and values. Pure functions.

The cells stay as docling returned them; the values are only an interpretation. Section 14 of
docs/phase1-spec.md has the checks. A number that fails one is stored as unparsed, and a
number that no check can judge is counted as unchecked. No number is moved or repaired.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations, takewhile
from typing import Literal

from filinglens.numbers import PrintedValue, ValueKind, joined_values, parse_value
from filinglens.quality import NEAR_PT, distance, fold
from filinglens.types import BBox, ParsedPage, TableBlock, TableCell, TextBlock, Word
from filinglens.units import Unit, read_unit, unit_of_value

type Basis = Literal["consolidated", "standalone", "unknown"]

SAME_LINE_PT = 3.0  # between the middles of two words on one printed line
WORD_GAP_PT = 5.0  # more than a space, less than the gap between two columns
YEAR_SHIFT_PT = 6.0  # between the right edges of a year and of a number below it
INDENT_PT = 3.0
CENTRE_PT = 5.0  # from the middle of a centred title to the middle of its table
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

_LIST_MARK = re.compile(r"\(?(?:[a-z]|[ivx]+|[0-9]{1,2})[).]\s", re.IGNORECASE)
_SIGNS = re.compile(r"[-()%\u2010-\u2015\u2212\u20b9`$\u20ac\u00a3]+")
_LOOSE_SIGN = re.compile(r"[-(\u2010-\u2015\u2212]+")


@dataclass(frozen=True, slots=True)
class InterpretedValue:
    row_index: int
    col_index: int
    row_label: str
    row_path: tuple[str, ...]  # the section rows above it
    column_header: str
    raw_value: str
    value: Decimal | None  # set only for a number, as printed: never multiplied by the unit
    value_kind: ValueKind
    # The unit of its own row or column: the table's unit does not apply. "%", "per share",
    # "shares", a unit of money as printed, or "unknown" if it is not clear.
    unit_override: str | None


@dataclass(frozen=True, slots=True)
class InterpretedTable:
    block: TableBlock  # with the flags of quality.py and of this module
    title: str | None
    unit_raw: str | None  # as printed; None if unknown
    unit_multiplier: Decimal | None
    basis: Basis
    basis_raw: str | None
    values: tuple[InterpretedValue, ...]
    unchecked_numbers: int  # numbers among the values that no check could judge


@dataclass(frozen=True, slots=True)
class _Segment:
    """Words printed next to each other on one line."""

    text: str
    bbox: BBox


def interpret_tables(
    page: ParsedPage, previous: ParsedPage | None = None
) -> tuple[InterpretedTable, ...]:
    """The tables of the page in reading order. `previous` is the page before it, if any."""
    tables = [block for block in page.blocks if isinstance(block, TableBlock)]
    segments = _segments(page.words) if tables else []
    result = []
    for table in tables:
        reader = _TableReader(table, page.words)
        title = _title(table, tables, page)
        unit = _unit(table, tables, segments, reader.numbers)
        basis, basis_raw = _basis(table, page, reader.numbers)
        may_continue = _CONTINUED.search(title or "") or _follows_a_table(table, page, previous)
        flags = ["possible_continuation"] if may_continue else []
        values: list[InterpretedValue] = []
        unchecked = 0
        if table.label == "document_index":
            flags.append("document_index")
        elif _is_signature_block(table):
            flags.append("signature_block")
        else:
            values, unchecked = reader.values(unit)
            flags += reader.flags()
        result.append(
            InterpretedTable(
                block=replace(table, flags=(*table.flags, *flags)),
                title=title,
                unit_raw=unit.raw if unit else None,
                unit_multiplier=unit.multiplier if unit else None,
                basis=basis,
                basis_raw=basis_raw,
                values=tuple(values),
                unchecked_numbers=unchecked,
            )
        )
    return tuple(result)


# Title, unit and basis: found by their place on the page, not by their place in the text.


def _title(table: TableBlock, tables: Sequence[TableBlock], page: ParsedPage) -> str | None:
    """The nearest heading above the table, unless another table stands between them."""
    above = [
        block
        for block in _headings_above(table, page)
        if _share_columns(block.bbox, table.bbox) and read_unit(block.text) is None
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
        and _middle(block.bbox) < table.bbox.t
    ]


def _table_between(box: BBox, table: TableBlock, tables: Sequence[TableBlock]) -> bool:
    return any(
        other is not table
        and _share_columns(other.bbox, table.bbox)
        and box.t < _middle(other.bbox) < table.bbox.t
        for other in tables
    )


def _unit(
    table: TableBlock,
    tables: Sequence[TableBlock],
    segments: Sequence[_Segment],
    numbers: Sequence[TableCell],
) -> Unit | None:
    """The unit printed over the whole table; None if there is none or if two disagree.

    A unit over one of several columns says nothing about the others: see unit_of_value.
    """
    units = [(segment, unit) for segment in segments if (unit := read_unit(segment.text))]
    inside = [(at, unit) for at, unit in units if distance(at.bbox, table.bbox) == 0]
    on_top = [unit for at, unit in inside if _is_over_all(at, table, segments, numbers)]
    above = [
        unit
        for at, unit in units
        if (at, unit) not in inside
        and _share_columns(at.bbox, table.bbox)
        and 0 <= table.bbox.t - _middle(at.bbox) <= UNIT_ABOVE_PT
        and not _table_between(at.bbox, table, tables)
    ]
    page_wide = [
        unit for at, unit in units if _PAGE_WIDE.search(at.text) and _middle(at.bbox) < table.bbox.t
    ]
    chosen = on_top or above or page_wide
    first = min((_middle(cell.bbox) for cell in numbers if cell.bbox), default=table.bbox.b)
    between_rows = [unit for at, unit in inside if _middle(at.bbox) > first]
    pairs = combinations([*chosen, *between_rows], 2)
    if not chosen or any(a.differs_from(b) for a, b in pairs):
        return None
    return chosen[0]


def _is_over_all(
    unit: _Segment,
    table: TableBlock,
    segments: Sequence[_Segment],
    numbers: Sequence[TableCell],
) -> bool:
    """Whether no heading stands over it or beside it, over other numbers."""
    return not _has_text_above(unit, table, segments) and not any(
        other is not unit
        and distance(other.bbox, table.bbox) == 0
        and _same_line(other.bbox, unit.bbox)
        and any(cell.bbox and _share_columns(other.bbox, cell.bbox) for cell in numbers)
        for other in segments
    )


def _has_text_above(unit: _Segment, table: TableBlock, segments: Sequence[_Segment]) -> bool:
    return any(
        distance(other.bbox, table.bbox) == 0
        and _middle(other.bbox) < _middle(unit.bbox) - SAME_LINE_PT
        and _share_columns(other.bbox, unit.bbox)
        for other in segments
    )


def _basis(
    table: TableBlock, page: ParsedPage, numbers: Sequence[TableCell]
) -> tuple[Basis, str | None]:
    """Only from a heading, a running header, the table's header or the statement's own note.

    A sentence that only mentions a basis proves nothing about the table. But if both words are
    anywhere on the page, or if the word stands over some of the columns, the basis is unknown.
    """
    texts = [page.raw_text]
    for block in page.blocks:
        if isinstance(block, TableBlock):
            texts += [cell.text for cell in block.cells]
        else:
            texts.append(block.text)
    found = {match.lower() for text in texts for match in _BASIS.findall(text)}
    if len(found) != 1:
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
        if isinstance(block, TableBlock)
        or not (block.is_furniture or read_unit(block.text) or _STATEMENT_NOTE.search(block.text))
    ]


def _is_signature_block(table: TableBlock) -> bool:
    text = " ".join(cell.text for cell in table.cells)
    if not (_IDENTITY.search(text) and _JOB_TITLE.search(text)):
        return False
    for cell in table.cells:
        # Also a doubtful one, such as fees with a footnote mark.
        is_amount = parse_value(cell.text) is not None and any(map(str.isdigit, cell.text))
        is_other = _is_period(cell.text) or _NO_AMOUNT.fullmatch(cell.text.strip())
        if (is_amount and not is_other) or len(cell.text) > SIGNATURE_CHARS:
            return False
    return True


# Rows, columns and values.


class _TableReader:
    def __init__(self, table: TableBlock, words: Iterable[Word]) -> None:
        self._table = table
        self._words = [
            (word.text, word.bbox)
            for word in words
            if word.bbox and distance(word.bbox, table.bbox) == 0
        ]
        self._rows: defaultdict[int, list[TableCell]] = defaultdict(list)
        self._at: defaultdict[tuple[int, int], list[TableCell]] = defaultdict(list)
        for cell in sorted(table.cells, key=_reading_order):
            if cell.text.strip():
                self._rows[cell.row].append(cell)
                for row in range(cell.row, cell.row + cell.row_span):
                    for col in range(cell.col, cell.col + cell.col_span):
                        self._at[row, col].append(cell)
        self._heading_lines: dict[TableCell, list[BBox]] = {}
        self._as_printed: dict[TableCell, bool] = {}
        self._flags: set[str] = set()
        self._amounts = self._find_amounts()
        self._maybe_years: set[int] = set()
        self._header_rows = self._find_header_rows()
        self._values_in = {row: self._find_value_cells(row) for row in list(self._rows)}
        self._value_rows = {row for row, cells in self._values_in.items() if cells}
        self._lines = self._find_lines()
        # The amounts of the table; the first column has labels.
        self.numbers = [cell for cell in self._amounts if cell.col and not self._is_reference(cell)]

    def flags(self) -> list[str]:
        """Complete only after values()."""
        return sorted(self._flags)

    def values(self, table_unit: Unit | None) -> tuple[list[InterpretedValue], int]:
        if not any(cell.col for row in self._header_rows for cell in self._rows[row]):
            self._flags.add("no_header")
        if any(len(cells) > 1 for cells in self._at.values()):
            self._flags.add("overlapping_cells")
        values: dict[tuple[int, int], InterpretedValue] = {}
        unchecked = 0
        filled = []
        for line, sections in self._lines_with_sections():
            count = 0
            for cell in self._values_in[line.row]:
                value, judged = self._interpret(cell, line, sections, table_unit)
                place = line.row, cell.col
                if place in values:  # one of two overlapping cells: keep both texts
                    raw = f"{values[place].raw_value} {value.raw_value}"
                    value = replace(value, raw_value=raw, value=None, value_kind="unparsed")
                values[place] = value
                count += value.value_kind != "reference"
                if value.value_kind == "number" and not judged:
                    unchecked += 1
            if count:
                filled.append(count)
        if len(set(filled)) > 1:
            self._flags.add("ragged_grid")
        if unchecked:
            self._flags.add("unchecked_numbers")
        return list(values.values()), unchecked

    def _interpret(
        self,
        cell: TableCell,
        line: "_Line",
        sections: Sequence[tuple[str, bool]],
        table_unit: Unit | None,
    ) -> tuple[InterpretedValue, bool]:
        """The value, and whether a check could judge its place."""
        headers = self._headers_of(cell)
        titles = list(dict.fromkeys(_one_line(head.text) for head in headers))
        printed = parse_value(cell.text) or PrintedValue("unparsed")
        judged = True
        if self._is_reference(cell):
            printed = PrintedValue("reference")
        elif joined_values(cell.text) > 1 or parse_value(cell.text) is None:
            self._flags.add("merged_values")
            printed = PrintedValue("unparsed")
        elif cell.is_column_header:
            self._flags.add("misplaced_number")
            printed = PrintedValue("unparsed")
        elif printed.kind == "number":
            place = self._judge(cell, headers)
            judged = place == "passed" and all(is_sure for _, is_sure in sections)
            if place in ("misplaced", "changed"):
                self._flags.add(f"{place}_number")
                printed = PrintedValue("unparsed")
            if any(_has_two_years(head.text) for head in headers):
                self._flags.add("merged_values")  # which of the two years is unknown
                printed = PrintedValue("unparsed")
            if any(len(self._at[place]) > 1 for place in _places(cell)):
                printed = PrintedValue("unparsed")
            if cell.row in self._maybe_years:
                printed = PrintedValue("unparsed")
        value = InterpretedValue(
            row_index=cell.row,
            col_index=cell.col,
            row_label=line.text,
            row_path=tuple(title for title, is_sure in sections if is_sure),
            column_header=" ".join(titles),
            raw_value=cell.text,
            value=printed.value,
            value_kind=printed.kind,
            unit_override=None
            if printed.kind == "reference"
            else unit_of_value(
                cell.text,
                line.text,
                sections,
                titles,
                table_unit,
            ),
        )
        return value, judged

    # Which rows are headers

    def _find_amounts(self) -> set[TableCell]:
        """Cells with a value in it that is no year, date or footnote mark of a header."""
        marked_rows = {cell.row for cell in self._table.cells if cell.is_column_header}
        amounts = {
            cell
            for row in marked_rows & set(self._rows)
            if self._is_row_of_values(row)
            for cell in self._rows[row]
            if cell.col
        }
        unclear = []
        for cell in self._table.cells:
            value = parse_value(cell.text)
            if value is None or _is_period(cell.text) or self._is_item_number(cell):
                continue
            is_number = value.kind == "number" or joined_values(cell.text) > 1
            if is_number and _CLEAR_AMOUNT.search(cell.text):
                amounts.add(cell)
            elif cell.is_column_header or (is_number and cell.row in marked_rows):
                if is_number:
                    unclear.append(cell)
            elif cell.col:
                amounts.add(cell)
        # docling can mark a row of values as a header. Its small numbers are amounts too.
        clear = [cell for cell in amounts if _CLEAR_AMOUNT.search(cell.text)]
        return amounts | {
            cell for cell in unclear if any(_on_one_line(cell, other) for other in clear)
        }

    def _is_row_of_values(self, row: int) -> bool:
        """A label in the first column and nothing but values after it."""
        first, *others = sorted(self._rows[row], key=lambda cell: cell.col)
        return (
            first.col == 0
            and _is_words(first.text)
            and bool(others)
            and all(parse_value(cell.text) and not _is_period(cell.text) for cell in others)
        )

    def _is_item_number(self, cell: TableCell) -> bool:
        """Such as 1.1 in the first column, with the label after it."""
        return cell.col == 0 and any(
            other.col and _is_words(other.text) for other in self._rows[cell.row]
        )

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
            has_year = any(_YEAR.search(cell.text) for r in header for cell in self._rows[r])
            texts = [cell.text for cell in self._rows[row] if cell.col]
            if has_year or not texts or not all(map(_is_period, texts)):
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
        return (
            not others
            and cell.col == 0
            and not _is_period(cell.text)
            and read_unit(_one_line(cell.text)) is None
        )

    def _has_amount(self, row: int) -> bool:
        return any(cell in self._amounts for cell in self._rows[row])

    def _headers_of(self, cell: TableCell) -> list[TableCell]:
        """The header cells over a cell, from top to bottom. Only the nearest block of rows."""
        found: list[TableCell] = []
        for row in range(cell.row - 1, -1, -1):
            over = [head for head in self._headings_in(row) if _covers_column(head, cell)]
            if found and not over and row not in self._header_rows:
                break
            found = over + found
        return found

    def _headings_in(self, row: int) -> list[TableCell]:
        return [
            head
            for head in self._rows.get(row, [])
            # A marked cell beside a label is a lost piece of the header; alone, a section.
            if (row in self._header_rows or (head.is_column_header and len(self._rows[row]) > 1))
            and head not in self._amounts
        ]

    def _is_reference(self, cell: TableCell) -> bool:
        """Whether it stands under a heading such as Note; a title may start there too."""
        is_title = cell.col_span > 1 or (
            len(self._rows[cell.row]) == 1 and not any(map(str.isdigit, cell.text))
        )
        return not is_title and any(
            head.col == cell.col and _REFERENCE.fullmatch(_one_line(head.text))
            for head in self._headers_of(cell)
        )

    # Labels and sections

    def _find_lines(self) -> list["_Line"]:
        """The rows below the header. A label that docling cut in two is one line."""
        result: list[_Line] = []
        columns = [cell.col for row in self._value_rows for cell in self._values_in[row]]
        first_value = min((col for col in columns if col), default=self._table.n_cols)
        rows = [row for row in sorted(self._rows) if row not in self._header_rows]
        pending: list[TableCell] = []  # the first line of a label that is cut
        for index, row in enumerate(rows):
            cells = self._label_cells(row)
            text = _one_line(" ".join(cell.text for cell in cells))
            has_values = row in self._value_rows
            if not (text or has_values):
                continue
            if not has_values:
                following = self._label_text(rows[index + 1]) if index + 1 < len(rows) else ""
                if _is_cut(text, following):
                    pending += cells
                    continue
                if index and _is_cut(self._label_text(rows[index - 1]), text):
                    continue
            cells = pending + cells
            pending = []
            starts = self._rows[row]
            result.append(
                _Line(
                    row=row,
                    text=_one_line(" ".join(cell.text for cell in cells)),
                    cells=cells,
                    left=cells[0].bbox.l if cells and cells[0].bbox else None,
                    has_values=has_values,
                    # Text in the columns of values is a value of its own, not a title.
                    is_title=not has_values
                    and (len(starts) == 1 or all(cell.col < first_value for cell in starts)),
                    is_centred=bool(cells) and self._is_centred(cells[0]),
                )
            )
        return result

    def _lines_with_sections(self) -> Iterable[tuple["_Line", list[tuple[str, bool]]]]:
        """Every row with values, and the titles over it: whether each surely applies."""
        sections: list[_Section] = []
        for index, line in enumerate(self._lines):
            sections = [section for section in sections if index < section.end]
            if line.is_title:
                end, sure_end = _section_end(self._lines, index)
                if not all(
                    self._reads_as_printed(title)
                    and title.bbox
                    and self._is_in_order(title.row, title.bbox)
                    for title in line.cells
                ):
                    end, sure_end = len(self._lines), index  # it may belong anywhere
                sections.append(_Section(line.text, end, sure_end))
            elif line.has_values:
                yield line, [(section.text, index < section.sure_end) for section in sections]

    def _is_centred(self, cell: TableCell) -> bool:
        """A title in the middle of the table, across several columns."""
        if cell.bbox is None or cell.col_span == 1:
            return False
        middle = (self._table.bbox.l + self._table.bbox.r) / 2
        return abs((cell.bbox.l + cell.bbox.r) / 2 - middle) <= CENTRE_PT

    def _label_text(self, row: int) -> str:
        return _one_line(" ".join(cell.text for cell in self._label_cells(row)))

    def _label_cells(self, row: int) -> list[TableCell]:
        """The cells left of the row's first value, also one that began in a row above."""
        values = self._values_in[row]
        first = min((cell.col for cell in values), default=self._table.n_cols)
        cells = [cell for col in range(first) for cell in self._at.get((row, col), [])]
        return [
            cell
            for cell in dict.fromkeys(cells)
            if (cell.row == row or (values and cell.row not in self._header_rows))
            # A wide cell that starts in the column of serial numbers is a section title.
            and not self._is_reference(cell)
            and not (cell.is_column_header and cell.col and len(self._rows[row]) > 1)
        ]

    def _find_value_cells(self, row: int) -> list[TableCell]:
        return [
            cell
            for cell in self._rows[row]
            if cell in self._amounts
            or self._hides_an_amount(cell)
            or (
                cell.col
                and (
                    self._is_reference(cell)
                    or (parse_value(cell.text) is not None and not cell.is_column_header)
                )
            )
        ]

    def _hides_an_amount(self, cell: TableCell) -> bool:
        """Whether an amount shares the cell with words from elsewhere, such as a label.

        The amount is printed apart from the words of its cell; a number in running text has a
        neighbour. It is level with the row's other numbers, or under a column of values that
        has no value in this row.
        """
        if parse_value(cell.text) is not None or cell.bbox is None or self._is_reference(cell):
            return False
        words = [(text, box) for text, box in self._words if distance(box, cell.bbox) <= 0]
        return any(
            joined_values(text) == 1
            and any(map(str.isdigit, text))
            and fold(text) in fold(cell.text)
            and not any(
                other is not box
                and _same_line(other, box)
                and max(other.l - box.r, box.l - other.r) < WORD_GAP_PT
                for _, other in words
            )
            and (self._is_level_with_values(cell, text, box) or self._fills_a_gap(cell, box))
            for text, box in words
        )

    def _is_level_with_values(self, cell: TableCell, text: str, printed: BBox) -> bool:
        column = [
            parse_value(other.text) is not None
            for cells in self._rows.values()
            for other in cells
            if other.col == cell.col and other is not cell and not other.is_column_header
        ]
        return (
            cell.col > 0
            and _CLEAR_AMOUNT.search(text) is not None
            and sum(column) * 2 > len(column)
            and any(
                other in self._amounts and other.bbox and _same_line(printed, other.bbox)
                for other in self._rows[cell.row]
            )
        )

    def _fills_a_gap(self, cell: TableCell, printed: BBox) -> bool:
        return any(
            other.col >= cell.col + cell.col_span
            and other.bbox
            and _share_columns(other.bbox, printed)
            and not self._at.get((cell.row, other.col))
            for other in self._amounts
        )

    # The checks of section 14

    def _judge(
        self, cell: TableCell, headers: Sequence[TableCell]
    ) -> Literal["passed", "misplaced", "changed", "unchecked"]:
        printed = self._printed_place(cell)
        if printed is None:
            return "unchecked"  # nothing to compare with, such as on a page without text
        reading = self._compare_signs(cell, printed)
        if reading == "changed":
            return "changed"
        amounts = self._values_in[cell.row]
        in_row = [
            label
            for col in range(cell.col)
            for label in self._at.get((cell.row, col), [])
            if _is_words(label.text) and not self._is_reference(label) and label not in amounts
        ]
        on_line = self._labels_on_line(printed)
        others = [label for label in on_line if not _covers_row(label, cell.row)]
        own = [label for label in in_row if label in on_line and self._is_of_one_row(label)]
        if others and not own:
            return "misplaced"
        if in_row and all(
            label.row_span == 1 and label.bbox and label.bbox.t > _middle(printed) + 1
            for label in in_row
        ):
            return "misplaced"
        year = self._year_above(printed, cell.row, headers)
        if year and not any(year in head.text for head in headers):
            return "misplaced"
        column = self._judge_column(cell, printed, headers)
        if column == "misplaced":
            return "misplaced"
        is_row_sure = (
            own
            and not others
            # A label printed on another line may belong to another row.
            and all(label in on_line for label in in_row if label.row_span == 1)
            and all(map(self._reads_as_printed, in_row))
            and self._is_in_order(cell.row, printed)
        )
        return column if is_row_sure and reading == "same" else "unchecked"

    def _judge_column(
        self, cell: TableCell, printed: BBox, headers: Sequence[TableCell]
    ) -> Literal["passed", "misplaced", "unchecked"]:
        """Compare the headings that the PDF prints over the number with those of its column."""
        lines = [
            (line, head)
            for row in range(cell.row)
            for head in self._headings_in(row)
            for line in self._lines_of(head)
            if _middle(line) < _middle(printed)
        ]
        over = {head for line, head in lines if _share_columns(line, printed)}
        others = {head for head in over if not _covers_column(head, cell)}
        # A heading over several columns with values cannot tell which of them is right.
        own = {head for head in over - others if self._value_columns(head) <= set(_columns(cell))}
        if others and not own:
            return "misplaced"
        if others or not own:
            return "unchecked"
        # A heading over several columns, such as a year, may be printed beside the number. Then
        # it must be nearer to the number than the headings of other columns on its line.
        for head in headers:
            if head in over:
                continue
            place = min(
                (line for line, other in lines if other is head),
                key=lambda line: _gap(line, printed),
                default=None,
            )
            if place is None or any(
                _same_line(line, place)
                and not _covers_column(other, cell)
                and _gap(line, printed) <= _gap(place, printed)
                for line, other in lines
            ):
                return "unchecked"
        return "passed" if all(map(self._reads_as_printed, headers)) else "unchecked"

    def _value_columns(self, head: TableCell) -> set[int]:
        return {cell.col for cell in self._amounts} & set(_columns(head))

    def _is_of_one_row(self, label: TableCell) -> bool:
        """Not of several rows with values, which it could not tell apart."""
        rows = range(label.row, label.row + label.row_span)
        return len(self._value_rows.intersection(rows)) == 1

    def _lines_of(self, head: TableCell) -> list[BBox]:
        """Where the PDF itself prints the words of a heading."""
        if head not in self._heading_lines:
            box, text = head.bbox, fold(head.text)
            words = [
                Word(word, place)
                for word, place in self._words
                if box and distance(place, box) <= NEAR_PT and fold(word) in text
            ]
            self._heading_lines[head] = [segment.bbox for segment in _segments(words)]
        return self._heading_lines[head]

    def _reads_as_printed(self, cell: TableCell) -> bool:
        """Whether a label or heading has all the words that the PDF prints there, and no other.

        A lost word may be the unit, such as "%", or the name of another row.
        """
        if cell.bbox is None:
            return False
        if cell not in self._as_printed:
            inside, near = Counter[str](), Counter[str]()
            for text, box in self._words:
                gap = distance(box, cell.bbox)
                is_shared = gap <= NEAR_PT and self._is_in_another_cell(text, box, cell)
                if gap <= 0 or (gap <= NEAR_PT and not is_shared):
                    near += _characters(text)
                if gap <= 0 and not is_shared:
                    inside += _characters(text)
            self._as_printed[cell] = inside <= _characters(cell.text) <= near
        return self._as_printed[cell]

    def _is_in_another_cell(self, text: str, box: BBox, cell: TableCell) -> bool:
        return any(
            other is not cell
            and other.bbox
            and distance(box, other.bbox) <= 0
            and fold(text) in fold(other.text)
            for other in self._table.cells
        )

    def _printed_place(self, cell: TableCell) -> BBox | None:
        """Where the PDF itself prints this number; None if that is not certain."""
        digits = re.search(r"[0-9][0-9,.]*", cell.text)
        if digits is None:
            return None
        found = [
            box
            for text, box in self._words
            if (cell.bbox is None or distance(box, cell.bbox) <= NEAR_PT)
            and digits[0] in re.findall(r"[0-9][0-9,.]*", fold(text))
        ]
        if cell.bbox is None:
            return found[0] if len(found) == 1 else None
        box = cell.bbox
        return min(found, key=lambda place: abs(_middle(place) - _middle(box)), default=None)

    def _compare_signs(
        self, cell: TableCell, printed: BBox
    ) -> Literal["same", "changed", "unchecked"]:
        """Whether the PDF prints the number with the same brackets, minus sign and unit."""
        line = sorted(
            (word for word in self._words if _same_line(word[1], printed)),
            key=lambda word: word[1].l,
        )
        first = last = next(index for index, word in enumerate(line) if word[1] is printed)
        while first and self._is_sign_beside(line[first - 1], line[first][1]):
            first -= 1
        while last + 1 < len(line) and self._is_sign_beside(line[last + 1], line[last][1]):
            last += 1
        text = "".join(word for word, _ in line[first : last + 1])
        value, stored = parse_value(text), parse_value(cell.text)
        if fold(text) != fold(cell.text):
            is_other = value and value.kind == "number" and value != stored
            return "changed" if is_other else "unchecked"
        # A minus sign or bracket may stand far from its number, at the edge of the column.
        if first and _LOOSE_SIGN.fullmatch(line[first - 1][0]):
            sign, box = line[first - 1]
            if not any(
                other.bbox
                and distance(box, other.bbox) <= NEAR_PT
                and fold(sign) in fold(other.text)
                for other in self._table.cells
            ):
                return "unchecked"
        return "same"

    @staticmethod
    def _is_sign_beside(word: tuple[str, BBox], other: BBox) -> bool:
        return _SIGNS.fullmatch(word[0]) is not None and _gap(word[1], other) <= WORD_GAP_PT

    def _labels_on_line(self, printed: BBox) -> list[TableCell]:
        """The cells that hold the words printed left of the number on its line."""
        words = [
            (fold(text), box)
            for text, box in self._words
            if _same_line(box, printed) and box.r < printed.l - WORD_GAP_PT and _has_letter(text)
        ]
        return [
            cell
            for cell in self._table.cells
            if cell.bbox
            and any(
                distance(box, cell.bbox) <= NEAR_PT and text in fold(cell.text)
                for text, box in words
            )
        ]

    def _is_in_order(self, row: int, printed: BBox) -> bool:
        """Whether the PDF too prints the titles of the rows above it over it, the others below."""
        return all(
            (line.row < row and _middle(title.bbox) <= _middle(printed) - SAME_LINE_PT)
            or (line.row > row and _middle(title.bbox) >= _middle(printed) + SAME_LINE_PT)
            for line in self._lines
            if line.is_title and line.row != row
            for title in line.cells
            if title.bbox
        )

    def _year_above(self, printed: BBox, row: int, headers: Sequence[TableCell]) -> str | None:
        """The nearest year printed over the number, between its header's place and its values."""
        if not headers:
            return None
        first, last = headers[0].row, headers[-1].row
        body = [r for r in self._rows if r not in self._header_rows and r <= row]
        before = [cell.bbox.b for r in body if r < first for cell in self._rows[r] if cell.bbox]
        after = [cell.bbox.t for r in body if r > last for cell in self._rows[r] if cell.bbox]
        above = [
            (box.t, text)
            for text, box in self._words
            if _YEAR.fullmatch(text)
            and max(before, default=box.t) - 1 <= box.t
            and box.b <= min(after, default=0) + 1
            and (abs(box.r - printed.r) <= YEAR_SHIFT_PT or _share_columns(box, printed))
        ]
        return max(above)[1] if above else None


@dataclass(frozen=True, slots=True)
class _Line:
    """One row below the header."""

    row: int
    text: str  # the label or title
    cells: list[TableCell]  # of the label or title
    left: float | None
    has_values: bool
    is_title: bool
    is_centred: bool


@dataclass(frozen=True, slots=True)
class _Section:
    text: str
    end: int  # the first line after it
    sure_end: int  # the first line that may be after it


def _section_end(lines: Sequence[_Line], start: int) -> tuple[int, int]:
    """The first line after the section of a title, and the first line that may be after it.

    The page shows the end by indented rows, by the next title in the middle of the table, or by
    the section's own total. Rows at the same edge as the title may as well follow the section.
    """
    title = lines[start]
    after = range(start + 1, len(lines))
    centred = next((i for i in after if lines[i].is_title and lines[i].is_centred), len(lines))
    if title.is_centred:
        return centred, centred
    after = range(start + 1, centred)
    if not after or title.left is None:
        return centred, start
    shifts = {i: _shift(title, lines[i]) for i in after}
    if shifts[start + 1] > INDENT_PT:
        end = next((i for i in after if shifts[i] <= INDENT_PT), centred)
        return end, end
    outer = next((i for i in after if shifts[i] < -INDENT_PT), centred)
    after = range(start + 1, outer)
    total = next((i for i in after if _is_total_of(lines[i].text, title.text)), None)
    if total is not None:
        return total, total
    if outer > start + 1 and lines[start + 1].is_title:  # two titles over the same rows
        sure_end = _section_end(lines, start + 1)[1]
        if shifts.get(start + 2, 0.0) <= INDENT_PT:
            return outer, sure_end
        rows = (i for i in range(sure_end, outer) if lines[i].has_values)
        return next((i for i in rows if shifts[i] <= INDENT_PT), outer), sure_end
    return next((i for i in after if lines[i].is_title), outer), start


def _shift(title: _Line, line: _Line) -> float:
    """How far a line starts to the right of the title; 0 if unknown."""
    return 0.0 if title.left is None or line.left is None else line.left - title.left


def _is_total_of(label: str, title: str) -> bool:
    """Such as "Total expenses (A + B)" for the section "II. Expenses:"."""

    def words(text: str) -> set[str]:
        text = re.sub(r"\([^)]*\)", " ", _LIST_MARK.sub("", text, count=1)).lower()
        return {word.rstrip("s") for word in re.findall(r"[^\W\d_]+", text)}

    small = {"total", "of", "the", "and"}
    names = words(title) - small
    return bool(names) and "total" in words(label) and words(label) - small == names


def _is_cut(first: str, second: str) -> bool:
    """Whether the second text is the rest of the first: an open bracket or a small letter."""
    return bool(first and second) and (
        first.count("(") > first.count(")")
        or (second[0].islower() and not _LIST_MARK.match(second))
        or second[0] == ")"
    )


def _segments(words: Iterable[Word]) -> list[_Segment]:
    placed = [(word.text, word.bbox) for word in words if word.bbox]
    lines: list[list[tuple[str, BBox]]] = []
    for text, box in sorted(placed, key=lambda word: _middle(word[1])):
        if lines and _same_line(lines[-1][-1][1], box):
            lines[-1].append((text, box))
        else:
            lines.append([(text, box)])
    segments: list[_Segment] = []
    for line in lines:
        line.sort(key=lambda word: word[1].l)
        for index, (text, box) in enumerate(line):
            if index and box.l - line[index - 1][1].r <= WORD_GAP_PT:
                last = segments[-1]
                segments[-1] = _Segment(f"{last.text} {text}", _union(last.bbox, box))
            else:
                segments.append(_Segment(text, box))
    return segments


def _reading_order(cell: TableCell) -> tuple[int, float, float]:
    # Overlapping header cells of one row are read from top to bottom.
    return cell.row, cell.bbox.t if cell.bbox else 0, cell.bbox.l if cell.bbox else cell.col


def _places(cell: TableCell) -> Iterable[tuple[int, int]]:
    for row in range(cell.row, cell.row + cell.row_span):
        for col in range(cell.col, cell.col + cell.col_span):
            yield row, col


def _on_one_line(a: TableCell, b: TableCell) -> bool:
    return a.row == b.row or bool(a.bbox and b.bbox and _same_line(a.bbox, b.bbox))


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
    return _has_letter(text) and parse_value(text) is None


def _characters(text: str) -> Counter[str]:
    """What a label or heading says, whatever its order, spaces and punctuation."""
    return Counter(char for char in fold(text).lower() if char.isalnum() or char in "%`₹$€£")


def _has_letter(text: str) -> bool:
    return any(map(str.isalpha, text))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _same_line(a: BBox, b: BBox) -> bool:
    return abs(_middle(a) - _middle(b)) < SAME_LINE_PT


def _share_columns(a: BBox, b: BBox) -> bool:
    return min(a.r, b.r) > max(a.l, b.l)


def _gap(a: BBox, b: BBox) -> float:
    """The empty space between them from left to right; 0 if one is over the other."""
    return max(a.l - b.r, b.l - a.r, 0.0)


def _middle(box: BBox) -> float:
    return (box.t + box.b) / 2


def _union(a: BBox, b: BBox) -> BBox:
    return BBox(min(a.l, b.l), min(a.t, b.t), max(a.r, b.r), max(a.b, b.b))
