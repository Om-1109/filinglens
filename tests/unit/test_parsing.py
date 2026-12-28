"""docling documents to our dataclasses. The documents are built by hand: no models, no PDF."""

from typing import Any

import pytest
from docling.datamodel.base_models import Cluster, TextElement
from docling.models.stages.reading_order.readingorder_model import ReadingOrderModel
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

from filinglens.parsing import to_parsed_document
from filinglens.types import BBox, TableBlock, TextBlock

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
