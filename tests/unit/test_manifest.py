"""`manifest check`, with fake companies and fake PDFs in a temporary directory."""

import csv
import errno
import hashlib
import io
import os
from pathlib import Path
from typing import Any

import pytest

from filinglens import manifest
from filinglens.cli import main
from filinglens.errors import ManifestError
from filinglens.manifest import CheckResult, check, pdf_path

# Written out, not taken from the code, so that the file format cannot change unnoticed.
HEADER = (
    "doc_key,symbol,company_name,sector,doc_type,fiscal_year,fiscal_quarter,period_end,"
    "published_on,source_url,sha256,ocr_enabled,supersedes"
)
WRONG_HASH = "0" * 64


class Project:
    """A temporary project directory: data/manifest.csv and data/pdfs/."""

    def __init__(self, root: Path) -> None:
        self.manifest = root / "data" / "manifest.csv"
        self.pdf_dir = root / "data" / "pdfs"
        self.pdf_dir.mkdir(parents=True)

    def pdf(self, doc_key: str, content: bytes | None = None) -> str:
        """Save a fake PDF, different for each doc_key, and return its sha256."""
        content = b"%PDF-1.4 fake " + doc_key.encode() if content is None else content
        (self.pdf_dir / f"{doc_key}.pdf").write_bytes(content)
        return hashlib.sha256(content).hexdigest()

    def row(self, doc_key: str = "fakeco-ar-fy2024", **over: str) -> dict[str, str]:
        """A valid row and its PDF."""
        return {
            "doc_key": doc_key,
            "symbol": "FAKECO",
            "company_name": "Fake Widgets, Ltd",
            "sector": "Widgets",
            "doc_type": "annual_report",
            "fiscal_year": "2024",
            "fiscal_quarter": "",
            "period_end": "2024-03-31",
            "published_on": "2024-05-20",
            "source_url": "https://example.com/fake.pdf",
            "sha256": self.pdf(doc_key),
            "ocr_enabled": "false",
            "supersedes": "",
        } | over

    def write(self, *rows: dict[str, str]) -> str:
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\n")
        writer.writerow(HEADER.split(","))
        writer.writerows(row.values() for row in rows)
        self.manifest.write_text(text.getvalue(), encoding="utf-8")
        return text.getvalue()

    def files(self) -> list[str]:
        """The files in data/, to show that no temporary file is left behind."""
        return [path.name for path in self.manifest.parent.iterdir() if path.is_file()]

    def check(self, *rows: dict[str, str], **options: Any) -> CheckResult:
        self.write(*rows)
        return check(self.manifest, self.pdf_dir, **options)


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def only_error(result: CheckResult) -> str:
    assert len(result.errors) == 1, result.errors
    return result.errors[0]


