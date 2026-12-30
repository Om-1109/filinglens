"""What the PDF prints in a table, and which cell holds it. Pure functions.

docling's cells are a claim; the PDF's own words are the evidence. Every printed word belongs to
one cell: to the nearest one that contains it, or else to the one it stands in, which then does
not read as printed. A word that stands in no cell is lost.
"""

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from itertools import pairwise

from filinglens.quality import NEAR_PT, distance, fold
from filinglens.types import BBox, TableBlock, TableCell, Word

SAME_LINE_PT = 3.0  # between the middles of two words on one printed line
WORD_GAP_PT = 5.0  # more than a space, less than the gap between two columns
_LIST_MARK = re.compile(r"\W*(?:[a-z]|[ivx]+|[0-9]{1,2}(?:\.[0-9]{1,2})?)?\W*", re.IGNORECASE)


@dataclass(eq=False, slots=True)
class PrintedWord:
    text: str
    bbox: BBox
    says: str = field(init=False)  # empty for a word of signs only, such as "-"
    cell: TableCell | None = None  # None if it is lost
    is_read: bool = False  # whether the text of the cell contains it

    def __post_init__(self) -> None:
        self.says = _characters(self.text)


@dataclass(frozen=True, slots=True)
class Segment:
    """Words printed next to each other on one line."""

    text: str
    bbox: BBox


class PrintedTable:
    def __init__(self, table: TableBlock, words: Iterable[Word]) -> None:
        self.words = sorted(
            (
                PrintedWord(fold(word.text), word.bbox)
                for word in words
                if word.bbox and distance(word.bbox, table.bbox) == 0
            ),
            key=lambda word: (middle(word.bbox), word.bbox.l),
        )
        self._middles = [middle(word.bbox) for word in self.words]
        self._find_cells(table)
        self._of: defaultdict[TableCell, list[PrintedWord]] = defaultdict(list)
        for word in self.words:
            if word.cell:
                self._of[word.cell].append(word)
        self.lost = [word for word in self.words if word.cell is None]
        # Of every label and heading: whether it is whole, and the cells that go on beside it.
        self._readings: dict[TableCell, tuple[bool, set[TableCell | None]]] = {}

    def _find_cells(self, table: TableBlock) -> None:
        best: dict[PrintedWord, tuple[bool, float, float]] = {}
        copies = Counter(word.text for word in self.words)
        for cell in table.cells:
            text, says, box = fold(cell.text), _characters(cell.text), cell.bbox
            if not text:
                continue
            if box is None:
                # Without a place, only a word that is printed once can be the right one.
                near = [(word, NEAR_PT) for word in self.words if copies[text] == 1]
                near = [(word, away) for word, away in near if word.text == text]
                size = 0.0
            else:
                words = self._between(box.t - NEAR_PT, box.b + NEAR_PT)
                near = [(word, distance(word.bbox, box)) for word in words]
                size = (box.r - box.l) * (box.b - box.t)
            for word, away in near:
                is_read = word.says in says if word.says else word.text in text
                rank = (not is_read, away, size)
                if away <= NEAR_PT and (word not in best or rank < best[word]):
                    best[word], word.cell, word.is_read = rank, cell, is_read

    def _between(self, top: float, bottom: float) -> list[PrintedWord]:
        return self.words[bisect_left(self._middles, top) : bisect_right(self._middles, bottom)]

    def of(self, cell: TableCell) -> list[PrintedWord]:
        return self._of.get(cell, [])

    def line(self, box: BBox) -> list[PrintedWord]:
        """The words on the same printed line, from left to right."""
        near = self._between(middle(box) - SAME_LINE_PT, middle(box) + SAME_LINE_PT)
        return sorted(near, key=lambda word: word.bbox.l)

    def pieces(self, cell: TableCell) -> list[BBox]:
        """The parts of a cell that stand apart from each other, or on different lines."""
        return [piece.bbox for piece in segments(self.of(cell))]

    def reads_as_printed(self, cell: TableCell, beside: Collection[TableCell] = ()) -> bool:
        """Whether a label or heading has exactly the words that the PDF prints there.

        A lost word may be the unit, such as "%", or the name of another row. So no other word
        may stand next to it either, unless it is in one of the cells `beside`.
        """
        if cell not in self._readings:
            words = self.of(cell)
            as_printed = "".join(word.says for word in words)
            self._readings[cell] = (
                Counter(as_printed) == Counter(_characters(cell.text))
                and not _is_in_two_pieces(segments(words)),
                {
                    other.cell
                    for word in words
                    for other in self.line(word.bbox)
                    if gap(other.bbox, word.bbox) <= WORD_GAP_PT
                },
            )
        is_whole, neighbours = self._readings[cell]
        return is_whole and neighbours <= {cell, *beside}


def _is_in_two_pieces(pieces: list[Segment]) -> bool:
    """Far apart on one line they are two labels or headings, except after a list mark."""
    return any(
        same_line(a.bbox, b.bbox) and not _LIST_MARK.fullmatch(a.text) for a, b in pairwise(pieces)
    )


def segments(words: Iterable[Word | PrintedWord]) -> list[Segment]:
    """The pieces of text on each printed line."""
    found: list[Segment] = []
    for line in printed_lines(words):
        for index, word in enumerate(line):
            if index and word.bbox.l - line[index - 1].bbox.r <= WORD_GAP_PT:
                found[-1] = join(found[-1], word)
            else:
                found.append(word)
    return found


def printed_lines(words: Iterable[Word | PrintedWord]) -> list[list[Segment]]:
    """The words of each printed line from left to right, each as a segment of its own."""
    placed = [Segment(word.text, word.bbox) for word in words if word.bbox]
    lines: list[list[Segment]] = []
    for word in sorted(placed, key=lambda word: middle(word.bbox)):
        if lines and same_line(lines[-1][-1].bbox, word.bbox):
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda word: word.bbox.l) for line in lines]


def join(a: Segment, b: Segment) -> Segment:
    return Segment(f"{a.text} {b.text}", union(a.bbox, b.bbox))


def _characters(text: str) -> str:
    """Letters, digits and unit marks: docling and pdfium differ in spaces and punctuation."""
    return "".join(char for char in fold(text).lower() if char.isalnum() or char in "%`₹$€£")


def middle(box: BBox) -> float:
    return (box.t + box.b) / 2


def same_line(a: BBox, b: BBox) -> bool:
    return abs(middle(a) - middle(b)) < SAME_LINE_PT


def is_above(a: BBox, b: BBox) -> bool:
    return middle(a) <= middle(b) - SAME_LINE_PT


def share_columns(a: BBox, b: BBox) -> bool:
    return min(a.r, b.r) > max(a.l, b.l)


def gap(a: BBox, b: BBox) -> float:
    """The empty space between them from left to right; 0 if one is over the other."""
    return max(a.l - b.r, b.l - a.r, 0.0)


def union(a: BBox, b: BBox) -> BBox:
    return BBox(min(a.l, b.l), min(a.t, b.t), max(a.r, b.r), max(a.b, b.b))
