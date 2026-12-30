"""Count what step 6 stores for one filing, and make a page to check some numbers by hand.

    uv run python scripts/value_audit.py infy-ar-fy2026

The page, data/verification/value-audit-DOC_KEY.html, shows random checked numbers beside the
PDF. The same seed picks the same numbers, as long as the parsed pages and the rules stay the same.
"""

import argparse
import base64
import io
import random
import sys
from collections import Counter
from collections.abc import Iterable
from html import escape
from pathlib import Path
from typing import Any, NamedTuple

import pypdfium2

from filinglens.config import ParseOptions, Settings
from filinglens.manifest import MANIFEST_PATH, PDF_DIR, check, pdf_path
from filinglens.quality import CheckedPage, check_document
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
    out.write_text(html_page(args.doc_key, intro, sections), encoding="utf-8")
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


HEAD = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Value audit</title><style>
body{font:16px/1.45 system-ui,sans-serif;margin:0;color:#1a1a1a;background:#f3f3f3}
header{padding:20px 24px;background:#fff;border-bottom:1px solid #ccc}
h1{font-size:22px;margin:0 0 6px}h2{font-size:18px;margin:0 0 10px}
nav a{display:inline-block;min-width:26px;padding:3px 4px;text-align:center}
section{display:grid;grid-template-columns:minmax(300px,420px) 1fr;gap:20px;margin:20px 24px;
padding:16px;background:#fff;border:1px solid #ccc}
section>div{position:sticky;top:12px;align-self:start}
table{border-collapse:collapse;width:100%}
th,td{border-top:1px solid #ddd;padding:7px 6px;text-align:left;vertical-align:top;
overflow-wrap:anywhere}th{width:38%;font-weight:600;color:#444}
svg{display:block;width:100%;border:1px solid #bbb;margin-bottom:12px}
rect{fill:#fe03;stroke:#d00;stroke-width:1.5}
@media(max-width:900px){section{grid-template-columns:1fr;margin:12px}
section>div{position:static}}</style>"""


def html_page(doc_key: str, intro: str, sections: list[str]) -> str:
    links = " ".join(f'<a href="#n{n}">{n}</a>' for n in range(1, len(sections) + 1))
    return (
        f"{HEAD}<header><h1>Value audit: {escape(doc_key)}</h1><p>{intro} The number is marked"
        f" in red on its page.</p><p>Nobody has judged these numbers yet.</p><nav>{links}</nav>"
        f"</header>{''.join(sections)}</html>"
    )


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
    whole = BBox(0, 0, page.width_pt or 0, page.height_pt or 0)
    jpeg = io.BytesIO()
    pdf[page.page_no - 1].render(scale=2).to_pil().convert("RGB").save(jpeg, "JPEG", quality=80)
    image = (
        f'<image id="p{number}" width="{whole.r}" height="{whole.b}" preserveAspectRatio="none"'
        f' href="data:image/jpeg;base64,{base64.b64encode(jpeg.getvalue()).decode()}"/>'
    )
    mark = (
        f'<rect x="{box.l - 2}" y="{box.t - 2}" width="{box.r - box.l + 4}"'
        f' height="{box.b - box.t + 4}"/>'
    )
    return (
        f'<section id="n{number}"><div><h2>{number}. PDF page {page.page_no}, table {table_no}'
        f"</h2><table>{lines}</table></div><div>"
        f"{svg(strip, [f'<use href="#p{number}"/>', mark])}{svg(whole, [image, mark])}"
        "</div></section>"
    )


def svg(view: BBox, content: Iterable[str]) -> str:
    size = f"{view.l:.1f} {view.t:.1f} {view.r - view.l:.1f} {view.b - view.t:.1f}"
    return f'<svg viewBox="{size}">{"".join(content)}</svg>'


if __name__ == "__main__":
    sys.exit(main())
