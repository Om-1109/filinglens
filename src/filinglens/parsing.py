"""PDF pages to the dataclasses in types.py. The only module that imports docling."""

import logging
import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    TableFormerMode,
    TableStructureOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.models.utils.hf_model_download import download_hf_model
from docling_core.types.doc import (
    BoundingBox,
    ContentLayer,
    DoclingDocument,
    ProvenanceItem,
    TableItem,
    TextItem,
)

from filinglens.config import LAYOUT_MODEL, TABLE_MODEL, ParseOptions
from filinglens.errors import ParseCrashedError, UnreadablePdfError
from filinglens.pdftext import PdfPage, clean_text, page_count, read_pages
from filinglens.quality import is_outside, is_valid_box
from filinglens.types import BBox, ParsedDocument, ParsedPage, TableBlock, TableCell, TextBlock

_log = logging.getLogger(__name__)

MODELS_DIR = Path("data/cache/models")


def local_models(models_dir: Path = MODELS_DIR) -> Path:
    """Return the folder with both models, downloading them the first time.

    Its name holds both commits, so a changed pin never loads an old copy.
    """
    models = (LAYOUT_MODEL, TABLE_MODEL)
    folder = models_dir / "-".join(commit[:8] for _, commit in models)
    if not folder.exists():
        # Rename at the end: an interrupted download must not look complete. The name is always
        # the same, so that the next try goes on with it and leaves nothing behind.
        partial = folder.with_name(f"{folder.name}.partial")
        for repo, commit in models:
            download_hf_model(repo, revision=commit, local_dir=partial / repo.replace("/", "--"))
        partial.rename(folder)
    return folder


class DoclingParser:
    """Loads the models once, then parses one window of pages per call. OCR is off."""

    def __init__(self, models: Path, options: ParseOptions) -> None:
        pipeline = PdfPipelineOptions(
            # With this set, docling reads models only from this folder and never downloads.
            artifacts_path=models,
            accelerator_options=AcceleratorOptions(
                device=AcceleratorDevice.CPU, num_threads=options.threads
            ),
            do_ocr=False,
            table_structure_options=TableStructureOptions(mode=TableFormerMode(options.table_mode)),
        )
        # The PDF reader has its own thread setting, which does not follow num_threads.
        backend = ThreadedDoclingParseBackendOptions(parser_threads=options.threads)
        self._converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline, backend_options=backend)
            },
        )
        self._converter.initialize_pipeline(InputFormat.PDF)

    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument:
        """Raise UnreadablePdfError if the file can never be parsed."""
        pdf_pages = read_pages(pdf, first_page, last_page)
        result = self._converter.convert(
            pdf, raises_on_error=False, page_range=(first_page, last_page)
        )
        failed = _failed_pages(result, range(first_page, last_page + 1))
        # docling skips a page object it cannot find, and numbers all later pages one too low.
        expected = page_count(pdf)
        if result.input.page_count != expected:
            raise UnreadablePdfError(
                f"{pdf.name}: damaged: docling finds {result.input.page_count} pages and pdfium"
                f" {expected}, so page numbers would be wrong"
            )
        return to_parsed_document(result.document, pdf_pages, failed)


def _failed_pages(result: ConversionResult, requested: Iterable[int]) -> set[int]:
    """docling's own failures. It puts failed pages back into the document as empty ones."""
    name = result.input.file.name
    reasons = "; ".join(error.error_message for error in result.errors) or "no reason given"
    reasons = reasons[:500]
    if not result.input.valid:
        raise UnreadablePdfError(f"{name}: docling cannot read it: {reasons}")
    with_error = {error.page_no for error in result.errors if error.page_no is not None}
    if result.status is ConversionStatus.FAILURE and not with_error:
        # The file is readable, so this may be temporary, such as too little memory.
        raise ParseCrashedError(f"{name}: docling stopped: {reasons}")
    failed = with_error | (set(requested) - {page.page_no for page in result.pages})
    if failed:
        _log.warning("%s: docling failed on pages %s: %s", name, sorted(failed), reasons)
    return failed


def to_parsed_document(
    document: DoclingDocument,
    pdf_pages: Sequence[PdfPage],
    failed: Collection[int] = (),
) -> ParsedDocument:
    """Return one page for each of pdf_pages, also for those that docling failed on."""
    other = document.pages.keys() - {page.page_no for page in pdf_pages}
    if other:
        raise ParseCrashedError(f"docling returned pages it was not asked for: {sorted(other)}")
    blocks, image_tables = _blocks_by_page(document)
    pages = []
    for pdf_page in pdf_pages:
        page_no = pdf_page.page_no
        size = _usable_size(document, page_no)
        page = None
        if size is not None and page_no not in failed:
            page = _parsed_page(pdf_page, size, blocks[page_no])
        if page is None:
            page = ParsedPage(
                page_no=page_no,
                width_pt=None if size is None else size[0],
                height_pt=None if size is None else size[1],
                blocks=(),
                raw_text=pdf_page.raw_text or "",
                words=pdf_page.words,
                dropped_repeats=0,
                flags=("parse_failed",),
            )
        elif page_no in image_tables:
            page = replace(page, flags=(*page.flags, "image_table"))
        pages.append(page)
    return ParsedDocument(pages=tuple(pages))


def _usable_size(document: DoclingDocument, page_no: int) -> tuple[float, float] | None:
    """docling's size only: pdfium makes one up (612 x 792) if it cannot read it."""
    if page_no not in document.pages:
        return None
    size = document.pages[page_no].size
    usable = all(math.isfinite(side) and side > 0 for side in (size.width, size.height))
    return (size.width, size.height) if usable else None


