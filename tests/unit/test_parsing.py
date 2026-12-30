"""docling documents to our dataclasses. The documents are built by hand: no models, no PDF."""

import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docling.backend.docling_parse_backend import ThreadedDoclingParseDocumentBackend
from docling.datamodel.base_models import (
    Cluster,
    ConversionStatus,
    DoclingComponentType,
    ErrorItem,
    InputFormat,
    Page,
    TextElement,
)
from docling.datamodel.document import ConversionResult, InputDocument
from docling.models.stages.reading_order.readingorder_model import ReadingOrderModel
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling_core.types.doc import (
    BoundingBox,
    ContentLayer,
    CoordOrigin,
    DocItemLabel,
    DoclingDocument,
    ProvenanceItem,
    Size,
    TableCell,
    TableData,
)
from pdfutil import ENCRYPTED, write_pdf

from filinglens.config import TABLE_MODEL
from filinglens.errors import ParseCrashedError, UnreadablePdfError
from filinglens.parsing import DoclingParser, local_models, to_parsed_document
from filinglens.pdftext import PdfPage, read_pages
from filinglens.quality import check_document
from filinglens.types import BBox, ParsedDocument, ParsedPage, TableBlock, TextBlock

HEIGHT = 800.0
FROM_BOTTOM = BoundingBox(l=10, t=700, r=200, b=680, coord_origin=CoordOrigin.BOTTOMLEFT)
FROM_TOP = BoundingBox(l=10, t=100, r=200, b=120, coord_origin=CoordOrigin.TOPLEFT)


def document(*page_numbers: int) -> DoclingDocument:
    doc = DoclingDocument(name="fakeco")
    for page_no in page_numbers:
        doc.add_page(page_no=page_no, size=Size(width=600, height=HEIGHT))
    return doc


def place(page_no: int, text: str = "") -> ProvenanceItem:
    return ProvenanceItem(page_no=page_no, charspan=(0, len(text)), bbox=FROM_BOTTOM)


def convert(doc: DoclingDocument, *page_numbers: int) -> tuple[ParsedPage, ...]:
    pdf_pages = [PdfPage(page_no, "", ()) for page_no in page_numbers]
    return to_parsed_document(doc, pdf_pages).pages


def texts(doc: DoclingDocument) -> list[tuple[int, str]]:
    pages = convert(doc, *doc.pages)
    return [(p.page_no, b.text) for p in pages for b in p.blocks if isinstance(b, TextBlock)]


def cell(row: int, col: int, text: str, left: float, top: float) -> TableCell:
    box = BoundingBox(l=left, t=top, r=left + 40, b=top + 10, coord_origin=CoordOrigin.TOPLEFT)
    return TableCell(
        text=text,
        bbox=box,
        start_row_offset_idx=row,
        end_row_offset_idx=row + 1,
        start_col_offset_idx=col,
        end_col_offset_idx=col + 1,
    )


def parse_with(result: ConversionResult, pdf: Path, last_page: int) -> ParsedDocument:
    """DoclingParser.parse, with this result in place of the models."""
    # The page count is docling's own, read from the PDF without any model.
    result.input.page_count = open_with_docling(pdf).page_count if result.input.valid else 0
    parser: Any = DoclingParser.__new__(DoclingParser)
    parser._converter = SimpleNamespace(convert=lambda *args, **kwargs: result)
    parsed: ParsedDocument = parser.parse(pdf, 1, last_page)
    return parsed


def open_with_docling(pdf: Path) -> InputDocument:
    return InputDocument(
        path_or_stream=pdf, format=InputFormat.PDF, backend=ThreadedDoclingParseDocumentBackend
    )


def docling_result(
    doc: DoclingDocument,
    status: ConversionStatus,
    good_pages: list[int],
    errors: list[tuple[int | None, str]],
    *,
    valid: bool = True,
) -> ConversionResult:
    source: Any = SimpleNamespace(valid=valid, file=Path("fakeco.pdf"))
    return ConversionResult.model_construct(
        input=source,
        status=status,
        document=doc,
        pages=[Page(page_no=page_no) for page_no in good_pages],
        errors=[
            ErrorItem(
                component_type=DoclingComponentType.PIPELINE,
                module_name="fake",
                error_message=message,
                page_no=page_no,
            )
            for page_no, message in errors
        ],
    )


