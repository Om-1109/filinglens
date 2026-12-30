"""Real worker processes on a real Postgres: killed, frozen, interrupted and racing each other."""

import os
import signal
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from pdfutil import write_pdf
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session
from workerutil import (
    FINGERPRINT,
    add_filings,
    lines,
    mark,
    query,
    rows_per_table,
    run,
    start_worker,
    wait_until,
)

from filinglens.db.models import Document
from filinglens.worker import enqueue

JOBS = "SELECT status, attempts, error_code FROM ingestion_jobs ORDER BY id"
CONTENT = "SELECT page_no, content FROM chunks ORDER BY chunk_index"
TEXT = [(number, f"Mangoes {number} of a") for number in range(1, 6)]


def write_filings(folder: Path, *names: str) -> list[Path]:
    """Each with another text: files with the same content share their parsed pages."""
    return [
        write_pdf(folder / f"{name}.pdf", *[f"Mangoes {no} of {name}" for no in range(1, 6)])
        for name in names
    ]


def add_jobs(engine: Engine, fingerprint: str = FINGERPRINT) -> None:
    with Session(engine) as session, session.begin():
        enqueue(session, fingerprint, session.scalars(select(Document.doc_key)).all())


def is_gone(pid: str) -> bool:
    status = Path("/proc") / pid / "status"
    try:
        return "State:\tZ" in status.read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True


def end_leases(engine: Engine) -> None:
    """As if five minutes had passed."""
    run(
        engine,
        "UPDATE ingestion_jobs SET lease_expires_at = now() - interval '1 s'"
        " WHERE status = 'running'",
    )


@pytest.fixture
def db(own_engine: Engine) -> Engine:
    return own_engine


@pytest.fixture
def pdf(db: Engine, tmp_path: Path) -> Path:
    """One filing with an older version in the database, and a job for a new one."""
    (path,) = write_filings(tmp_path, "a")
    add_filings(db, path)
    run(
        db,
        "INSERT INTO document_pages (document_id, page_no, text, raw_text, width_pt, height_pt)"
        " VALUES (1, 1, 'Old mangoes', '', 600, 800)",
    )
    run(
        db,
        "INSERT INTO chunks (document_id, page_no, chunk_index, kind, content, char_start,"
        " char_end, bboxes, token_count, embedding) SELECT 1, 1, 0, 'text', 'Old mangoes', 0, 11,"
        " '[]', 5, array_fill(0.1, ARRAY[384])::vector",
    )
    run(
        db,
        "UPDATE documents SET page_count = 1, index_fingerprint = 'old', indexed_at = now()",
    )
    add_jobs(db)
    return path


@contextmanager
def no_chunk_is_written(engine: Engine) -> Iterator[None]:
    """Until the end of the block, the first INSERT INTO chunks waits.

    A lock on the whole table would stop the worker earlier, when it deletes the old chunks.
    """
    run(
        engine,
        "CREATE FUNCTION wait() RETURNS trigger LANGUAGE plpgsql AS"
        " 'BEGIN PERFORM pg_advisory_xact_lock(1); RETURN NEW; END'",
    )
    run(
        engine,
        "CREATE TRIGGER wait BEFORE INSERT ON chunks FOR EACH ROW EXECUTE FUNCTION wait()",
    )
    with engine.connect() as other, other.begin():
        other.execute(text("SELECT pg_advisory_xact_lock(1)"))
        yield


def is_blocked(engine: Engine) -> bool:
    return bool(
        query(
            engine,
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database()"
            " AND wait_event_type = 'Lock' AND query LIKE 'INSERT INTO chunks%'",
        )
    )


def recover(engine: Engine, folder: Path) -> None:
    """A second worker finishes the job, once the lease of the first one has ended."""
    assert query(engine, CONTENT) == [(1, "Old mangoes")]
    assert query(engine, JOBS) == [("running", 1, None)]
    end_leases(engine)

    second = start_worker(engine, folder)
    second.join(60)

    assert second.exitcode == 0
    assert query(engine, JOBS) == [("succeeded", 2, None)]
    assert query(engine, CONTENT) == TEXT
    assert rows_per_table(engine)["document_pages"] == 5


def test_kill_9_while_parsing(db: Engine, pdf: Path) -> None:
    mark(pdf, "hang-parse").touch()
    first = start_worker(db, pdf.parent)
    wait_until(lambda: bool(lines(pdf, "in-parse")))
    (child,) = lines(pdf, "in-parse")
    assert int(child) != first.pid

    first.kill()
    first.join()

    wait_until(lambda: is_gone(child))  # the parser must not go on and hold its memory
    mark(pdf, "hang-parse").unlink()
    recover(db, pdf.parent)
    # Pages 1 and 2 were in the cache already.
    assert lines(pdf, "parsed") == ["1-2", "3-4", "3-4", "5-5"]


def test_kill_9_while_embedding(db: Engine, pdf: Path) -> None:
    mark(pdf, "hang-embed").touch()
    first = start_worker(db, pdf.parent)
    wait_until(lambda: bool(lines(pdf, "in-embed")))

    first.kill()
    first.join()

    mark(pdf, "hang-embed").unlink()
    recover(db, pdf.parent)
    assert lines(pdf, "parsed") == ["1-2", "3-4", "5-5"]  # not parsed again


