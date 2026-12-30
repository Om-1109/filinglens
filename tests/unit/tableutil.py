"""Hand-made tables. The companies and all figures are made up.

`printed` lays a table out as a PDF would, with words in the same places; `changed`, `joined`
and `swapped` then put a cell where docling would wrongly put it.
"""

import dataclasses

from filinglens.tables import InterpretedTable, InterpretedValue, interpret_tables
from filinglens.types import BBox, ParsedPage, TableBlock, TableCell, TextBlock, Word

ROW_PT, COL_PT, CHAR_PT = 20, 100, 4
LEFT, TOP = 50, 200
INDENT = "  "  # two spaces move a label to the right

HEADER = ["Particulars", "2026", "2025"]


def printed(
    rows: list[list[str]], *, headers: int = 1, top: float = TOP, label: str = "table"
) -> TableBlock:
    """Labels on the left edge of their column, everything else on its right edge."""
    cells = []
    for row, texts in enumerate(rows):
        for col, text in enumerate(texts):
            if not text:
                continue
            width = CHAR_PT * len(text.strip())
            left = LEFT + COL_PT * col
            left += CHAR_PT * (len(text) - len(text.lstrip())) if col == 0 else 90 - width
            y = top + ROW_PT * row
            box = BBox(left, y, left + width, y + 8)
            cells.append(TableCell(row, col, 1, 1, text.strip(), row < headers, False, box))
    n_rows, n_cols = len(rows), max(map(len, rows))
    box = BBox(LEFT - 5, top - 5, LEFT + COL_PT * n_cols, top + ROW_PT * n_rows)
    return TableBlock(label, box, n_rows, n_cols, tuple(cells))


def changed(table: TableBlock, text: str, /, **changes: object) -> TableBlock:
    """The table with other fields for the one cell that has this text."""
    assert [cell.text for cell in table.cells].count(text) == 1
    return dataclasses.replace(
        table,
        cells=tuple(
            dataclasses.replace(cell, **changes) if cell.text == text else cell  # type: ignore[arg-type]
            for cell in table.cells
        ),
    )


def joined(table: TableBlock, first: str, second: str) -> TableBlock:
    """docling put the text of the second cell into the first one."""
    a = next(cell for cell in table.cells if cell.text == first)
    b = next(cell for cell in table.cells if cell.text == second)
    assert a.bbox
    assert b.bbox
    box = BBox(
        min(a.bbox.l, b.bbox.l),
        min(a.bbox.t, b.bbox.t),
        max(a.bbox.r, b.bbox.r),
        max(a.bbox.b, b.bbox.b),
    )
    cell = dataclasses.replace(a, text=f"{a.text} {b.text}", bbox=box)
    kept = tuple(cell if other is a else other for other in table.cells if other is not b)
    return dataclasses.replace(table, cells=kept)


def centred(table: TableBlock, text: str) -> TableBlock:
    """The title is printed in the middle of the table, across all columns from its own on."""
    (cell,) = [cell for cell in table.cells if cell.text == text]
    assert cell.bbox
    middle, half = (table.bbox.l + table.bbox.r) / 2, CHAR_PT * len(text) / 2
    box = dataclasses.replace(cell.bbox, l=middle - half, r=middle + half)
    return changed(table, text, bbox=box, col_span=table.n_cols - cell.col)


def words_of(text: str, box: BBox) -> list[Word]:
    words = []
    left = box.l
    for word in text.split(" "):
        if word:  # more than one space is a gap
            words.append(Word(word, BBox(left, box.t, left + CHAR_PT * len(word), box.b)))
        left += CHAR_PT * (len(word) + 1)
    return words


def text(content: str, top: float, *, left: float = LEFT, label: str = "text") -> TextBlock:
    box = BBox(left, top, left + CHAR_PT * len(content), top + 8)
    return TextBlock(label, content, box, is_furniture=label.startswith("page_"))


def heading(content: str, top: float) -> TextBlock:
    return text(content, top, label="section_header")


def page(
    *blocks: TextBlock | TableBlock, as_printed: TableBlock | None = None, has_text: bool = True
) -> ParsedPage:
    """A page whose words come from its blocks, or from `as_printed` for the table."""
    words = []
    for block in blocks:
        if isinstance(block, TextBlock):
            words += words_of(block.text, block.bbox)
        else:
            for cell in (as_printed or block).cells:
                if cell.bbox:
                    words += words_of(cell.text, cell.bbox)
    raw_text = " ".join(word.text for word in words) if has_text else ""
    return ParsedPage(
        page_no=1,
        width_pt=1000,
        height_pt=1000,
        blocks=blocks,
        raw_text=raw_text,
        words=tuple(words) if has_text else (),
        dropped_repeats=0,
        flags=(),
    )


def only(parsed: ParsedPage) -> InterpretedTable:
    (table,) = interpret_tables(parsed)
    return table


def at(table: InterpretedTable, row: int, col: int) -> InterpretedValue:
    (value,) = [v for v in table.values if (v.row_index, v.col_index) == (row, col)]
    return value


def swapped(table: TableBlock, first: str, second: str) -> TableBlock:
    """docling put each of the two cells in the column of the other. The page stays the same."""
    a = next(cell for cell in table.cells if cell.text == first)
    b = next(cell for cell in table.cells if cell.text == second)
    return changed(changed(table, first, col=b.col), second, col=a.col)


def kinds(table: InterpretedTable) -> dict[str, str]:
    return {value.raw_value: value.value_kind for value in table.values}


CRORE = "(In ₹ crore)"


def with_unit(
    table: TableBlock, line: str = CRORE, *, as_printed: TableBlock | None = None
) -> InterpretedTable:
    """The table with a unit line over it. A number without a unit is never checked."""
    return only(page(text(line, 180), table, as_printed=as_printed))


def reasons(table: InterpretedTable) -> dict[str, tuple[str, ...]]:
    return {value.raw_value: value.unchecked_reasons for value in table.values}


def checked(table: InterpretedTable) -> set[str]:
    return {
        value.raw_value
        for value in table.values
        if value.value_kind == "number" and not value.unchecked_reasons
    }


def without(table: TableBlock, text: str) -> TableBlock:
    """docling lost the cell. The page still prints it."""
    kept = tuple(cell for cell in table.cells if cell.text != text)
    assert len(kept) == len(table.cells) - 1
    return dataclasses.replace(table, cells=kept)


def overrides(table: InterpretedTable) -> dict[str, str | None]:
    return {value.raw_value: value.unit_override for value in table.values}
