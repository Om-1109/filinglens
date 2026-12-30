"""Count what step 6 stores for one filing, and make a page to check some numbers by hand.

    uv run python scripts/value_audit.py infy-ar-fy2026

The page, data/verification/value-audit-DOC_KEY.html, shows random checked numbers beside the
PDF. The same seed picks the same numbers, as long as the parsed pages and the rules stay the same.
"""

import argparse
import random
import sys
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any, NamedTuple

import pypdfium2

from filinglens.config import ParseOptions, Settings
from filinglens.manifest import MANIFEST_PATH, PDF_DIR, check, pdf_path
from filinglens.quality import CheckedPage, check_document
from filinglens.reports import PageImage, html_page, svg
from filinglens.safe_parsing import parse_document
from filinglens.tables import InterpretedTable, InterpretedValue, interpret_tables
from filinglens.types import BBox, ParsedPage

OUT_DIR = Path("data/verification")
MARGIN_PT = 30  # of the page around the line of a number


class Stored(NamedTuple):
    page: ParsedPage
    table_no: int  # on its page, from 1
    table: InterpretedTable
    value: InterpretedValue


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("doc_key")
    parser.add_argument("--seed", type=int, default=20261228)
    parser.add_argument("--count", type=int, default=50)
    args = parser.parse_args()

    pages = load_pages(args.doc_key)
    tables = [
        (page, table_no, table)
        for page, previous in zip(pages, [None, *pages], strict=False)
        for table_no, table in enumerate(interpret_tables(page, previous), 1)
    ]
    print_counts([table for _, _, table in tables])
    checked = [
        Stored(page, table_no, table, value)
        for page, table_no, table in tables
        for value in table.values
        if value.value_kind == "number" and not value.unchecked_reasons
    ]
    picked = sorted(random.Random(args.seed).sample(range(len(checked)), args.count))  # noqa: S311
    intro = (
        f"{args.count} numbers, picked at random (seed {args.seed}) from the {len(checked):,}"
        " stored numbers that passed all checks. Unchecked numbers are left out."
    )
    with pypdfium2.PdfDocument(pdf_path(args.doc_key)) as pdf:
        sections = [
            render(pdf, number, checked[index]) for number, index in enumerate(picked, start=1)
        ]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"value-audit-{args.doc_key}.html"
    links = " ".join(f'<a href="#n{number}">{number}</a>' for number in range(1, args.count + 1))
    header = (
        f"<p>{intro} The number is marked in red on its page.</p>"
        f"<p>Nobody has judged these numbers yet.</p><nav>{links}</nav>"
    )
    page = html_page(f"Value audit: {args.doc_key}", header, sections)
    out.write_text(page, encoding="utf-8")
    print(f"{out}: {intro}")
    return 0


def load_pages(doc_key: str) -> list[ParsedPage]:
    return [checked.page for checked in load_checked_pages(doc_key)]


def load_checked_pages(doc_key: str) -> tuple[CheckedPage, ...]:
    """The pages of a filing in the manifest, parsed if they are not in the cache."""
    rows = [row for row in check(MANIFEST_PATH, PDF_DIR).rows if row.doc_key == doc_key]
    if not rows or rows[0].sha256 is None:
        raise SystemExit(f"{doc_key} is not in {MANIFEST_PATH}, or has no PDF or no sha256")
    options = ParseOptions()
    document = parse_document(pdf_path(doc_key), rows[0].sha256, options, Settings())
    return check_document(document, options.window_pages)


def print_counts(tables: list[InterpretedTable]) -> None:
    values = [value for table in tables for value in table.values]
    numbers = [value for value in values if value.value_kind == "number"]
    reasons = [value.unchecked_reasons for value in numbers if value.unchecked_reasons]
    show("values", Counter(value.value_kind for value in values))
    share = 1 - len(reasons) / (len(numbers) or 1)
    print(f"numbers: {len(numbers) - len(reasons):,} checked ({share:.1%}), {len(reasons):,} not")
    show("  a reason, alone or with others", Counter(r for why in reasons for r in why))
    show("  all reasons of a number", Counter(" + ".join(why) for why in reasons))
    show("units of the numbers' own", Counter(value.unit_override for value in numbers))
    show("tables by flag", Counter(flag for table in tables for flag in table.block.flags))
    print(f"tables: {len(tables)}, without a flag {sum(not t.block.flags for t in tables)}")
    show("tables by unit", Counter(table.unit_raw for table in tables))
    show("tables by basis", Counter(table.basis for table in tables))
    for name, found in {
        "without a unit": [table for table in tables if table.unit_raw is None],
        "with a unit that has no multiplier": [
            table for table in tables if table.unit_raw and table.unit_multiplier is None
        ],
        "with an unknown basis": [table for table in tables if table.basis == "unknown"],
    }.items():
        counts = [sum(value.value_kind == "number" for value in table.values) for table in found]
        print(f"tables {name}: {len(found)}, {sum(map(bool, counts))} with {sum(counts):,} numbers")


def show(title: str, counts: Counter[Any]) -> None:
    print(f"{title}: {', '.join(f'{name} {count:,}' for name, count in counts.most_common())}")


def render(pdf: pypdfium2.PdfDocument, number: int, stored: Stored) -> str:
    page, table_no, table, value = stored
    (cell,) = [
        cell
        for cell in table.block.cells
        if (cell.row, cell.col) == (value.row_index, value.col_index)
    ]
    of_table = table.unit_raw or "unknown"
    fields = {
        "Stored value": str(value.value),
        "As printed (raw)": value.raw_value,
        "Row label": value.row_label or "none",
        "Section": " > ".join(value.row_path) or "none stored",
        "Column header": value.column_header or "none",
        "Unit of this number": f"{of_table} (from the table)"
        if value.unit_override is None
        else f"{value.unit_override} (from its own row, column or cell)",
        "Unit of the table": of_table,
        "Basis": table.basis,
        "Table title": table.title or "none",
    }
    lines = "".join(
        f"<tr><th scope=row>{name}</th><td>{escape(text)}</td></tr>"
        for name, text in fields.items()
    )
    box, frame = cell.bbox or table.block.bbox, table.block.bbox
    strip = BBox(frame.l - 6, box.t - MARGIN_PT, frame.r + 6, box.b + MARGIN_PT)
    whole = PageImage(pdf, page.page_no, f"p{number}")
    mark = (
        f'<rect x="{box.l - 2}" y="{box.t - 2}" width="{box.r - box.l + 4}"'
        f' height="{box.b - box.t + 4}"/>'
    )
    return (
        f'<section id="n{number}"><div><h2>{number}. PDF page {page.page_no}, table {table_no}'
        f"</h2><table>{lines}</table></div><div>"
        f"{svg(strip, [whole.again, mark])}{svg(whole.box, [whole.image, mark])}"
        "</div></section>"
    )


if __name__ == "__main__":
    sys.exit(main())