def test_every_box_gets_a_top_left_origin() -> None:
    doc = document(1)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))
    position: dict[str, Any] = {"start_row_offset_idx": 0, "end_row_offset_idx": 1}
    cells = [
        TableCell(
            text="Revenue", bbox=FROM_TOP, start_col_offset_idx=0, end_col_offset_idx=1, **position
        ),
        TableCell(text="1,234", start_col_offset_idx=1, end_col_offset_idx=2, **position),
    ]
    doc.add_table(TableData(table_cells=cells, num_rows=1, num_cols=2), prov=place(1))

    (page,) = convert(doc, 1)

    text, table = page.blocks
    assert text.bbox == table.bbox == BBox(10, 100, 200, 120)
    assert isinstance(table, TableBlock)
    assert [cell.text for cell in table.cells] == ["Revenue", "1,234"]
    assert table.cells[0].bbox == BBox(10, 100, 200, 120)
    assert table.cells[1].bbox is None  # kept, and no box is invented


def test_a_page_docling_did_not_return_is_failed() -> None:
    pages = convert(document(21, 23), 21, 22, 23, 24)

    # Every page is there, under its own number.
    assert [page.page_no for page in pages] == [21, 22, 23, 24]
    assert [page.flags for page in pages] == [(), ("parse_failed",), (), ("parse_failed",)]


def test_a_page_docling_was_not_asked_for_is_an_error() -> None:
    # As if docling had numbered the pages of the second window from 1 again.
    with pytest.raises(ParseCrashedError, match=r"not asked for: \[1, 2\]"):
        convert(document(1, 2), 21, 22)


def test_a_page_that_failed_inside_docling_is_failed(tmp_path: Path) -> None:
    doc = document(1)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))
    errors: list[tuple[int | None, str]] = [(2, "bad page")]
    result = docling_result(doc, ConversionStatus.PARTIAL_SUCCESS, [1], errors)
    pipeline: Any = StandardPdfPipeline
    # docling's own code puts the failed pages back as empty ones.
    pipeline._add_failed_pages_to_document(None, result, [1, 2, 3])
    assert set(doc.pages) == {1, 2, 3}

    # Blank in the PDF, so that only docling's own report can tell.
    parsed = parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Fake text", "", ""), 3)

    assert [page.page_no for page in parsed.pages] == [1, 2, 3]
    assert parsed.failed_pages == (2, 3)


def test_an_empty_page_is_failed_only_if_the_pdf_has_text_on_it(tmp_path: Path) -> None:
    result = docling_result(document(1, 2), ConversionStatus.SUCCESS, [1, 2], [])

    parsed = parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Lost text", ""), 2)

    assert parsed.failed_pages == (1,)  # page 2 is truly blank
    assert [page.raw_text for page in parsed.pages] == ["Lost text", ""]


def test_a_page_neither_library_can_read_is_failed_and_a_blank_one_is_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # docling reports no error for any of them and returns nothing for pages 1 and 2.
    doc = document(1, 2, 3)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(3))
    unreadable, blank, only_docling = PdfPage(1, None, ()), PdfPage(2, "", ()), PdfPage(3, None, ())

    pages = to_parsed_document(doc, [unreadable, blank, only_docling]).pages

    assert [page.flags for page in pages] == [("parse_failed",), (), ()]
    assert [page.raw_text for page in pages] == ["", "", ""]
    assert caplog.messages == ["neither docling nor pdfium can read page 1"]


def test_a_failed_page_keeps_its_raw_text_and_a_size_docling_knows(tmp_path: Path) -> None:
    errors: list[tuple[int | None, str]] = [(1, "bad page"), (2, "bad page")]
    result = docling_result(document(1), ConversionStatus.PARTIAL_SUCCESS, [], errors)

    parsed = parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Fake text", "Fake text"), 2)

    assert [(page.width_pt, page.height_pt) for page in parsed.pages] == [(600, 800), (None, None)]
    assert [page.raw_text for page in parsed.pages] == ["Fake text", "Fake text"]
    assert [page.blocks for page in parsed.pages] == [(), ()]
    assert parsed.failed_pages == (1, 2)


@pytest.mark.parametrize("size", [(0, 0), (0, 800), (600, -1), (math.nan, 800), (600, math.inf)])
@pytest.mark.parametrize("has_text", [True, False])
def test_a_page_without_a_usable_size_is_failed_and_no_size_is_invented(
    size: tuple[float, float], has_text: bool
) -> None:
    doc = DoclingDocument(name="fakeco")
    doc.add_page(page_no=1, size=Size(width=size[0], height=size[1]))
    if has_text:
        doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))

    (page,) = convert(doc, 1)

    # The database allows null sizes only together, and only with this flag.
    assert (page.width_pt, page.height_pt) == (None, None)
    assert (page.blocks, page.flags) == ((), ("parse_failed",))


