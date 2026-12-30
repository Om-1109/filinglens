"""The queue: who gets a job, what a failure leaves behind, and what a second run adds."""

import itertools
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Timer

import pytest
from dbutil import vector
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from test_manifest_sync import fake_row
from workerutil import FINGERPRINT, add_filings, query, rows_per_table, run, wait_until

from filinglens import worker
from filinglens.chunking import Chunk
from filinglens.errors import (
    ParseCrashedError,
    ParseTimeoutError,
    ProgramChangedError,
    UnreadablePdfError,
)
from filinglens.manifest import sync
from filinglens.pipeline import Beat, Prepared
from filinglens.quality import CheckedPage
from filinglens.types import BBox, ParsedPage
from filinglens.worker import Claim, Stop, claim, drain, enqueue

JOBS = "SELECT status, attempts, error_code FROM ingestion_jobs ORDER BY id"


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(worker, "MAX_BACKOFF_SECONDS", 0.1)


@pytest.fixture
def db(own_engine: Engine, tmp_path: Path) -> Engine:
    """Two filings, a and b, without a job."""
    pdfs = [tmp_path / f"{name}.pdf" for name in "ab"]
    for pdf in pdfs:
        pdf.write_bytes(pdf.name.encode())
    add_filings(own_engine, *pdfs)
    return own_engine


def add_jobs(engine: Engine, fingerprint: str = FINGERPRINT, *, retry_failed: bool = False) -> int:
    with Session(engine) as session, session.begin():
        return enqueue(session, fingerprint, ["a", "b"], retry_failed=retry_failed)


def prepared(content: str = "Mangoes") -> Prepared:
    page = ParsedPage(1, 600.0, 800.0, (), content, (), 0, ())
    chunk = Chunk(1, None, content, "", 0, len(content), (BBox(1, 1, 9, 9),), 3)
    return Prepared(
        pages=[CheckedPage(page, content, (), None)],
        tables=[()],
        chunks=[chunk],
        vectors=[vector()],
        metrics={"pages": 1},
    )


def work(claimed: Claim, beat: Beat) -> Prepared:
    beat()
    return prepared()


def drained(engine: Engine, do: worker.Work = work, fingerprint: str = FINGERPRINT) -> Counter[str]:
    return drain(engine, fingerprint, do, Stop())


# Adding jobs


def test_a_second_run_adds_no_row_to_any_table(db: Engine) -> None:
    assert add_jobs(db) == 2
    assert add_jobs(db) == 0  # both have a job already
    assert drained(db) == {"succeeded": 2}
    before = rows_per_table(db)
    assert before["chunks"] == before["ingestion_jobs"] == 2

    assert add_jobs(db) == 0
    assert drained(db) == {}

    assert rows_per_table(db) == before


def test_other_settings_index_every_filing_again(db: Engine) -> None:
    add_jobs(db)
    drained(db)

    assert add_jobs(db, "fake-2") == 2
    assert drained(db, fingerprint="fake-2") == {"succeeded": 2}

    assert query(db, "SELECT DISTINCT index_fingerprint FROM documents") == [("fake-2",)]
    assert rows_per_table(db)["chunks"] == 2


def test_only_the_named_filings_get_a_job(db: Engine) -> None:
    with Session(db) as session, session.begin():
        assert enqueue(session, FINGERPRINT, []) == 0
        assert enqueue(session, FINGERPRINT, ["b"]) == 1

    assert query(db, "SELECT document_id FROM ingestion_jobs") == [(2,)]


def test_a_failed_filing_is_only_tried_again_on_request_or_with_other_settings(db: Engine) -> None:
    def fail(claimed: Claim, beat: Beat) -> Prepared:
        raise UnreadablePdfError("a.pdf: damaged")

    add_jobs(db)
    drained(db, fail)

    assert add_jobs(db) == 0
    assert add_jobs(db, "fake-2") == 2
    assert drained(db, fail, "fake-2") == {"failed": 2}
    assert add_jobs(db, retry_failed=True) == 2
    assert drained(db) == {"succeeded": 2}

    # The newest result counts, also after other settings were in use for a while.
    add_jobs(db, "fake-3")
    drained(db, fingerprint="fake-3")
    assert add_jobs(db) == 2


