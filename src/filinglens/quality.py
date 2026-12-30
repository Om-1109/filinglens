"""Checks on parsed pages. Pure functions: no files, no database, no docling."""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from filinglens.errors import InvalidTableError
from filinglens.types import BBox, ParsedDocument, ParsedPage, TableBlock, TextBlock, Word

BOX_TOLERANCE_PT = 1.0
LOW_TEXT_CHARS = 50  # a cover or a scan; the shortest page with real text had 92
MIN_NUMERIC_RECALL = 0.95
NEAR_PT = 3.0  # from the middle of a word to the box of the text that holds it
SHARED_WIDTH_PT = 5.0  # two blocks of one column share more than this
OVERLAP_PT = 2.0  # so far the boxes of two blocks below each other may overlap

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_DOTS = re.compile(r"\.{4,}")  # from an entry of a table of contents to its page number
# Control characters except TAB and line break, such as "indent to here" of a layout program, and
# the soft hyphen. They have no width, so a quote typed from the page would not match.
_INVISIBLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\xad]")
# The last two are how pdfium marks a hyphen at the end of a line.
_SAME_SIGNS = str.maketrans(
    "\u2010\u2011\u2012\u2013\u2014\u2212\u2018\u2019\u201c\u201d\ufffe\uffff", "------''\"\"--"
)


@dataclass(frozen=True, slots=True)
class PlacedBlock:
    """A block of the body and its place in the text of the page: text[start:end]."""

    block: TextBlock | TableBlock
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class CheckedPage:
    page: ParsedPage  # with its page flags and table flags
    text: str  # the body in reading order, without running headers and footers
    blocks: tuple[PlacedBlock, ...]  # what the text consists of
    numeric_recall: float | None  # None if raw_text has no number


def check_document(document: ParsedDocument, window_pages: int) -> tuple[CheckedPage, ...]:
    last_page = document.pages[-1].page_no if document.pages else 0
    running = _running_lines(document)
    return tuple(_check_page(page, window_pages, last_page, running) for page in document.pages)


def _check_page(
    page: ParsedPage, window_pages: int, last_page: int, running: set[str]
) -> CheckedPage:
    for block in page.blocks:
        if isinstance(block, TableBlock):
            check_cells(block, page)
    edges = _tables_at_window_edge(page, window_pages, last_page)
    blocks = tuple(
        replace(
            block,
            flags=(
                *(["window_edge"] if block in edges else []),
                *_missing_box_flags(block),
                *_dropped_word_flags(block, page),
            ),
        )
        if isinstance(block, TableBlock)
        else block
        for block in page.blocks
    )
    recall = numeric_recall(page)
    flags = list(page.flags)
    if len("".join(_all_text(page).split())) < LOW_TEXT_CHARS:
        flags.append("low_text")
    if recall is not None and recall < MIN_NUMERIC_RECALL:
        flags.append("numeric_loss")
    body = [block for block in blocks if _is_body(block, running)]
    placed = _place(body if _is_sideways(page) else _in_reading_order(body))
    return CheckedPage(
        page=replace(page, blocks=blocks, flags=tuple(flags)),
        text="\n".join(_shown_text(each.block) for each in placed),
        blocks=placed,
        numeric_recall=recall,
    )


def _running_lines(document: ParsedDocument) -> set[str]:
    """Header and footer texts that stand on more than one page. Their numbers may differ."""
    pages = Counter(
        line
        for page in document.pages
        for line in {
            _without_digits(block.text)
            for block in page.blocks
            if isinstance(block, TextBlock) and block.is_furniture
        }
    )
    return {line for line, count in pages.items() if count > 1}


def _is_body(block: TextBlock | TableBlock, running: set[str]) -> bool:
    """docling also takes a question at the top of one page for a header. That one is kept."""
    if isinstance(block, TableBlock) or not block.is_furniture:
        return True
    line = _without_digits(block.text)
    return any(map(str.isalpha, line)) and line not in running


def _without_digits(text: str) -> str:
    return re.sub(r"\d+", "", fold(text)).lower()


def _is_sideways(page: ParsedPage) -> bool:
    """Most words are taller than wide, so what stands above is not what is read before."""
    boxes = [word.bbox for word in page.words if word.bbox and len(word.text) > 3]
    return sum(box.b - box.t > box.r - box.l for box in boxes) * 2 > len(boxes)


def _in_reading_order(blocks: Sequence[TextBlock | TableBlock]) -> list[TextBlock | TableBlock]:
    """Put the blocks that docling returned too late before the one they stand above.

    docling can return the bottom of a page before the top of its right column. That text would
    get the heading of another section. Headings right over the later block stay with it.
    """
    late = _late_blocks(blocks)
    ordered: list[int] = []
    for number, block in enumerate(blocks):
        place = next((at for at, other in enumerate(ordered) if number in late[other]), None)
        if place is None:
            ordered.append(number)
            continue
        while (
            place
            and is_heading(heading := blocks[ordered[place - 1]])
            and _is_over(heading, blocks[ordered[place]])
            and _is_above(block, heading)
        ):
            place -= 1
        ordered.insert(place, number)
    return [blocks[number] for number in ordered]


