"""The filing manifest: data/manifest.csv, its checks, and its sync to the database.

`check` reads only files. `sync` takes the rows of a check that found no errors.
"""

import csv
import hashlib
import io
import os
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from filinglens.db.models import Company, Document
from filinglens.errors import ManifestError

MANIFEST_PATH = Path("data/manifest.csv")
PDF_DIR = Path("data/pdfs")

_DOC_KEY = r"[a-z0-9]+(-[a-z0-9]+)*"
_DOC_KEY_RULE = "must be lowercase letters and digits in groups joined by single hyphens"


def _format(pattern: str, rule: str) -> BeforeValidator:
    """Check the exact text before pydantic converts it: pydantic reads "0" as a date."""

    def validate(value: str) -> str:
        # Not re.match with $, which also accepts a trailing newline.
        if re.fullmatch(pattern, value) is None:
            raise ValueError(rule)
        return value

    return BeforeValidator(validate)


def _clean_text(value: str) -> str:
    if value != value.strip() or not value.isprintable():
        raise ValueError("must not have spaces around it or control characters in it")
    return value


def _ocr_is_off(value: bool) -> bool:
    # Without this, a scanned filing would be stored almost empty and nobody would be told.
    if value:
        raise ValueError("OCR is not supported yet, so this must be false")
    return value


type _DocKey = Annotated[str, _format(_DOC_KEY, _DOC_KEY_RULE)]
type _Text = Annotated[str, AfterValidator(_clean_text)]
type _Date = Annotated[date, _format(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "must be a YYYY-MM-DD date")]


class ManifestRow(BaseModel):
    """One filing. The fields are the CSV columns, in order."""

    model_config = ConfigDict(frozen=True)

    doc_key: _DocKey
    symbol: Annotated[str, _format(r"[A-Z0-9&-]+", "must be uppercase letters, digits, & or -")]
    company_name: _Text
    sector: _Text
    doc_type: Literal["annual_report", "quarterly_results", "call_transcript"]
    fiscal_year: int = Field(ge=2000, le=2100)
    fiscal_quarter: int | None = Field(default=None, ge=1, le=4)
    period_end: _Date
    published_on: _Date
    source_url: Annotated[str, _format(r"https?://[!-~]+", "must be an http or https URL")]
    sha256: Annotated[str, _format(r"[0-9a-f]{64}", "must be 64 lowercase hex digits")] | None = (
        None
    )
    ocr_enabled: Annotated[
        bool, _format("true|false", "must be true or false"), AfterValidator(_ocr_is_off)
    ]
    supersedes: _DocKey | None = None

    @model_validator(mode="after")
    def _fields_agree(self) -> Self:
        if (self.doc_type == "annual_report") != (self.fiscal_quarter is None):
            raise ValueError("fiscal_quarter must be empty for annual_report, and only for it")
        if self.published_on < self.period_end:
            raise ValueError("published_on is before period_end")
        return self


COLUMNS = list(ManifestRow.model_fields)

type _Records = list[tuple[int, list[str]]]  # (line number, raw fields)
type _Rows = list[tuple[int, ManifestRow]]  # (line number, valid row)


