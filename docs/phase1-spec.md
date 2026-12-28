# FILINGLENS PHASE 1: FOUNDATION AND INGESTION

Working rules for contributors and coding agents are in [CLAUDE.md](../CLAUDE.md).
Section 13 lists the changes approved after the first draft; they are already
merged into the sections below.

## 1. CONTEXT
FilingLens answers questions about Indian listed companies from annual reports,
quarterly results and earnings-call transcripts, citing document, page and exact
quote, and says "not found" rather than guessing. It is an open-source
project; correctness and measured quality come first.

Later phases (do NOT build): 2 search and cited answers, 3 reranking and evals,
4 agent and promise tracker, 5 UI.
Phase 1 delivers: manifest, parsing, tables, chunks, embeddings, storage,
worker, CLI, eval format and validator, docs, CI.
Forbidden in Phase 1: search queries, BM25, HNSW, tsvector, FastAPI, LLM calls,
auth, UI, caching of answers, tables not listed in section 4.

## 2. STACK
Python 3.12, uv with committed lockfile, Pydantic v2, pydantic-settings,
SQLAlchemy 2, Alembic, psycopg 3, pgvector, docling, sentence-transformers,
CPU-only torch and torchvision through an explicit uv index
(https://download.pytorch.org/whl/cpu), pypdfium2. PostgreSQL 17 with pgvector,
image pgvector/pgvector:0.8.7-pg17 in both compose and tests.
torch and torchvision must be DIRECT dependencies: uv applies the index pin only
to direct ones, and otherwise resolves the CUDA build. Add each library in the
step that first uses it.
Dev: ruff, mypy strict, pytest, testcontainers, reportlab.
Use argparse and stdlib logging. No Typer, structlog, Redis, Celery or FastAPI.
Any other dependency needs the owner's approval: say what it solves and why the current
stack cannot.

## 3. ARCHITECTURE
Modular monolith under src/filinglens:
cli.py, config.py (settings, logging, fingerprints), errors.py, types.py,
manifest.py, parsing.py, quality.py, numbers.py, tables.py, chunking.py,
embedding.py, pipeline.py, worker.py, reports.py, evalset.py,
db/models.py, db/session.py.

- Only parsing.py imports docling. It converts output to frozen dataclasses in
  types.py: ParsedDocument, ParsedPage, TextBlock, TableBlock.
- quality, numbers, tables and chunking are pure functions: no DB, no files.
- pipeline.py receives the parser and embedder as plain callables.
- No repository classes, service layer, DI framework or plugin system.

Flow: manifest -> job -> claim -> parse in child process (cached windows) ->
quality -> tables -> chunks -> embeddings -> one short transaction.

## 4. DATABASE SCHEMA
bigint identity primary keys unless stated. Name every constraint. Use text +
CHECK, not ENUM. timestamptz everywhere. "Finite" means a CHECK with an upper bound,
< 'Infinity': Postgres sorts NaN above Infinity, so > 0 alone accepts both.
Migration 0001 is rewritten in place to this schema in step 2. Once the step 2 PR is
merged, 0001 is frozen: every later schema change needs a new migration.

companies: symbol text unique, name, sector, created_at.

documents: company_id FK RESTRICT; doc_key text unique, CHECK
^[a-z0-9]+(-[a-z0-9]+)*$; doc_type CHECK (annual_report, quarterly_results,
call_transcript); fiscal_year smallint CHECK 2000-2100; fiscal_quarter smallint
null CHECK 1-4; period_end date; published_on date; source_url; sha256 text
CHECK 64 lowercase hex; ocr_enabled boolean default false; supersedes_id self FK
RESTRICT null; page_count int null CHECK > 0; index_fingerprint text null;
indexed_at null; created_at.
  CHECK annual_report if and only if fiscal_quarter is null.
  CHECK index_fingerprint and indexed_at are both null or both set.
  CHECK page_count is set when index_fingerprint is set.
  CHECK supersedes_id <> id.
  Indexes: (company_id, fiscal_year); (sha256) NOT unique.

document_pages: PK (document_id FK CASCADE, page_no CHECK >= 1); text; raw_text;
width_pt, height_pt real null CHECK > 0 and finite; numeric_recall real null CHECK 0-1;
flags text[] default '{}'.
  CHECK width_pt and height_pt are both null or both set.
  CHECK they are null only if flags @> ARRAY['parse_failed']::text[]. Do not use = ANY:
  it gives null when flags contains a null, and a CHECK lets null pass.

extracted_tables: (document_id, page_no) FK document_pages CASCADE; table_index
CHECK >= 0; title null; bbox jsonb object; n_rows, n_cols CHECK > 0; cells jsonb array;
unit_raw null; unit_multiplier numeric null CHECK > 0 and finite; basis CHECK
(consolidated, standalone, unknown) default unknown; basis_raw null;
flags text[] default '{}'.
  Unique (document_id, table_index). Index (document_id, page_no).
  Unique (id, document_id, page_no), only as the target of the chunks foreign key.
  Each cell in cells: row, col, row_span, col_span, text, is_column_header,
  is_row_header, bbox (null if docling gives none). bbox is one bounding box object and
  chunks.bboxes is an array of them; section 5 (Parsing) defines the object.
  "jsonb object" and "jsonb array" mean a CHECK on jsonb_typeof, which also rejects JSON
  null. The database checks nothing inside them; code must (section 5).

table_values: PK (table_id FK CASCADE, row_index, col_index), indexes CHECK >= 0;
row_label; row_path text[] default '{}'; column_header; raw_value; value numeric
null; value_kind CHECK (number, dash, not_available, reference, unparsed);
unit_override null.
  CHECK value is set if and only if value_kind = number.
  CHECK value is finite: > '-Infinity' and < 'Infinity'.

chunks: (document_id, page_no) FK document_pages CASCADE; chunk_index CHECK >= 0;
kind CHECK (text, table); table_id null; content;
context_prefix default ''; char_start CHECK >= 0; char_end; bboxes jsonb array;
token_count CHECK 1-512; embedding vector(384) NOT NULL.
  Unique (document_id, chunk_index). CHECK char_end > char_start.
  CHECK length(content) = char_end - char_start.
  CHECK kind = table if and only if table_id is set.
  (table_id, document_id, page_no) FK extracted_tables (id, document_id, page_no)
  CASCADE: a table chunk is on the same page as its table. A null table_id is allowed.
  Indexes: (document_id, page_no); (table_id) where not null.

ingestion_jobs: document_id FK CASCADE; index_fingerprint; status CHECK (queued,
running, succeeded, failed) default queued; attempts smallint default 0;
max_attempts smallint default 3 CHECK > 0; run_after default now(); lease_token
uuid null; lease_expires_at null; error_code null; error_message null; metrics
jsonb object default '{}'; created_at; finished_at null.
  CHECK attempts between 0 and max_attempts.
  CHECK lease_token and lease_expires_at are set if and only if running.
  CHECK finished_at is set if and only if succeeded or failed.
  Partial unique index on (document_id) where status in (queued, running).
  Partial index on (run_after) where status in (queued, running).

## 5. INGESTION RULES
Manifest
- One committed file, data/manifest.csv, with these columns: doc_key, symbol,
  company_name, sector, doc_type, fiscal_year, fiscal_quarter, period_end,
  published_on, source_url, sha256, ocr_enabled, supersedes.
- supersedes holds the doc_key of the filing this one replaces, or is empty.
- Reject a symbol that appears with two different names or two different sectors.
- Reject a symbol that is not uppercase. The database does not check this.
- PDFs are saved by hand in a browser. The project never downloads filings.

Identity
- doc_key is the stable public identity, pinned to one sha256. A hash mismatch
  is an error. A revised filing is a new doc_key with supersedes set.
- Same sha256 under two doc_keys is allowed with a warning.
- PDF path is always data/pdfs/{doc_key}.pdf. Never read a path from the CSV.
- Removing a manifest line never deletes data. Report it as orphaned.

Fingerprints (sha256 of canonical JSON, computed, never typed by hand)
- parse_fingerprint: docling version, commit hash of every model docling uses
  (layout and table structure), parse options, window size, OCR flag,
  PARSE_CODE_VERSION. For OCR documents, also the OCR engine, its backend and the
  identity of its model files: commit hash, or sha256 of each file if there is none.
  Cache key together with the file sha256.
- index_fingerprint: parse_fingerprint, table and chunk settings, embedding model
  name + revision, INDEX_CODE_VERSION.
- Skip a document when its stored index_fingerprint matches. A second ingest run
  must add 0 rows to every table, including ingestion_jobs.

Parsing
- One child process per document (multiprocessing "spawn").
- Pin every docling model to a commit hash. In docling 2.159.2 the layout model
  defaults to branch "main" and the table model to a hard-coded tag (v2.3.0), so
  download each model at its hash and point docling's artifacts_path there.
- Parse fixed page windows with docling page_range. Start at 20 pages; step 4
  decides the final value. Save each window atomically (temp file, then rename)
  under data/cache/. A retry resumes at the first missing window.
- Verify that page numbers in later windows are original PDF page numbers.
- The parent loop renews the lease, checks a per-window timeout, and reads the
  child's memory from /proc. It kills the child on timeout or memory limit.
- Child memory = VmRSS + VmSwap. RSS alone looks small once pages are swapped out.
- Memory limit: FILINGLENS_PARSE_MEMORY_LIMIT_MB, default 6144. Budget for an 11 GB
  machine (10.7 usable): child 6, Postgres 1, worker with bge 1, system and Docker
  1.5, spare 1.2. These are estimates until step 4 (child, Postgres, system) and
  step 8 (worker) measure them.
- The child exits when its parent dies, even on kill -9. Otherwise it keeps running
  and holds its memory.
- OCR is OFF unless the manifest enables it for that document.
- The OCR engine is RapidOCR with its torch backend, named explicitly, never docling's
  automatic choice. Its model files must also be in artifacts_path: once that path is
  set, docling does not download them and raises FileNotFoundError.
- Carry the last heading across windows. Flag tables touching a window edge.
- Convert every bounding box to top-left origin, PDF points. Check each box's
  own origin; do not assume text and table boxes match.
- A bounding box is {"l": left, "t": top, "r": right, "b": bottom}: numbers in PDF
  points, top-left origin. l < r, t < b, and the box lies within the page (width_pt,
  height_pt) with 1 point of tolerance on each side.
- Validate every bounding box against this rule in code (step 5). The database only
  checks that a table's bbox is an object and that a chunk's bboxes is an array.
- page_no is the 1-based PDF page index, not the printed number.
- Every page gets a row, even if parsing failed (flag parse_failed). Fail the
  document if more than 5% of pages failed.
- If no library can read a page's size, flag it parse_failed and store null for both
  width_pt and height_pt; never invent a size. Such a page stores empty text if none
  could be read, and has no tables or chunks, because its boxes cannot be checked.

Page text
- text = body blocks in reading order joined by newlines. Tables are rendered in
  place, one row per line, cells separated by TAB.
- raw_text = text layer read with pypdfium2, independent of docling layout.
- Remove NUL characters before computing any offset.
- Running headers and footers stay out of text, but use raw_text when looking
  for "Consolidated", "Standalone" and units.

Quality checks
- numeric_recall = share of numeric tokens in raw_text also present in the body,
  header and footer text together, counting repeats. Null if raw_text has no
  numbers. Headers and footers are included because text leaves them out on
  purpose; comparing with text alone would flag good pages.
- Page flags: low_text, parse_failed, numeric_loss (recall < 0.95), ocr_used.
- Table flags: no_header, window_edge, possible_continuation, ragged_grid,
  missing_cell_bbox (a cell with a number has no bounding box).
- Do not merge tables across pages. Only flag them.
- Docling has no implemented table confidence score, so do not rely on one.

Tables and numbers
- cells is the source of truth. table_values is only an interpretation.
- Validate the shape of every cell, its bbox included, in code (step 6). The database
  only checks that cells is an array.
- A cell's bbox may be null. If docling gives no box for a cell, keep the cell and store
  null; never invent a box. To locate that number on the page, fall back to the table's
  bbox. If a cell with a number has no box, add the table flag missing_cell_bbox.
- Accept 1,23,456.78 and 1,234,567.89, currency symbols, (123) as negative, and
  percentages. Reject bad grouping such as 1,2,34 as unparsed.
- "-" is dash with null value, never zero. NA / N.A. / Nil is not_available.
- Columns headed Note, Notes or Note No. are reference, never money.
- Values with footnote markers (123*) are unparsed.
- Use Decimal, never float. Never multiply by the unit.
- EPS and percentage rows set unit_override.
- unit_multiplier: lakh 100000, crore 10000000, million 1000000; else null.
- basis is unknown if evidence is missing or both bases appear.
- Keep (Restated), (Audited) and period text inside column_header.
- Section rows without values become row_path for the rows below.

Chunking
- A chunk belongs to exactly one page.
- INVARIANT: page.text[char_start:char_end] == chunk.content, always.
- Embedded text = context_prefix + newline + content. Prefix holds the heading
  path and, for tables, title, unit and column headers.
- At most 450 tokens for the whole embedded text including special tokens,
  counted with the bge tokenizer.
- Pack neighbouring blocks under the same heading; split at sentence ends.
  No overlap.
- Table chunks hold whole rows. If one row is too long, shorten the prefix
  first, then split by columns and repeat the row label in the prefix.

Embeddings
- BAAI/bge-small-en-v1.5, pinned to a revision hash, 384 dims, normalized,
  batched, on CPU. No instruction prefix on passages.
- Raise an error on over-long input. Never allow silent truncation.
- After models are downloaded, run with HF_HUB_OFFLINE=1.

Transactions
- Parse, chunk and embed with NO transaction open.
- Final transaction: lock the job row and check id + lease_token + running;
  delete the document's pages (cascades); insert pages, tables, values, chunks;
  update the document; mark the job succeeded; commit.
- If the token does not match, write nothing.

Worker
- Claim in one short transaction, FOR UPDATE SKIP LOCKED, ordered by run_after,
  id. Eligible: queued and due, or running with an expired lease; attempts must
  be below max_attempts. Set a new lease_token and increment attempts at claim.
- Lease 5 minutes, renewed at least every minute, including between embedding
  batches. Expired jobs with no attempts left become failed.
- Backoff: random(0, min(900, 30 * 2^attempts)) seconds.
- Permanent errors fail at once: not a PDF, encrypted, hash mismatch, over
  limits. Temporary errors retry: timeout, memory, DB connection.
- SIGINT/SIGTERM: stop claiming, kill the child, return the job to queued and
  give back the attempt.
- One failed document never stops the others. Default is one worker. On an 11 GB
  machine run only one: two 6 GB parse children do not fit.

## 6. CLI
filinglens manifest check [--write-hashes]  (fills empty hashes only)
filinglens ingest [--company SYMBOL] [--retry-failed]  (sync, enqueue, drain)
filinglens worker        (drain the queue only)
filinglens stats         (per company + totals: documents, pages, chunks, tables,
                          values, failed jobs, flag counts, unknown-basis tables)
filinglens sample-tables --seed N  (40 tables: 2 per company, one of them the
                          consolidated P&L if found; page image + values to
                          data/verification/)
filinglens validate-evals
Exit non-zero on errors. Print clear messages, never tracebacks, for user errors.

## 7. EVAL FORMAT (evals/questions.jsonl)
Pydantic models with extra="forbid":
id (q001 pattern), question, type (single_fact, table_lookup, comparison,
management_said, unanswerable), split (dev, test), expected_answer or null,
numeric {value as decimal string, unit, basis} or null,
evidence [{doc_key, page, quote}], unanswerable_reason or null, notes or null.

Validator, reporting every error with its line number:
- valid JSON and schema; unique ids; doc_key exists; page within page_count
- answerable: expected_answer and at least 1 evidence item
- unanswerable: no evidence, null answer and numeric, reason required
- quote is on that page after Unicode NFKC, dash/quote folding and whitespace
  normalization. Search text, then raw_text. A match only in raw_text passes
  with a "parser lost this text" warning.
- print counts per type, split and company
Fixtures use obviously fake companies. Never put fake data in questions.jsonl.

## 8. QUALITY, SECURITY, TESTS
Security
- Secrets only from environment / .env (gitignored). Commit .env.example.
- Postgres bound to 127.0.0.1, default host port 5433 so it does not clash with
  another Postgres on 5432. Parameterized SQL only.
- Before parsing: check %PDF- signature, configurable max size and page count.
- Logs contain doc_key, job id, stage, durations and error codes. Never document
  text, credentials or database URLs. Truncate stored error messages.
- .gitignore: PDFs, cache, verification, .env. Commit only source URLs.

Tests
- Real PostgreSQL through Testcontainers for all DB tests, using the same image
  as compose. Never mock the database. Fake only docling and the embedder.
- unit: numbers, tables, chunking, quality, manifest, fingerprints, eval schema.
- integration: every constraint; upgrade/downgrade/upgrade; alembic check;
  idempotency; rollback on failure mid-insert keeps the old version; re-chunk
  without re-parse; two workers never share a job; expired lease recovery; stale
  token rejected; poison PDF isolation; graceful shutdown;
  kill -9 of the worker also ends its parse child.
- slow: real docling and bge on small PDFs generated with reportlab, including
  corrupt, encrypted, blank and two-window files.
- CI on every PR: lockfile check, ruff check, ruff format --check, mypy strict,
  unit + integration, separate slow job with cached models. Minimal permissions.

Code: type everything, small functions, comments only for non-obvious reasons,
no unused options or "for later" code.

## 9. STEPS (stop after each)
Every verify ends with the full, unfiltered `uv run pytest`, so a -k filter earlier in
the command cannot hide a failure.
1 Skeleton + CI. CLAUDE.md: short rules, commands, link to this spec. The slow CI
  job is added with the first slow test.
  Verify: uv run ruff check . && uv run mypy src
          && docker compose up -d --wait && uv run pytest
2 Schema + migration. Rewrite 0001 in place on a new branch. Leave the old Postgres
  16 volume (filinglens_pgdata) alone. List every existing test that is removed or
  changed, and why.
  Run `uv run alembic downgrade base` before EACH edit to 0001, while the file still
  matches the database. Alembic compares only revision ids, so a database already at
  0001 would silently keep the old tables. Ask the owner before recreating any database.
  alembic check needs an upgraded database and ignores CHECK constraints by default:
  turn on alembic.ext.checkconstraint_byname (compares names only). It does not
  compare partial-index conditions either, so tests must cover both.
  Verify: uv run pytest tests/integration && uv run alembic upgrade head
          && uv run alembic check && uv run pytest
3 Manifest. Include the uppercase symbol rule (section 5).
  Verify: uv run filinglens manifest check && uv run pytest
4 BENCHMARK, HARD STOP. The owner supplies one real annual report and the pages of
  its consolidated statements before this step starts. Measure seconds per page,
  peak memory, failed pages; compare window sizes, FAST vs ACCURATE tables, thread
  counts; show 5 tables beside the PDF; estimate the full corpus. Write only
  measured numbers to docs/benchmarks.md. The owner chooses the settings.
  - Use infy-ar-fy2026, PDF pages 280-319, for the 40-page tests. Balance sheet 285-286,
    profit and loss 287-288, cash flow 294-295.
  - Each run gets a fresh child under the memory limit, with Postgres running.
  - First run: 20-page windows, ACCURATE, 4 threads, OCR off.
  - Then change one thing at a time on the same 40 pages: FAST, 8 threads, 10-page
    windows. Try 40-page windows only if the 20-page peak leaves room.
  - If a run exceeds the limit, lower docling's max_pages_in_flight (default 8)
    before shrinking windows: docling documents that it bounds peak memory
    whatever the document length.
  - Record memory after every window (to see growth) and the machine's lowest free
    memory. Finish with one run over the whole report.
  Verify: uv run python scripts/bench_parse.py data/pdfs/<doc_key>.pdf
          && uv run pytest
5 Child-process parsing, cache, quality checks, bounding box validation. Confirm when
  docling really leaves a table cell without a box.
  Verify: uv run pytest -k "parsing or quality" && uv run pytest
6 Numbers and tables, cell validation. A table's title, basis and unit may come after the
  table in the extracted text (seen on infy-ar-fy2026 PDF pages 285-286). Use position on
  the page, not text order.
  Verify: uv run pytest -k "numbers or tables" && uv run pytest
7 Chunking. Verify: uv run pytest -k chunking && uv run pytest
8 Embeddings, pipeline, atomic storage.
  Verify: uv run pytest -k "pipeline or embedding" && uv run pytest
9 Worker, ingest, stats, sample-tables. Run 3 pilot companies twice.
  Verify: uv run filinglens ingest && uv run filinglens stats && uv run pytest
10 Eval format + validator.
  Verify: uv run filinglens validate-evals && uv run pytest
11 Full 20-company run (the owner starts it) and docs.
  Verify: every check in section 11, then uv run pytest

## 10. DOCS
README (setup, database, ingestion, measured results), docs/design.md,
docs/evals.md (format and labelling rules), docs/benchmarks.md, and
docs/problem.md with headings only.
ADRs, each with context, rejected options, consequences and what would change
the decision: 0001 one Postgres; 0002 docling in a child process with cached
windows; 0003 one-page chunks with exact offsets; 0004 identity and fingerprints.
Explain why, not what the code already says.

## 11. DONE WHEN
- 20 companies, at least 98% of documents indexed, each failure documented
- page rows equal page_count for every indexed document
- 100% of chunks satisfy the offset invariant (SQL check on real data)
- 0 chunks above 450 tokens
- second ingest adds 0 rows to every table
- kill -9 mid-run recovers with no duplicate or partial document
- a chunk-setting change re-indexes with 0 docling calls
- the owner's 400-cell table audit is published (target 95% or higher)
- the owner's 100 questions pass validate-evals
- CI is green and a fresh clone works from the README alone

## 12. ALWAYS STOP AND ASK IF
- step 4 shows memory failure, bad tables or an impractical run time
- the schema needs to change
- a new dependency seems necessary
- a test can only pass by weakening it
- you would delete data, rewrite Git history or run something irreversible

## 13. APPROVED CHANGES (2026-12-28)
Each rule is stated in the section named; this list records why.
- Migration 0001 is rewritten in place (4, 9): no database holds data, and Postgres 17
  cannot read the Postgres 16 volume. The old volume and Git history stay untouched.
- Downgrade before each edit to 0001, and freeze it once step 2 is merged (4, 9): Alembic
  would otherwise treat a database with the old tables as up to date.
- Every verify ends with the full test run (9): the first step 2 filter selected only 7 of
  129 integration tests and skipped every constraint test.
- One committed spec; working rules live in CLAUDE.md. The older plan is removed.
- Manifest location, columns and symbol consistency rule (5): the draft left them open.
- pypdfium2 is a direct dependency from its first use (2): the code imports it, so it
  must not rely on docling installing it.
- numeric_recall also counts header and footer text (5): three header or footer numbers
  would otherwise flag any page with fewer than 60 numbers.
- The parse child exits with its parent, proven by a kill -9 test (5, 8): tested on
  Linux, a spawned child otherwise survives.
- All docling models are pinned by commit hash and part of parse_fingerprint (5): results
  could otherwise change without a version change.
- RapidOCR is named explicitly and its model files are fingerprinted (5): documents with
  ocr_enabled would otherwise fail to parse once artifacts_path is set.
- alembic upgrade head runs before alembic check, with CHECK names compared (9).
- torch and torchvision are direct dependencies (2): a test lock without them resolved
  18 NVIDIA/CUDA packages; with them, none.
- The benchmark starts at 20-page windows, and the child limit is 6 GB of RAM plus swap
  (5, 9): the machine has 11 GB of RAM and 8 GB of swap, shared with Postgres.
- Host port 5433 (8).
- A table chunk must be on the same document and page as its table (4): a foreign key on
  table_id alone let a chunk cite a table from another page or filing.
- Money, multiplier and page size columns reject NaN and Infinity (4): > 0 alone does not.
- The manifest check rejects a symbol that is not uppercase (5, 9): the database CHECK for
  it was removed when 0001 was rewritten.
- Bounding box and cell shapes are validated in code, in steps 5 and 6 (4, 5, 9): the
  database only checks for an object or an array.
- Bounding boxes use named fields l, t, r, b (4, 5): the draft did not define the format,
  and a bare list of four numbers does not say which number is which.
- A cell without a box is kept with a null bbox and flagged if it holds a number (4, 5, 9):
  dropping it would lose a value, and an invented box would cite the wrong place.
- bbox and metrics must be JSON objects (4): SQLAlchemy stores Python None as JSON null by
  default, and NOT NULL accepts that.
- A page whose size cannot be read is stored with null sizes and parse_failed (4, 5): one
  corrupt page would otherwise fail the whole document or force an invented size.
- PDFs are saved by hand, never downloaded by the project (5): the owner's decision.
- Step 4 uses infy-ar-fy2026, PDF pages 280-319 (9): the owner supplied the report and the
  pages of its consolidated statements.
- Step 6 finds a table's title, basis and unit by position on the page (9): on
  infy-ar-fy2026 PDF pages 285-286 they come after the table in the extracted text.
