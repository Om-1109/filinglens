"""What is stored: counts per company, and pages to compare stored tables with the PDF."""

import base64
import io
import random
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from html import escape
from pathlib import Path
from typing import Any

import pypdfium2
from sqlalchemy import Connection, RowMapping, text

from filinglens.errors import ManifestError
from filinglens.manifest import hash_pdf, pdf_path
from filinglens.types import BBox

COLUMNS = (
    "documents",
    "indexed",
    "pages",
    "chunks",
    "tables",
    "unknown_basis",
    "values",
    "unchecked_numbers",
    "failed_jobs",
)
TABLES_PER_COMPANY = 2

# Counted for each document first: joining pages, values and chunks at once would multiply them.
_COUNTS = text("""
WITH per_document AS (
    SELECT d.company_id,
        1 AS documents,
        (d.index_fingerprint IS NOT NULL)::int AS indexed,
        (SELECT count(*) FROM document_pages p WHERE p.document_id = d.id) AS pages,
        (SELECT count(*) FROM chunks k WHERE k.document_id = d.id) AS chunks,
        (SELECT count(*) FROM extracted_tables t WHERE t.document_id = d.id) AS tables,
        (SELECT count(*) FROM extracted_tables t
            WHERE t.document_id = d.id AND t.basis = 'unknown') AS unknown_basis,
        (SELECT count(*) FROM extracted_tables t JOIN table_values v ON v.table_id = t.id
            WHERE t.document_id = d.id) AS values,
        (SELECT count(*) FROM extracted_tables t JOIN table_values v ON v.table_id = t.id
            WHERE t.document_id = d.id AND v.value_kind = 'number'
                AND cardinality(v.unchecked_reasons) > 0) AS unchecked_numbers,
        (SELECT count(*) FROM ingestion_jobs j
            WHERE j.document_id = d.id AND j.status = 'failed') AS failed_jobs
    FROM documents d
)
SELECT coalesce(c.symbol, 'TOTAL') AS symbol,
    sum(documents) AS documents, sum(indexed) AS indexed, sum(pages) AS pages,
    sum(chunks) AS chunks, sum(tables) AS tables, sum(unknown_basis) AS unknown_basis,
    sum(values) AS values, sum(unchecked_numbers) AS unchecked_numbers,
    sum(failed_jobs) AS failed_jobs
FROM per_document p JOIN companies c ON c.id = p.company_id
GROUP BY ROLLUP (c.symbol)
ORDER BY grouping(c.symbol), c.symbol
""")

_FLAGS = text("""
SELECT coalesce(c.symbol, 'TOTAL') AS symbol, flag, count(*)
FROM (
    SELECT document_id, unnest(flags) AS flag FROM document_pages
    UNION ALL
    SELECT document_id, unnest(flags) FROM extracted_tables
) f JOIN documents d ON d.id = f.document_id JOIN companies c ON c.id = d.company_id
GROUP BY flag, ROLLUP (c.symbol)
ORDER BY count(*) DESC, flag
""")

# Every filing that is not stored and that nobody works on, also if no error was recorded for it.
_FAILURES = text("""
SELECT d.doc_key, j.error_code || ': ' || j.error_message AS error
FROM documents d LEFT JOIN LATERAL (
    SELECT * FROM ingestion_jobs
    WHERE document_id = d.id AND index_fingerprint = :fingerprint
    ORDER BY id DESC LIMIT 1
) j ON j.status = 'failed'
WHERE d.doc_key = ANY(:doc_keys) AND d.index_fingerprint IS DISTINCT FROM :fingerprint
    AND NOT EXISTS (SELECT FROM ingestion_jobs a
        WHERE a.document_id = d.id AND a.status IN ('queued', 'running'))
ORDER BY d.doc_key
""")

