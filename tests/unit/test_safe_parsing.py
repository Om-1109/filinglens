"""Limits, cache and resume, with a real child process and a fake parser: no docling."""

import hashlib
import logging
import multiprocessing
import os
import signal
import time
from collections.abc import Callable, Collection
from functools import partial
from pathlib import Path

import pytest
from pdfutil import ENCRYPTED, OVERFLOW, write_pdf

from filinglens.config import ParseOptions, Settings
from filinglens.errors import (
    OverLimitError,
    ParseCrashedError,
    ParseMemoryError,
    ParseTimeoutError,
    PdfChangedError,
    PermanentError,
    ProgramChangedError,
    TemporaryError,
    TooManyFailedPagesError,
    UnreadablePdfError,
)
from filinglens.pdftext import read_pages
from filinglens.safe_parsing import parse_document
from filinglens.types import ParsedDocument, ParsedPage

OPTIONS = ParseOptions(window_pages=2)

# What the fake parser does before it returns a window: may return the pages that failed.
type Act = Callable[[Path, int], Collection[int]]


def work(pdf: Path, first: int) -> Collection[int]:
    return ()


def first_time(pdf: Path) -> bool:
    marker = pdf.with_suffix(".once")
    if marker.exists():
        return False
    marker.touch()
    return True


def killed_once_on_page_3(pdf: Path, first: int) -> Collection[int]:
    if first == 3 and first_time(pdf):
        os.kill(os.getpid(), signal.SIGKILL)
    return ()


def crash_once_on_page_3(pdf: Path, first: int) -> Collection[int]:
    if first == 3 and first_time(pdf):
        raise RuntimeError("Secret mangoes " + "x" * 5000)
    return ()


def log_much(pdf: Path, first: int) -> Collection[int]:
    logging.getLogger("docling.fake").error("Secret mangoes")
    logging.getLogger("filinglens.fake").warning("a line of our own")
    return ()


def hang_once(pdf: Path, first: int) -> Collection[int]:
    if first_time(pdf):
        pdf.with_suffix(".pid").write_text(str(os.getpid()))
        time.sleep(120)
    return ()


def use_much_memory_once(pdf: Path, first: int) -> Collection[int]:
    if first_time(pdf):
        pdf.with_suffix(".pid").write_text(str(os.getpid()))
        memory = b"x" * 600 * 1024**2
        time.sleep(120)
        del memory
    return ()


def replace_pdf_on_page_3(pdf: Path, first: int) -> Collection[int]:
    if first == 3:
        write_pdf(pdf, *["Another filing"] * 5)
    return ()


def fail_page_1_once(pdf: Path, first: int) -> Collection[int]:
    return (1,) if first == 1 and first_time(pdf) else ()


class FakeParser:
    def __init__(self, act: Act) -> None:
        self._act = act

    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument:
        record(pdf, f"{first_page}-{last_page}")
        failed = self._act(pdf, first_page)
        return ParsedDocument(
            pages=tuple(
                ParsedPage(
                    page_no=page.page_no,
                    width_pt=600.0,
                    height_pt=800.0,
                    blocks=(),
                    raw_text=page.raw_text or "",
                    words=page.words,
                    dropped_repeats=0,
                    flags=("parse_failed",) if page.page_no in failed else (),
                )
                for page in read_pages(pdf, first_page, last_page)
            )
        )


def record(pdf: Path, event: str) -> None:
    with pdf.with_suffix(".log").open("a") as log:
        log.write(event + "\n")


def no_download() -> None:
    pass


def slow_download() -> None:
    time.sleep(4)


def load_fake(act: Act, pdf: Path, options: ParseOptions) -> FakeParser:
    record(pdf, "load")
    return FakeParser(act)


def parse(
    pdf: Path,
    act: Act = work,
    *,
    sha256: str = "",
    download: Callable[[], None] = no_download,
    **limits: float,
) -> ParsedDocument:
    return parse_document(
        pdf,
        sha256 or hashlib.sha256(pdf.read_bytes()).hexdigest(),
        OPTIONS,
        Settings.model_validate(limits),
        cache_dir=pdf.parent / "cache",
        download=download,
        load_parser=partial(load_fake, act, pdf),
    )


def events(pdf: Path) -> list[str]:
    """What the fake parser did since the last call."""
    log = pdf.with_suffix(".log")
    lines = log.read_text().splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    return lines


def windows(pdf: Path) -> list[Path]:
    return sorted(pdf.parent.glob("cache/*/*/*.json"))


def child_is_gone(pdf: Path) -> bool:
    """Wait up to 10 seconds for the process that wrote its number in hang_once."""
    status = Path("/proc") / pdf.with_suffix(".pid").read_text() / "status"
    for _ in range(100):
        # A zombie has ended: it holds no memory and only waits to be collected.
        if not status.exists() or "State:\tZ" in status.read_text():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    return write_pdf(tmp_path / "fakeco.pdf", *[f"Page {n}" for n in range(1, 6)])


