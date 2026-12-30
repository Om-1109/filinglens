"""The job queue: claim a job, keep its lease, index the filing and record the result.

The queue is the table ingestion_jobs. A worker owns a job only while the job holds the token that
this worker set. A worker that slept for too long finds another token there and writes nothing.
Every transaction here is short: none is open while a filing is parsed or embedded.
"""

import logging
import os
import random
import signal
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Engine, and_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from filinglens.db.models import ACTIVE_JOB, Document, IngestionJob
from filinglens.errors import PermanentError, ProgramChangedError, TemporaryError, place
from filinglens.pipeline import Beat, Prepared, index_document

LEASE = timedelta(minutes=5)
RENEW_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 900.0
POLL_SECONDS = 5.0
MAX_OUTAGE_SECONDS = 300.0
MAX_MESSAGE_CHARS = 300

# Any other error is a fault of the filing or of the program, and a retry gives the same result.
_TEMPORARY = (TemporaryError, OperationalError, MemoryError, OSError)

_log = logging.getLogger(__name__)


class LeaseLostError(Exception):
    """Another worker has the job now, so this one must not write anything."""


class StopRequestedError(Exception):
    """Ctrl+C or a stop signal: give the job back."""


@dataclass(frozen=True, slots=True)
class Claim:
    job_id: int
    token: UUID
    document_id: int
    doc_key: str
    sha256: str
    attempt: int


# Reads, cuts and embeds one filing, and calls the function it gets every few seconds.
type Work = Callable[[Claim, Beat], Prepared]


class Stop:
    """A request to stop.

    Not a threading.Event: a signal handler can interrupt the very code that holds the lock of
    the event. It would then wait for this lock for ever.
    """

    def __init__(self) -> None:
        self._is_set = False

    def set(self) -> None:
        self._is_set = True

    def is_set(self) -> bool:
        return self._is_set

    def wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._is_set and time.monotonic() < end:
            time.sleep(min(seconds, 0.1))


def stop_on_signals() -> Stop:
    """Set by Ctrl+C or a stop signal. A second one ends the process at once."""
    stop = Stop()
    first = 0.0

    def handle(number: int, frame: object) -> None:
        nonlocal first
        if not stop.is_set():
            stop.set()
            first = time.monotonic()
        elif time.monotonic() - first > 0.5:  # `timeout 60 uv run ...` sends each signal twice
            # Not by an exception: psycopg catches it and waits on, if the database hangs.
            os.write(2, b"error: stopped, a running job is free again after 5 minutes\n")
            os._exit(1)

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)
    return stop


def enqueue(
    session: Session, fingerprint: str, doc_keys: Collection[str], *, retry_failed: bool = False
) -> int:
    """Add a job for each of these filings that is not stored with this fingerprint.

    A filing whose last try with this fingerprint failed would fail again, so it needs
    retry_failed. The caller commits.
    """
    due = select(Document.id, literal(fingerprint)).where(
        Document.doc_key.in_(doc_keys), Document.index_fingerprint.is_distinct_from(fingerprint)
    )
    if not retry_failed:
        last = (
            select(IngestionJob.status)
            .where(
                IngestionJob.document_id == Document.id,
                IngestionJob.index_fingerprint == fingerprint,
            )
            .order_by(IngestionJob.id.desc())
            .limit(1)
        )
        due = due.where(last.scalar_subquery().is_distinct_from("failed"))
    added = session.scalars(
        insert(IngestionJob)
        .from_select(["document_id", "index_fingerprint"], due.order_by(Document.id))
        # The filing has a job already, perhaps from another process at this very moment.
        .on_conflict_do_nothing(index_elements=["document_id"], index_where=ACTIVE_JOB)
        .returning(IngestionJob.id)
    )
    return len(added.all())


# By the clock of the database, the same one for every worker.
_IS_DUE = and_(IngestionJob.status == "queued", IngestionJob.run_after <= func.now())
_IS_EXPIRED = and_(IngestionJob.status == "running", IngestionJob.lease_expires_at < func.now())