# The profit and loss statement with the most numbers is the main one, not a summary of it.
_TABLES = text("""
SELECT c.symbol, t.id, count(*) AS numbers,
    t.basis = 'consolidated' AND t.title ~* 'profit\\s+(and|&)\\s+loss' AS is_profit_and_loss
FROM extracted_tables t JOIN documents d ON d.id = t.document_id
    JOIN companies c ON c.id = d.company_id
    JOIN table_values v ON v.table_id = t.id AND v.value_kind = 'number'
GROUP BY c.symbol, t.id
ORDER BY c.symbol, t.id
""")

_ONE_TABLE = text("""
SELECT c.symbol, d.doc_key, d.sha256, t.*,
    (SELECT count(*) FROM extracted_tables o WHERE o.document_id = t.document_id
        AND o.page_no = t.page_no AND o.table_index <= t.table_index) AS table_no
FROM extracted_tables t JOIN documents d ON d.id = t.document_id
    JOIN companies c ON c.id = d.company_id
WHERE t.id = :id
""")


def stats(connection: Connection) -> str:
    """A line for each company and one for the total, then their flags."""
    rows = connection.execute(_COUNTS).mappings().all()
    if not rows or rows[0]["documents"] is None:
        return "no documents are stored yet"
    lines = [["company", *COLUMNS]]
    lines += [[row["symbol"], *(f"{row[name]:,}" for name in COLUMNS)] for row in rows]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    flags: defaultdict[str, list[str]] = defaultdict(list)
    for symbol, flag, count in connection.execute(_FLAGS):
        flags[symbol].append(f"{flag} {count:,}")
    return "\n".join(
        [
            *(
                "  ".join([line[0].ljust(widths[0]), *map(str.rjust, line[1:], widths[1:])])
                for line in lines
            ),
            "",
            "flags of pages and tables:",
            *(f"  {row['symbol']}: {', '.join(flags[row['symbol']]) or 'none'}" for row in rows),
        ]
    )


def failures(connection: Connection, fingerprint: str, doc_keys: Collection[str]) -> list[str]:
    """Which of these filings are not stored with these settings, and why."""
    rows = connection.execute(_FAILURES, {"fingerprint": fingerprint, "doc_keys": list(doc_keys)})
    return [f"{doc_key}: {error or 'not stored with these settings'}" for doc_key, error in rows]


def sample_tables(connection: Connection, seed: int, pdf_dir: Path, out: Path) -> int:
    """Write a page with tables of every company beside the PDF. Returns how many."""
    by_company: defaultdict[str, list[Any]] = defaultdict(list)
    for row in connection.execute(_TABLES):
        by_company[row.symbol].append(row)
    sections = []
    for symbol, tables in by_company.items():
        # A seed for each company: a new company does not change what is picked for the others.
        picker = random.Random(f"{seed} {symbol}")  # noqa: S311
        main = [table for table in tables if table.is_profit_and_loss]
        picked = [max(main, key=lambda table: table.numbers)] if main else []
        others = [table for table in tables if table not in picked]
        count = min(TABLES_PER_COMPANY - len(picked), len(others))
        for table in [*picked, *picker.sample(others, count)]:
            why = "consolidated profit and loss" if table in picked else "picked at random"
            sections.append(_table_section(connection, table.id, why, pdf_dir))
    header = f"<p>{len(sections)} tables, seed {seed}. Nobody has compared them yet.</p>"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_page("Stored tables beside the PDF", header, sections), encoding="utf-8")
    return len(sections)