@dataclass
class CheckResult:
    rows: list[ManifestRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    filled: list[str] = field(default_factory=list)  # doc_keys that got a hash


def pdf_path(doc_key: str, pdf_dir: Path = PDF_DIR) -> Path:
    """Build every PDF path here, so an unchecked doc_key never reaches the file system."""
    if re.fullmatch(_DOC_KEY, doc_key) is None:
        raise ValueError(f"doc_key {doc_key!r} {_DOC_KEY_RULE}")
    return pdf_dir / f"{doc_key}.pdf"


def check(manifest: Path, pdf_dir: Path, *, write_hashes: bool = False) -> CheckResult:
    """Check every row, then every PDF. With write_hashes, fill the empty sha256 fields.

    No PDF is opened and nothing is written until every row is valid.
    """
    content = manifest.read_bytes()
    try:
        records = _read_records(content)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ManifestError(f"{manifest} is not a valid UTF-8 CSV file: {exc}") from exc
    rows, errors = _parse(records)
    errors += _cross_row_errors(rows)
    if errors:
        return CheckResult(errors=errors)

    result = CheckResult()
    hashes: dict[int, str] = {}
    for line, row in rows:
        path = pdf_path(row.doc_key, pdf_dir)
        try:
            actual = _hash_pdf(path)
        except OSError as exc:
            result.errors.append(f"line {line}: cannot read {path}: {exc.strerror}")
        except ManifestError as exc:
            result.errors.append(f"line {line}: {exc}")
        else:
            if row.sha256 is None and write_hashes:
                hashes[line] = actual
                row = row.model_copy(update={"sha256": actual})
            elif row.sha256 is None:
                result.errors.append(f"line {line}: sha256 is empty; --write-hashes fills it")
            elif row.sha256 != actual:
                result.errors.append(
                    f"line {line}: sha256 does not match {path}, which has {actual}."
                    " A revised filing needs a new doc_key with supersedes set"
                )
        result.rows.append(row)
    if hashes:
        _write_hashes(manifest, content, records, hashes)
        result.filled = [row.doc_key for line, row in rows if line in hashes]

    same_hash = defaultdict(list)
    for row in result.rows:
        if row.sha256 is not None:
            same_hash[row.sha256].append(row.doc_key)
    result.warnings = [
        f"same sha256 under {', '.join(doc_keys)}"
        for doc_keys in same_hash.values()
        if len(doc_keys) > 1
    ]
    return result


def sync(session: Session, rows: Sequence[ManifestRow]) -> list[str]:
    """Write checked rows to companies and documents. The caller commits.

    Returns the orphaned doc_keys: documents in the database with no manifest line. They are
    never deleted.
    """
    # Or else two runs at the same moment would both add the same new filing. Reading goes on.
    session.execute(text("LOCK TABLE companies, documents IN SHARE ROW EXCLUSIVE MODE"))
    companies = {company.symbol: company for company in session.scalars(select(Company))}
    documents = {document.doc_key: document for document in session.scalars(select(Document))}
    # Before any write: a doc_key is pinned to one file for good.
    for row in rows:
        stored = documents.get(row.doc_key)
        if stored is not None and stored.sha256 != row.sha256:
            raise ManifestError(
                f"{row.doc_key}: sha256 differs from the one in the database."
                " A revised filing needs a new doc_key with supersedes set"
            )

    for row in rows:
        company = companies.get(row.symbol)
        if company is None:
            company = companies[row.symbol] = Company(symbol=row.symbol)
            session.add(company)
        company.name = row.company_name
        company.sector = row.sector
    session.flush()  # gives new companies an id

    for row in rows:
        document = documents.get(row.doc_key)
        if document is None:
            document = documents[row.doc_key] = Document(doc_key=row.doc_key, sha256=row.sha256)
            session.add(document)
        document.company_id = companies[row.symbol].id
        document.doc_type = row.doc_type
        document.fiscal_year = row.fiscal_year
        document.fiscal_quarter = row.fiscal_quarter
        document.period_end = row.period_end
        document.published_on = row.published_on
        document.source_url = row.source_url
        document.ocr_enabled = row.ocr_enabled
    session.flush()  # gives new documents an id, so a row may supersede a later line

    for row in rows:
        older = documents[row.supersedes].id if row.supersedes else None
        documents[row.doc_key].supersedes_id = older
    session.flush()
    return sorted(documents.keys() - {row.doc_key for row in rows})


def _read_records(content: bytes) -> _Records:
    # utf-8-sig: Excel puts a byte order mark before the first column name.
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    return [(reader.line_num, fields) for fields in reader]


def _parse(records: _Records) -> tuple[_Rows, list[str]]:
    if not records or records[0][1] != COLUMNS:
        return [], [f"line 1: the header must be {','.join(COLUMNS)}"]
    rows: _Rows = []
    errors: list[str] = []
    for line, fields in records[1:]:
        if not fields:  # blank line
            continue
        if len(fields) != len(COLUMNS):
            errors.append(f"line {line}: expected {len(COLUMNS)} fields, found {len(fields)}")
            continue
        # Drop empty fields: the optional ones become None, the others are reported as missing.
        values = {name: value for name, value in zip(COLUMNS, fields, strict=True) if value}
        try:
            rows.append((line, ManifestRow.model_validate(values)))
        except ValidationError as exc:
            for error in exc.errors():
                name = f"{error['loc'][0]}: " if error["loc"] else ""
                got = f", got {error['input']!r}" if isinstance(error["input"], str) else ""
                message = error["msg"].removeprefix("Value error, ")
                errors.append(f"line {line}: {name}{message}{got}")
    return rows, errors


def _cross_row_errors(rows: _Rows) -> list[str]:
    errors: list[str] = []
    first_line: dict[str, int] = {}
    companies: dict[str, tuple[str, str]] = {}
    for line, row in rows:
        first = first_line.setdefault(row.doc_key, line)
        if first != line:
            errors.append(f"line {line}: doc_key {row.doc_key} is already on line {first}")
        company = (row.company_name, row.sector)
        known = companies.setdefault(row.symbol, company)
        if company != known:
            errors.append(
                f"line {line}: symbol {row.symbol} has name and sector {company},"
                f" but {known} on an earlier line"
            )

    supersedes = {row.doc_key: row.supersedes for _, row in rows}
    for line, row in rows:
        if row.supersedes is not None and row.supersedes not in supersedes:
            errors.append(f"line {line}: supersedes unknown doc_key {row.supersedes}")
        seen: set[str] = set()
        older = row.supersedes
        while older is not None and older not in seen:
            seen.add(older)
            older = supersedes.get(older)
        if row.doc_key in seen:
            errors.append(f"line {line}: {row.doc_key} supersedes itself, directly or in a loop")
    return errors


def _hash_pdf(path: Path) -> str:
    with path.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise ManifestError(f"{path} is not a PDF")
        file.seek(0)
        return hashlib.file_digest(file, "sha256").hexdigest()


def _write_hashes(
    manifest: Path, content: bytes, records: _Records, hashes: dict[int, str]
) -> None:
    """Rewrite the manifest with these sha256 fields, by line number, and no other change.

    `content` is what `records` was read from. If the file is different by now, nothing is
    written: someone edited it while the PDFs were being hashed.
    """
    column = COLUMNS.index("sha256")
    for line, fields in records:
        if line in hashes:
            fields[column] = hashes[line]
    # Write beside it, then rename: a crash cannot leave half a manifest.
    temp = manifest.with_name(f"{manifest.name}.{os.getpid()}.tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="") as file:
            csv.writer(file, lineterminator="\n").writerows(fields for _, fields in records)
            file.flush()
            os.fsync(file.fileno())  # the data must be on disk before the rename is
        # Compared last, to leave the shortest time for another edit.
        if manifest.read_bytes() != content:
            raise ManifestError(
                f"{manifest} was changed while its PDFs were being hashed."
                " Nothing was written; run the command again"
            )
        os.replace(temp, manifest)
    finally:
        temp.unlink(missing_ok=True)
