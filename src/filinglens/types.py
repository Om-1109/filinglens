"""What a parsed PDF looks like to the rest of the code. No docling types here.

Boxes are in PDF points with the origin at the top left of the page.
Page numbers are 1-based PDF page indexes, never printed page numbers.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BBox:
    l: float  # noqa: E741  (l, t, r, b are the stored field names)
    t: float
    r: float
    b: float


@dataclass(frozen=True, slots=True)
class Word:
    """One word of the PDF's own text layer, read without docling."""

    text: str
    bbox: BBox | None  # None if the PDF gives no usable position


@dataclass(frozen=True, slots=True)
class TextBlock:
    label: str  # docling's label, e.g. text, section_header, list_item, page_footer
    text: str
    bbox: BBox
    is_furniture: bool  # a running header or footer


@dataclass(frozen=True, slots=True)
class TableCell:
    row: int
    col: int
    row_span: int
    col_span: int
    text: str
    is_column_header: bool
    is_row_header: bool
    bbox: BBox | None  # None if docling gives none; never invented


@dataclass(frozen=True, slots=True)
class TableBlock:
    label: str  # table, or document_index for a table of contents
    bbox: BBox
    n_rows: int
    n_cols: int
    cells: tuple[TableCell, ...]
    flags: tuple[str, ...] = ()  # set by quality.py


@dataclass(frozen=True, slots=True)
class ParsedPage:
    page_no: int
    # The page as shown, after rotation. Both None if docling gave no usable size.
    width_pt: float | None
    height_pt: float | None
    blocks: tuple[TextBlock | TableBlock, ...]  # in reading order; none if parsing failed
    raw_text: str  # the PDF's own text layer, read without docling
    words: tuple[Word, ...]  # the words of raw_text
    dropped_repeats: int  # text blocks left out because a table's cells already hold them
    # parse_failed; image_table: docling found a table but no rows in it
    flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    pages: tuple[ParsedPage, ...]  # every page that was asked for, also a failed one

    @property
    def failed_pages(self) -> tuple[int, ...]:
        return tuple(page.page_no for page in self.pages if "parse_failed" in page.flags)
