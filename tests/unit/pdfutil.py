"""Small made-up PDFs, written by hand so that every byte is known."""

from pathlib import Path

_KEY = "00" * 32
# Says that a password is needed, which no reader can guess.
ENCRYPTED = f"/ID[<00><00>]/Encrypt <</Filter/Standard/V 1/R 2/P -4/O<{_KEY}>/U<{_KEY}>>>"


# Used as the text of a page, this draws "12,345" at a position too large for pdfium, which
# then gives NaN for its place.
OVERFLOW = f"Fake 678) Tj {'9' * 39} 0 Td (12,345"


def write_pdf(path: Path, *page_texts: str, trailer: str = "", page_extra: str = "") -> Path:
    """One page of 600 x 800 points per text. There is no xref table, which pdfium rebuilds."""
    kids = " ".join(f"{10 + 2 * i} 0 R" for i in range(len(page_texts)))
    objects = [
        "1 0 obj <</Type/Catalog/Pages 2 0 R>> endobj",
        f"2 0 obj <</Type/Pages/Count {len(page_texts)}/Kids[{kids}]>> endobj",
        "3 0 obj <</Type/Font/Subtype/Type1/BaseFont/Helvetica>> endobj",
    ]
    for i, text in enumerate(page_texts):
        content = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET" if text else ""
        objects += [
            f"{10 + 2 * i} 0 obj <</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]{page_extra}"
            f"/Resources<</Font<</F1 3 0 R>>>>/Contents {11 + 2 * i} 0 R>> endobj",
            f"{11 + 2 * i} 0 obj <</Length {len(content)}>> stream\n{content}\nendstream endobj",
        ]
    end = f"trailer <</Root 1 0 R{trailer}>>\n%%EOF"
    path.write_bytes("\n".join(["%PDF-1.4", *objects, end]).encode())
    return path