def _late_blocks(blocks: Sequence[TextBlock | TableBlock]) -> list[set[int]]:
    """For each block, the later ones that belong before it: above it and in its columns.

    Blocks that docling returned one after the other in the same columns move together or not at
    all. A list would be torn apart if only its first column stands above another block.
    """
    runs: list[list[int]] = []
    column = None
    for number, block in enumerate(blocks):
        if column and _share_width(column, block.bbox):
            runs[-1].append(number)
            left, right = min(column.l, block.bbox.l), max(column.r, block.bbox.r)
            column = replace(column, l=left, r=right)
        else:
            runs.append([number])
            column = block.bbox
    late: list[set[int]] = []
    for number, block in enumerate(blocks):
        above = [[i for i in run if i > number and _is_above(blocks[i], block)] for run in runs]
        late.append(
            {i for run in above if all(_is_over(blocks[i], block) for i in run) for i in run}
        )
    return late


def _is_over(block: TextBlock | TableBlock, other: TextBlock | TableBlock) -> bool:
    return _is_above(block, other) and _share_width(block.bbox, other.bbox)


def _is_above(block: TextBlock | TableBlock, other: TextBlock | TableBlock) -> bool:
    return block.bbox.b <= other.bbox.t + OVERLAP_PT


def _share_width(a: BBox, b: BBox) -> bool:
    return min(a.r, b.r) - max(a.l, b.l) > SHARED_WIDTH_PT


def is_heading(block: TextBlock | TableBlock) -> bool:
    return isinstance(block, TextBlock) and block.label in ("section_header", "title")


def _place(blocks: Iterable[TextBlock | TableBlock]) -> tuple[PlacedBlock, ...]:
    placed = []
    start = 0
    for block in blocks:
        end = start + len(_shown_text(block))
        placed.append(PlacedBlock(block, start, end))
        start = end + 1  # the line break between two blocks
    return tuple(placed)


def _shown_text(block: TextBlock | TableBlock) -> str:
    return _DOTS.sub("...", without_invisible(_block_text(block)))


def without_invisible(text: str) -> str:
    return _INVISIBLE.sub("", text)


def numeric_recall(page: ParsedPage) -> float | None:
    """The share of the PDF's own numbers that docling also returned, repeats counted.

    A number is left out only if it is known to lie outside the visible page, such as in a
    printer's file name below it. One with an unknown position counts.
    """
    expected = Counter(
        number
        for word in page.words
        if not is_outside(word.bbox, page.width_pt, page.height_pt)
        for number in _NUMBER.findall(word.text)
    )
    if not expected:
        return None
    lost = expected - Counter(_NUMBER.findall(_all_text(page)))
    return 1 - lost.total() / expected.total()


def is_outside(box: BBox | None, width_pt: float | None, height_pt: float | None) -> bool:
    """Whether nothing of the box is on the page. False if that is unknown."""
    if box is None or width_pt is None or height_pt is None:
        return False
    return box.r <= 0 or box.b <= 0 or box.l >= width_pt or box.t >= height_pt


def is_valid_box(box: BBox, width_pt: float, height_pt: float) -> bool:
    return (
        all(math.isfinite(side) for side in (box.l, box.t, box.r, box.b))
        and box.l < box.r
        and box.t < box.b
        and min(box.l, box.t) >= -BOX_TOLERANCE_PT
        and box.r <= width_pt + BOX_TOLERANCE_PT
        and box.b <= height_pt + BOX_TOLERANCE_PT
    )


def check_cells(table: TableBlock, page: ParsedPage) -> None:
    """Raise InvalidTableError if a cell cannot be stored. The database does not check this."""
    if table.n_rows < 1 or table.n_cols < 1:
        raise InvalidTableError(f"page {page.page_no}: a table has no rows or no columns")
    for cell in table.cells:
        fits = (
            min(cell.row, cell.col) >= 0
            and min(cell.row_span, cell.col_span) >= 1
            and cell.row + cell.row_span <= table.n_rows
            and cell.col + cell.col_span <= table.n_cols
        )
        if not fits:
            raise InvalidTableError(
                f"page {page.page_no}: the cell at row {cell.row}, column {cell.col} is outside"
                f" its table of {table.n_rows} rows and {table.n_cols} columns"
            )
        if cell.bbox is None:
            continue
        if page.width_pt is None or page.height_pt is None:
            raise InvalidTableError(f"page {page.page_no}: a table on a page of unknown size")
        if not is_valid_box(cell.bbox, page.width_pt, page.height_pt):
            raise InvalidTableError(
                f"page {page.page_no}: the box of the cell at row {cell.row}, column {cell.col}"
                " is not on the page"
            )


