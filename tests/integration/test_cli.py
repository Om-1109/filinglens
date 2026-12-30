"""The commands that use the database, from the manifest to the stored rows."""

import json
import re
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from pdfutil import write_pdf
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session
from workerutil import load_fake, no_download, query, rows_per_table, run, token_spans, wait_until

from filinglens import chunking, cli, manifest, pipeline, reports, worker
from filinglens.cli import main
from filinglens.config import ParseOptions, Settings
from filinglens.db.session import make_engine
from filinglens.pipeline import index_fingerprint
from filinglens.reports import COLUMNS
from filinglens.safe_parsing import parse_document

HEADER = ",".join(manifest.COLUMNS)


def line(doc_key: str, symbol: str) -> str:
    return (
        f"{doc_key},{symbol},{symbol.title()} Ltd,Widgets,annual_report,2026,,2026-03-31,"
        "2026-05-20,https://example.com/fake.pdf,,false,"
    )


class Project:
    """A folder with a manifest and PDFs, and an empty database of its own."""

    def __init__(self, folder: Path) -> None:
        self.manifest = folder / "data/manifest.csv"
        self.pdfs = folder / "data/pdfs"
        self.pdfs.mkdir(parents=True)
        for name in ("fakeco-a", "fakeco-b", "shamco-a"):
            write_pdf(self.pdfs / f"{name}.pdf", f"Mangoes of {name}", "More mangoes")
        self.write(
            line("fakeco-a", "FAKECO"), line("fakeco-b", "FAKECO"), line("shamco-a", "SHAMCO")
        )

    def write(self, *lines: str) -> None:
        self.manifest.write_text("\n".join([HEADER, *lines]) + "\n")
        assert main(["manifest", "check", "--write-hashes"]) == 0


@pytest.fixture
def loads() -> list[str]:
    """One entry each time the embedding model is loaded."""
    return []


@pytest.fixture
def project(
    own_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loads: list[str]
) -> Project:
    monkeypatch.chdir(tmp_path)
    url = own_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", url)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(worker, "MAX_BACKOFF_SECONDS", 0)

    def embed(texts: Sequence[str], beat: Callable[[], None]) -> list[list[float]]:
        return [[1.0] + [0.0] * 383 for _ in texts]

    def load_embedder(folder: Path) -> SimpleNamespace:
        loads.append("loaded")
        return SimpleNamespace(token_spans=token_spans, embed=embed)

    embedding = ModuleType("filinglens.embedding")
    vars(embedding).update(Embedder=load_embedder, local_model=lambda: tmp_path)
    monkeypatch.setitem(sys.modules, "filinglens.embedding", embedding)
    fake_parse = partial(parse_document, download=no_download, load_parser=load_fake)
    monkeypatch.setattr(cli, "parse_document", fake_parse)
    return Project(tmp_path)