def test_valid_manifest(project: Project) -> None:
    annual = project.row()
    quarterly = project.row(
        "fakeco-q1-fy2025",
        doc_type="quarterly_results",
        fiscal_year="2025",
        fiscal_quarter="1",
        period_end="2024-06-30",
        published_on="2024-07-15",
    )
    other = project.row("m-and-m-ar-fy2024", symbol="M&M-FAKE", company_name="Fake Motors")

    result = project.check(annual, quarterly, other)

    assert result.errors == result.warnings == result.filled == []
    assert [row.doc_key for row in result.rows] == [
        "fakeco-ar-fy2024",
        "fakeco-q1-fy2025",
        "m-and-m-ar-fy2024",
    ]
    assert result.rows[0].fiscal_quarter is None
    assert result.rows[0].supersedes is None
    assert result.rows[1].fiscal_quarter == 1
    assert result.rows[1].ocr_enabled is False


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"doc_key": "../fakeco-ar-fy2024"}, "doc_key: must be lowercase"),
        ({"doc_key": "fakeco-ar-fy2024\n"}, "doc_key: must be lowercase"),
        ({"doc_key": "/tmp/fakeco"}, "doc_key: must be lowercase"),  # noqa: S108
        ({"doc_key": "FAKECO-ar"}, "doc_key: must be lowercase"),
        ({"doc_key": "fakeco--ar"}, "doc_key: must be lowercase"),
        ({"doc_key": ""}, "doc_key: Field required"),
        ({"symbol": "fakeco"}, "symbol: must be uppercase"),
        ({"symbol": "FAKECo"}, "symbol: must be uppercase"),
        ({"symbol": "FAKECO\n"}, "symbol: must be uppercase"),
        ({"company_name": ""}, "company_name: Field required"),
        ({"company_name": "Fake Widgets "}, "company_name: must not have spaces"),
        ({"company_name": "Fake\0Widgets"}, "company_name: must not have spaces"),
        ({"sector": " Widgets"}, "sector: must not have spaces"),
        ({"doc_type": "press_release"}, "doc_type: Input should be 'annual_report'"),
        ({"fiscal_year": "1999"}, "fiscal_year: Input should be greater"),
        ({"fiscal_year": "2101"}, "fiscal_year: Input should be less"),
        ({"fiscal_year": "FY24"}, "fiscal_year: Input should be a valid integer"),
        ({"doc_type": "quarterly_results", "fiscal_quarter": "5"}, "fiscal_quarter: Input should"),
        ({"doc_type": "quarterly_results"}, "fiscal_quarter must be empty for annual_report"),
        ({"fiscal_quarter": "4"}, "fiscal_quarter must be empty for annual_report"),
        ({"period_end": ""}, "period_end: Field required"),
        ({"period_end": "2024-02-30"}, "period_end: Input should be a valid date"),
        ({"period_end": "31/03/2024"}, "period_end: must be a YYYY-MM-DD date"),
        ({"period_end": "2024-3-31"}, "period_end: must be a YYYY-MM-DD date"),
        ({"period_end": "2024-03-31\n"}, "period_end: must be a YYYY-MM-DD date"),
        # pydantic alone reads this as a Unix time, 2024-03-31.
        ({"period_end": "1711843200"}, "period_end: must be a YYYY-MM-DD date"),
        ({"published_on": "0"}, "published_on: must be a YYYY-MM-DD date"),
        ({"published_on": "2024-03-30"}, "published_on is before period_end"),
        ({"source_url": "javascript:alert(1)"}, "source_url: must be an http"),
        ({"source_url": "https://example.com/a b.pdf"}, "source_url: must be an http"),
        ({"sha256": "A" * 64}, "sha256: must be 64 lowercase hex"),
        ({"sha256": "a" * 63}, "sha256: must be 64 lowercase hex"),
        ({"ocr_enabled": ""}, "ocr_enabled: Field required"),
        ({"ocr_enabled": "yes"}, "ocr_enabled: must be true or false"),
        ({"ocr_enabled": "true"}, "ocr_enabled: OCR is not supported yet"),
        ({"supersedes": "../fakeco"}, "supersedes: must be lowercase"),
    ],
)
def test_bad_field_is_rejected_before_any_path_is_built(
    project: Project, monkeypatch: pytest.MonkeyPatch, changed: dict[str, str], message: str
) -> None:
    def no_path(*_: object) -> Path:
        raise AssertionError("a path was built from an unchecked manifest")

    monkeypatch.setattr(manifest, "pdf_path", no_path)
    before = project.write(project.row() | changed)

    result = check(project.manifest, project.pdf_dir, write_hashes=True)

    # The line number depends on how many lines a field with a newline takes.
    assert only_error(result).partition(": ")[2].startswith(message)
    assert result.rows == []
    assert project.manifest.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("doc_key", ["../fakeco", "fakeco\n", "/fakeco", "fake/co", ".", ""])
def test_pdf_path_checks_the_doc_key_itself(doc_key: str) -> None:
    with pytest.raises(ValueError, match="must be lowercase"):
        pdf_path(doc_key)


def test_pdf_path() -> None:
    assert pdf_path("fakeco-ar-fy2024") == Path("data/pdfs/fakeco-ar-fy2024.pdf")


def test_every_bad_field_is_reported_with_its_line(project: Project) -> None:
    result = project.check(
        project.row(),
        project.row("fakeco-ar-fy2023", symbol="fakeco", period_end="soon"),
        project.row("fakeco-ar-fy2022", ocr_enabled="no"),
    )

    assert [error.split(",")[0] for error in result.errors] == [
        "line 3: symbol: must be uppercase letters",
        "line 3: period_end: must be a YYYY-MM-DD date",
        "line 4: ocr_enabled: must be true or false",
    ]


def test_duplicate_doc_key(project: Project) -> None:
    result = project.check(project.row(), project.row())

    assert only_error(result) == "line 3: doc_key fakeco-ar-fy2024 is already on line 2"


