"""PDF pages to the dataclasses in types.py. The only module that imports docling."""

import logging
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pypdfium2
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

from filinglens.errors import UnreadablePdfError
from filinglens.types import BBox, ParsedDocument, ParsedPage, TableBlock, TableCell, TextBlock

_log = logging.getLogger(__name__)

# Hugging Face repository and commit. By itself docling takes the layout model from branch
# "main" and the table model from tag v2.3.0, and both can move.
LAYOUT_MODEL = ("docling-project/docling-layout-heron", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8")
TABLE_MODEL = ("docling-project/docling-models", "fc0f2d45e2218ea24bce5045f58a389aed16dc23")
MODELS_DIR = Path("data/cache/models")


def local_models(models_dir: Path = MODELS_DIR) -> Path:
    """Return the folder with both models, downloading them the first time.

    Its name holds both commits, so a changed pin never loads an old copy.
    """
    models = (LAYOUT_MODEL, TABLE_MODEL)
    folder = models_dir / "-".join(commit[:8] for _, commit in models)
    if not folder.exists():
        models_dir.mkdir(parents=True, exist_ok=True)
        # Rename at the end: an interrupted download must not look complete.
        with TemporaryDirectory(dir=models_dir) as temp:
            complete = Path(temp) / "complete"
            for repo, commit in models:
                download_hf_model(
                    repo, revision=commit, local_dir=complete / repo.replace("/", "--")
                )
            complete.rename(folder)
    return folder


class DoclingParser:
    """Loads the models once, then parses one window of pages per call. OCR is off."""

    def __init__(
        self, models: Path, *, table_mode: Literal["accurate", "fast"], threads: int
    ) -> None:
        pipeline = PdfPipelineOptions(
            # With this set, docling reads models only from this folder and never downloads.
            artifacts_path=models,
            accelerator_options=AcceleratorOptions(
                device=AcceleratorDevice.CPU, num_threads=threads
            ),
            do_ocr=False,
            table_structure_options=TableStructureOptions(mode=TableFormerMode(table_mode)),
        )
        # The PDF reader has its own thread setting, which does not follow num_threads.
        backend = ThreadedDoclingParseBackendOptions(parser_threads=threads)
        self._converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline, backend_options=backend)
            },
        )
        self._converter.initialize_pipeline(InputFormat.PDF)

    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument:
        """Raise UnreadablePdfError if the file can never be parsed."""
        try:
            pypdfium2.PdfDocument(pdf).close()
        except pypdfium2.PdfiumError as error:
            raise UnreadablePdfError(f"{pdf.name}: not a readable PDF: {error}") from error
        result = self._converter.convert(
            pdf, raises_on_error=False, page_range=(first_page, last_page)
        )
        requested = range(first_page, last_page + 1)
        parsed = to_parsed_document(result.document, requested, _failed_pages(result, requested))
        return _fail_lost_pages(parsed, pdf)


def _failed_pages(result: ConversionResult, requested: Iterable[int]) -> set[int]:
    """docling's own failures. It puts failed pages back into the document as empty ones."""
    name = result.input.file.name
    reasons = "; ".join(error.error_message for error in result.errors) or "no reason given"
    if not result.input.valid:
        raise UnreadablePdfError(f"{name}: docling cannot read it: {reasons}")
    with_error = {error.page_no for error in result.errors if error.page_no is not None}
    if result.status is ConversionStatus.FAILURE and not with_error:
        # The file is readable, so this may be temporary, such as too little memory.
        raise RuntimeError(f"{name}: docling stopped: {reasons}")
    failed = with_error | (set(requested) - {page.page_no for page in result.pages})
    if failed:
        _log.warning("%s: docling failed on pages %s: %s", name, sorted(failed), reasons)
    return failed


def _fail_lost_pages(parsed: ParsedDocument, pdf: Path) -> ParsedDocument:
    """Fail a page that came back empty, without an error, although the PDF has text on it."""
    empty = [page.page_no for page in parsed.pages if not page.blocks]
    with pypdfium2.PdfDocument(pdf) as document:
        lost = {n for n in empty if document[n - 1].get_textpage().get_text_bounded().strip()}
    if lost:
        _log.warning("%s: docling returned nothing for pages %s", pdf.name, sorted(lost))
    return ParsedDocument(
        pages=tuple(page for page in parsed.pages if page.page_no not in lost),
        failed_pages=tuple(sorted(lost.union(parsed.failed_pages))),
    )


def to_parsed_document(
    document: DoclingDocument, requested: Iterable[int], failed: Collection[int] = ()
) -> ParsedDocument:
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
                        text=text,
                        bbox=_bbox(prov.bbox, height),
                        is_furniture=item.content_layer is ContentLayer.FURNITURE,
                    )
                )
    pages = []
    for page_no, page in sorted(document.pages.items()):
        if page_no in failed:
            continue
        tables = [block for block in blocks[page_no] if isinstance(block, TableBlock)]
        kept = [
            block
            for block in blocks[page_no]
            if isinstance(block, TableBlock) or not any(_repeats(block, table) for table in tables)
        ]
        pages.append(
            ParsedPage(
                page_no=page_no,
                width_pt=page.size.width,
                height_pt=page.size.height,
                blocks=tuple(kept),
                dropped_repeats=len(blocks[page_no]) - len(kept),
                flags=("image_table",) if page_no in image_tables else (),
            )
        )
    missing = set(requested) - document.pages.keys()
    return ParsedDocument(pages=tuple(pages), failed_pages=tuple(sorted(missing.union(failed))))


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
                text=cell.text,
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