def test_text_outside_the_visible_page_does_not_count_as_lost(tmp_path: Path) -> None:
    # A printer's file name and date, below the visible part of the page.
    pdf = write_pdf(
        tmp_path / "fakeco.pdf", "Fakeco.indd 45 12/05/2026", page_extra="/CropBox[0 710 600 800]"
    )
    doc = DoclingDocument(name="fakeco")
    doc.add_page(page_no=1, size=Size(width=600, height=90))

    parsed = to_parsed_document(doc, read_pages(pdf, 1, 1))
    (checked,) = check_document(parsed, 20)

    assert parsed.pages[0].raw_text == "Fakeco.indd 45 12/05/2026"  # still the full text layer
    assert (checked.numeric_recall, checked.page.flags) == (None, ("low_text",))


def test_a_stopped_model_download_goes_on_in_the_same_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def download(repo: str, *, revision: str, local_dir: Path) -> None:
        calls.append(repo)
        local_dir.mkdir(parents=True, exist_ok=True)
        if repo == TABLE_MODEL[0] and not (local_dir / "half").exists():
            (local_dir / "half").touch()
            raise ConnectionError("fake network failure")

    monkeypatch.setattr("filinglens.parsing.download_hf_model", download)
    models = tmp_path / "models"
    with pytest.raises(ConnectionError):
        local_models(models)
    (partial,) = models.iterdir()
    assert partial.name.endswith(".partial")  # never taken for a complete copy

    folder = local_models(models)

    assert list(models.iterdir()) == [folder]  # nothing is left behind
    assert len(list(folder.glob("*/half"))) == 1  # what was there has been used
    assert local_models(models) == folder
    assert len(calls) == 4  # two in each try, and none once the copy is complete


def test_a_block_outside_the_page_fails_the_page() -> None:
    doc = document(1, 2)
    outside = BoundingBox(l=10, t=100, r=602, b=120, coord_origin=CoordOrigin.TOPLEFT)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))
    prov = ProvenanceItem(page_no=2, charspan=(0, 0), bbox=outside)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=prov)

    assert [page.flags for page in convert(doc, 1, 2)] == [(), ("parse_failed",)]


def test_a_cell_with_a_bad_box_is_kept_without_it() -> None:
    doc = document(1)
    cells = [cell(0, 0, "Fake revenue", 10, 100), cell(0, 1, "100", 590, 100)]
    doc.add_table(TableData(table_cells=cells, num_rows=1, num_cols=2), prov=place(1))

    (page,) = convert(doc, 1)

    (table,) = page.blocks
    assert isinstance(table, TableBlock)
    assert [(c.text, c.bbox) for c in table.cells] == [
        ("Fake revenue", BBox(10, 100, 50, 110)),
        ("100", None),
    ]


def test_nul_characters_are_removed() -> None:
    doc = document(1)
    doc.add_text(DocItemLabel.TEXT, "Fake\x00 text", prov=place(1))

    assert texts(doc) == [(1, "Fake text")]


@pytest.mark.parametrize("kind", ["not a PDF", "cut off", "encrypted"])
def test_an_unreadable_file_is_a_permanent_error(tmp_path: Path, kind: str) -> None:
    pdf = tmp_path / "fakeco.pdf"
    if kind == "encrypted":
        write_pdf(pdf, "Fake text", trailer=ENCRYPTED)
    else:
        pdf.write_bytes(b"not a pdf" if kind == "not a PDF" else b"%PDF-1.4\n1 0 obj <</Ty")
    result = docling_result(document(), ConversionStatus.FAILURE, [], [])

    reason = {"not a PDF": "not a PDF", "cut off": "format", "encrypted": "password"}[kind]
    with pytest.raises(UnreadablePdfError, match=rf"^fakeco\.pdf: .*{reason}"):
        parse_with(result, pdf, 1)


def test_a_file_only_docling_cannot_read_is_a_permanent_error(tmp_path: Path) -> None:
    result = docling_result(
        document(), ConversionStatus.FAILURE, [], [(None, "Secret mangoes\0")], valid=False
    )

    # Without docling's own message, which can quote the filing.
    with pytest.raises(UnreadablePdfError, match=r"^fakeco\.pdf: docling cannot read it$"):
        parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Fake text"), 1)


def test_a_pdf_whose_pages_docling_would_number_wrongly_is_rejected(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "Page 1", "Page 2", "Page 3")
    # Page 2 is in the page list, but its object is gone. docling skips it, so that page 3
    # would become page 2.
    pdf.write_bytes(pdf.read_bytes().replace(b"12 0 obj <</Type/Page", b"99 0 obj <</Type/Gone"))
    result = docling_result(document(1, 2, 3), ConversionStatus.SUCCESS, [1, 2, 3], [])

    with pytest.raises(UnreadablePdfError, match="docling finds 2 pages and pdfium 3"):
        parse_with(result, pdf, 3)


