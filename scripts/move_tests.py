"""Make docling's errors on purpose and count the wrong numbers that are still stored as checked.

    uv run python scripts/move_tests.py infy-ar-fy2026

One error at a time is made in the cells that docling returned; the words of the PDF stay as
printed. Every possible error of each kind is made once: nothing here is random. Of every number
in the table that is checked without the error, whatever its row, this counts what becomes of it.
It is missed if it is still checked although its value, label, section, heading or unit is no
longer the one stored without the error. A heading that lost only its unit is still the same if
the number keeps that unit.
"""

import argparse
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from decimal import Decimal
from itertools import pairwise
from typing import NamedTuple

from value_audit import load_pages

from filinglens.printed import union
from filinglens.tables import interpret_tables
from filinglens.types import ParsedPage, TableBlock, TableCell
from filinglens.units import Unit, named_unit

UNIT = re.compile(r"\((?:in )?[`₹$][^()]*\)|\(in [^()]*\)|\(%\)|%|\bin [`₹] crore\b", re.IGNORECASE)
RESULTS = ("unparsed", "unchecked", "missed", "lost")

type Place = tuple[int, int]  # row and column
type Changes = dict[TableCell, TableCell]  # as docling returned a cell: as it is with the error


class Stored(NamedTuple):
    """What a reader is told about one value."""

    state: str  # checked, unchecked, or the kind of a value that is no number
    value: Decimal | None
    label: str
    path: tuple[str, ...]
    header: str  # without its unit
    unit: Unit | None


class Error(NamedTuple):
    kind: str
    changes: Changes
    moved: dict[Place, Place]  # the numbers that stand in another place because of it


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("doc_key")
    args = parser.parse_args()

    counts: Counter[tuple[str, str]] = Counter()
    missed: list[str] = []
    with ProcessPoolExecutor() as pool:
        for page_counts, page_missed in pool.map(try_page, load_pages(args.doc_key)):
            counts += page_counts
            missed += page_missed
    print("\n".join(missed))
    print(f"\n| Error | Errors made | Numbers affected | {' | '.join(RESULTS)} |")
    print("|---" * (3 + len(RESULTS)) + "|")
    for kind in sorted({kind for kind, _ in counts}):
        found = [counts[kind, result] for result in RESULTS]
        row = [counts[kind, "errors"], sum(found), *found]
        print(f"| {kind} | {' | '.join(f'{count:,}' for count in row)} |")
    return 0


def try_page(page: ParsedPage) -> tuple[Counter[tuple[str, str]], list[str]]:
    counts: Counter[tuple[str, str]] = Counter()
    missed = []
    for table in page.blocks:
        if not isinstance(table, TableBlock):
            continue
        before = read(page, table, table)
        for error in errors(table, before):
            cells = tuple(error.changes.get(cell, cell) for cell in table.cells)
            after = read(page, table, replace(table, cells=cells))
            counts[error.kind, "errors"] += 1
            for place, stored in before.items():
                now = after.get(error.moved.get(place, place))
                if stored.state != "checked" or now == stored:
                    continue
                result = "lost" if now is None else now.state
                if result == "checked":
                    result = "missed"
                    missed.append(f"page {page.page_no}, {error.kind}: {stored} -> {now}")
                counts[error.kind, result if result in RESULTS else "unparsed"] += 1
    return counts, missed


def read(page: ParsedPage, table: TableBlock, changed: TableBlock) -> dict[Place, Stored]:
    """The values stored for `changed` if docling had returned it in the place of `table`."""
    index = [block for block in page.blocks if isinstance(block, TableBlock)].index(table)
    # Of the other tables only their place on the page matters, so leave out their cells.
    blocks = tuple(
        (changed if block is table else replace(block, cells=()))
        if isinstance(block, TableBlock)
        else block
        for block in page.blocks
    )
    result = interpret_tables(replace(page, blocks=blocks))[index]
    stored = {}
    for value in result.values:
        state: str = value.value_kind
        if state == "number":
            state = "unchecked" if value.unchecked_reasons else "checked"
        stored[value.row_index, value.col_index] = Stored(
            state,
            value.value,
            value.row_label,
            value.row_path,
            without_unit(value.column_header),
            meaning(value.unit_override or result.unit_raw),
        )
    return stored


def errors(table: TableBlock, stored: dict[Place, Stored]) -> Iterator[Error]:
    numbers = {place: value.value for place, value in stored.items() if value.value is not None}
    if not numbers:
        return
    rows: defaultdict[int, list[TableCell]] = defaultdict(list)
    for cell in sorted(table.cells, key=lambda cell: (cell.row, cell.col)):
        if cell.text.strip():
            rows[cell.row].append(cell)
    with_values = {row for row, _ in stored}
    first_col = min(col for _, col in stored)
    titles = [
        row
        for row, cells in rows.items()
        if row not in with_values
        and (row > min(with_values) or not any(cell.is_column_header for cell in cells))
        and (len(cells) == 1 or all(cell.col < first_col for cell in cells))
    ]
    headings = [
        [cell for cell in cells if cell.col]
        for row, cells in rows.items()
        if row not in with_values and row not in titles
    ]
    labels = {
        row: [
            cell
            for cell in rows[row]
            if cell.col < min(col for r, col in stored if r == row) and has_letter(cell.text)
        ]
        for row in with_values
    }
    yield from number_errors(rows, numbers)
    yield from label_errors(rows, labels)
    yield from title_errors(rows, titles, numbers)
    yield from joined_errors(rows, titles, labels)
    yield from heading_errors(headings)
    for kind, cells in (
        ("Unit lost in a row label", [cell for row in labels.values() for cell in row]),
        ("Unit lost in a section title", [cell for row in titles for cell in rows[row]]),
        ("Unit lost in a heading", [cell for row in headings for cell in row]),
    ):
        for cell in cells:
            if has_letter(cell.text) and UNIT.search(cell.text):
                yield Error(kind, {cell: replace(cell, text=without_unit(cell.text))}, {})


