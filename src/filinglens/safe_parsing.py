"""Parse one PDF in a child process, window by window, with a cache and limits.

The child can be killed at any moment. Every finished window is in the cache by then, so the
next try goes on from there. This module does not import docling: only the child loads it.
"""

import ctypes
import logging
import math
import multiprocessing
import os
import signal
import time
from collections.abc import Callable
from hashlib import file_digest, sha256
from multiprocessing.connection import Connection
from multiprocessing.context import SpawnProcess
from pathlib import Path
from typing import Protocol

from pydantic import TypeAdapter, ValidationError

from filinglens.config import LOG_FORMAT, ParseOptions, Settings, parse_fingerprint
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
    place,
)
from filinglens.pdftext import page_count
from filinglens.types import ParsedDocument, ParsedPage

CACHE_DIR = Path("data/cache/parsed")
MAX_FAILED_PERCENT = 5
_SAMPLE_SECONDS = 0.2
_PR_SET_PDEATHSIG = 1  # from Linux's prctl.h
_WINDOW = TypeAdapter(ParsedDocument)

_log = logging.getLogger(__name__)


class WindowParser(Protocol):
    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument: ...


type LoadParser = Callable[[ParseOptions], WindowParser]


def download_models() -> None:
    from filinglens.parsing import local_models

    local_models()


def load_docling(options: ParseOptions) -> WindowParser:
    # Imported here, so that only the child pays for docling and torch.
    from filinglens.parsing import DoclingParser, local_models

    return DoclingParser(local_models(), options)


def parse_document(
    pdf: Path,
    expected_sha256: str,
    options: ParseOptions,
    settings: Settings,
    *,
    cache_dir: Path = CACHE_DIR,
    download: Callable[[], None] = download_models,
    load_parser: LoadParser = load_docling,
    beat: Callable[[], None] = lambda: None,
) -> ParsedDocument:
    """Return every page of the PDF. Raise a PermanentError, TemporaryError or ProgramChangedError.

    `beat` is called several times a second. An exception from it ends the child too.
    """
    folder = cache_dir / expected_sha256 / parse_fingerprint(options)
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(
        target=_child,
        args=(
            sender,
            os.getpid(),
            pdf,
            expected_sha256,
            options,
            settings,
            folder,
            download,
            load_parser,
        ),
    )
    child.start()
    sender.close()  # so that the end of the child ends the pipe
    try:
        pages = _wait(child, receiver, pdf.name, settings, beat)
    finally:
        child.kill()
        child.join()
        receiver.close()
    return _collect(pdf.name, folder, pages, options.window_pages)


def _wait(
    child: SpawnProcess,
    receiver: Connection,
    name: str,
    settings: Settings,
    beat: Callable[[], None],
) -> int:
    """Return the page count once every window is in the cache."""
    deadline = time.monotonic() + settings.parse_window_timeout_s
    while True:
        beat()
        memory = proc_mb(Path(f"/proc/{child.pid}/status"))
        used_mb = memory.get("VmRSS", 0) + memory.get("VmSwap", 0)
        if used_mb > settings.parse_memory_limit_mb:
            raise ParseMemoryError(
                f"{name}: parsing used {used_mb:.0f} MB,"
                f" the limit is {settings.parse_memory_limit_mb} MB"
            )
        if time.monotonic() > deadline:
            raise ParseTimeoutError(
                f"{name}: no progress for {settings.parse_window_timeout_s:.0f} s"
            )
        if not receiver.poll(_SAMPLE_SECONDS):
            continue
        try:
            message = receiver.recv()
        except (EOFError, OSError):
            child.join()
            raise ParseCrashedError(
                f"{name}: the parse process ended with exit code {child.exitcode}"
            ) from None
        if isinstance(message, Exception):
            raise message
        if isinstance(message, int):
            return message
        if message is None:  # a download follows, and its speed depends on the network
            deadline = math.inf
            continue
        _log.info("%s: %s, %.0f MB", name, message, used_mb)
        deadline = time.monotonic() + settings.parse_window_timeout_s


def _collect(name: str, folder: Path, page_count: int, window_pages: int) -> ParsedDocument:
    pages: list[ParsedPage] = []
    with_failures = []
    for first, last in _windows(page_count, window_pages):
        path = _window_path(folder, first, last)
        window = _read_window(path, first, last)
        if window is None:
            raise ParseCrashedError(f"{name}: the cache file {path.name} was lost or damaged")
        pages += window.pages
        if window.failed_pages:
            with_failures.append(path)
    document = ParsedDocument(pages=tuple(pages))
    failed = document.failed_pages
    if len(failed) * 100 > page_count * MAX_FAILED_PERCENT:
        for path in with_failures:
            path.unlink()  # so that a retry parses these pages again
        raise TooManyFailedPagesError(
            f"{name}: {len(failed)} of {page_count} pages failed, first {list(failed[:10])}"
        )
    return document