def _has_attempts(fingerprint: str) -> ColumnElement[bool]:
    """Attempts that were made with other settings do not count."""
    return or_(
        IngestionJob.attempts < IngestionJob.max_attempts,
        IngestionJob.index_fingerprint != fingerprint,
    )


def fail_lost_jobs(engine: Engine, fingerprint: str) -> list[str]:
    """A worker that was killed at the last attempt could not record the failure itself."""
    with Session(engine) as session, session.begin():
        lost = session.execute(
            select(IngestionJob, Document.doc_key)
            .join(Document, Document.id == IngestionJob.document_id)
            .where(_IS_EXPIRED, ~_has_attempts(fingerprint))
            .with_for_update(of=IngestionJob, skip_locked=True)
        ).all()
        for job, _ in lost:
            _finish(job, "failed")
            job.error_code = "lease_expired"
            job.error_message = "the worker ended without a result at the last attempt"
        return [doc_key for _, doc_key in lost]


def claim(engine: Engine, fingerprint: str) -> Claim | None:
    with Session(engine) as session, session.begin():
        job = session.scalars(
            select(IngestionJob)
            .where(or_(_IS_DUE, _IS_EXPIRED), _has_attempts(fingerprint))
            .order_by(IngestionJob.run_after, IngestionJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).one_or_none()
        if job is None:
            return None
        if job.index_fingerprint != fingerprint:  # the settings have changed since it was queued
            job.index_fingerprint = fingerprint
            job.attempts = 0
        job.status = "running"
        job.attempts += 1
        job.lease_token = token = uuid4()
        job.lease_expires_at = func.now() + LEASE
        document = session.get_one(Document, job.document_id)
        return Claim(job.id, token, document.id, document.doc_key, document.sha256, job.attempts)


def _is_mine(claimed: Claim) -> ColumnElement[bool]:
    return and_(
        IngestionJob.id == claimed.job_id,
        IngestionJob.lease_token == claimed.token,
        IngestionJob.status == "running",
    )


def _lock(session: Session, claimed: Claim) -> IngestionJob:
    job = session.scalars(
        select(IngestionJob).where(_is_mine(claimed)).with_for_update()
    ).one_or_none()
    if job is None:
        raise LeaseLostError
    return job


def _finish(job: IngestionJob, status: str) -> None:
    job.status = status
    job.finished_at = func.now()
    job.lease_token = job.lease_expires_at = None


def _requeue(job: IngestionJob, seconds: float) -> None:
    job.status = "queued"
    job.run_after = func.now() + timedelta(seconds=seconds)
    job.lease_token = job.lease_expires_at = None


class _Heartbeat:
    """Called often while a job runs. It renews the lease in time, and stops the job if asked."""

    def __init__(self, engine: Engine, claimed: Claim, stop: Stop) -> None:
        self._engine, self._claimed, self._stop = engine, claimed, stop
        self._next = time.monotonic() + RENEW_SECONDS

    def __call__(self) -> None:
        if self._stop.is_set():
            raise StopRequestedError
        if time.monotonic() < self._next:
            return
        self._next = time.monotonic() + RENEW_SECONDS
        try:
            with Session(self._engine) as session, session.begin():
                _lock(session, self._claimed).lease_expires_at = func.now() + LEASE
        except OperationalError:
            # The lease lasts for more tries, and the token is checked again before any write.
            _log.warning("%s: could not renew the lease", self._claimed.doc_key)


def active_jobs(engine: Engine) -> int:
    with engine.connect() as connection:
        count = select(func.count()).select_from(IngestionJob).where(ACTIVE_JOB)
        return connection.execute(count).scalar_one()


def _patiently[T](stop: Stop, ask: Callable[[], T]) -> T:
    """Postgres may be restarted during a long run. That must not end it."""
    end = time.monotonic() + MAX_OUTAGE_SECONDS
    is_away = False
    while True:
        try:
            return ask()
        except OperationalError:
            if stop.is_set() or time.monotonic() > end:
                raise
            if not is_away:
                _log.warning("the database is away, trying for %.0f s", MAX_OUTAGE_SECONDS)
                is_away = True
            stop.wait(POLL_SECONDS)


def drain(engine: Engine, fingerprint: str, work: Work, stop: Stop) -> Counter[str]:
    """Work until no job is queued or running, and count the results.

    It also waits for jobs that are due later and for jobs of other workers: if one of those is
    killed, nobody else would take its job.
    """
    results: Counter[str] = Counter()
    is_waiting = False
    while not stop.is_set():
        for doc_key in _patiently(stop, partial(fail_lost_jobs, engine, fingerprint)):
            _log.error("%s: failed: the worker was killed at the last attempt", doc_key)
            results["failed"] += 1
        claimed = _patiently(stop, partial(claim, engine, fingerprint))
        if claimed is not None:
            is_waiting = False
            results[run(engine, claimed, fingerprint, work, stop)] += 1
            continue
        left = _patiently(stop, partial(active_jobs, engine))
        if not left:
            break
        if not is_waiting:
            _log.info("waiting for %d jobs that are due later or that another worker has", left)
            is_waiting = True
        stop.wait(POLL_SECONDS)
    return results


def run(engine: Engine, claimed: Claim, fingerprint: str, work: Work, stop: Stop) -> str:
    """Index one filing. Whatever goes wrong with it is recorded and never stops the worker."""
    name = claimed.doc_key
    _log.info("%s: job %d, attempt %d", name, claimed.job_id, claimed.attempt)
    start = time.monotonic()
    beat = _Heartbeat(engine, claimed, stop)

    def finish(session: Session, metrics: dict[str, Any]) -> None:
        job = _lock(session, claimed)
        _finish(job, "succeeded")
        job.metrics = metrics
        job.error_code = job.error_message = None  # of an earlier attempt

    try:
        is_new = index_document(
            engine, claimed.document_id, fingerprint, lambda: work(claimed, beat), finish
        )
        _log.info(
            "%s: %s after %.0f s",
            name,
            "indexed" if is_new else "was already indexed",
            time.monotonic() - start,
        )
        return "succeeded"
    except LeaseLostError:
        _log.warning("%s: another worker has job %d now", name, claimed.job_id)
        return "lost"
    except Exception as error:
        result = _patiently(stop, partial(_record, engine, claimed, error, stop))
        if isinstance(error, ProgramChangedError):
            raise  # every other filing would end in the same way
        return result


def _record(engine: Engine, claimed: Claim, error: Exception, stop: Stop) -> str:
    """Give the job back, or write down why it failed."""
    name = claimed.doc_key
    with Session(engine) as session, session.begin():
        try:
            job = _lock(session, claimed)
        except LeaseLostError:
            return "lost"
        if stop.is_set() or isinstance(error, ProgramChangedError):
            # Also if the signal ended something that the job was waiting for.
            _requeue(job, 0)
            job.attempts -= 1  # the stop was not the filing's fault
            _log.info("%s: stopped, job %d is queued again", name, claimed.job_id)
            return "stopped"
        job.error_code, job.error_message = _describe(error)
        if not isinstance(error, _TEMPORARY) or job.attempts >= job.max_attempts:
            _finish(job, "failed")
            _log.error("%s: failed: %s: %s", name, job.error_code, job.error_message)
            return "failed"
        # Random, so that jobs that failed together do not all come back together.
        seconds = random.uniform(0, min(MAX_BACKOFF_SECONDS, 30 * 2**job.attempts))  # noqa: S311
        _requeue(job, seconds)
        _log.warning(
            "%s: next try in %.0f s: %s: %s", name, seconds, job.error_code, job.error_message
        )
        return "retried"


def _describe(error: Exception) -> tuple[str, str]:
    """A code and a message for the log and the database, without any text of the filing."""
    code = type(error).__name__
    if isinstance(error, PermanentError | TemporaryError):
        return code, str(error)[:MAX_MESSAGE_CHARS]
    if isinstance(error, DBAPIError):
        # The message of Postgres has the row that was refused.
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        return code, f"sqlstate {getattr(error.orig, 'sqlstate', None)}, constraint {constraint}"
    return code, place(error)
