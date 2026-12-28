"""PDF pages to the dataclasses in types.py. The only module that imports docling."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
from docling.datamodel.base_models import InputFormat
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

from filinglens.types import BBox, ParsedDocument, ParsedPage, TableBlock, TableCell, TextBlock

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
        result = self._converter.convert(
            pdf, raises_on_error=False, page_range=(first_page, last_page)
        )
        return to_parsed_document(result.document, range(first_page, last_page + 1))


def to_parsed_document(document: DoclingDocument, requested: Iterable[int]) -> ParsedDocument:
    blocks: defaultdict[int, list[TextBlock | TableBlock]] = defaultdict(list)
    heights = {page_no: page.size.height for page_no, page in document.pages.items()}
    # Text inside pictures is included: infographic pages keep their numbers there.
    for item, _ in document.iterate_items(
        traverse_pictures=True, included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}
    ):
        if isinstance(item, TableItem):
            page_no = item.prov[0].page_no
            blocks[page_no].append(_table_block(item, heights[page_no]))
        elif isinstance(item, TextItem):
            for prov, text in _split_by_place(item):
                blocks[prov.page_no].append(
                    TextBlock(
                        label=item.label.value,
                        text=text,
                        bbox=_bbox(prov.bbox, heights[prov.page_no]),
                        is_furniture=item.content_layer is ContentLayer.FURNITURE,
                    )
                )
    return ParsedDocument(
        pages=tuple(
            ParsedPage(page_no, page.size.width, page.size.height, tuple(blocks[page_no]))
            for page_no, page in sorted(document.pages.items())
        ),
        failed_pages=tuple(page_no for page_no in requested if page_no not in document.pages),
    )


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
