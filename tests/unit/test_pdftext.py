"""The PDF's own text and the places of its words."""

from pathlib import Path

import pytest
from docling.backend.docling_parse_backend import ThreadedDoclingParseDocumentBackend
from docling.datamodel.base_models import InputFormat
from docling.datamodel.document import InputDocument
from pdfutil import OVERFLOW, write_pdf

from filinglens.pdftext import clean_text, page_count, read_pages
from filinglens.types import BBox

VISIBLE = "/CropBox[20 100 580 750]"


def sides(box: BBox) -> tuple[float, float, float, float]:
    return box.l, box.t, box.r, box.b


# The text starts 50 points from the left and 700 from the bottom of the unrotated page.
@pytest.mark.parametrize(
    ("page_extra", "size", "place"),
    [
        ("", (600, 800), (50, 91, 81, 103)),
        ("/Rotate 90", (800, 600), (697, 50, 709, 81)),  # goes down the right side
        ("/Rotate 180", (600, 800), (519, 697, 550, 709)),  # upside down, bottom right
        ("/Rotate 270", (800, 600), (91, 519, 103, 550)),  # goes up the left side
        (VISIBLE, (560, 650), (30, 41, 61, 53)),
        (f"{VISIBLE}/Rotate 90", (650, 560), (597, 30, 609, 61)),
        (f"{VISIBLE}/Rotate 180", (560, 650), (499, 597, 530, 609)),
        (f"{VISIBLE}/Rotate 270", (650, 560), (41, 499, 53, 530)),
    ],
)
def test_words_have_their_place_on_the_page_as_shown(
    tmp_path: Path,
    page_extra: str,
    size: tuple[float, float],
    place: tuple[float, float, float, float],
) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "Alpha 123", page_extra=page_extra)

    (page,) = read_pages(pdf, 1, 1)

    assert [word.text for word in page.words] == ["Alpha", "123"]
    assert page.words[0].bbox is not None
    assert sides(page.words[0].bbox) == pytest.approx(place, abs=1)
    # docling's own reader must agree, because the two are compared. This uses no model.
    source = InputDocument(
        path_or_stream=pdf,
        format=InputFormat.PDF,
        backend=ThreadedDoclingParseDocumentBackend,
    )
    backend = source._backend
    assert isinstance(backend, ThreadedDoclingParseDocumentBackend)
    (docling_page,) = backend.iter_pages()
    shown = docling_page.get_size()
    assert (shown.width, shown.height) == pytest.approx(size)
    segmented = docling_page.get_segmented_page()
    assert segmented is not None
    box = segmented.word_cells[0].rect.to_bounding_box().to_top_left_origin(size[1])
    assert (box.l, box.t, box.r, box.b) == pytest.approx(place, abs=1)


def test_only_the_asked_pages_are_read_with_their_own_numbers(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "one", "two", "", "four")

    pages = read_pages(pdf, 2, 4)

    assert page_count(pdf) == 4
    assert [(p.page_no, p.raw_text, len(p.words)) for p in pages] == [
        (2, "two", 1),
        (3, "", 0),
        (4, "four", 1),
    ]


def test_a_row_of_dots_does_not_join_a_title_to_its_page_number(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "Loans......261 1.5 etc.")

    (page,) = read_pages(pdf, 1, 1)

    assert [word.text for word in page.words] == ["Loans", "261", "1.5", "etc."]


def test_text_postgres_cannot_store_is_removed() -> None:
    assert clean_text("a\x00b\ud800c \u20b9") == "abc \u20b9"


def test_a_word_with_an_invalid_position_is_kept_without_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", OVERFLOW)

    (page,) = read_pages(pdf, 1, 1)

    # It is not joined to the word beside it in the PDF, whose position is good.
    places = {word.text: word.bbox is not None for word in page.words}
    assert places == {"Fake": True, "678": True, "12,345": False}
    assert "12,345" in (page.raw_text or "")
    assert caplog.messages == ["fakeco.pdf: page 1: 1 words have an invalid position"]


def test_a_page_pdfium_cannot_read_is_not_taken_for_a_blank_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", "one", "two", "")
    # The page list names an object that is not a page.
    pdf.write_bytes(pdf.read_bytes().replace(b"12 0 obj <</Type/Page/", b"12 0 obj <</Type/Font/"))

    pages = read_pages(pdf, 1, 3)

    assert [page.raw_text for page in pages] == ["one", None, ""]
    assert [message.partition(":")[2][:29] for message in caplog.messages] == [
        " pdfium cannot read page 2: F"
    ]