def test_a_docling_crash_on_a_readable_file_is_not_permanent(tmp_path: Path) -> None:
    result = docling_result(document(), ConversionStatus.FAILURE, [1], [(None, "Secret mangoes")])

    with pytest.raises(ParseCrashedError, match=r"^fakeco\.pdf: docling stopped$"):
        parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Fake text"), 1)


def test_only_text_that_repeats_the_cells_under_it_is_dropped() -> None:
    doc = document(1)
    cells = [cell(0, 0, "Fake revenue", 10, 100), cell(0, 1, "100", 60, 100)]
    table_box = BoundingBox(l=10, t=100, r=200, b=140, coord_origin=CoordOrigin.TOPLEFT)
    doc.add_table(
        TableData(table_cells=cells, num_rows=2, num_cols=2),
        prov=ProvenanceItem(page_no=1, charspan=(0, 0), bbox=table_box),
    )
    for text, left, top in [
        ("100", 60, 100),  # the copy
        ("100", 60, 120),  # the same number in a place without a cell: a lost second value
        ("100 100", 60, 100),  # one more than the cell holds
        ("Fake costs", 10, 100),  # "costs" is in no cell
        ("100", 60, 300),  # below the table
    ]:
        box = cell(0, 0, text, left, top).bbox
        assert box is not None
        doc.add_text(
            DocItemLabel.TEXT, text, prov=ProvenanceItem(page_no=1, charspan=(0, 0), bbox=box)
        )

    (page,) = convert(doc, 1)

    kept = [(b.text, b.bbox.t) for b in page.blocks if isinstance(b, TextBlock)]
    assert kept == [("100", 120), ("100 100", 100), ("Fake costs", 100), ("100", 300)]
    assert page.dropped_repeats == 1


def test_a_table_without_rows_becomes_a_page_flag() -> None:
    doc = document(1, 2)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))
    doc.add_table(TableData(table_cells=[], num_rows=0, num_cols=0), prov=place(1))

    pages = convert(doc, 1, 2)

    assert [type(block) for block in pages[0].blocks] == [TextBlock]
    assert [page.flags for page in pages] == [("image_table",), ()]


def test_running_headers_are_kept_and_marked() -> None:
    doc = document(1)
    doc.add_text(
        DocItemLabel.PAGE_HEADER, "Fakeco", prov=place(1), content_layer=ContentLayer.FURNITURE
    )
    doc.add_text(DocItemLabel.TEXT, "Body", prov=place(1))

    (page,) = convert(doc, 1)

    assert [block.is_furniture for block in page.blocks if isinstance(block, TextBlock)] == [
        True,
        False,
    ]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (["one two", "three", "four"], ["one two", "three", "four"]),
        (["reve-", "nue rose", "again"], ["reve", "nue rose", "again"]),  # hyphen removed
        (["one", "reve-", "nue"], ["one", "reve", "nue"]),
        (["FY-", "2024 was good"], ["FY-", "2024 was good"]),  # hyphen kept, no space added
    ],
)
@pytest.mark.parametrize("marker", ["", "(a) "])
def test_text_joined_across_pages_goes_back_to_its_pages(
    parts: list[str], expected: list[str], marker: str
) -> None:
    doc = document(*range(1, len(parts) + 1))
    item = doc.add_text(
        DocItemLabel.TEXT, parts[0], orig=marker + parts[0], prov=place(1, parts[0])
    )
    # docling's own code does the joining, so an upgrade that changes it fails here.
    model: Any = ReadingOrderModel
    for page_no, part in enumerate(parts[1:], start=2):
        box = Cluster(id=page_no, label=DocItemLabel.TEXT, bbox=FROM_TOP)
        element = TextElement(
            label=DocItemLabel.TEXT, id=page_no, page_no=page_no, cluster=box, text=part
        )
        model._merge_elements(model, element, element, item, HEIGHT)

    assert texts(doc) == list(enumerate([marker + expected[0], *expected[1:]], start=1))


def test_a_part_on_a_page_of_another_height_keeps_its_place() -> None:
    doc = document(1)
    doc.add_page(page_no=2, size=Size(width=800, height=600))
    item = doc.add_text(DocItemLabel.TEXT, "one", prov=place(1, "one"))
    model: Any = ReadingOrderModel
    box = Cluster(id=2, label=DocItemLabel.TEXT, bbox=FROM_TOP)
    part = TextElement(label=DocItemLabel.TEXT, id=2, page_no=2, cluster=box, text="two")
    model._merge_elements(model, part, part, item, HEIGHT)  # docling passes page 1's height

    pages = convert(doc, 1, 2)

    assert [page.blocks[0].bbox for page in pages] == [BBox(10, 100, 200, 120)] * 2