def _all_text(page: ParsedPage) -> str:
    return "\n".join(_block_text(block) for block in page.blocks)


def _block_text(block: TextBlock | TableBlock) -> str:
    return _table_text(block) if isinstance(block, TableBlock) else block.text


def _table_text(table: TableBlock) -> str:
    """One line per row, cells separated by TAB. A cell over several places is written once."""
    grid = [[""] * table.n_cols for _ in range(table.n_rows)]
    for cell in table.cells:
        text = " ".join(cell.text.split())  # a line break or TAB would look like a new cell
        # Two cells can claim one place. Keep both texts.
        grid[cell.row][cell.col] = f"{grid[cell.row][cell.col]} {text}".strip()
    return "\n".join("\t".join(row) for row in grid)


def _tables_at_window_edge(
    page: ParsedPage, window_pages: int, last_page: int
) -> list[TextBlock | TableBlock]:
    """Tables that may go on in the next window, or began in the one before."""
    body = [b for b in page.blocks if isinstance(b, TableBlock) or not b.is_furniture]
    edges = []
    if page.page_no % window_pages == 0 and page.page_no != last_page:
        edges += body[-1:]
    if (page.page_no - 1) % window_pages == 0 and page.page_no != 1:
        edges += body[:1]
    return edges


def _missing_box_flags(table: TableBlock) -> list[str]:
    lost = any(cell.bbox is None and any(map(str.isdigit, cell.text)) for cell in table.cells)
    return ["missing_cell_bbox"] if lost else []


def _dropped_word_flags(table: TableBlock, page: ParsedPage) -> list[str]:
    lost = dropped_words(table, page)
    if not lost:
        return []
    has_digit = any(char.isdigit() for word in lost for char in word.text)
    return ["dropped_words", "dropped_number"] if has_digit else ["dropped_words"]


def dropped_words(table: TableBlock, page: ParsedPage) -> list[Word]:
    """Words printed inside the table of which docling returned too few copies.

    Each word docling returned accounts for one printed word: first for one in the same place,
    then for one near it, so that "1,500" never excuses a lost "500". A word that landed in
    the wrong cell is not dropped, so at last any copy left over in the table counts.
    """
    printed = [word for word in page.words if word.bbox and distance(word.bbox, table.bbox) == 0]
    missing = {index: fold(word.text) for index, word in enumerate(printed)}
    cells = [(cell.bbox or table.bbox, _tokens(cell.text)) for cell in table.cells]
    blocks = [
        (block.bbox, _tokens(block.text)) for block in page.blocks if isinstance(block, TextBlock)
    ]
    for reach, places in ((0.0, cells + blocks), (NEAR_PT, cells + blocks), (math.inf, cells)):
        for box, tokens in places:
            near = [
                index
                for index in missing
                if (place := printed[index].bbox) and distance(place, box) <= reach
            ]
            # Joined words first, or another "Note" could use up the copy that "Note 2" needs.
            _match_joined(missing, near, tokens)
            for index in near:
                if missing.get(index) in tokens:
                    tokens[tokens.index(missing.pop(index))] = ""
    # A bullet is not a word.
    return [printed[index] for index, text in missing.items() if any(map(str.isalnum, text))]


def _match_joined(missing: dict[int, str], near: list[int], tokens: list[str]) -> None:
    """docling and pdfium do not always agree where a word ends, as in "Note2" and "Note 2".

    A matched word leaves `missing`, and a used token becomes empty.
    """
    for index in near:
        if index in missing and missing[index] not in tokens:
            run = _run(tokens, missing[index])
            if run:
                del missing[index]
            for position in run:
                tokens[position] = ""
    for used, token in enumerate(tokens):
        open_words = [index for index in near if index in missing]
        parts = [missing[index] for index in open_words]
        if token not in parts:
            run = _run(parts, token)
            if run:
                tokens[used] = ""
            for position in run:
                del missing[open_words[position]]


def _run(parts: list[str], whole: str) -> range:
    """The neighbouring parts that make up the whole word together, or an empty range."""
    for start in range(len(parts)):
        joined = ""
        for end in range(start, len(parts)):
            joined += parts[end]
            if not parts[end] or not whole.startswith(joined):
                break
            if joined == whole:
                return range(start, end + 1)
    return range(0)


def _tokens(text: str) -> list[str]:
    # pdftext.py splits its words at a row of dots too.
    return [fold(word) for word in re.split(r"\s+|\.{2,}", text) if word]


def distance(inner: BBox, box: BBox) -> float:
    """From the middle of one box to the edge of the other; 0 if it is inside."""
    x, y = (inner.l + inner.r) / 2, (inner.t + inner.b) / 2
    return max(box.l - x, x - box.r, box.t - y, y - box.b, 0.0)


def fold(text: str) -> str:
    """docling changes dashes, quotes and spaces, so make them the same before comparing."""
    return "".join(unicodedata.normalize("NFKC", text).translate(_SAME_SIGNS).split())
