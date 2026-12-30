"""Real worker processes with a fake parser and a fake embedder.

Files beside a PDF steer them: while NAME.hang-parse exists, parsing NAME.pdf hangs, and so on.
Each process writes its number to a file first, so that a test knows when it is there. A process
that hangs with "deaf" ignores KeyboardInterrupt, as psycopg does while a database does not answer.
"""

import hashlib
import multiprocessing
import os
import signal
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import date
from functools import partial
from multiprocessing.context import SpawnProcess
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from filinglens import worker
from filinglens.config import ParseOptions, Settings
from filinglens.db.models import Company, Document
from filinglens.pdftext import read_pages
from filinglens.pipeline import Beat, Prepared, prepare
from filinglens.safe_parsing import parse_document
from filinglens.types import BBox, ParsedDocument, ParsedPage, TextBlock
from filinglens.worker import Claim, drain, stop_on_signals

OPTIONS = ParseOptions(window_pages=2)
FINGERPRINT = "fake-1"


def wait_until(is_true: Callable[[], bool], seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not is_true():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)


def mark(pdf: Path, name: str) -> Path:
    return pdf.with_suffix(f".{name}")


def add_line(pdf: Path, name: str, line: object) -> None:
    with mark(pdf, name).open("a") as file:
        file.write(f"{line}\n")


def lines(pdf: Path, name: str) -> list[str]:
    path = mark(pdf, name)
    return path.read_text().splitlines() if path.exists() else []


def hang(pdf: Path, stage: str, beat: Beat = lambda: None) -> None:
    """Wait as long as the test wants."""
    if mark(pdf, f"hang-{stage}").exists():
        add_line(pdf, f"in-{stage}", os.getpid())
        while mark(pdf, f"hang-{stage}").exists():
            beat()
            time.sleep(0.05)
    if mark(pdf, f"deaf-{stage}").exists():
        add_line(pdf, f"in-{stage}", os.getpid())
        while True:
            with suppress(KeyboardInterrupt):
                time.sleep(60)


class FakeParser:
    def parse(self, pdf: Path, first_page: int, last_page: int) -> ParsedDocument:
        add_line(pdf, "parsed", f"{first_page}-{last_page}")
        if mark(pdf, "poison").exists():
            os.kill(os.getpid(), signal.SIGKILL)
        if first_page > 1:
            hang(pdf, "parse")
        return ParsedDocument(
            tuple(
                ParsedPage(
                    page_no=page.page_no,
                    width_pt=600.0,
                    height_pt=800.0,
                    blocks=(TextBlock("text", page.raw_text or "", BBox(1, 1, 9, 9), False),),
                    raw_text=page.raw_text or "",
                    words=page.words,
                    dropped_repeats=0,
                    flags=(),
                )
                for page in read_pages(pdf, first_page, last_page)
            )
        )


def load_fake(options: ParseOptions) -> FakeParser:
    return FakeParser()


def no_download() -> None:
    pass


def token_spans(content: str) -> list[tuple[int, int]]:
    return [(index, index + 1) for index, char in enumerate(content) if not char.isspace()][:400]


def fake_embed(pdf: Path, texts: Sequence[str], beat: Beat) -> list[list[float]]:
    hang(pdf, "embed", beat)
    return [[1.0] + [0.0] * 383 for _ in texts]


def work(folder: Path, claimed: Claim, beat: Beat) -> Prepared:
    pdf = folder / f"{claimed.doc_key}.pdf"
    add_line(pdf, "worked", os.getpid())
    parse = partial(
        parse_document,
        pdf,
        claimed.sha256,
        OPTIONS,
        Settings.model_validate({}),
        cache_dir=folder / "cache",
        download=no_download,
        load_parser=load_fake,
        beat=beat,
    )
    return prepare(parse, OPTIONS.window_pages, token_spans, partial(fake_embed, pdf), beat)


def _worker(url: str, folder: Path) -> None:
    os.setpgrp()  # a process group of its own, as in a terminal
    worker.POLL_SECONDS = 0.1
    worker.MAX_BACKOFF_SECONDS = 0.1
    drain(create_engine(url), FINGERPRINT, partial(work, folder), stop_on_signals())


def start_worker(engine: Engine, folder: Path) -> SpawnProcess:
    process = multiprocessing.get_context("spawn").Process(
        target=_worker, args=(engine.url.render_as_string(hide_password=False), folder)
    )
    process.start()
    return process


def add_filings(engine: Engine, *pdfs: Path) -> None:
    with Session(engine) as session, session.begin():
        company = Company(symbol="FAKECO", name="Fake Widgets Ltd", sector="Widgets")
        session.add(company)
        session.flush()
        for pdf in pdfs:
            session.add(
                Document(
                    company_id=company.id,
                    doc_key=pdf.stem,
                    doc_type="annual_report",
                    fiscal_year=2026,
                    period_end=date(2026, 3, 31),
                    published_on=date(2026, 5, 20),
                    source_url="https://example.com/fake.pdf",
                    sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),
                )
            )


def query(engine: Engine, statement: str) -> list[tuple[object, ...]]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement))]


def run(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


def rows_per_table(engine: Engine) -> dict[str, int]:
    names = "companies documents document_pages extracted_tables table_values chunks ingestion_jobs"
    return {
        name: int(str(query(engine, f"SELECT count(*) FROM {name}")[0][0]))  # noqa: S608
        for name in names.split()
    }