def test_all_pages_come_back_and_a_second_run_uses_only_the_cache(pdf: Path) -> None:
    first = parse(pdf)
    assert events(pdf) == ["load", "1-2", "3-4", "5-5"]

    second = parse(pdf)

    assert events(pdf) == []  # not even the models are loaded
    assert second == first
    assert [(p.page_no, p.raw_text) for p in first.pages] == [(n, f"Page {n}") for n in range(1, 6)]


def test_other_options_do_not_use_the_same_cache(pdf: Path) -> None:
    parse(pdf)
    events(pdf)

    parse_document(
        pdf,
        hashlib.sha256(pdf.read_bytes()).hexdigest(),
        ParseOptions(window_pages=2, table_mode="fast"),
        Settings.model_validate({}),
        cache_dir=pdf.parent / "cache",
        download=no_download,
        load_parser=partial(load_fake, work, pdf),
    )

    assert events(pdf) == ["load", "1-2", "3-4", "5-5"]


def test_a_killed_parse_goes_on_at_the_first_missing_window(pdf: Path) -> None:
    with pytest.raises(ParseCrashedError, match=r"^fakeco\.pdf: .* exit code -9$"):
        parse(pdf, killed_once_on_page_3)
    assert events(pdf) == ["load", "1-2", "3-4"]

    document = parse(pdf, killed_once_on_page_3)

    assert events(pdf) == ["load", "3-4", "5-5"]  # 1-2 is not parsed again
    assert [page.page_no for page in document.pages] == [1, 2, 3, 4, 5]


def test_a_crash_on_a_readable_file_can_be_retried(pdf: Path) -> None:
    # Only the kind and the place: a message of docling can quote the filing.
    place = r"RuntimeError in test_safe_parsing\.py, line \d+"
    with pytest.raises(TemporaryError, match=rf"^fakeco\.pdf: {place}$"):
        parse(pdf, crash_once_on_page_3)
    events(pdf)

    assert len(parse(pdf, crash_once_on_page_3).pages) == 5
    assert events(pdf) == ["load", "3-4", "5-5"]