def is_waiting(engine: Engine) -> bool:
    waiting = "SELECT FROM pg_stat_activity WHERE datname = current_database()"
    return bool(query(engine, f"{waiting} AND wait_event_type = 'Lock'"))


def test_two_runs_at_the_same_moment_add_everything_once(own_engine: Engine) -> None:
    rows = [fake_row(), fake_row("shamco-ar-fy2024", symbol="SHAMCO", company_name="Sham Motors")]

    def sync_and_enqueue(session: Session) -> int:
        sync(session, rows)
        return enqueue(session, FINGERPRINT, [row.doc_key for row in rows])

    def second_run() -> int:
        with Session(own_engine) as session, session.begin():
            return sync_and_enqueue(session)

    with ThreadPoolExecutor(1) as pool, Session(own_engine) as first:
        assert sync_and_enqueue(first) == 2
        second = pool.submit(second_run)
        wait_until(lambda: is_waiting(own_engine))
        first.commit()

        assert second.result(30) == 0

    counts = rows_per_table(own_engine)
    assert counts["companies"] == counts["documents"] == counts["ingestion_jobs"] == 2


# Claiming


def test_a_claim_starts_a_lease_of_five_minutes(db: Engine) -> None:
    add_jobs(db)

    claimed = claim(db, FINGERPRINT)

    assert claimed
    assert (claimed.doc_key, claimed.attempt) == ("a", 1)
    ((status, attempts, is_mine, is_right),) = query(
        db,
        f"SELECT status, attempts, lease_token = '{claimed.token}',"  # noqa: S608
        " lease_expires_at - now() BETWEEN interval '4 min 50 s' AND interval '5 min'"
        f" FROM ingestion_jobs WHERE id = {claimed.job_id}",
    )
    assert (status, attempts, is_mine, is_right) == ("running", 1, True, True)


def test_a_job_gets_the_settings_of_the_worker_that_does_it(db: Engine) -> None:
    # Or a failure would be recorded for the settings of the day when the job was added.
    add_jobs(db, "old")

    claim(db, "new")

    jobs = query(db, "SELECT status, index_fingerprint FROM ingestion_jobs ORDER BY id")
    assert jobs == [("running", "new"), ("queued", "old")]


def test_jobs_are_claimed_in_the_order_they_are_due(db: Engine) -> None:
    add_jobs(db)
    run(db, "UPDATE ingestion_jobs SET run_after = now() - interval '1 h' WHERE id = 2")

    first, second, third = (claim(db, FINGERPRINT) for _ in range(3))

    assert first
    assert second
    assert (first.job_id, second.job_id, third) == (2, 1, None)


def test_a_job_that_is_not_due_yet_is_left_alone(db: Engine) -> None:
    add_jobs(db)
    run(db, "UPDATE ingestion_jobs SET run_after = now() + interval '1 min'")

    assert claim(db, FINGERPRINT) is None


def test_a_job_with_an_expired_lease_is_claimed_again(db: Engine) -> None:
    add_jobs(db)
    first = claim(db, FINGERPRINT)
    assert first
    run(db, "UPDATE ingestion_jobs SET lease_expires_at = now() - interval '1 s' WHERE id = 1")

    claims = [claim(db, FINGERPRINT), claim(db, FINGERPRINT)]

    assert {(c.job_id, c.attempt) for c in claims if c} == {(1, 2), (2, 1)}
    assert first.token not in {c.token for c in claims if c}


def kill_at_the_last_attempt(engine: Engine, fingerprint: str = FINGERPRINT) -> None:
    """What three kill -9 leave of the job of a."""
    add_jobs(engine, fingerprint)
    claim(engine, fingerprint)
    run(
        engine,
        "UPDATE ingestion_jobs SET attempts = 3, lease_expires_at = now() - interval '1 s'"
        " WHERE id = 1",
    )


