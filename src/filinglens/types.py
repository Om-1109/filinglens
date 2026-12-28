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


@dataclass(frozen=True, slots=True)
class ParsedPage:
    page_no: int
    width_pt: float
    height_pt: float
    blocks: tuple[TextBlock | TableBlock, ...]  # in reading order
    dropped_repeats: int  # text blocks left out because a table's cells already hold them
    flags: tuple[str, ...]  # image_table: docling found a table here but no rows in it


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    pages: tuple[ParsedPage, ...]
    failed_pages: tuple[int, ...]  # requested but not parsed; these are not in pages
