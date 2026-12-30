"""Command line. Exit codes: 0 success, 1 a reported error, 2 wrong usage."""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from filinglens.config import LOG_FORMAT, ParseOptions, Settings
from filinglens.db.models import Company, Document, DocumentPage
from filinglens.db.session import make_engine
from filinglens.errors import ConfigError, ManifestError, ProgramChangedError
from filinglens.evalset import QUESTIONS_PATH, Filing, check_questions
from filinglens.manifest import MANIFEST_PATH, PDF_DIR, CheckResult, check, pdf_path, sync
from filinglens.pipeline import Beat, Prepared, index_fingerprint, prepare
from filinglens.reports import failures, sample_tables, stats
from filinglens.safe_parsing import parse_document
from filinglens.worker import Claim, Work, active_jobs, drain, enqueue, stop_on_signals

if TYPE_CHECKING:
    from filinglens.embedding import Embedder

OUT_DIR = Path("data/verification")
_UNDEFINED = ("42P01", "42703")  # Postgres: a table or a column is missing


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(format=LOG_FORMAT)
    logging.getLogger("filinglens").setLevel(logging.INFO)
    run: Callable[[argparse.Namespace], int] = args.run
    try:
        return run(args)
    except (ManifestError, ConfigError, ProgramChangedError, OSError) as exc:
        message = str(exc)
    except (OperationalError, ProgrammingError) as exc:
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if sqlstate in _UNDEFINED:
            message = "the database has no tables or old ones, run: uv run alembic upgrade head"
        elif sqlstate and isinstance(exc, ProgrammingError):
            raise
        else:  # also for an unknown option in the URL
            message = f"the database cannot be used: {str(exc.orig).splitlines()[0]}"
    except KeyboardInterrupt:  # only before the first job: see stop_on_signals
        message = "stopped"
    print(f"error: {message}", file=sys.stderr)
    return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="filinglens")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    manifest = commands.add_parser("manifest", help="the list of filings, data/manifest.csv")
    manifest_commands = manifest.add_subparsers(required=True, metavar="COMMAND")
    command = manifest_commands.add_parser("check", help="check the manifest and its PDFs")
    command.add_argument(
        "--write-hashes",
        action="store_true",
        help="fill empty sha256 fields from the PDFs; never replaces an existing one",
    )
    command.set_defaults(run=_manifest_check)

    command = commands.add_parser("ingest", help="store every filing that is not stored yet")
    command.add_argument("--company", metavar="SYMBOL", help="only add jobs for this company")
    command.add_argument(
        "--retry-failed", action="store_true", help="also try filings again that failed before"
    )
    command.set_defaults(run=_ingest)

    command = commands.add_parser("worker", help="only work on the jobs that are waiting")
    command.set_defaults(run=_worker)

    command = commands.add_parser("stats", help="count what is stored for each company")
    command.set_defaults(run=_stats)

    command = commands.add_parser(
        "sample-tables", help="write a page with random stored tables beside the PDF"
    )
    command.add_argument("--seed", type=int, required=True, help="the same seed, the same tables")
    command.set_defaults(run=_sample_tables)

    command = commands.add_parser(
        "validate-evals", help="check evals/questions.jsonl against the stored pages"
    )
    command.set_defaults(run=_validate_evals)
    return parser


def _manifest_check(args: argparse.Namespace) -> int:
    result = check(MANIFEST_PATH, PDF_DIR, write_hashes=args.write_hashes)
    for doc_key in result.filled:
        print(f"filled sha256 of {doc_key}")
    return 1 if _has_errors(result) else 0


def _has_errors(result: CheckResult) -> bool:
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    if result.errors:
        print(f"{MANIFEST_PATH}: errors: {len(result.errors)}", file=sys.stderr)
        return True
    companies = len({row.symbol for row in result.rows})
    print(f"{MANIFEST_PATH}: OK, documents: {len(result.rows)}, companies: {companies}")
    return False


