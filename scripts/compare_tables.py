"""Compare the tables of two saved benchmark runs with each other and with the PDF.

    uv run python scripts/compare_tables.py PDF FAST.json ACCURATE.json --pages 285,286

Every word that the PDF's text layer has inside a table must be in one of its cells. This
prints the words that are in no cell, and every number that the two runs place differently:
in a cell with other text, or in another row or column. Rows and columns are matched by the
words they share, so one extra row does not shift all the numbers below it.
The HTML file shows the page beside both tables, for --pages and for each page with a finding.
The text layer is read with pdfium, not with docling, so docling's own losses are visible.
"""

import argparse
import base64
import io
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from typing import Any, NamedTuple

import pypdfium2

type Json = dict[str, Any]
# The last two are how pdfium marks a hyphen at the end of a line.
SAME_SIGNS = str.maketrans(
    "\u2010\u2011\u2012\u2013\u2014\u2212\u2018\u2019\u201c\u201d\ufffe\uffff", "------''\"\"--"
)
MAX_DISTANCE_PT = 3.0  # from the middle of a word to the box of the cell that holds it


class Word(NamedTuple):
    text: str
    l: float  # noqa: E741
    t: float
    r: float
    b: float

    @property
    def is_number(self) -> bool:
        return any(char.isdigit() for char in self.text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pdf", type=Path)
    parser.add_argument("runs", type=Path, nargs=2, help="two JSON files of bench_parse.py")
    parser.add_argument("--pages", default="", help="pages to show even without a finding")
    parser.add_argument("--out", type=Path, default=Path("data/verification/tables.html"))
    args = parser.parse_args()

    names = [path.stem for path in args.runs]
    runs = [json.loads(path.read_text())["pages"] for path in args.runs]
    show = {int(page_no) for page_no in args.pages.split(",") if page_no}
    sections = []
    total = differing = 0
    with pypdfium2.PdfDocument(args.pdf) as pdf:
        for pages in zip(*runs, strict=True):
            page_no, height = pages[0]["page_no"], pages[0]["height_pt"]
            tables = [[b for b in page["blocks"] if "cells" in b] for page in pages]
            if not same_places(*tables):
                raise SystemExit(f"page {page_no}: the runs found different tables")
            words = page_words(pdf[page_no - 1], height)
            total += len(tables[0])
            findings: list[str] = []
            lost: list[Word] = []
            for index, pair in enumerate(zip(*tables, strict=True)):
                lines, missing, differs = compare(pair, words, names)
                findings += [f"page {page_no} table {index}: {line}" for line in lines]
                lost += missing
                differing += differs
            print("\n".join(findings), end="\n" * bool(findings))
            if findings or page_no in show:
                sections.append(render(pdf[page_no - 1], pages, tables, names, lost, findings))
    print(f"tables: {total}, with a different grid or text: {differing}")
    args.out.write_text(HEAD + "".join(sections))
    print(args.out)
    return 0


def same_places(first: list[Json], second: list[Json]) -> bool:
    # Repeated runs move a box by up to 0.0002 points.
    return len(first) == len(second) and all(
        abs(a["bbox"][side] - b["bbox"][side]) < 0.01
        for a, b in zip(first, second, strict=True)
        for side in "ltrb"
    )


def compare(
    pair: tuple[Json, ...], words: list[Word], names: list[str]
) -> tuple[list[str], list[Word], bool]:
    box = pair[0]["bbox"]
    inside = [word for word in words if distance(word, box) == 0]
    found = [{word: locate(word, table) for word in inside} for table in pair]
    lines = []
    missing = []
    for name, cells in zip(names, found, strict=True):
        for word in inside:
            if cells[word] is None:
                kind = "NUMBER" if word.is_number else "text"
                lines.append(f"{name} lost {kind} {word.text!r} at x={word.l:.0f} y={word.t:.0f}")
                missing.append(word)
    both = {w: (a, b) for w in inside if (a := found[0][w]) and (b := found[1][w])}
    moved = {axis: moved_words(both, axis) for axis in ("row", "col")}
    for word, (a, b) in both.items():
        reasons = [axis for axis, words_moved in moved.items() if word in words_moved]
        if plain(a["text"]) != plain(b["text"]):
            reasons.insert(0, "cell text")
        if word.is_number and reasons:
            places = " | ".join(
                f"{name}: row {cell['row']} col {cell['col']} {cell['text']!r}"
                for name, cell in zip(names, (a, b), strict=True)
            )
            lines.append(f"number {word.text!r} differs in {', '.join(reasons)}: {places}")
    grids = [
        (table["n_rows"], table["n_cols"], {position(c): c["text"] for c in table["cells"]})
        for table in pair
    ]
    return lines, missing, grids[0] != grids[1]


def moved_words(both: dict[Word, tuple[Json, Json]], axis: str) -> set[Word]:
    """Words whose row (or column) in one run is not the one its other words went to."""
    moved = set()
    for one, other in ((0, 1), (1, 0)):
        partners: defaultdict[int, Counter[int]] = defaultdict(Counter)
        for cells in both.values():
            partners[cells[one][axis]][cells[other][axis]] += 1
        moved |= {
            word
            for word, cells in both.items()
            if partners[cells[one][axis]].most_common(1)[0][0] != cells[other][axis]
        }
    return moved


def locate(word: Word, table: Json) -> Json | None:
    """The cell that holds this word, or None if the table lost it."""
    near = [
        (distance(word, cell["bbox"]), index)
        for index, cell in enumerate(table["cells"])
        if cell["bbox"] and plain(word.text) in plain(cell["text"])
    ]
    if not near or min(near)[0] > MAX_DISTANCE_PT:
        return None
    cell: Json = table["cells"][min(near)[1]]
    return cell


def covers(cell: Json, axis: str, index: int) -> bool:
    return bool(cell[axis] <= index < cell[axis] + cell[f"{axis}_span"])


def position(cell: Json) -> tuple[int, ...]:
    return cell["row"], cell["col"], cell["row_span"], cell["col_span"]


def distance(word: Word, box: Json) -> float:
    x, y = (word.l + word.r) / 2, (word.t + word.b) / 2
    return max(box["l"] - x, x - box["r"], box["t"] - y, y - box["b"], 0.0)


def plain(text: str) -> str:
    """docling changes dashes, quotes and spaces, so make them the same before comparing."""
    text = unicodedata.normalize("NFKC", text).translate(SAME_SIGNS)
    return "".join(text.split())


def page_words(page: pypdfium2.PdfPage, height: float) -> list[Word]:
    """The words of the text layer, with boxes on the page as it is shown."""
    if page.get_rotation() not in (0, 90):
        raise SystemExit(f"page rotation {page.get_rotation()} is not supported")
    text_page = page.get_textpage()
    words: list[Word] = []
    chars: list[tuple[str, tuple[float, float, float, float]]] = []
    for index in range(text_page.count_chars() + 1):
        char = text_page.get_text_range(index, 1) if index < text_page.count_chars() else " "
        if char.strip():
            chars.append((char, text_page.get_charbox(index)))
        elif chars:
            left, bottom, right, top = zip(*(box for _, box in chars), strict=True)
            text = "".join(char for char, _ in chars)
            if page.get_rotation() == 90:  # pdfium gives boxes on the unrotated page
                words.append(Word(text, min(bottom), min(left), max(top), max(right)))
            else:
                words.append(
                    Word(text, min(left), height - max(top), max(right), height - min(bottom))
                )
            chars = []
    return words


HEAD = """<!doctype html><meta charset=utf-8><title>Extracted tables</title><style>
body{font:13px system-ui;margin:16px}section{display:flex;gap:14px;align-items:start}
svg{width:36%;flex:none;border:1px solid #999;position:sticky;top:8px}
section>div{flex:1;min-width:0;overflow:auto}rect{fill:none;stroke-width:1}
.table{stroke:#d33}.lost{stroke:#d33;stroke-width:2;fill:#d334}
table{border-collapse:collapse;margin-bottom:20px}td{border:1px solid #bbb;padding:2px 5px}
.head{font-weight:700}.differs{background:#ffe48a}.nobox{background:#ffd9d9}
.gap{background:#eee}h2{margin-top:36px;border-top:2px solid #333;padding-top:12px}</style>
<h1>Page, fast tables and accurate tables</h1><p>On the page: red outline = table, red fill =
text that is missing from at least one of the two tables. In the tables: bold = column header,
yellow = not the same in the other table
(an extra row also marks every row below it), pink = docling gave no box, grey = docling gave no
cell.</p>"""


def render(
    page: pypdfium2.PdfPage,
    pages: tuple[Json, ...],
    tables: list[list[Json]],
    names: list[str],
    lost: list[Word],
    findings: list[str],
) -> str:
    png = io.BytesIO()
    page.render(scale=2).to_pil().save(png, "PNG")
    boxes = [("table", table["bbox"]) for table in tables[0]]
    boxes += [("lost", {"l": w.l - 1, "t": w.t - 1, "r": w.r + 1, "b": w.b + 1}) for w in lost]
    rects = "".join(
        f'<rect class="{kind}" x="{box["l"]:.1f}" y="{box["t"]:.1f}"'
        f' width="{box["r"] - box["l"]:.1f}" height="{box["b"] - box["t"]:.1f}"/>'
        for kind, box in boxes
    )
    columns = "".join(
        f"<div><h3>{escape(name)}</h3>"
        + "".join(table_html(table, other) for table, other in zip(own, others, strict=True))
        + "</div>"
        for name, own, others in zip(names, tables, reversed(tables), strict=True)
    )
    return (
        f"<h2>PDF page {pages[0]['page_no']}</h2>"
        f"<ul>{''.join(f'<li>{escape(line)}</li>' for line in findings)}</ul><section>"
        f'<svg viewBox="0 0 {pages[0]["width_pt"]:g} {pages[0]["height_pt"]:g}">'
        f'<image width="100%" height="100%" href="data:image/png;base64,'
        f'{base64.b64encode(png.getvalue()).decode()}"/>{rects}</svg>{columns}</section>'
    )


def table_html(table: Json, other: Json) -> str:
    cells = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
    same = {(position(cell), cell["text"]) for cell in other["cells"]}
    rows = []
    for row in range(table["n_rows"]):
        columns = []
        for col in range(table["n_cols"]):
            cell = cells.get((row, col))
            if cell is None:
                covered = any(
                    covers(c, "row", row) and covers(c, "col", col) for c in cells.values()
                )
                columns.append("" if covered else '<td class="gap"></td>')
                continue
            marks = {
                "head": cell["is_column_header"],
                "differs": (position(cell), cell["text"]) not in same,
                "nobox": cell["bbox"] is None,
            }
            columns.append(
                f'<td class="{" ".join(mark for mark, on in marks.items() if on)}"'
                f" rowspan={cell['row_span']} colspan={cell['col_span']}>"
                f"{escape(cell['text'])}</td>"
            )
        rows.append(f"<tr>{''.join(columns)}</tr>")
    return f"<p>{table['n_rows']} x {table['n_cols']}</p><table>{''.join(rows)}</table>"


if __name__ == "__main__":
    sys.exit(main())
