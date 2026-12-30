"""Cut the text of a filing into chunks for search. Pure functions: no files, no database.

A chunk is always a piece of page.text, cut out by its offsets and never rewritten, so a citation
finds its exact words again. What a reader would know from the rest of the page (heading, title,
unit, column headers) goes into a prefix. It is embedded with the chunk but never quoted.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import reduce
from itertools import takewhile, zip_longest

from filinglens.errors import PermanentError
from filinglens.printed import union
from filinglens.quality import CheckedPage, PlacedBlock, is_heading, without_invisible
from filinglens.tables import InterpretedTable
from filinglens.types import BBox, TableBlock, TextBlock
from filinglens.units import read_unit

MAX_TOKENS = 450  # of prefix and content together, special tokens included
SPECIAL_TOKENS = 2  # [CLS] and [SEP]
MAX_PREFIX_TOKENS = 150
MAX_ROW_TOKENS = MAX_TOKENS - SPECIAL_TOKENS - 40  # of a row that is not cut; 40 for its context
LEAD_TOKENS = 50  # so much text right before a table moves into the table's first chunk
MAX_LEAD_TOKENS = 100
MAX_ROW_LABEL_TOKENS = 40

# The range of every token of a text, without the special tokens.
type TokenSpans = Callable[[str], Sequence[tuple[int, int]]]

# Not after "Mr.", "Rs.", "No.", "Ltd." or an initial, and not after the number of a list item.
_SENTENCE_END = re.compile(
    r"\n|(?:[!?]|(?<!\b[A-Za-z])(?<!\b[A-Z][a-z])(?<!\b[A-Z][a-z][a-z])(?<!^[0-9])(?<!^[0-9][0-9])\.)"
    r"[\"'\u201d\u2019)\]]*[ \t]+(?=[\"'\u201c\u2018(\[]*[^\W\d_a-z])",
    re.MULTILINE,
)
_SPACE = re.compile(r"[ \t\n]+")
_CELL_END = re.compile(r"[\t\n]")


class ChunkTooLongError(PermanentError):
    """A fault of this module: the model would read only a part of the chunk."""


@dataclass(frozen=True, slots=True)
class Chunk:
    page_no: int
    table_no: int | None  # its table among page.blocks, from 0; None for text
    content: str
    context_prefix: str
    char_start: int
    char_end: int
    bboxes: tuple[BBox, ...]
    token_count: int  # of embedded_text, special tokens included

    @property
    def embedded_text(self) -> str:
        return f"{self.context_prefix}\n{self.content}"


def chunk_document(
    pages: Sequence[CheckedPage],
    tables: Sequence[Sequence[InterpretedTable]],
    token_spans: TokenSpans,
) -> list[Chunk]:
    """The chunks of a filing in reading order. `tables` has the tables of each page."""
    chunks: list[Chunk] = []
    path: tuple[str, ...] = ()
    for page, found in zip(pages, tables, strict=True):
        if "parse_failed" in page.page.flags:
            path = ()  # it may have had another heading
        groups = _groups(page, path)
        if groups:
            path = groups[-1].path
        chunks += _PageCutter(page, found, token_spans).cut(groups)
    return chunks


@dataclass(slots=True)
class _Group:
    """A table, or the text blocks that follow each other under one heading."""

    path: tuple[str, ...]
    blocks: list[PlacedBlock]

    @property
    def is_table(self) -> bool:
        return isinstance(self.blocks[0].block, TableBlock)


def _groups(page: CheckedPage, path: tuple[str, ...]) -> list[_Group]:
    """`path` has the last headings of the pages before. Headings printed together belong together.

    docling does not say which heading is above which, so older ones are not kept.
    """
    groups: list[_Group] = []
    after_heading = False
    for placed in page.blocks:
        if is_heading(placed.block):
            text = page.text[placed.start : placed.end]
            path = (*path, text) if after_heading else (text,)
        is_new = is_heading(placed.block) and not after_heading
        if not groups or is_new or groups[-1].is_table or isinstance(placed.block, TableBlock):
            groups.append(_Group(path, [placed]))
        else:
            groups[-1].blocks.append(placed)
            groups[-1].path = path
        after_heading = is_heading(placed.block)
    return groups


@dataclass(frozen=True, slots=True)
class _Context:
    """What the prefix of a chunk says."""

    path: tuple[str, ...]
    sentence: str = ""  # that names the table, such as "Trade receivables are as follows:"
    unit: str | None = None
    columns: tuple[str, ...] = ()  # one entry for each cell of a row, so that they line up
    row: str = ""

    @property
    def text(self) -> str:
        lines = [
            " > ".join(self.path),
            self.sentence,
            f"Unit: {self.unit}" if self.unit else "",
            f"Columns: {' | '.join(self.columns)}" if any(self.columns) else "",
            f"Row: {self.row}" if self.row else "",
        ]
        return "\n".join(filter(None, lines))


@dataclass(frozen=True, slots=True)
class _Lead:
    """The end of the text before a table that belongs to the table."""

    start: int
    sentence: str
    blocks: Sequence[PlacedBlock]


class _PageCutter:
    def __init__(
        self, page: CheckedPage, tables: Sequence[InterpretedTable], token_spans: TokenSpans
    ) -> None:
        self._page, self._text, self._spans = page, page.text, token_spans
        in_order = [block for block in page.page.blocks if isinstance(block, TableBlock)]
        # By block, not by counting: the reading order of page.blocks can be another one.
        self._tables = {
            id(block): (number, table)
            for number, (block, table) in enumerate(zip(in_order, tables, strict=True))
        }

    def cut(self, groups: Sequence[_Group]) -> Iterator[Chunk]:
        lead: _Lead | None = None
        for group, following in zip_longest(groups, groups[1:]):
            if group.is_table:
                yield from self._cut_table(group, lead)
                lead = None
                continue
            lead = self._lead(group) if following and following.is_table else None
            end = lead.start if lead else group.blocks[-1].end
            prefix = self._fit(_Context(group.path), MAX_PREFIX_TOKENS)
            room = MAX_TOKENS - SPECIAL_TOKENS - self._count(prefix)
            for start, stop in self._pieces(group.blocks[0].start, end, room):
                yield self._chunk(None, start, stop, prefix, _boxes(group.blocks, start, stop))

    def _count(self, text: str) -> int:
        return len(self._spans(text))

    def _chunk(
        self, table_no: int | None, start: int, end: int, prefix: str, boxes: Sequence[BBox]
    ) -> Chunk:
        content = self._text[start:end]
        chunk = Chunk(
            self._page.page.page_no, table_no, content, prefix, start, end, tuple(boxes), 0
        )
        count = self._count(chunk.embedded_text) + SPECIAL_TOKENS
        if count > MAX_TOKENS:
            raise ChunkTooLongError(f"page {chunk.page_no}: {count} tokens from character {start}")
        return replace(chunk, token_count=count)

    def _fit(self, context: _Context, room: int) -> str:
        """As much context as fits. Only whole parts are left out: half a name is another name."""
        while self._count(context.text) > room:
            if len(context.path) > 1:
                context = replace(context, path=context.path[-1:])
            elif context.sentence:
                context = replace(context, sentence="")
            elif context.columns:
                context = replace(context, columns=context.columns[:-1])
            elif context.path:
                context = replace(context, path=())
            else:
                return ""
        return context.text

    def _pieces(
        self, start: int, end: int, room: int, *, by_cell: bool = False
    ) -> Iterator[tuple[int, int]]:
        """Cut a range at sentence ends, or else at spaces, or else between two tokens.

        With `by_cell`, cut it between two cells if the piece is at least half full then.
        """
        while spans := self._spans(self._text[start:end]):
            stop = end
            if len(spans) > room:
                limit = start + spans[room][0]  # here starts the first token that does not fit
                half = start + spans[room // 2][0]
                stop = (
                    (by_cell and self._last(_CELL_END, half, limit))
                    or self._last(_SENTENCE_END, start, limit)
                    or self._last(_SPACE, start, limit)
                    or limit
                )
            piece = self._text[start:stop].rstrip()
            if self._count(piece):
                yield start, start + len(piece)
            start = stop

    def _last(self, mark: re.Pattern[str], start: int, limit: int) -> int | None:
        """Where the last such mark ends, after `start` and up to `limit`."""
        # A pattern may look at the character after the mark, so let it see one more.
        ends = (match.end() for match in mark.finditer(self._text, start, limit + 1))
        return max((end for end in ends if start < end <= limit), default=None)

    def _lead(self, group: _Group) -> _Lead | None:
        """What stands right before a table and is about it: a unit line, a caption, "... are:"."""
        blocks = group.blocks
        first = len(blocks)
        while first and _is_note_of_table(blocks[first - 1].block):
            first -= 1
        start = blocks[first].start if first < len(blocks) else None
        sentence = ""
        if first and not is_heading(blocks[first - 1].block):
            named = blocks[first - 1]
            begin = self._last(_SENTENCE_END, named.start, named.end - 1) or named.start
            text = self._text[begin : named.end].rstrip()
            if text.endswith(":") and self._count(text) <= MAX_LEAD_TOKENS:
                start, sentence = begin, text
        if self._count(self._text[blocks[0].start : blocks[-1].end]) <= LEAD_TOKENS:
            start = blocks[0].start
        return None if start is None else _Lead(start, sentence, blocks)

    def _cut_table(self, group: _Group, lead: _Lead | None) -> Iterator[Chunk]:
        """Whole rows, as many as fit."""
        (placed,) = group.blocks
        number, table = self._tables[id(placed.block)]
        rows = list(self._rows(placed))
        sizes = [self._count(self._text[start:end]) for start, end in rows]
        spanned, titles = _spanned_rows(table), _title_rows(table)
        path, sentence = group.path, lead.sentence if lead else ""
        # The title was found by its place on the page. It is surer than the last heading of the
        # text, but not than the heading of the sentence that names the table.
        if table.title and not (
            path and (sentence or _one_line(path[-1]) == _one_line(table.title))
        ):
            path = (_one_line(table.title),)
        first = 0
        while first < len(rows):
            context = _Context(path, unit=table.unit_raw, columns=_columns(table, first))
            start = rows[first][0]
            if lead and first == 0:
                start = lead.start
            else:
                context = replace(context, sentence=sentence)
            prefix = self._fit(context, MAX_PREFIX_TOKENS)
            room = MAX_TOKENS - SPECIAL_TOKENS - self._count(prefix)
            used = [self._count(self._text[start : rows[first][0]])]
            stop = first  # the first row that does not fit
            while stop < len(rows) and used[-1] + sizes[stop] <= room:
                used.append(used[-1] + sizes[stop])
                stop += 1
            if stop < len(rows) and table.header_rows.issuperset(range(first, stop)):
                # The next row is long. It stays whole if it can, or else the header rows above
                # it, if any, go with its first piece.
                if stop == first or not sizes[stop] <= MAX_ROW_TOKENS < used[-1] + sizes[stop]:
                    boxes = [*_lead_boxes(lead, start), _row_box(table, range(first, stop + 1))]
                    yield from self._cut_row(number, start, rows[stop], context, sentence, boxes)
                    first = stop + 1
                    continue
            elif stop < len(rows):
                stop = _best_stop(first, stop, used, spanned, titles)
            if used[stop - first]:
                boxes = [*_lead_boxes(lead, start), _row_box(table, range(first, stop))]
                yield self._chunk(number, start, rows[stop - 1][1], prefix, boxes)
            first = stop

    def _rows(self, placed: PlacedBlock) -> Iterator[tuple[int, int]]:
        start = placed.start
        for line in self._text[placed.start : placed.end].split("\n"):
            yield start, start + len(line)
            start += len(line) + 1

    def _cut_row(
        self,
        number: int,
        start: int,
        row: tuple[int, int],
        context: _Context,
        sentence: str,
        boxes: list[BBox],
    ) -> Iterator[Chunk]:
        """A row that does not fit with its whole context, and the header rows right above it.

        First it gets less context. If that is not enough, it is cut between its cells. Each
        piece then has the headers of its own cells in the prefix, and the label of the row.
        """
        begin, end = row
        size = self._count(self._text[start:end])
        if size <= MAX_ROW_TOKENS:
            prefix = self._fit(context, MAX_TOKENS - SPECIAL_TOKENS - size)
            yield self._chunk(number, start, end, prefix, boxes)
            return
        label = self._text[begin:end].partition("\t")[0]
        if self._count(label) > MAX_ROW_LABEL_TOKENS:
            label = ""
        room = MAX_TOKENS - SPECIAL_TOKENS - MAX_PREFIX_TOKENS
        for left, right in self._pieces(start, end, room, by_cell=True):
            first_col = self._text.count("\t", begin, max(left, begin))
            last_col = self._text.count("\t", begin, max(right, begin))
            piece = replace(
                context,
                sentence=sentence if left > start else context.sentence,
                columns=context.columns[first_col : last_col + 1],
                row=label if left > begin else "",
            )
            yield self._chunk(number, left, right, self._fit(piece, MAX_PREFIX_TOKENS), boxes)


def _is_note_of_table(block: TextBlock | TableBlock) -> bool:
    return isinstance(block, TextBlock) and (
        block.label == "caption" or read_unit(block.text) is not None
    )


def _best_stop(
    first: int, stop: int, used: Sequence[int], spanned: set[int], titles: set[int]
) -> int:
    """Where to cut a table that goes on: before a title, and not inside a cell over many rows."""
    uncut = [row for row in range(first + 1, stop + 1) if row not in spanned]
    stop = uncut[-1] if uncut else stop
    # The rows below a section title need it. But do not leave the chunk half empty for that.
    late = [
        row
        for row in range(first + 1, stop)
        if row in titles and used[row - first] * 2 >= used[stop - first]
    ]
    return late[-1] if late else stop


def _spanned_rows(table: InterpretedTable) -> set[int]:
    """Rows that go on with a cell of the row above, such as a label over three rows."""
    return {
        row
        for cell in table.block.cells
        if cell.text.strip() and cell.row not in table.header_rows
        for row in range(cell.row + 1, cell.row + cell.row_span)
    }


def _title_rows(table: InterpretedTable) -> set[int]:
    """Rows with one text and no value, in a table that has values."""
    with_values = {value.row_index for value in table.values}
    texts = Counter(cell.row for cell in table.block.cells if cell.text.strip())
    alone = {row for row, count in texts.items() if count == 1}
    return alone - with_values - table.header_rows if with_values else set()


def _columns(table: InterpretedTable, row: int) -> tuple[str, ...]:
    """The headers over each cell of the row, from top to bottom, or none if they may be wrong."""
    if "misplaced_number" in table.block.flags:
        return ()
    # A chunk may begin with the header itself.
    row = next((r for r in range(row, table.block.n_rows) if r not in table.header_rows), row)
    nearest = max((header for header in table.header_rows if header < row), default=-1)
    rows = set(takewhile(table.header_rows.__contains__, range(nearest, -1, -1)))
    heads = [cell for cell in table.block.cells if cell.row in rows and cell.text.strip()]
    heads.sort(key=lambda head: head.row)
    # Two numbers in one cell can come from two columns.
    is_merged = "merged_values" in table.block.flags
    unproven = {
        value.col_index
        for value in table.values
        if "column" in value.unchecked_reasons or (is_merged and value.value_kind == "unparsed")
    }
    return tuple(
        ""
        if col in unproven
        else " ".join(
            dict.fromkeys(
                _one_line(head.text) for head in heads if head.col <= col < head.col + head.col_span
            )
        )
        for col in range(table.block.n_cols)
    )


def _row_box(table: InterpretedTable, rows: range) -> BBox:
    boxes = [cell.bbox for cell in table.block.cells if cell.bbox and cell.row in rows]
    return reduce(union, boxes) if boxes else table.block.bbox


def _lead_boxes(lead: _Lead | None, start: int) -> list[BBox]:
    return _boxes(lead.blocks, start, lead.blocks[-1].end) if lead and start == lead.start else []


def _boxes(blocks: Sequence[PlacedBlock], start: int, end: int) -> list[BBox]:
    return [placed.block.bbox for placed in blocks if placed.start < end and placed.end > start]


def _one_line(text: str) -> str:
    return " ".join(without_invisible(text).split())