def number_errors(
    rows: dict[int, list[TableCell]], numbers: dict[Place, Decimal]
) -> Iterator[Error]:
    at = {(cell.row, cell.col): cell for cells in rows.values() for cell in cells}
    for (row, col), value in numbers.items():
        cell = at[row, col]
        for kind, place in (
            ("Number in the next row", (row + 1, col)),
            ("Number in the next column", (row, col + 1)),
        ):
            other = at.get(place)
            if other and place in numbers and value != numbers[place]:
                changes = {
                    cell: replace(cell, row=other.row, col=other.col),
                    other: replace(other, row=row, col=col),
                }
                yield Error(kind, changes, {(row, col): place, place: (row, col)})
        if value < 0:
            kind, text = "Sign of a negative number lost", re.sub(r"[^0-9.,%]", "", cell.text)
        else:
            kind, text = "Brackets added to a number", f"({cell.text})"
        yield Error(kind, {cell: replace(cell, text=text)}, {})
        if "%" in cell.text:
            text = cell.text.replace("%", "")
            yield Error('"%" lost in the cell', {cell: replace(cell, text=text)}, {})


def meaning(unit: str | None) -> Unit | None:
    """The same for "(In ₹ crore)" and "₹ crore"."""
    found = named_unit(unit or "")
    return replace(found, raw="money") if found and found.is_money else found


def label_errors(
    rows: dict[int, list[TableCell]], labels: dict[int, list[TableCell]]
) -> Iterator[Error]:
    for upper, lower in pairwise(rows):
        above, below = labels.get(upper), labels.get(lower)
        if not above or not below:
            continue
        pairs = [
            (a, b)
            for a, b in zip(above, below, strict=False)
            if a.col == b.col and a.text != b.text
        ]
        if [cell.text for cell in above] != [cell.text for cell in below]:
            yield Error("Row labels swapped", swapped_rows(above, below), {})
        if len(above) == len(below) > 1:
            for a, b in pairs:
                yield Error("One of several label cells swapped", swapped_rows([a], [b]), {})


def title_errors(
    rows: dict[int, list[TableCell]], titles: list[int], numbers: dict[Place, Decimal]
) -> Iterator[Error]:
    for upper, lower in pairwise(rows):
        for kind, title, other in (
            ("Section title one row too low", upper, lower),
            ("Section title one row too high", lower, upper),
        ):
            if title in titles and any(row == other for row, _ in numbers):
                moved = {(row, col): (title, col) for row, col in numbers if row == other}
                yield Error(kind, swapped_rows(rows[title], rows[other]), moved)
    for first, second in pairwise(titles):
        if [cell.text for cell in rows[first]] != [cell.text for cell in rows[second]]:
            yield Error("Two section titles swapped", swapped_rows(rows[first], rows[second]), {})


def joined_errors(
    rows: dict[int, list[TableCell]], titles: list[int], labels: dict[int, list[TableCell]]
) -> Iterator[Error]:
    """docling put the texts of two rows into one cell, in the first or in the second row."""
    texts = labels | {row: rows[row] for row in titles}
    for upper, lower in pairwise(rows):
        cells = [*texts.get(upper, []), *texts.get(lower, [])]
        if {cell.row for cell in cells} != {upper, lower} or len(cells) != 2:
            continue
        first, second = cells
        if not (first.bbox and second.bbox):
            continue
        text, box = f"{first.text} {second.text}", union(first.bbox, second.bbox)
        kind = ("Two row labels", "Section title and row label", "Two section titles")[
            (upper in titles) + (lower in titles)
        ]
        for kept, lost in ((first, second), (second, first)):
            changes = {kept: replace(kept, text=text, bbox=box), lost: replace(lost, text="")}
            yield Error(f"{kind} in one cell", changes, {})


def heading_errors(headings: list[list[TableCell]]) -> Iterator[Error]:
    for row in headings:
        for left, right in pairwise(row):
            if left.col + left.col_span != right.col or left.text == right.text:
                continue
            if left.col_span == right.col_span:
                changes = {left: replace(left, col=right.col), right: replace(right, col=left.col)}
                yield Error("Two headings swapped", changes, {})
            if unit := UNIT.search(left.text):
                changes = {
                    left: replace(left, text=without_unit(left.text)),
                    right: replace(right, text=f"{right.text} {unit[0]}"),
                }
                yield Error("Unit moved to the next heading", changes, {})


def swapped_rows(first: list[TableCell], second: list[TableCell]) -> Changes:
    return {
        **{cell: replace(cell, row=second[0].row) for cell in first},
        **{cell: replace(cell, row=first[0].row) for cell in second},
    }


def without_unit(text: str) -> str:
    return " ".join(UNIT.sub(" ", text).split())


def has_letter(text: str) -> bool:
    return any(map(str.isalpha, text))


if __name__ == "__main__":
    sys.exit(main())
