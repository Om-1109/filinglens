"""The PDF's own text layer, read with pdfium and independent of docling."""

import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pypdfium2

from filinglens.errors import UnreadablePdfError
from filinglens.types import BBox, Word

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PdfPage:
    page_no: int
    raw_text: str | None  # None if pdfium cannot read the page, "" if it has no text
    words: tuple[Word, ...]


def page_count(pdf: Path) -> int:
    """Raise UnreadablePdfError if pdfium cannot open the file."""
    with _open(pdf) as document:
        return len(document)


def read_pages(pdf: Path, first_page: int, last_page: int) -> list[PdfPage]:
    with _open(pdf) as document:
        return [
            _read_page(document, pdf.name, page_no) for page_no in range(first_page, last_page + 1)
        ]


def clean_text(text: str) -> str:
    """Remove what Postgres cannot store: NUL and halves of surrogate pairs."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def _open(pdf: Path) -> Any:
    with pdf.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise UnreadablePdfError(f"{pdf.name}: not a PDF")
    try:
        return pypdfium2.PdfDocument(pdf)
    except pypdfium2.PdfiumError as error:
        raise UnreadablePdfError(f"{pdf.name}: not a readable PDF: {error}") from error


def _read_page(document: Any, name: str, page_no: int) -> PdfPage:
    try:
        page = document[page_no - 1]
        text_page = page.get_textpage()
        raw_text = clean_text(text_page.get_text_range())
        words = tuple(_words(page, text_page))
    except pypdfium2.PdfiumError as error:
        # One bad page must not stop the document. docling may still be able to read it.
        _log.warning("%s: pdfium cannot read page %d: %s", name, page_no, error)
        return PdfPage(page_no, None, ())
    without_place = sum(word.bbox is None for word in words)
    if without_place:
        _log.warning("%s: page %d: %d words have an invalid position", name, page_no, without_place)
    return PdfPage(page_no, raw_text, words)


def _words(page: Any, text_page: Any) -> Iterator[Word]:
    count = text_page.count_chars()
    chars = [clean_text(text_page.get_text_range(index, 1)) for index in range(count)]
    text = ""
    box: _Rect | None = None
    last: _Rect | None = None
    for index, char in enumerate([*chars, " "]):
        # A row of dots leads the eye from a title to its page number. It joins no words.
        is_leader = char == "." and "." in (
            *chars[max(index - 1, 0) : index],
            *chars[index + 1 : index + 2],
        )
        ends_word = is_leader or not char.strip()
        char_box = None if ends_word else _char_box(text_page, index)
        # pdfium puts no space between a page number and the text it happens to come before.
        if text and (ends_word or _far_apart(last, char_box)):
            yield Word(text, None if box is None else _as_shown(page, box))
            text = ""
        if not ends_word:
            box = _union(box, char_box) if text and box and char_box else char_box
            text += char
            last = char_box


type _Rect = tuple[float, float, float, float]  # left, bottom, right, top, as pdfium gives it


def _char_box(text_page: Any, index: int) -> _Rect | None:
    """None if pdfium has no usable position: it can return NaN when a position overflows."""
    try:
        box: _Rect = text_page.get_charbox(index)
    except pypdfium2.PdfiumError:
        return None
    return box if all(map(math.isfinite, box)) else None


def _far_apart(a: _Rect | None, b: _Rect | None) -> bool:
    """Whether the gap between two characters is wider than the larger of them."""
    if a is None or b is None:
        return a is not b  # a word has a position for all of its characters or for none
    gap = max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])
    return gap > max(a[2] - a[0], a[3] - a[1], b[2] - b[0], b[3] - b[1])


def _union(a: _Rect, b: _Rect) -> _Rect:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _as_shown(page: Any, box: _Rect) -> BBox:
    """pdfium ignores the page's rotation and visible area; docling's boxes follow both."""
    left, bottom, right, top = page.get_bbox()
    l, b, r, t = box[0] - left, box[1] - bottom, box[2] - left, box[3] - bottom  # noqa: E741
    width, height = right - left, top - bottom
    match page.get_rotation():
        case 90:
            return BBox(b, l, t, r)
        case 180:
            return BBox(width - r, b, width - l, t)
        case 270:
            return BBox(height - t, width - r, height - b, width - l)
        case _:
            return BBox(l, height - t, r, height - b)