def test_kill_9_in_the_middle_of_the_final_write(db: Engine, pdf: Path) -> None:
    with no_chunk_is_written(db):
        first = start_worker(db, pdf.parent)
        # By now it has deleted the old rows and written the new pages.
        wait_until(lambda: is_blocked(db))
        first.kill()
        first.join()

    wait_until(lambda: not is_blocked(db))
    recover(db, pdf.parent)


def test_a_worker_that_was_frozen_for_too_long_writes_nothing(db: Engine, pdf: Path) -> None:
    mark(pdf, "hang-embed").touch()
    first = start_worker(db, pdf.parent)
    wait_until(lambda: bool(lines(pdf, "in-embed")))
    assert first.pid
    os.kill(first.pid, signal.SIGSTOP)
    mark(pdf, "hang-embed").unlink()
    try:
        recover(db, pdf.parent)
        before = query(db, "SELECT ctid::text, xmin::text FROM chunks ORDER BY 1")
    finally:
        os.kill(first.pid, signal.SIGCONT)
    first.join(60)

    assert first.exitcode == 0
    assert query(db, "SELECT ctid::text, xmin::text FROM chunks ORDER BY 1") == before
    assert query(db, JOBS) == [("succeeded", 2, None)]


def ctrl_c(pid: int) -> None:
    os.killpg(pid, signal.SIGINT)  # as a terminal does: to the parser as well


def terminate(pid: int) -> None:
    os.kill(pid, signal.SIGTERM)


def terminate_twice(pid: int) -> None:
    """As `timeout 60 uv run filinglens ingest` does: both programs pass the signal on."""
    os.kill(pid, signal.SIGTERM)
    time.sleep(0.01)
    os.kill(pid, signal.SIGTERM)


@pytest.mark.parametrize("stage", ["parse", "embed"])
@pytest.mark.parametrize("send", [ctrl_c, terminate, terminate_twice])
def test_a_stop_signal_gives_the_job_back(
    db: Engine,
    pdf: Path,
    stage: str,
    send: Callable[[int], None],
    capfd: pytest.CaptureFixture[str],
) -> None:
    mark(pdf, f"hang-{stage}").touch()
    process = start_worker(db, pdf.parent)
    wait_until(lambda: bool(lines(pdf, f"in-{stage}")))
    assert process.pid

    with db.connect() as connection:
        # It cannot give the job back and end before the last signal has arrived.
        connection.execute(text("SELECT FROM ingestion_jobs FOR UPDATE"))
        send(process.pid)
    process.join(20)

    assert process.exitcode == 0
    assert is_gone(lines(pdf, f"in-{stage}")[0])
    assert query(db, JOBS) == [("queued", 0, None)]
    assert query(db, CONTENT) == [(1, "Old mangoes")]
    assert "Traceback" not in capfd.readouterr().err  # of the worker or of the parser


def test_a_second_ctrl_c_ends_it_at_once(db: Engine, pdf: Path) -> None:
    with no_chunk_is_written(db):
        process = start_worker(db, pdf.parent)
        wait_until(lambda: is_blocked(db))
        assert process.pid
        os.kill(process.pid, signal.SIGINT)
        process.join(1)
        assert process.is_alive()  # it wants to finish the write
        os.kill(process.pid, signal.SIGINT)
        process.join(20)
        assert process.exitcode not in (None, 0)

    assert query(db, CONTENT) == [(1, "Old mangoes")]


def test_a_second_ctrl_c_ends_a_worker_that_hangs(
    db: Engine, pdf: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    mark(pdf, "deaf-embed").touch()
    process = start_worker(db, pdf.parent)
    wait_until(lambda: bool(lines(pdf, "in-embed")))
    assert process.pid

    for _ in range(2):
        os.kill(process.pid, signal.SIGINT)
        process.join(1)

    assert process.exitcode == 1
    assert "free again after 5 minutes" in capfd.readouterr().err


def test_two_workers_never_share_a_job(db: Engine, tmp_path: Path) -> None:
    pdfs = write_filings(tmp_path, *[f"f{number}" for number in range(12)])
    add_filings(db, *pdfs)
    add_jobs(db)

    workers = [start_worker(db, tmp_path) for _ in range(2)]
    for process in workers:
        process.join(120)

    assert [process.exitcode for process in workers] == [0, 0]
    assert query(db, JOBS) == [("succeeded", 1, None)] * 12
    by_filing = [lines(pdf, "worked") for pdf in pdfs]
    assert [len(pids) for pids in by_filing] == [1] * 12
    assert {pid for (pid,) in by_filing} == {str(process.pid) for process in workers}
    assert rows_per_table(db)["document_pages"] == rows_per_table(db)["chunks"] == 60


def test_a_poison_pdf_uses_up_its_attempts_and_fails_alone(db: Engine, tmp_path: Path) -> None:
    pdfs = write_filings(tmp_path, "a", "b", "c")
    add_filings(db, *pdfs)
    mark(pdfs[1], "poison").touch()  # it kills every process that parses it
    write_pdf(pdfs[2], "Not the file of the manifest")
    add_jobs(db)

    process = start_worker(db, tmp_path)
    process.join(60)

    assert process.exitcode == 0
    assert query(db, JOBS) == [
        ("succeeded", 1, None),
        ("failed", 3, "ParseCrashedError"),
        ("failed", 1, "PdfChangedError"),
    ]
    assert query(db, "SELECT DISTINCT document_id FROM document_pages") == [(1,)]