def _ingest(args: argparse.Namespace) -> int:
    result = check(MANIFEST_PATH, PDF_DIR)
    if _has_errors(result):
        return 1
    if args.company is not None and args.company not in {row.symbol for row in result.rows}:
        raise ManifestError(f"{MANIFEST_PATH} has no company with the symbol {args.company}")
    settings = _settings()
    engine = make_engine(settings)
    fingerprint = index_fingerprint(ParseOptions())
    doc_keys = [row.doc_key for row in result.rows if args.company in (None, row.symbol)]
    with Session(engine) as session, session.begin():
        orphans = sync(session, result.rows)
    # In a transaction of its own. The sync locks the filings, and adding a job can wait for a
    # worker that is writing its filing. That worker would wait for the sync: a deadlock.
    with Session(engine) as session, session.begin():
        added = enqueue(session, fingerprint, doc_keys, retry_failed=args.retry_failed)
    for doc_key in orphans:
        print(
            f"warning: {doc_key} is no longer in the manifest, it stays in the database as it is",
            file=sys.stderr,
        )
    print(f"new jobs: {added}")
    is_done = _drain(engine, settings, fingerprint)
    with engine.connect() as connection:
        failed = failures(connection, fingerprint, doc_keys)
    for failure in failed:
        print(f"error: {failure}", file=sys.stderr)
    if failed:
        print("ingest --retry-failed tries them again", file=sys.stderr)
    return 0 if is_done and not failed else 1


def _worker(args: argparse.Namespace) -> int:
    settings = _settings()
    engine = make_engine(settings)
    return 0 if _drain(engine, settings, index_fingerprint(ParseOptions())) else 1


def _stats(args: argparse.Namespace) -> int:
    with _reader() as connection:
        print(stats(connection))
    return 0


def _sample_tables(args: argparse.Namespace) -> int:
    out = OUT_DIR / f"sample-tables-{args.seed}.html"
    with _reader() as connection:
        count = sample_tables(connection, args.seed, PDF_DIR, out)
    print(f"{out}: tables: {count}")
    return 0


def _reader() -> Connection:
    """For several queries that see the same rows, also while a worker replaces a filing."""
    engine = make_engine(_settings())
    return engine.execution_options(isolation_level="REPEATABLE READ").connect()


def _validate_evals(args: argparse.Namespace) -> int:
    content = QUESTIONS_PATH.read_bytes()
    with _reader() as connection:

        @cache
        def find_filing(doc_key: str) -> Filing | None:
            row = connection.execute(
                select(Company.symbol, Document.page_count)
                .join(Document)
                .where(Document.doc_key == doc_key)
            ).one_or_none()
            if row is None or row.page_count is None:
                return None
            return Filing(row.symbol, row.page_count)

        @cache
        def read_page(doc_key: str, page: int) -> tuple[str, str]:
            row = connection.execute(
                select(DocumentPage.text, DocumentPage.raw_text)
                .join(Document)
                .where(Document.doc_key == doc_key, DocumentPage.page_no == page)
            ).one()
            return row.text, row.raw_text

        result = check_questions(content, find_filing, read_page)
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    print(f"{QUESTIONS_PATH}: questions: {len(result.questions)}, errors: {len(result.errors)}")
    for name, counts in result.counts.items():
        listed = ", ".join(f"{key} {number}" for key, number in sorted(counts.items()))
        print(f"by {name}: {listed or 'none'}")
    return 1 if result.errors else 0


def _settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        # Without the value: it can hold a password.
        names = ", ".join(f"FILINGLENS_{error['loc'][0]}".upper() for error in exc.errors())
        raise ConfigError(f"wrong value of {names}, see .env.example") from None


def _drain(engine: Engine, settings: Settings, fingerprint: str) -> bool:
    """Work on all jobs that are waiting. Returns whether none failed or is left."""
    if not active_jobs(engine):
        print("no job is waiting")
        return True
    # Loaded only if there is work, because it takes seconds, and before the first job is
    # claimed: a model that cannot be downloaded must not use up the attempts of a filing.
    from filinglens.embedding import Embedder, local_model

    work = _work(settings, Embedder(local_model()))
    results = drain(engine, fingerprint, work, stop_on_signals())
    print(f"jobs: {', '.join(f'{count} {name}' for name, count in results.items()) or 'none'}")
    left = active_jobs(engine)
    if left:
        print(f"stopped, jobs that are left: {left}", file=sys.stderr)
    return not left and not results["failed"]


def _work(settings: Settings, embedder: "Embedder") -> Work:
    options = ParseOptions()

    def work(claimed: Claim, beat: Beat) -> Prepared:
        parse = partial(
            parse_document,
            pdf_path(claimed.doc_key),
            claimed.sha256,
            options,
            settings,
            beat=beat,
        )
        return prepare(parse, options.window_pages, embedder.token_spans, embedder.embed, beat)

    return work