def _table_section(connection: Connection, table_id: int, why: str, pdf_dir: Path) -> str:
    table = connection.execute(_ONE_TABLE, {"id": table_id}).mappings().one()
    values = connection.execute(
        text("SELECT * FROM table_values WHERE table_id = :id ORDER BY row_index, col_index"),
        {"id": table_id},
    ).mappings()
    fields = {
        "Title": table["title"],
        "Unit": table["unit_raw"],
        "Basis": table["basis"],
        "Flags": ", ".join(table["flags"]),
    }
    about = "".join(
        f"<tr><th scope=row>{name}</th><td>{escape(content or 'none')}</td></tr>"
        for name, content in fields.items()
    )
    lines = "".join(map(_value_line, values))
    box = BBox(**table["bbox"])
    path = pdf_path(table["doc_key"], pdf_dir)
    if hash_pdf(path) != table["sha256"]:
        raise ManifestError(f"{path} is not the file that was stored")
    with pypdfium2.PdfDocument(path) as pdf:
        page = PageImage(pdf, table["page_no"], f"t{table_id}")
    view = BBox(box.l - 10, max(0, box.t - 60), box.r + 10, box.b + 10)
    heads = "".join(
        f"<th>{head}</th>"
        for head in ("Section, label", "Heading", "As printed", "Stored", "Unit", "Unchecked")
    )
    return (
        f"<section><div><h2>{escape(table['symbol'])}: {escape(table['doc_key'])}, PDF page"
        f" {table['page_no']}, table {table['table_no']} ({why})</h2><table>{about}</table>"
        f"{svg(view, [page.image])}</div><div><table><tr>{heads}</tr>{lines}</table></div>"
        "</section>"
    )


def _value_line(value: RowMapping) -> str:
    is_number = value["value_kind"] == "number"
    cells = [
        " > ".join([*value["row_path"], value["row_label"]]),
        value["column_header"],
        value["raw_value"],
        f"{value['value']}" if is_number else value["value_kind"],
        value["unit_override"] or "",
        ", ".join(value["unchecked_reasons"]),
    ]
    return f"<tr>{''.join(f'<td>{escape(cell)}</td>' for cell in cells)}</tr>"


class PageImage:
    """A page as an image for `svg`, in the units of the stored boxes: PDF points."""

    def __init__(self, pdf: pypdfium2.PdfDocument, page_no: int, name: str) -> None:
        page = pdf[page_no - 1]
        jpeg = io.BytesIO()
        page.render(scale=2).to_pil().convert("RGB").save(jpeg, "JPEG", quality=80)
        self.box = BBox(0, 0, *page.get_size())
        self.image = (
            f'<image id="{name}" width="{self.box.r}" height="{self.box.b}"'
            ' preserveAspectRatio="none"'
            f' href="data:image/jpeg;base64,{base64.b64encode(jpeg.getvalue()).decode()}"/>'
        )
        self.again = f'<use href="#{name}"/>'  # for a second picture of the same page


def svg(view: BBox, content: Iterable[str]) -> str:
    size = f"{view.l:.1f} {view.t:.1f} {view.r - view.l:.1f} {view.b - view.t:.1f}"
    return f'<svg viewBox="{size}">{"".join(content)}</svg>'


_HEAD = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><style>
body{font:16px/1.45 system-ui,sans-serif;margin:0;color:#1a1a1a;background:#f3f3f3}
header{padding:20px 24px;background:#fff;border-bottom:1px solid #ccc}
h1{font-size:22px;margin:0 0 6px}h2{font-size:18px;margin:0 0 10px}
nav a{display:inline-block;min-width:26px;padding:3px 4px;text-align:center}
section{display:grid;grid-template-columns:minmax(300px,2fr) 3fr;gap:20px;margin:20px 24px;
padding:16px;background:#fff;border:1px solid #ccc}
section>div{position:sticky;top:12px;align-self:start}
table{border-collapse:collapse;width:100%}
th,td{border-top:1px solid #ddd;padding:7px 6px;text-align:left;vertical-align:top;
overflow-wrap:anywhere}th{font-weight:600;color:#444}
svg{display:block;width:100%;border:1px solid #bbb;margin-bottom:12px}
rect{fill:#fe03;stroke:#d00;stroke-width:1.5}
@media(max-width:900px){section{grid-template-columns:1fr;margin:12px}
section>div{position:static}}</style>"""


def html_page(title: str, header: str, sections: Sequence[str]) -> str:
    """`header` and `sections` are HTML, `title` is not."""
    return (
        f"{_HEAD}<title>{escape(title)}</title><header><h1>{escape(title)}</h1>{header}"
        f"</header>{''.join(sections)}</html>"
    )
