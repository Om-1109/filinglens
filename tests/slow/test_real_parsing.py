"""Real docling models on small made-up PDFs, through the same child process as in use.

The first run downloads the models (about 500 MB) to data/cache/models.
"""

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table

from filinglens.config import ParseOptions, Settings
from filinglens.errors import UnreadablePdfError
from filinglens.quality import CheckedPage, check_document
from filinglens.safe_parsing import WindowParser, parse_document
from filinglens.types import ParsedDocument, TableBlock

pytestmark = pytest.mark.slow

WIDTH, HEIGHT = 595, 842
OPTIONS = ParseOptions(window_pages=3)
BLANK = 2
# PDF page: how far a reader has to turn it. Pages 4 to 6 are the second window.
TURNED = {1: 0, 3: 90, 4: 180, 5: 270, 6: 0}


def draw_page(canvas: Canvas, page_no: int, turn: int = 0) -> None:
    """The same layout on every page. A turned page is drawn so that it is shown upright."""
    canvas.setPageRotation(turn)
    match turn:
        case 90:
            canvas.transform(0, 1, -1, 0, HEIGHT, 0)
        case 180:
            canvas.transform(-1, 0, 0, -1, WIDTH, HEIGHT)
        case 270:
            canvas.transform(0, -1, 1, 0, 0, WIDTH)
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(72, 760, f"Fakeco section {page_no}")
    canvas.setFont("Helvetica", 11)
    canvas.drawString(72, 730, f"This made-up paragraph is on page {page_no} of the filing.")
    table = Table(
        [
            ["Particulars", "2026", "2025"],
            ["Fake revenue", f"1,23{page_no}", "1,111"],
            ["Fake costs", f"(45{page_no})", "(400)"],
            ["Fake profit", "781", "711"],
        ],
        colWidths=[180, 90, 90],
        style=[("GRID", (0, 0), (-1, -1), 0.5, "black")],
    )
    table.wrapOn(canvas, WIDTH, HEIGHT)
    table.drawOn(canvas, 72, 600)
    canvas.showPage()


def parse(
    pdf: Path, cache_dir: Path, load_parser: Callable[[ParseOptions], WindowParser] | None = None
) -> ParsedDocument:
    sha256 = hashlib.sha256(pdf.read_bytes()).hexdigest()
    settings = Settings.model_validate({})
    if load_parser is None:
        return parse_document(pdf, sha256, OPTIONS, settings, cache_dir=cache_dir)
    return parse_document(
        pdf, sha256, OPTIONS, settings, cache_dir=cache_dir, load_parser=load_parser
    )


def no_parser(options: ParseOptions) -> WindowParser:
    raise AssertionError("the models were loaded again")


@pytest.fixture(scope="module")
def filing(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, ParsedDocument]:
    """Six pages in two windows, parsed once for all tests: the PDF, the cache and the result."""
    folder = tmp_path_factory.mktemp("filing")
    pdf = folder / "fakeco.pdf"
    canvas = Canvas(str(pdf), pagesize=(WIDTH, HEIGHT))
    for page_no in range(1, 7):
        if page_no == BLANK:
            canvas.showPage()
        else:
            draw_page(canvas, page_no, TURNED[page_no])
    canvas.save()
    return pdf, folder / "cache", parse(pdf, folder / "cache")


@pytest.fixture(scope="module")
def pages(filing: tuple[Path, Path, ParsedDocument]) -> dict[int, CheckedPage]:
    return {
        checked.page.page_no: checked for checked in check_document(filing[2], OPTIONS.window_pages)
    }


def test_the_second_window_keeps_the_page_numbers_of_the_pdf(
    pages: dict[int, CheckedPage],
) -> None:
    assert list(pages) == [1, 2, 3, 4, 5, 6]
    for page_no in TURNED:
        sentence = f"This made-up paragraph is on page {page_no} of the filing."
        assert sentence in pages[page_no].text  # docling
        assert sentence in pages[page_no].page.raw_text  # pdfium


@pytest.mark.parametrize("page_no", TURNED)
def test_a_turned_page_gives_the_same_as_an_upright_one(
    pages: dict[int, CheckedPage], page_no: int
) -> None:
    page = pages[page_no].page
    assert (page.width_pt, page.height_pt) == pytest.approx((WIDTH, HEIGHT))
    assert pages[page_no].numeric_recall == 1
    assert page.flags == ()

    (table,) = [block for block in page.blocks if isinstance(block, TableBlock)]
    assert {(cell.row, cell.col): cell.text for cell in table.cells} == {
        (0, 0): "Particulars",
        (0, 1): "2026",
        (0, 2): "2025",
        (1, 0): "Fake revenue",
        (1, 1): f"1,23{page_no}",
        (1, 2): "1,111",
        (2, 0): "Fake costs",
        (2, 1): f"(45{page_no})",
        (2, 2): "(400)",
        (3, 0): "Fake profit",
        (3, 1): "781",
        (3, 2): "711",
    }
    # It was drawn at 72 to 432 points from the left and 170 to 242 from the top.
    box = table.bbox
    assert (box.l, box.t, box.r, box.b) == pytest.approx((72, 170, 432, 242), abs=5)
    # Every printed word is found in it, so pdfium's and docling's places agree.
    assert not {"dropped_words", "dropped_number", "missing_cell_bbox"} & set(table.flags)


def test_a_blank_page_is_not_a_failed_page(pages: dict[int, CheckedPage]) -> None:
    blank = pages[BLANK]

    assert (blank.text, blank.page.raw_text, blank.numeric_recall) == ("", "", None)
    assert blank.page.flags == ("low_text",)
    assert blank.page.width_pt == WIDTH


def test_a_second_run_loads_no_models(filing: tuple[Path, Path, ParsedDocument]) -> None:
    pdf, cache, document = filing

    assert parse(pdf, cache, no_parser) == document


def test_an_encrypted_pdf_is_rejected_and_a_restricted_one_is_read(tmp_path: Path) -> None:
    for name, user_password in [("locked", "fake"), ("restricted", "")]:
        lock = StandardEncryption(user_password, ownerPassword="fakeowner", canCopy=0)
        canvas = Canvas(str(tmp_path / f"{name}.pdf"), pagesize=(WIDTH, HEIGHT), encrypt=lock)
        draw_page(canvas, 1)
        canvas.save()

    with pytest.raises(UnreadablePdfError, match="password"):
        parse(tmp_path / "locked.pdf", tmp_path / "cache", no_parser)
    # It opens without a password in every PDF viewer; only printing or copying is restricted.
    (page,) = parse(tmp_path / "restricted.pdf", tmp_path / "cache").pages
    assert "Fakeco section 1" in page.raw_text
    assert any(isinstance(block, TableBlock) for block in page.blocks)


def test_a_corrupt_pdf_is_rejected(tmp_path: Path) -> None:
    pdf = tmp_path / "fakeco.pdf"
    canvas = Canvas(str(pdf), pagesize=(WIDTH, HEIGHT))
    draw_page(canvas, 1)
    canvas.save()
    pdf.write_bytes(pdf.read_bytes()[:300])  # a download that was cut off

    with pytest.raises(UnreadablePdfError, match="not a readable PDF"):
        parse(pdf, tmp_path / "cache", no_parser)
