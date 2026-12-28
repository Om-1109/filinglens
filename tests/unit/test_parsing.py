"""docling documents to our dataclasses. The documents are built by hand: no models, no PDF."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docling.datamodel.base_models import (
    Cluster,
    ConversionStatus,
    DoclingComponentType,
    ErrorItem,
    Page,
    TextElement,
)
from docling.datamodel.document import ConversionResult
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

from filinglens.errors import UnreadablePdfError
from filinglens.parsing import DoclingParser, to_parsed_document
from filinglens.types import BBox, ParsedDocument, TableBlock, TextBlock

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


def texts(doc: DoclingDocument) -> list[tuple[int, str]]:
    parsed = to_parsed_document(doc, [])
    return [(p.page_no, b.text) for p in parsed.pages for b in p.blocks if isinstance(b, TextBlock)]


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


def write_pdf(path: Path, *page_texts: str, trailer: str = "") -> Path:
    """A small PDF. It has no xref table, which pdfium rebuilds."""
    kids = " ".join(f"{10 + 2 * i} 0 R" for i in range(len(page_texts)))
    objects = [
        "1 0 obj <</Type/Catalog/Pages 2 0 R>> endobj",
        f"2 0 obj <</Type/Pages/Count {len(page_texts)}/Kids[{kids}]>> endobj",
        "3 0 obj <</Type/Font/Subtype/Type1/BaseFont/Helvetica>> endobj",
    ]
    for i, text in enumerate(page_texts):
        content = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET" if text else ""
        objects += [
            f"{10 + 2 * i} 0 obj <</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]"
            f"/Resources<</Font<</F1 3 0 R>>>>/Contents {11 + 2 * i} 0 R>> endobj",
            f"{11 + 2 * i} 0 obj <</Length {len(content)}>> stream\n{content}\nendstream endobj",
        ]
    end = f"trailer <</Root 1 0 R{trailer}>>\n%%EOF"
    path.write_bytes("\n".join(["%PDF-1.4", *objects, end]).encode())
    return path


def parse_with(result: ConversionResult, pdf: Path, last_page: int) -> ParsedDocument:
    """DoclingParser.parse, with this result in place of the models."""
    parser: Any = DoclingParser.__new__(DoclingParser)
    parser._converter = SimpleNamespace(convert=lambda *args, **kwargs: result)
    parsed: ParsedDocument = parser.parse(pdf, 1, last_page)
    return parsed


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

    (page,) = to_parsed_document(doc, [1]).pages

    text, table = page.blocks
    assert text.bbox == table.bbox == BBox(10, 100, 200, 120)
    assert isinstance(table, TableBlock)
    assert [cell.text for cell in table.cells] == ["Revenue", "1,234"]
    assert table.cells[0].bbox == BBox(10, 100, 200, 120)
    assert table.cells[1].bbox is None  # kept, and no box is invented


def test_a_page_docling_did_not_return_is_failed() -> None:
    parsed = to_parsed_document(document(21, 23), range(21, 25))

    assert [page.page_no for page in parsed.pages] == [21, 23]
    assert parsed.failed_pages == (22, 24)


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

    assert [page.page_no for page in parsed.pages] == [1]
    assert parsed.failed_pages == (2, 3)


def test_an_empty_page_is_failed_only_if_the_pdf_has_text_on_it(tmp_path: Path) -> None:
    result = docling_result(document(1, 2), ConversionStatus.SUCCESS, [1, 2], [])

    parsed = parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Lost text", ""), 2)

    assert parsed.failed_pages == (1,)
    assert [page.page_no for page in parsed.pages] == [2]  # truly blank


@pytest.mark.parametrize("kind", ["not a PDF", "cut off", "encrypted"])
def test_an_unreadable_file_is_a_permanent_error(tmp_path: Path, kind: str) -> None:
    pdf = tmp_path / "fakeco.pdf"
    if kind == "encrypted":
        key = "00" * 32
        lock = f"/ID[<00><00>]/Encrypt <</Filter/Standard/V 1/R 2/P -4/O<{key}>/U<{key}>>>"
        write_pdf(pdf, "Fake text", trailer=lock)
    else:
        pdf.write_bytes(b"not a pdf" if kind == "not a PDF" else b"%PDF-1.4\n1 0 obj <</Ty")
    result = docling_result(document(), ConversionStatus.FAILURE, [], [])

    reason = "password" if kind == "encrypted" else "format"
    with pytest.raises(UnreadablePdfError, match=rf"^fakeco\.pdf: not a readable PDF: .*{reason}"):
        parse_with(result, pdf, 1)


def test_a_file_only_docling_cannot_read_is_a_permanent_error(tmp_path: Path) -> None:
    result = docling_result(
        document(), ConversionStatus.FAILURE, [], [(None, "bad fonts")], valid=False
    )

    with pytest.raises(UnreadablePdfError, match="docling cannot read it: bad fonts"):
        parse_with(result, write_pdf(tmp_path / "fakeco.pdf", "Fake text"), 1)


def test_a_docling_crash_on_a_readable_file_is_not_permanent(tmp_path: Path) -> None:
    result = docling_result(document(), ConversionStatus.FAILURE, [1], [(None, "no memory")])

    with pytest.raises(RuntimeError, match="docling stopped: no memory"):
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

    (page,) = to_parsed_document(doc, [1]).pages

    kept = [(b.text, b.bbox.t) for b in page.blocks if isinstance(b, TextBlock)]
    assert kept == [("100", 120), ("100 100", 100), ("Fake costs", 100), ("100", 300)]
    assert page.dropped_repeats == 1


def test_a_table_without_rows_becomes_a_page_flag() -> None:
    doc = document(1, 2)
    doc.add_text(DocItemLabel.TEXT, "Fake text", prov=place(1))
    doc.add_table(TableData(table_cells=[], num_rows=0, num_cols=0), prov=place(1))

    parsed = to_parsed_document(doc, [1, 2])

    assert [type(block) for block in parsed.pages[0].blocks] == [TextBlock]
    assert [page.flags for page in parsed.pages] == [("image_table",), ()]
    assert parsed.failed_pages == ()


def test_running_headers_are_kept_and_marked() -> None:
    doc = document(1)
    doc.add_text(
        DocItemLabel.PAGE_HEADER, "Fakeco", prov=place(1), content_layer=ContentLayer.FURNITURE
    )
    doc.add_text(DocItemLabel.TEXT, "Body", prov=place(1))

    (page,) = to_parsed_document(doc, [1]).pages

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

    pages = to_parsed_document(doc, [1, 2]).pages

    assert [page.blocks[0].bbox for page in pages] == [BBox(10, 100, 200, 120)] * 2