def _child(
    sender: Connection,
    parent_pid: int,
    pdf: Path,
    expected_sha256: str,
    options: ParseOptions,
    settings: Settings,
    folder: Path,
    download: Callable[[], None],
    load_parser: LoadParser,
) -> None:
    _die_with_parent(parent_pid)
    # Ctrl+C in a terminal reaches this process too. The parent decides what happens then.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # Only our own lines: docling logs its errors too, and they can quote the filing.
    handler = logging.StreamHandler()
    handler.addFilter(logging.Filter("filinglens"))
    logging.basicConfig(format=LOG_FORMAT, handlers=[handler])
    try:
        # This process has read the code from the disk again. Pages that other code has parsed
        # must not be saved under the fingerprint of the parent.
        if parse_fingerprint(options) != folder.name:
            raise ProgramChangedError(
                "the program or a library was changed while this command was running,"
                " so start it again"
            )
        sender.send(
            _parse_missing_windows(
                sender, pdf, expected_sha256, options, settings, folder, download, load_parser
            )
        )
    except (PermanentError, TemporaryError, ProgramChangedError) as error:
        sender.send(error)
    except Exception as error:
        # Not sent as it is: the parent would have to import docling to read its error classes.
        sender.send(ParseCrashedError(f"{pdf.name}: {type(error).__name__} {place(error)}"))


def _die_with_parent(parent_pid: int) -> None:
    """Have Linux kill this process when its parent dies, even by kill -9."""
    if ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL) != 0:
        raise OSError("prctl failed")
    if os.getppid() != parent_pid:
        raise SystemExit("the parent died before this process was ready")


def _parse_missing_windows(
    sender: Connection,
    pdf: Path,
    expected_sha256: str,
    options: ParseOptions,
    settings: Settings,
    folder: Path,
    download: Callable[[], None],
    load_parser: LoadParser,
) -> int:
    if not pdf.exists():
        raise PdfChangedError(f"{pdf.name}: the file is missing")
    size_mb = pdf.stat().st_size / 1024**2
    if size_mb > settings.max_pdf_mb:
        raise OverLimitError(f"{pdf.name}: {size_mb:.0f} MB, the limit is {settings.max_pdf_mb} MB")
    pages = page_count(pdf)
    if pages == 0:
        raise UnreadablePdfError(f"{pdf.name}: has no pages")
    if pages > settings.max_pdf_pages:
        raise OverLimitError(f"{pdf.name}: {pages} pages, the limit is {settings.max_pdf_pages}")
    _check_hash(pdf, expected_sha256)
    parser = None
    for first, last in _windows(pages, options.window_pages):
        path = _window_path(folder, first, last)
        if _read_window(path, first, last) is not None:
            continue
        start = time.monotonic()
        if parser is None:
            sender.send(None)
            download()
            sender.send("models are on disk")
            start = time.monotonic()
            parser = load_parser(options)
            sender.send(f"models loaded in {time.monotonic() - start:.1f} s")
            start = time.monotonic()
        window = parser.parse(pdf, first, last)
        # Again after every window: someone may have replaced the file in the meantime.
        _check_hash(pdf, expected_sha256)
        _write_window(path, window)
        sender.send(f"pages {first}-{last} parsed in {time.monotonic() - start:.1f} s")
    return pages


def _check_hash(pdf: Path, expected_sha256: str) -> None:
    with pdf.open("rb") as file:
        if file_digest(file, "sha256").hexdigest() != expected_sha256:
            raise PdfChangedError(f"{pdf.name}: its sha256 is not the one in the manifest")


def _windows(page_count: int, window_pages: int) -> list[tuple[int, int]]:
    return [
        (first, min(first + window_pages - 1, page_count))
        for first in range(1, page_count + 1, window_pages)
    ]


def _window_path(folder: Path, first: int, last: int) -> Path:
    return folder / f"{first:05}-{last:05}.json"


def _write_window(path: Path, window: ParsedDocument) -> None:
    """Write a checksum line, then the pages."""
    content = _WINDOW.dump_json(window)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write beside it, then rename: a killed process cannot leave half a window.
    temp = path.with_suffix(".tmp")
    with temp.open("wb") as file:
        file.write(sha256(content).hexdigest().encode() + b"\n" + content)
        file.flush()
        os.fsync(file.fileno())  # the data must be on disk before the rename is
    temp.replace(path)


def _read_window(path: Path, first: int, last: int) -> ParsedDocument | None:
    """None if the file is missing, damaged, or holds other pages."""
    try:
        checksum, _, content = path.read_bytes().partition(b"\n")
    except FileNotFoundError:
        return None
    if checksum == sha256(content).hexdigest().encode():
        try:
            window = _WINDOW.validate_json(content)
        except ValidationError:
            pass
        else:
            if [page.page_no for page in window.pages] == list(range(first, last + 1)):
                return window
    _log.warning("ignored a damaged cache file: %s", path)
    return None


def proc_mb(path: Path) -> dict[str, float]:
    """The "Name:  123 kB" lines of a /proc file, in MB. Empty once the process is gone."""
    try:
        lines = path.read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return {}
    fields = (line.split() for line in lines if line.endswith(" kB"))
    return {name.rstrip(":"): int(value) / 1024 for name, value, _ in fields}