def test_a_job_that_was_killed_at_its_last_attempt_has_failed(
    db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    kill_at_the_last_attempt(db)

    assert drained(db) == {"failed": 1, "succeeded": 1}

    assert query(db, JOBS) == [("failed", 3, "lease_expired"), ("succeeded", 1, None)]
    assert "a: failed: " in caplog.text


def test_a_job_without_attempts_left_is_not_claimed(db: Engine) -> None:
    # Its lease can end just after the worker has looked for such jobs.
    kill_at_the_last_attempt(db)

    claims = [claim(db, FINGERPRINT), claim(db, FINGERPRINT)]

    assert [c.job_id for c in claims if c] == [2]


def test_attempts_with_other_settings_do_not_count(db: Engine) -> None:
    kill_at_the_last_attempt(db, "old")

    assert drained(db) == {"succeeded": 2}

    assert query(db, JOBS) == [("succeeded", 1, None), ("succeeded", 1, None)]


def test_a_claimed_job_is_locked_until_the_end_of_the_transaction(db: Engine) -> None:
    add_jobs(db)
    claimed = claim(db, FINGERPRINT)
    assert claimed
    free = "SELECT id FROM ingestion_jobs ORDER BY id FOR UPDATE SKIP LOCKED"
    assert query(db, free) == [(1,), (2,)]

    with Session(db) as session, session.begin():
        worker._lock(session, claimed)

        assert query(db, free) == [(2,)]


# Failures


def test_a_permanent_error_fails_at_once_and_alone(db: Engine) -> None:
    def fail_a(claimed: Claim, beat: Beat) -> Prepared:
        if claimed.doc_key == "a":
            raise UnreadablePdfError("a.pdf: not a PDF")
        return prepared()

    add_jobs(db)

    assert drained(db, fail_a) == {"failed": 1, "succeeded": 1}

    assert query(db, JOBS) == [("failed", 1, "UnreadablePdfError"), ("succeeded", 1, None)]
    message = "SELECT error_message FROM ingestion_jobs WHERE id = 1"
    assert query(db, message) == [("a.pdf: not a PDF",)]


def test_the_metrics_are_stored_and_a_long_message_is_cut(db: Engine) -> None:
    def fail_a(claimed: Claim, beat: Beat) -> Prepared:
        if claimed.doc_key == "a":
            raise UnreadablePdfError("x" * 10_000)
        return prepared()

    add_jobs(db)
    drained(db, fail_a)

    assert query(db, "SELECT error_message, metrics FROM ingestion_jobs ORDER BY id") == [
        ("x" * 300, {}),
        (None, {"pages": 1}),
    ]


@pytest.mark.parametrize(
    ("error", "is_retried"),
    [
        (ParseTimeoutError("a.pdf: no progress"), True),
        (OperationalError("SELECT 1", {}, Exception("fake: no connection")), True),
        (MemoryError(), True),
        (OSError(28, "No space left on device"), True),
        (UnreadablePdfError("a.pdf: damaged"), False),
        (ValueError("a fault in the code"), False),
        (IntegrityError("INSERT", {}, Exception("fake: refused")), False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "",
)
def test_only_temporary_errors_are_retried(db: Engine, error: Exception, is_retried: bool) -> None:
    def fail_once(claimed: Claim, beat: Beat) -> Prepared:
        if claimed.doc_key == "a" and claimed.attempt == 1:
            raise error
        return prepared()

    add_jobs(db)

    expected = {"retried": 1, "succeeded": 2} if is_retried else {"failed": 1, "succeeded": 1}
    assert drained(db, fail_once) == expected


def test_a_temporary_error_is_tried_again_until_the_attempts_are_used_up(db: Engine) -> None:
    tries: Counter[str] = Counter()

    def fail(claimed: Claim, beat: Beat) -> Prepared:
        tries[claimed.doc_key] += 1
        if claimed.doc_key == "a" or tries["b"] < 3:
            raise ParseTimeoutError(f"{claimed.doc_key}.pdf: no progress")
        return prepared()

    add_jobs(db)

    assert drained(db, fail) == {"retried": 4, "failed": 1, "succeeded": 1}

    assert tries == {"a": 3, "b": 3}
    assert query(db, JOBS) == [("failed", 3, "ParseTimeoutError"), ("succeeded", 3, None)]


def test_the_wait_before_the_next_try_is_random_and_grows(
    db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(claimed: Claim, beat: Beat) -> Prepared:
        raise ParseTimeoutError("a.pdf: no progress")

    asked = []

    def longest(low: float, high: float) -> float:
        asked.append((low, high))
        return high

    monkeypatch.setattr(worker, "MAX_BACKOFF_SECONDS", 100)
    monkeypatch.setattr("random.uniform", longest)
    add_jobs(db)
    for expected in (60, 100):
        claimed = claim(db, FINGERPRINT)
        assert claimed
        worker.run(db, claimed, FINGERPRINT, fail, Stop())
        ((seconds,),) = query(
            db,
            "SELECT round(extract(epoch FROM run_after - now())) FROM ingestion_jobs"  # noqa: S608
            f" WHERE id = {claimed.job_id}",
        )
        assert expected - 2 <= int(str(seconds)) <= expected
        run(
            db,
            "UPDATE ingestion_jobs SET run_after = now() - interval '1 d'"  # noqa: S608
            f" WHERE id = {claimed.job_id}",
        )
    assert asked == [(0, 60), (0, 100)]


def docling_error(claimed: Claim, beat: Beat) -> Prepared:
    raise ParseCrashedError("a.pdf: ValueError in fonts.py, line 5")


def other_error(claimed: Claim, beat: Beat) -> Prepared:
    raise ValueError("Secret mangoes")


def refused_row(claimed: Claim, beat: Beat) -> Prepared:
    whole = prepared("Secret mangoes")
    return Prepared(
        whole.pages, whole.tables, [*whole.chunks, *whole.chunks], [vector(dim=3)] * 2, {}
    )


@pytest.mark.parametrize(
    ("fault", "code", "message"),
    [
        (docling_error, "ParseCrashedError", "a.pdf: ValueError in fonts.py, line 5"),
        (other_error, "ValueError", "in test_worker.py, line "),
        (refused_row, "DataError", "sqlstate 22000, constraint None"),
    ],
)
def test_no_text_of_a_filing_is_logged_or_stored_with_an_error(
    db: Engine,
    caplog: pytest.LogCaptureFixture,
    fault: worker.Work,
    code: str,
    message: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    add_jobs(db)

    drained(db, fault)

    ((stored_code, stored),) = query(
        db, "SELECT DISTINCT error_code, error_message FROM ingestion_jobs"
    )
    assert stored_code == code
    assert str(stored).startswith(message)
    assert code in caplog.text
    assert "Secret" not in caplog.text + str(stored)


# The lease


def test_the_lease_is_renewed_in_time(db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    lease = "SELECT lease_expires_at FROM ingestion_jobs WHERE id = 1"
    seen = []

    def slow(claimed: Claim, beat: Beat) -> Prepared:
        for _ in range(3):
            time.sleep(0.02)
            beat()
            seen.append(query(db, lease)[0])
        return prepared()

    add_jobs(db)
    first = claim(db, FINGERPRINT)
    assert first
    worker.run(db, first, FINGERPRINT, slow, Stop())
    assert len(set(seen)) == 1  # not due yet
    assert worker.RENEW_SECONDS <= 60

    seen.clear()
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0)
    lease = lease.replace("id = 1", "id = 2")
    second = claim(db, FINGERPRINT)
    assert second
    worker.run(db, second, FINGERPRINT, slow, Stop())
    assert seen == sorted(set(seen))
    assert len(seen) == 3


def test_a_worker_goes_on_if_the_database_is_away_for_a_moment(
    db: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0)
    real_lock = worker._lock

    def fail(*args: object) -> None:
        monkeypatch.setattr(worker, "_lock", real_lock)
        raise OperationalError("SELECT 1", {}, Exception("fake: no connection"))

    def work_without_database(claimed: Claim, beat: Beat) -> Prepared:
        monkeypatch.setattr(worker, "_lock", fail)
        beat()
        return prepared()

    add_jobs(db)

    assert drained(db, work_without_database) == {"succeeded": 2}
    assert "could not renew the lease" in caplog.text


@pytest.mark.parametrize("renew_seconds", [0, 30])
def test_a_worker_that_lost_its_job_writes_nothing(
    db: Engine, monkeypatch: pytest.MonkeyPatch, renew_seconds: float
) -> None:
    monkeypatch.setattr(worker, "RENEW_SECONDS", renew_seconds)
    run(db, "DELETE FROM documents WHERE doc_key = 'b'")

    def overtaken(claimed: Claim, beat: Beat) -> Prepared:
        # Meanwhile the lease ends, and another worker finishes the job.
        run(db, "UPDATE ingestion_jobs SET lease_expires_at = now() - interval '1 s'")
        other = claim(db, FINGERPRINT)
        assert other
        monkeypatch.setattr(worker, "RENEW_SECONDS", 30)
        done = worker.run(db, other, FINGERPRINT, lambda *_: prepared("Pears"), Stop())
        assert done == "succeeded"
        beat()
        return prepared("Mangoes")

    add_jobs(db)

    assert drained(db, overtaken) == {"lost": 1}

    assert query(db, "SELECT content FROM chunks") == [("Pears",)]
    assert query(db, JOBS) == [("succeeded", 2, None)]


@pytest.mark.parametrize("ends_with", ["a renewal", "the final write", "an error"])
def test_a_worker_leaves_a_job_alone_that_another_one_is_doing(
    db: Engine, monkeypatch: pytest.MonkeyPatch, ends_with: str
) -> None:
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0 if ends_with == "a renewal" else 30)
    add_jobs(db)
    first = claim(db, FINGERPRINT)
    assert first
    run(db, f"UPDATE ingestion_jobs SET lease_expires_at = now() WHERE id = {first.job_id}")  # noqa: S608
    run(db, f"UPDATE ingestion_jobs SET run_after = now() + '1 h' WHERE id <> {first.job_id}")  # noqa: S608
    other = claim(db, FINGERPRINT)
    assert other
    job = "SELECT status, attempts, lease_token, lease_expires_at, error_code"
    job = f"{job} FROM ingestion_jobs WHERE id = {first.job_id}"
    before = query(db, job)
    assert before[0][:3] == ("running", 2, other.token)

    def late(claimed: Claim, beat: Beat) -> Prepared:
        beat()
        if ends_with == "an error":
            raise UnreadablePdfError("a.pdf: damaged")
        return prepared()

    assert worker.run(db, first, FINGERPRINT, late, Stop()) == "lost"

    assert query(db, "SELECT count(*) FROM document_pages") == [(0,)]
    assert query(db, job) == before


def test_a_filing_that_was_stored_in_the_meantime_is_not_read_again(db: Engine) -> None:
    add_jobs(db)
    run(
        db,
        f"UPDATE documents SET index_fingerprint = '{FINGERPRINT}', page_count = 1,"  # noqa: S608
        " indexed_at = now()",
    )

    def never(claimed: Claim, beat: Beat) -> Prepared:
        raise AssertionError

    assert drained(db, never) == {"succeeded": 2}


# Stopping


@pytest.mark.parametrize("breaks", [False, True], ids=["at the next beat", "with an error"])
def test_a_stopped_job_is_queued_again_and_keeps_its_attempts(db: Engine, breaks: bool) -> None:
    stop = Stop()

    def interrupted(claimed: Claim, beat: Beat) -> Prepared:
        stop.set()
        if breaks:
            raise ParseCrashedError("a.pdf: the parse process ended")
        beat()
        raise AssertionError("it went on")

    add_jobs(db)

    assert drain(db, FINGERPRINT, interrupted, stop) == {"stopped": 1}

    assert query(db, JOBS) == [("queued", 0, None), ("queued", 0, None)]
    assert rows_per_table(db)["document_pages"] == 0
    assert drained(db) == {"succeeded": 2}


def test_a_changed_program_ends_the_worker_and_gives_the_job_back(db: Engine) -> None:
    def changed(claimed: Claim, beat: Beat) -> Prepared:
        raise ProgramChangedError("fake")

    add_jobs(db)

    with pytest.raises(ProgramChangedError):
        drained(db, changed)

    assert query(db, JOBS) == [("queued", 0, None), ("queued", 0, None)]


# An outage


def go_away(engine: Engine, seconds: float) -> None:
    """Postgres ends every connection and refuses new ones for a while, as when it restarts."""
    name = engine.url.database
    server = create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    run(server, f"ALTER DATABASE {name} ALLOW_CONNECTIONS false")
    run(
        server,
        f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{name}'",  # noqa: S608
    )
    Timer(seconds, run, [server, f"ALTER DATABASE {name} ALLOW_CONNECTIONS true"]).start()


@pytest.mark.parametrize("breaks", [False, True], ids=["after the work", "after an error"])
def test_the_database_is_away_at_the_end_of_a_job(db: Engine, breaks: bool) -> None:
    def work_then_outage(claimed: Claim, beat: Beat) -> Prepared:
        if (claimed.doc_key, claimed.attempt) == ("a", 1):
            go_away(db, 0.5)
            if breaks:
                raise ParseTimeoutError("a.pdf: no progress")
        return prepared()

    add_jobs(db)

    assert drained(db, work_then_outage) == {"retried": 1, "succeeded": 2}

    assert query(db, JOBS) == [("succeeded", 2, None), ("succeeded", 1, None)]


def test_the_database_is_away_while_it_waits(db: Engine, caplog: pytest.LogCaptureFixture) -> None:
    add_jobs(db)
    run(db, "UPDATE ingestion_jobs SET run_after = now() + interval '1 s' WHERE id = 2")

    def then_outage(claimed: Claim, beat: Beat) -> Prepared:
        if claimed.doc_key == "a":
            Timer(0.3, go_away, [db, 0.5]).start()
        return prepared()

    assert drained(db, then_outage) == {"succeeded": 2}
    assert caplog.text.count("the database is away") == 1


@pytest.mark.parametrize("name", ["fail_lost_jobs", "claim", "active_jobs"])
def test_every_question_to_the_database_is_asked_again(
    db: Engine, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    real, calls = getattr(worker, name), itertools.count()

    def fail_first(*args: object) -> object:
        if next(calls) == 0:
            raise OperationalError("SELECT 1", {}, Exception("fake: no connection"))
        return real(*args)

    monkeypatch.setattr(worker, name, fail_first)
    add_jobs(db)

    assert drained(db) == {"succeeded": 2}


def test_it_does_not_wait_for_ever_for_the_database(
    db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "MAX_OUTAGE_SECONDS", 0.2)
    add_jobs(db)
    go_away(db, 2)

    with pytest.raises(OperationalError):
        drained(db)

    wait_until(lambda: can_connect(db))


def test_a_stop_ends_the_wait_for_the_database(db: Engine) -> None:
    add_jobs(db)
    stop = Stop()
    go_away(db, 3)
    Timer(0.3, stop.set).start()
    start = time.monotonic()

    with pytest.raises(OperationalError):
        drain(db, FINGERPRINT, work, stop)

    assert time.monotonic() - start < 2
    wait_until(lambda: can_connect(db))


def can_connect(engine: Engine) -> bool:
    try:
        return bool(query(engine, "SELECT 1"))
    except OperationalError:
        return False


# Waiting


def test_it_waits_for_a_job_that_another_worker_has(db: Engine) -> None:
    add_jobs(db)
    assert claim(db, FINGERPRINT)
    # The other worker was killed.
    run(db, "UPDATE ingestion_jobs SET lease_expires_at = now() + interval '0.5 s' WHERE id = 1")

    assert drained(db) == {"succeeded": 2}

    assert query(db, JOBS) == [("succeeded", 2, None), ("succeeded", 1, None)]


def test_it_waits_for_a_job_that_is_due_later(db: Engine) -> None:
    add_jobs(db)
    run(db, "UPDATE ingestion_jobs SET run_after = now() + interval '0.5 s' WHERE id = 2")

    assert drained(db) == {"succeeded": 2}


def test_a_stop_ends_the_wait(db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "POLL_SECONDS", 60)
    add_jobs(db)
    run(db, "UPDATE ingestion_jobs SET run_after = now() + interval '1 d' WHERE id = 2")
    stop = Stop()

    def then_stop(claimed: Claim, beat: Beat) -> Prepared:
        Timer(0.5, stop.set).start()
        return prepared()

    start = time.monotonic()
    assert drain(db, FINGERPRINT, then_stop, stop) == {"succeeded": 1}
    assert time.monotonic() - start < 30


def test_two_workers_that_claim_at_once_get_different_jobs(db: Engine) -> None:
    add_jobs(db)
    with db.connect() as other, other.begin():
        # Another worker is in the middle of claiming the first job.
        other.execute(text("SELECT FROM ingestion_jobs WHERE id = 1 FOR UPDATE"))

        claimed = claim(db, FINGERPRINT)
        nothing = claim(db, FINGERPRINT)

    assert claimed
    assert (claimed.job_id, nothing) == (2, None)