def _blocks_by_page(
    document: DoclingDocument,
) -> tuple[defaultdict[int, list[TextBlock | TableBlock]], set[int]]:
    """The blocks of every page in reading order, and the pages with a table without rows."""
    blocks: defaultdict[int, list[TextBlock | TableBlock]] = defaultdict(list)
    image_tables: set[int] = set()
    heights = {page_no: page.size.height for page_no, page in document.pages.items()}
    # Text inside pictures is included: infographic pages keep their numbers there.
    for item, _ in document.iterate_items(
        traverse_pictures=True, included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}
    ):
        if isinstance(item, TableItem):
            page_no = item.prov[0].page_no
            if item.data.num_rows and item.data.num_cols:
                blocks[page_no].append(_table_block(item, heights[page_no]))
            else:
                image_tables.add(page_no)
        elif isinstance(item, TextItem):
            # docling converts the box of every part with the height of the first part's page.
            height = heights[item.prov[0].page_no] if item.prov else 0
            for prov, text in _split_by_place(item):
                blocks[prov.page_no].append(
                    TextBlock(
                        label=item.label.value,
                        text=clean_text(text),
                        bbox=_bbox(prov.bbox, height),
                        is_furniture=item.content_layer is ContentLayer.FURNITURE,
                    )
                )
    return blocks, image_tables


def _parsed_page(
    pdf_page: PdfPage, size: tuple[float, float], blocks: list[TextBlock | TableBlock]
) -> ParsedPage | None:
    """None if this page must count as failed."""
    width, height = size
    if not blocks and pdf_page.raw_text is None:
        _log.warning("neither docling nor pdfium can read page %d", pdf_page.page_no)
        return None
    if not blocks and any(not is_outside(word.bbox, width, height) for word in pdf_page.words):
        _log.warning("docling returned nothing for page %d, which has text", pdf_page.page_no)
        return None
    if not all(is_valid_box(block.bbox, width, height) for block in blocks):
        # Without its place a block cannot be cited, and leaving it out would hide the loss.
        _log.warning("docling returned a box outside page %d", pdf_page.page_no)
        return None
    tables = [block for block in blocks if isinstance(block, TableBlock)]
    kept = tuple(
        _without_bad_cell_boxes(block, width, height) if isinstance(block, TableBlock) else block
        for block in blocks
        if isinstance(block, TableBlock) or not any(_repeats(block, table) for table in tables)
    )
    return ParsedPage(
        page_no=pdf_page.page_no,
        width_pt=width,
        height_pt=height,
        blocks=kept,
        raw_text=pdf_page.raw_text or "",
        words=pdf_page.words,
        dropped_repeats=len(blocks) - len(kept),
        flags=(),
    )


def _without_bad_cell_boxes(table: TableBlock, width: float, height: float) -> TableBlock:
    """Keep the cell, as if docling had given it no box: its text is still right."""
    return replace(
        table,
        cells=tuple(
            cell
            if cell.bbox is None or is_valid_box(cell.bbox, width, height)
            else replace(cell, bbox=None)
            for cell in table.cells
        ),
    )


def _repeats(block: TextBlock, table: TableBlock) -> bool:
    """Whether the block lies in the table and the cells under it hold all its words.

    docling returns a cell's text a second time when a picture covers the table. Words are
    counted, and only in the cells under the block: the same number elsewhere is no copy.
    """
    box, outer = block.bbox, table.bbox
    inside = (
        box.l >= outer.l - 1
        and box.t >= outer.t - 1
        and box.r <= outer.r + 1
        and box.b <= outer.b + 1
    )
    if not inside:
        return False
    under = Counter(
        word
        for cell in table.cells
        if cell.bbox is not None
        and min(cell.bbox.r, box.r) > max(cell.bbox.l, box.l)
        and min(cell.bbox.b, box.b) > max(cell.bbox.t, box.t)
        for word in cell.text.split()
    )
    return Counter(block.text.split()) <= under


def _split_by_place(item: TextItem) -> Iterator[tuple[ProvenanceItem, str]]:
    """Undo docling's joining of a paragraph that continues in another column or page.

    docling appends each part to the text and records its length and the length of the text
    before it. The text before it is one character shorter if a hyphen was removed.
    """
    # orig keeps list markers such as "(a)", which docling removes from text.
    text = item.orig
    marker = len(text) - len(item.text)
    ends = [marker + prov.charspan[0] - 1 for prov in item.prov[1:]] + [len(text)]
    starts = [0] + [
        end - (prov.charspan[1] - prov.charspan[0])
        for prov, end in zip(item.prov[1:], ends[1:], strict=True)
    ]
    for prov, start, end, next_start in zip(
        item.prov, starts, ends, [*starts[1:], len(text)], strict=True
    ):
        yield prov, text[start : min(end, next_start)]


def _table_block(item: TableItem, page_height: float) -> TableBlock:
    return TableBlock(
        label=item.label.value,
        bbox=_bbox(item.prov[0].bbox, page_height),
        n_rows=item.data.num_rows,
        n_cols=item.data.num_cols,
        cells=tuple(
            TableCell(
                row=cell.start_row_offset_idx,
                col=cell.start_col_offset_idx,
                row_span=cell.row_span,
                col_span=cell.col_span,
                text=clean_text(cell.text),
                is_column_header=cell.column_header,
                is_row_header=cell.row_header,
                bbox=None if cell.bbox is None else _bbox(cell.bbox, page_height),
            )
            for cell in item.data.table_cells
        ),
    )


def _bbox(box: BoundingBox, page_height: float) -> BBox:
    # Each box names its own origin: docling uses bottom left for blocks, top left for cells.
    box = box.to_top_left_origin(page_height)
    return BBox(box.l, box.t, box.r, box.b)