def test_only_our_own_lines_of_the_child_are_logged(
    pdf: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    parse(pdf, log_much)

    error = capfd.readouterr().err
    assert error.count("WARNING a line of our own") == 3
    assert "Secret" not in error


def test_nothing_is_parsed_if_the_program_was_changed_meanwhile(
    pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The child reads the code from the disk again, so it does not see this change.
    monkeypatch.setattr("filinglens.config.PARSE_CODE_VERSION", 99)

    with pytest.raises(ProgramChangedError, match="start it again"):
        parse(pdf)

    assert events(pdf) == []
    assert not windows(pdf)


def test_a_hanging_parse_is_stopped(pdf: Path) -> None:
    start = time.monotonic()

    with pytest.raises(ParseTimeoutError, match="no progress for 4 s"):
        parse(pdf, hang_once, parse_window_timeout_s=4)

    assert time.monotonic() - start < 30
    assert child_is_gone(pdf)
    assert len(parse(pdf, hang_once).pages) == 5


def test_the_time_limit_does_not_include_the_model_download(pdf: Path) -> None:
    with pytest.raises(ParseTimeoutError, match="no progress for 3 s"):
        parse(pdf, hang_once, download=slow_download, parse_window_timeout_s=3)

    # The download took longer than the limit, but it was the parse after it that was stopped.
    assert events(pdf) == ["load", "1-2"]


def test_a_word_with_an_invalid_position_does_not_block_the_document(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", OVERFLOW)

    document = parse(pdf)

    assert [word.text for word in document.pages[0].words if word.bbox is None] == ["12,345"]
    events(pdf)
    assert parse(pdf) == document
    assert events(pdf) == []  # the saved window can be read


def test_a_parse_over_the_memory_limit_is_stopped(pdf: Path) -> None:
    with pytest.raises(ParseMemoryError, match=r"parsing used \d+ MB, the limit is 400 MB"):
        parse(pdf, use_much_memory_once, parse_memory_limit_mb=400)

    assert child_is_gone(pdf)
    # The limit is above what the child needs without the overrun.
    assert len(parse(pdf, use_much_memory_once, parse_memory_limit_mb=400).pages) == 5


def test_kill_9_on_the_parent_also_ends_the_child(pdf: Path) -> None:
    parent = multiprocessing.get_context("spawn").Process(target=parse, args=(pdf, hang_once))
    parent.start()
    pid_file = pdf.with_suffix(".pid")
    for _ in range(300):
        if pid_file.exists() and pid_file.read_text():
            break
        time.sleep(0.1)
    child = Path("/proc") / pid_file.read_text()
    assert child.exists()

    parent.kill()
    parent.join()

    assert parent.exitcode == -signal.SIGKILL
    assert child_is_gone(pdf)


@pytest.mark.parametrize(
    "damage",
    [
        lambda content: content[: len(content) // 2],
        lambda content: content.replace(b"Page 3", b"Page 8"),  # still valid JSON
        lambda content: b"",
    ],
    ids=["cut off", "changed", "empty"],
)
def test_a_damaged_cache_file_is_parsed_again(pdf: Path, damage: Callable[[bytes], bytes]) -> None:
    good = parse(pdf)
    events(pdf)
    second = windows(pdf)[1]
    content = second.read_bytes()
    second.write_bytes(damage(content))
    assert second.read_bytes() != content

    assert parse(pdf) == good
    assert events(pdf) == ["load", "3-4"]
    assert second.read_bytes() == content


def test_a_cache_file_with_other_pages_is_not_used(pdf: Path) -> None:
    good = parse(pdf)
    events(pdf)
    first, second, _ = windows(pdf)
    second.write_bytes(first.read_bytes())  # undamaged, but it holds pages 1-2

    assert parse(pdf) == good
    assert events(pdf) == ["load", "3-4"]


def test_a_half_written_file_is_never_taken_for_a_window(pdf: Path) -> None:
    good = parse(pdf)
    events(pdf)
    second = windows(pdf)[1]
    # What a kill in the middle of writing leaves: no rename, so only the temporary file.
    second.with_suffix(".tmp").write_bytes(second.read_bytes()[:50])
    second.unlink()

    assert parse(pdf) == good
    assert events(pdf) == ["load", "3-4"]
    assert not list(pdf.parent.glob("cache/*/*/*.tmp"))


def test_a_pdf_changed_after_the_manifest_check_is_rejected(pdf: Path) -> None:
    checked = hashlib.sha256(pdf.read_bytes()).hexdigest()
    write_pdf(pdf, "Another filing")

    with pytest.raises(PdfChangedError, match="not the one in the manifest") as error:
        parse(pdf, sha256=checked)

    assert isinstance(error.value, PermanentError)
    assert events(pdf) == []


def test_a_pdf_changed_during_the_parse_is_rejected(pdf: Path) -> None:
    with pytest.raises(PdfChangedError, match="not the one in the manifest"):
        parse(pdf, replace_pdf_on_page_3)

    # The window that was read from the other file is not saved under the old hash.
    assert [path.name for path in windows(pdf)] == ["00001-00002.json"]


def test_a_missing_pdf_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PdfChangedError, match="the file is missing"):
        parse(tmp_path / "fakeco.pdf", sha256="0" * 64)


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("not a PDF", "not a PDF"),
        ("cut off", "not a readable PDF: .*format"),
        ("encrypted", "not a readable PDF: .*password"),
        ("no pages", "has no pages|not a readable PDF"),
    ],
)
def test_an_unreadable_file_fails_at_once(tmp_path: Path, kind: str, reason: str) -> None:
    pdf = tmp_path / "fakeco.pdf"
    match kind:
        case "not a PDF":
            pdf.write_bytes(b"<html>Please log in</html>")
        case "cut off":
            pdf.write_bytes(b"%PDF-1.4\n1 0 obj <</Ty")
        case "encrypted":
            write_pdf(pdf, "Fake text", trailer=ENCRYPTED)
        case _:
            write_pdf(pdf)

    with pytest.raises(UnreadablePdfError, match=rf"^fakeco\.pdf: ({reason})") as error:
        parse(pdf)

    assert isinstance(error.value, PermanentError)
    assert events(pdf) == []  # the models are not even loaded


def test_a_pdf_over_the_limits_is_rejected(pdf: Path) -> None:
    with pytest.raises(OverLimitError, match="5 pages, the limit is 4"):
        parse(pdf, max_pdf_pages=4)

    pdf.write_bytes(pdf.read_bytes() + b"\n%" + b"x" * 1024**2)
    with pytest.raises(OverLimitError, match="1 MB, the limit is 1 MB"):
        parse(pdf, max_pdf_mb=1)

    assert events(pdf) == []


def test_more_than_5_percent_failed_pages_fails_the_document(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", *["Fake text"] * 19)  # 1 of 19 is 5.3%

    with pytest.raises(TooManyFailedPagesError, match=r"1 of 19 pages failed, first \[1\]"):
        parse(pdf, fail_page_1_once)
    events(pdf)

    # A retry parses the window with the failed page again, and only that one.
    assert parse(pdf, fail_page_1_once).failed_pages == ()
    assert events(pdf) == ["load", "1-2"]


def test_5_percent_failed_pages_is_accepted_and_each_has_a_row(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "fakeco.pdf", *["Fake text"] * 20)

    document = parse(pdf, fail_page_1_once)

    assert document.failed_pages == (1,)
    assert [page.page_no for page in document.pages] == list(range(1, 21))