def test_ingest_stores_every_filing_and_a_second_run_changes_nothing(
    project: Project, own_engine: Engine, loads: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest"]) == 0
    before = rows_per_table(own_engine)
    everything = [
        query(own_engine, f"SELECT ctid::text, xmin::text, t FROM {name} t ORDER BY 1")  # noqa: S608
        for name in before
        if name not in ("companies", "documents")
    ]
    assert before["documents"] == before["ingestion_jobs"] == 3
    assert before["document_pages"] == before["chunks"] == 6
    assert loads == ["loaded"]
    capsys.readouterr()

    assert main(["ingest"]) == 0

    assert rows_per_table(own_engine) == before
    assert everything == [
        query(own_engine, f"SELECT ctid::text, xmin::text, t FROM {name} t ORDER BY 1")  # noqa: S608
        for name in before
        if name not in ("companies", "documents")
    ]
    assert loads == ["loaded"]  # the model is not even loaded
    assert "new jobs: 0\nno job is waiting\n" in capsys.readouterr().out


def test_ingest_stops_before_the_sync_if_the_manifest_has_an_error(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    (project.pdfs / "shamco-a.pdf").write_bytes(b"%PDF- another file")

    assert main(["ingest"]) == 1

    assert set(rows_per_table(own_engine).values()) == {0}
    assert "line 4: sha256 does not match" in capsys.readouterr().err


def test_ingest_of_one_company(project: Project, own_engine: Engine) -> None:
    assert main(["ingest", "--company", "SHAMCO"]) == 0

    stored = "SELECT doc_key FROM documents WHERE index_fingerprint IS NOT NULL"
    assert query(own_engine, stored) == [("shamco-a",)]
    assert rows_per_table(own_engine)["ingestion_jobs"] == 1


def test_ingest_of_an_unknown_company(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest", "--company", "Shamco"]) == 1

    assert "has no company with the symbol Shamco" in capsys.readouterr().err
    assert set(rows_per_table(own_engine).values()) == {0}


def test_a_filing_that_cannot_be_read_is_reported_until_it_is_stored(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = project.pdfs / "fakeco-b.pdf"
    whole = broken.read_bytes()
    broken.write_bytes(b"%PDF-1.4 cut off")
    project.write(line("fakeco-a", "FAKECO"), line("fakeco-b", "FAKECO"))

    assert main(["ingest"]) == 1
    error = capsys.readouterr().err
    assert "error: fakeco-b: UnreadablePdfError: " in error
    assert "ingest --retry-failed tries them again" in error
    assert "Traceback" not in error

    # Not tried again by itself, but still reported.
    assert main(["ingest"]) == 1
    captured = capsys.readouterr()
    assert "new jobs: 0" in captured.out
    assert "error: fakeco-b: UnreadablePdfError: " in captured.err
    assert main(["ingest", "--retry-failed"]) == 1
    assert "jobs: 1 failed" in capsys.readouterr().out

    # Another file needs another doc_key, as for any revised filing.
    broken.write_bytes(b"%PDF-1.4 cut off")
    write_pdf(project.pdfs / "fakeco-c.pdf", "Mangoes")
    assert whole != (project.pdfs / "fakeco-c.pdf").read_bytes()
    project.write(line("fakeco-a", "FAKECO"), line("fakeco-c", "FAKECO"))
    assert main(["ingest", "--company", "FAKECO"]) == 0  # the manifest does not want fakeco-b
    assert "warning: fakeco-b is no longer in the manifest" in capsys.readouterr().err


def test_a_filing_that_left_the_manifest_stays_as_it_is(
    project: Project,
    own_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["ingest"]) == 0
    (old,) = query(own_engine, "SELECT DISTINCT index_fingerprint FROM documents")
    (project.pdfs / "shamco-a.pdf").unlink()
    project.write(line("fakeco-a", "FAKECO"), line("fakeco-b", "FAKECO"))
    monkeypatch.setattr(chunking, "LEAD_TOKENS", 0)  # so that every filing is indexed again
    capsys.readouterr()

    assert main(["ingest"]) == 0

    captured = capsys.readouterr()
    assert "new jobs: 2\n" in captured.out
    assert "warning: shamco-a is no longer in the manifest" in captured.err
    kept = "SELECT doc_key FROM documents WHERE index_fingerprint = "
    assert query(own_engine, f"{kept} '{old[0]}'") == [("shamco-a",)]
    assert rows_per_table(own_engine)["chunks"] == 6


def fake_work() -> worker.Work:
    return cli._work(Settings(), sys.modules["filinglens.embedding"].Embedder(Path()))


def test_ingest_while_a_worker_writes_a_filing(
    project: Project, own_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["ingest"]) == 0
    run(own_engine, "UPDATE documents SET index_fingerprint = 'old' WHERE id = 1")
    run(own_engine, "INSERT INTO ingestion_jobs (document_id, index_fingerprint) VALUES (1, 'x')")
    is_writing = Event()
    store = pipeline.store

    def slow_store(session: Session, *args: Any) -> None:
        session.flush()  # the job is marked as done, the filing is not written yet
        is_writing.set()
        waiting = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database()"
        wait_until(lambda: bool(query(own_engine, f"{waiting} AND wait_event_type = 'Lock'")))
        store(session, *args)

    monkeypatch.setattr(pipeline, "store", slow_store)
    fingerprint = index_fingerprint(ParseOptions())
    with ThreadPoolExecutor() as pool:
        done = pool.submit(worker.drain, own_engine, fingerprint, fake_work(), worker.Stop())
        assert is_writing.wait(30)

        assert main(["ingest"]) == 0

        assert set(done.result()) == {"succeeded"}
    jobs = "SELECT DISTINCT status, attempts, error_code FROM ingestion_jobs"
    assert query(own_engine, jobs) == [("succeeded", 1, None)]


def test_a_filing_is_reported_with_the_error_of_these_settings(
    project: Project, own_engine: Engine
) -> None:
    (project.pdfs / "fakeco-b.pdf").write_bytes(b"%PDF-1.4 cut off")
    project.write(line("fakeco-b", "FAKECO"))
    assert main(["ingest"]) == 1

    with own_engine.connect() as connection:
        fingerprint = index_fingerprint(ParseOptions())
        (mine,) = reports.failures(connection, fingerprint, ["fakeco-b"])
        assert mine.startswith("fakeco-b: UnreadablePdfError: ")
        (other,) = reports.failures(connection, "other settings", ["fakeco-b"])
        assert other == "fakeco-b: not stored with these settings"
        assert reports.failures(connection, fingerprint, ["fakeco-a"]) == []


def test_ingest_reports_a_filing_that_was_stored_with_other_settings_meanwhile(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    """By a worker that was started before the settings were changed."""
    assert main(["ingest"]) == 0
    run(own_engine, "UPDATE documents SET index_fingerprint = 'older' WHERE id = 1")
    run(own_engine, "INSERT INTO ingestion_jobs (document_id, index_fingerprint) VALUES (1, 'old')")
    claimed = worker.claim(own_engine, "old")
    assert claimed

    def finish_later() -> str:
        time.sleep(0.5)
        return worker.run(own_engine, claimed, "old", fake_work(), worker.Stop())

    with ThreadPoolExecutor() as pool:
        done = pool.submit(finish_later)
        assert main(["ingest"]) == 1
        assert done.result() == "succeeded"

    captured = capsys.readouterr()
    assert "jobs: none\n" in captured.out
    assert "error: fakeco-a: not stored with these settings\n" in captured.err
    assert main(["ingest"]) == 0


@pytest.mark.parametrize("command", ["ingest", "worker"])
def test_a_job_that_was_killed_at_its_last_attempt_is_reported(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    assert main(["ingest"]) == 0
    run(own_engine, "UPDATE documents SET index_fingerprint = 'old' WHERE id = 1")
    run(
        own_engine,
        "INSERT INTO ingestion_jobs (document_id, index_fingerprint, status, attempts,"
        " lease_token, lease_expires_at) SELECT 1, index_fingerprint, 'running', 3,"
        " gen_random_uuid(), now() - interval '1 s' FROM documents WHERE id = 2",
    )

    assert main([command]) == 1

    captured = capsys.readouterr()
    assert "jobs: 1 failed\n" in captured.out
    assert ("error: fakeco-a: lease_expired: " in captured.err) == (command == "ingest")


def test_a_changed_program_ends_ingest(
    project: Project,
    own_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The parser is a new process, so it has the code that is on the disk now.
    monkeypatch.setattr("filinglens.config.PARSE_CODE_VERSION", 99)

    assert main(["ingest"]) == 1

    error = capsys.readouterr().err
    assert "error: the program or a library was changed" in error
    assert "Traceback" not in error
    jobs = "SELECT DISTINCT status, attempts FROM ingestion_jobs"
    assert query(own_engine, jobs) == [("queued", 0)]


def test_ctrl_c_before_the_first_job(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "sync", interrupted)

    assert main(["ingest"]) == 1

    assert capsys.readouterr().err == "error: stopped\n"


def test_a_failure_of_another_company_does_not_matter(project: Project) -> None:
    (project.pdfs / "fakeco-b.pdf").write_bytes(b"%PDF-1.4 cut off")
    project.write(line("fakeco-b", "FAKECO"), line("shamco-a", "SHAMCO"))
    assert main(["ingest"]) == 1

    assert main(["ingest", "--company", "SHAMCO"]) == 0


def test_the_worker_only_works_on_waiting_jobs(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["worker"]) == 0
    assert capsys.readouterr().out.endswith("no job is waiting\n")
    assert main(["ingest"]) == 0
    run(own_engine, "UPDATE documents SET index_fingerprint = 'old'")
    assert main(["worker"]) == 0  # it adds no jobs itself
    run(own_engine, "INSERT INTO ingestion_jobs (document_id, index_fingerprint) VALUES (1, 'x')")
    capsys.readouterr()

    assert main(["worker"]) == 0

    assert capsys.readouterr().out == "jobs: 1 succeeded\n"
    run(own_engine, "INSERT INTO ingestion_jobs (document_id, index_fingerprint) VALUES (2, 'x')")
    (project.pdfs / "fakeco-b.pdf").write_bytes(b"another file")
    assert main(["worker"]) == 1


@pytest.mark.parametrize("command", ["ingest", "worker"])
def test_a_stopped_run_says_what_is_left(
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    stop = worker.Stop()
    stop.set()
    with monkeypatch.context() as patch:
        patch.setattr(cli, "stop_on_signals", lambda: stop)
        assert main(["ingest"]) == 1
        assert main([command]) == 1

    error = capsys.readouterr().err
    assert error.count("stopped, jobs that are left: 3\n") == 2
    assert "not stored" not in error  # it says that already
    assert main([command]) == 0


def test_stats(project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["stats"]) == 0
    assert capsys.readouterr().out.endswith("no documents are stored yet\n")
    assert main(["ingest"]) == 0
    add_tables(own_engine)
    run(
        own_engine,
        "UPDATE document_pages SET flags = CASE WHEN document_id = 1 AND page_no = 1"
        " THEN '{parse_failed}'::text[] ELSE '{}' END",
    )
    run(
        own_engine,
        "INSERT INTO ingestion_jobs (document_id, index_fingerprint, status, finished_at)"
        " VALUES (3, 'x', 'failed', now()), (3, 'y', 'failed', now())",
    )
    run(own_engine, "UPDATE documents SET index_fingerprint = NULL, indexed_at = NULL WHERE id = 2")
    capsys.readouterr()

    assert main(["stats"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [entry.split() for entry in lines[:4]] == [
        ["company", *COLUMNS],
        ["FAKECO", "2", "1", "4", "4", "6", "2", "18", "6", "0"],
        ["SHAMCO", "1", "1", "2", "2", "3", "1", "9", "3", "2"],
        ["TOTAL", "3", "2", "6", "6", "9", "3", "27", "9", "2"],
    ]
    assert lines[5:] == [
        "flags of pages and tables:",
        "  FAKECO: no_header 6, parse_failed 1",
        "  SHAMCO: no_header 3",
        "  TOTAL: no_header 9, parse_failed 1",
    ]


def add_tables(engine: Engine) -> None:
    """Three tables on page 1 of every filing: the consolidated profit and loss is the second.

    Each has 2 numbers, one of them unchecked, and an unchecked dash.
    """
    run(
        engine,
        "INSERT INTO extracted_tables (document_id, page_no, table_index, title, bbox, n_rows,"
        " n_cols, cells, basis, basis_raw, flags)"
        " SELECT d.id, 1, i, (ARRAY['Boats', 'Statement of Profit and Loss <b>', 'Oars'])[i + 1],"
        """ '{"l": 40, "t": 80, "r": 200, "b": 120}', 1, 4, '[]',"""
        " (ARRAY['standalone', 'consolidated', 'unknown'])[i + 1],"
        " (ARRAY['Standalone', 'Consolidated', NULL])[i + 1], '{no_header}'"
        " FROM documents d, generate_series(0, 2) i",
    )
    run(
        engine,
        "INSERT INTO table_values (table_id, row_index, col_index, row_label, column_header,"
        " raw_value, value, value_kind, unchecked_reasons)"
        " SELECT id, 0, c, 'Mangoes & pears', '2026', (ARRAY['1.50', '2', '-'])[c],"
        " (ARRAY[1.50, 2, NULL])[c], (ARRAY['number', 'number', 'dash'])[c],"
        " (ARRAY['{}', '{unit}', '{unit}'])[c]::text[]"
        " FROM extracted_tables, generate_series(1, 3) c",
    )


def test_sample_tables(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest"]) == 0
    add_tables(own_engine)
    # The profit and loss of fakeco-a has one number, that of fakeco-b two. No other table of
    # this company has a number.
    run(
        own_engine,
        "UPDATE table_values SET value_kind = 'dash', value = NULL, raw_value = '-',"
        " unchecked_reasons = '{}' FROM extracted_tables t WHERE t.id = table_id"
        " AND document_id IN (1, 2) AND (table_index <> 1 OR (document_id = 1 AND col_index = 2))",
    )
    run(own_engine, "UPDATE companies SET symbol = 'SHAM&CO' WHERE symbol = 'SHAMCO'")

    assert main(["sample-tables", "--seed", "7"]) == 0

    out = Path("data/verification/sample-tables-7.html")
    assert f"{out}: tables: 4" in capsys.readouterr().out
    page = out.read_text()
    assert page.count("(consolidated profit and loss)") == 2
    assert page.count("(picked at random)") == 2
    assert "FAKECO: fakeco-b, PDF page 1, table 2 (consolidated profit and loss)" in page
    assert "FAKECO: fakeco-a, PDF page 1, table 2 (picked at random)" in page
    assert "SHAM&amp;CO: shamco-a, PDF page 1, table 2 (consolidated profit and loss)" in page
    assert page.count('href="data:image/jpeg;base64,') == 4
    assert "Statement of Profit and Loss &lt;b&gt;" in page
    assert "<td>Mangoes &amp; pears</td><td>2026</td><td>1.50</td><td>1.50</td>" in page
    assert "<td>2</td><td>2</td><td></td><td>unit</td>" in page

    out.unlink()
    assert main(["sample-tables", "--seed", "7"]) == 0
    assert out.read_text() == page


def test_the_seed_decides_which_tables_are_shown(
    project: Project, own_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Several per company, so that two random choices do not agree by chance.
    monkeypatch.setattr(reports, "TABLES_PER_COMPANY", 6)
    assert main(["ingest"]) == 0
    add_tables(own_engine)

    def shown(seed: str) -> list[str]:
        assert main(["sample-tables", "--seed", seed]) == 0
        page = Path(f"data/verification/sample-tables-{seed}.html").read_text()
        return re.findall(r"PDF page \d+, table \d+|(?:fakeco|shamco)-[ab]", page)

    first = shown("7")

    assert shown("7") == first
    assert shown("8") != first


def test_sample_tables_while_a_filing_is_replaced(
    project: Project, own_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["ingest"]) == 0
    add_tables(own_engine)
    table_section = reports._table_section

    def replaced_meanwhile(*args: Any) -> str:
        run(own_engine, "DELETE FROM extracted_tables")
        return table_section(*args)

    monkeypatch.setattr(reports, "_table_section", replaced_meanwhile)

    assert main(["sample-tables", "--seed", "7"]) == 0

    assert Path("data/verification/sample-tables-7.html").read_text().count("<h2>") == 4


@pytest.mark.parametrize(
    "content", [b"%PDF-1.4 another file", b"no PDF", None], ids=["another", "no PDF", "missing"]
)
def test_sample_tables_needs_the_pdf_that_was_stored(
    project: Project,
    own_engine: Engine,
    capsys: pytest.CaptureFixture[str],
    content: bytes | None,
) -> None:
    assert main(["ingest"]) == 0
    add_tables(own_engine)
    pdf = project.pdfs / "shamco-a.pdf"
    pdf.unlink()
    if content is not None:
        pdf.write_bytes(content)

    assert main(["sample-tables", "--seed", "7"]) == 1

    error = capsys.readouterr().err
    assert "error: " in error
    assert "shamco-a.pdf" in error
    assert "Traceback" not in error
    assert not Path("data/verification/sample-tables-7.html").exists()


def database(engine: Engine) -> Engine:
    """The same database, connected as the commands do it."""
    url = engine.url.render_as_string(hide_password=False)
    return make_engine(Settings.model_validate({"database_url": url}))


def test_a_connection_that_ended_is_replaced(own_engine: Engine) -> None:
    engine = database(own_engine)
    ((process,),) = query(engine, "SELECT pg_backend_pid()")

    run(own_engine, f"SELECT pg_terminate_backend({process})")

    assert query(engine, "SELECT 1") == [(1,)]


def test_an_error_of_the_database_does_not_show_what_was_sent(own_engine: Engine) -> None:
    engine = database(own_engine)

    with engine.connect() as connection, pytest.raises(ProgrammingError) as caught:
        connection.execute(text("SELECT :content FROM nothing"), {"content": "Secret mangoes"})

    assert "nothing" in str(caught.value)
    assert "Secret" not in str(caught.value)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", "FILINGLENS_DATABASE_URL is not set"),
        ("not a url", "FILINGLENS_DATABASE_URL is not a valid URL"),
        ("postgresql+psycopg://a:secret@127.0.0.1:1/x", "the database cannot be used: "),
        ("postgresql+psycopg://a:secret@127.0.0.1:1/x?ssl=1", "the database cannot be used: "),
        # A password must have its special characters escaped, or a part of it becomes the host.
        ("postgresql+psycopg://a:secret@secret@127.0.0.1:1/x", 'write "%40" for "@"'),
        ("postgresql+psycopg://a:x@secret:secret@127.0.0.1:1/x", "FILINGLENS_DATABASE_URL is not"),
        ("postgresql+psycopg://a:x@127.0.0.1:secret/x", "FILINGLENS_DATABASE_URL is not"),
        ("postgresql://a:secret@127.0.0.1:1/x", "FILINGLENS_DATABASE_URL must start with"),
        ("mysql://a:secret@127.0.0.1:1/x", "FILINGLENS_DATABASE_URL must start with"),
    ],
)
@pytest.mark.parametrize("command", [["ingest"], ["worker"], ["stats"]])
def test_a_wrong_database_url_gives_a_clear_message(
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    url: str,
    message: str,
    command: list[str],
) -> None:
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", url)

    assert main(command) == 1

    error = capsys.readouterr().err
    assert error.count("error: ") == 1
    assert message in error
    assert "secret" not in error
    assert "Traceback" not in error


def test_a_database_without_tables_gives_a_clear_message(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    with own_engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))

    assert main(["ingest"]) == 1

    assert "error: the database has no tables or old ones, run: uv run alembic upgrade head" in (
        capsys.readouterr().err
    )


def test_a_wrong_setting_is_named_without_its_value(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FILINGLENS_MAX_PDF_MB", "secret")

    assert main(["ingest"]) == 1

    error = capsys.readouterr().err
    assert "error: wrong value of FILINGLENS_MAX_PDF_MB" in error
    assert "secret" not in error


def question(**changes: object) -> str:
    fields = {
        "id": "q001",
        "question": "Whose mangoes are on page 1?",
        "type": "single_fact",
        "split": "dev",
        "expected_answer": "Those of fakeco-a",
        "numeric": None,
        "evidence": [{"doc_key": "fakeco-a", "page": 1, "quote": "Mangoes of fakeco\u2013a"}],
        "unanswerable_reason": None,
        "notes": None,
    }
    return json.dumps(fields | changes) + "\n"


def test_validate_evals(
    project: Project, own_engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest"]) == 0
    run(own_engine, "UPDATE document_pages SET raw_text = 'A lost sentence.' WHERE page_no = 2")
    # Known, but not stored.
    run(
        own_engine,
        "UPDATE documents SET index_fingerprint = NULL, indexed_at = NULL, page_count = NULL"
        " WHERE doc_key = 'shamco-a'",
    )
    lost = [{"doc_key": "fakeco-b", "page": 2, "quote": "A lost sentence."}]
    questions = Path("evals/questions.jsonl")
    questions.parent.mkdir()
    questions.write_text(question() + question(id="q002", split="test", evidence=lost))
    capsys.readouterr()

    assert main(["validate-evals"]) == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"{questions}: questions: 2, errors: 0",
        "by type: single_fact 2",
        "by split: dev 1, test 1",
        "by company: FAKECO 2",
    ]
    assert captured.err.splitlines() == [
        "warning: line 2: the parser lost this text on page 2 of fakeco-b: 'A lost sentence.'"
    ]

    wrong = [
        {"doc_key": doc_key, "page": page, "quote": "Mangoes of nobody"}
        for doc_key, page in [("fakeco-a", 1), ("fakeco-a", 3), ("shamco-a", 1), ("noco-a", 1)]
    ]
    questions.write_text(question() + "{\n" + question(id="q003", evidence=wrong))

    assert main(["validate-evals"]) == 1

    captured = capsys.readouterr()
    assert captured.out.startswith(f"{questions}: questions: 1, errors: 5\n")
    errors = captured.err.splitlines()
    assert errors[0].startswith("error: line 2: Invalid JSON")
    assert errors[1:] == [
        "error: line 3: the quote is not on page 1 of fakeco-a: 'Mangoes of nobody'",
        "error: line 3: fakeco-a has 2 pages, not 3",
        "error: line 3: shamco-a is not an indexed filing",
        "error: line 3: noco-a is not an indexed filing",
    ]


def test_validate_evals_without_questions(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["validate-evals"]) == 1
    assert "evals/questions.jsonl" in capsys.readouterr().err

    Path("evals").mkdir()
    Path("evals/questions.jsonl").touch()
    assert main(["validate-evals"]) == 0
    assert "questions: 0, errors: 0" in capsys.readouterr().out