@pytest.mark.parametrize("changed", [{"company_name": "Fake Gadgets"}, {"sector": "Gadgets"}])
def test_one_symbol_with_two_names_or_sectors(project: Project, changed: dict[str, str]) -> None:
    result = project.check(project.row(), project.row("fakeco-ar-fy2023", **changed))

    assert only_error(result).startswith("line 3: symbol FAKECO has name and sector")


def test_supersedes_may_name_a_later_line(project: Project) -> None:
    revised = project.row("fakeco-ar-fy2024-r1", supersedes="fakeco-ar-fy2024")

    assert project.check(revised, project.row()).errors == []


def test_unknown_supersedes(project: Project) -> None:
    result = project.check(project.row(supersedes="fakeco-ar-fy1900"))

    assert only_error(result) == "line 2: supersedes unknown doc_key fakeco-ar-fy1900"


def test_supersedes_loop(project: Project) -> None:
    result = project.check(
        project.row("fake-self", supersedes="fake-self"),
        project.row("fake-a", supersedes="fake-b"),
        project.row("fake-b", supersedes="fake-a"),
        project.row("fake-c", supersedes="fake-a"),  # points at the loop, is not in it
    )

    assert [error.split(" supersedes")[0] for error in result.errors] == [
        "line 2: fake-self",
        "line 3: fake-a",
        "line 4: fake-b",
    ]


def test_wrong_hash(project: Project) -> None:
    result = project.check(project.row(sha256=WRONG_HASH))

    assert only_error(result).startswith("line 2: sha256 does not match")


def test_missing_file(project: Project) -> None:
    row = project.row()
    (project.pdf_dir / "fakeco-ar-fy2024.pdf").unlink()

    error = only_error(project.check(row))

    assert error.startswith("line 2: cannot read")
    assert error.endswith("fakeco-ar-fy2024.pdf: No such file or directory")


@pytest.mark.parametrize("content", [b"", b"%PDF", b"<html>Access denied</html>"])
def test_file_that_is_not_a_pdf(project: Project, content: bytes) -> None:
    row = project.row()
    # Its hash matches, so only the signature can fail.
    row["sha256"] = project.pdf("fakeco-ar-fy2024", content)

    assert only_error(project.check(row)).endswith("fakeco-ar-fy2024.pdf is not a PDF")


def test_same_hash_under_two_doc_keys_is_only_a_warning(project: Project) -> None:
    first, second = project.row(), project.row("fakeco-ar-fy2024-copy")
    second["sha256"] = project.pdf("fakeco-ar-fy2024-copy", b"%PDF-1.4 fake fakeco-ar-fy2024")

    result = project.check(first, second)

    assert result.errors == []
    assert result.warnings == ["same sha256 under fakeco-ar-fy2024, fakeco-ar-fy2024-copy"]


def test_empty_hash_is_an_error_without_write_hashes(project: Project) -> None:
    before = project.write(project.row(sha256=""))

    result = check(project.manifest, project.pdf_dir)

    assert only_error(result) == "line 2: sha256 is empty; --write-hashes fills it"
    assert project.manifest.read_text(encoding="utf-8") == before


def test_write_hashes_fills_only_empty_hashes(project: Project) -> None:
    empty = project.row()
    wrong = project.row("fakeco-ar-fy2023", sha256=WRONG_HASH)
    missing = project.row("fakeco-ar-fy2022", sha256="")
    (project.pdf_dir / "fakeco-ar-fy2022.pdf").unlink()
    not_pdf = project.row("fakeco-ar-fy2021", sha256="")
    project.pdf("fakeco-ar-fy2021", b"<html>")
    expected = project.write(empty, wrong, missing, not_pdf)
    text = project.write(empty | {"sha256": ""}, wrong, missing, not_pdf)
    assert text != expected

    result = check(project.manifest, project.pdf_dir, write_hashes=True)

    assert result.filled == ["fakeco-ar-fy2024"]
    assert result.rows[0].sha256 == empty["sha256"]
    # The wrong hash stays, and is still an error. So are the two bad files.
    assert [error[:7] for error in result.errors] == ["line 3:", "line 4:", "line 5:"]
    assert "sha256 does not match" in result.errors[0]
    assert project.manifest.read_text(encoding="utf-8") == expected
    assert project.files() == ["manifest.csv"]


def test_write_hashes_does_not_touch_a_complete_manifest(project: Project) -> None:
    # Other line endings than --write-hashes would write.
    text = project.write(project.row()).replace("\n", "\r\n").encode()
    project.manifest.write_bytes(text)

    result = check(project.manifest, project.pdf_dir, write_hashes=True)

    assert result.errors == result.filled == []
    assert project.manifest.read_bytes() == text


def test_byte_order_mark_and_blank_lines_are_accepted(project: Project) -> None:
    text = project.write(project.row())
    project.manifest.write_text("\ufeff" + text + "\n\n", encoding="utf-8")

    result = check(project.manifest, project.pdf_dir)

    assert result.errors == []
    assert len(result.rows) == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "line 1: the header must be doc_key,symbol,"),
        (HEADER.replace("sector,", "") + "\n", "line 1: the header must be doc_key,symbol,"),
        # An unquoted comma in a name shifts every later field.
        (HEADER + "\nfake-a,FAKECO,Fake Widgets, Ltd,W,annual_report,2024,,,,,,,\n", "line 2: exp"),
    ],
)
def test_wrong_header_or_field_count(project: Project, text: str, message: str) -> None:
    project.manifest.write_text(text, encoding="utf-8")

    assert only_error(check(project.manifest, project.pdf_dir)).startswith(message)


@pytest.mark.parametrize("content", [b"\xff\xfe\x00", HEADER.encode() + b'\nfake-a,"FAKECO\n'])
def test_file_that_is_not_utf8_csv(project: Project, content: bytes) -> None:
    project.manifest.write_bytes(content)

    with pytest.raises(ManifestError, match="is not a valid UTF-8 CSV file"):
        check(project.manifest, project.pdf_dir)


@pytest.fixture
def in_project(project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.chdir(tmp_path)
    return project


def test_cli_success(in_project: Project, capsys: pytest.CaptureFixture[str]) -> None:
    in_project.write(in_project.row(sha256=""))

    assert main(["manifest", "check", "--write-hashes"]) == 0
    assert main(["manifest", "check"]) == 0

    out, err = capsys.readouterr()
    ok = "data/manifest.csv: OK, documents: 1, companies: 1\n"
    assert out == "filled sha256 of fakeco-ar-fy2024\n" + ok + ok
    assert err == ""


def test_cli_reports_errors(in_project: Project, capsys: pytest.CaptureFixture[str]) -> None:
    in_project.write(in_project.row(symbol="fakeco"))

    assert main(["manifest", "check"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("error: line 2: symbol: must be uppercase")
    assert err.endswith("data/manifest.csv: errors: 1\n")


def test_edit_made_during_hashing_is_kept(
    in_project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first, added = in_project.row(sha256=""), in_project.row("fakeco-ar-fy2023")
    edited = in_project.write(first, added)
    in_project.write(first)
    hash_pdf = manifest._hash_pdf

    def edit_then_hash(path: Path) -> str:
        in_project.manifest.write_text(edited, encoding="utf-8")
        return hash_pdf(path)

    monkeypatch.setattr(manifest, "_hash_pdf", edit_then_hash)

    assert main(["manifest", "check", "--write-hashes"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "error: data/manifest.csv was changed while its PDFs were being hashed."
        " Nothing was written; run the command again\n"
    )
    assert in_project.manifest.read_text(encoding="utf-8") == edited
    assert in_project.files() == ["manifest.csv"]


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_failure_while_writing_leaves_the_manifest_unchanged(
    in_project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step: str,
) -> None:
    before = in_project.write(in_project.row(sha256=""))

    def disk_full(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, step, disk_full)

    assert main(["manifest", "check", "--write-hashes"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert "No space left on device" in err
    assert in_project.manifest.read_text(encoding="utf-8") == before
    assert in_project.files() == ["manifest.csv"]


def test_cli_says_that_ocr_is_not_supported(
    in_project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    in_project.write(in_project.row(), in_project.row("fakeco-ar-fy2023", ocr_enabled="true"))

    assert main(["manifest", "check"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "error: line 3: ocr_enabled: OCR is not supported yet, so this must be false, got 'true'\n"
        "data/manifest.csv: errors: 1\n"
    )


def test_cli_without_a_manifest(in_project: Project, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["manifest", "check"]) == 1

    assert "No such file or directory: 'data/manifest.csv'" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["manifest"], ["manifest", "download"]])
def test_cli_wrong_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(argv)

    assert excinfo.value.code == 2
    assert "usage: filinglens" in capsys.readouterr().err
