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
4 agent and promise tracker, 5 UI. Phase 5 must escape source_url when showing it as a
link: the manifest check accepts any printable characters after http(s)://.
Phase 1 delivers: manifest, parsing, tables, chunks, embeddings, storage,
worker, CLI, eval format and validator, docs, CI.
Forbidden in Phase 1: search queries, BM25, HNSW, tsvector, FastAPI, LLM calls,
auth, UI, caching of answers, tables not listed in section 4.

## 2. STACK
Python 3.12, uv with committed lockfile, Pydantic v2, pydantic-settings,
SQLAlchemy 2, Alembic, psycopg 3, pgvector, docling, sentence-transformers,
CPU-only torch and torchvision through an explicit uv index
(https://download.pytorch.org/whl/cpu), docling-core, pypdfium2. PostgreSQL 17 with pgvector,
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
manifest.py, pdftext.py, parsing.py, safe_parsing.py, quality.py, numbers.py, units.py,
printed.py, tables.py, chunking.py, embedding.py, pipeline.py, worker.py, reports.py,
evalset.py, db/models.py, db/session.py.

- Only parsing.py imports docling. It converts output to frozen dataclasses in
  types.py: ParsedDocument, ParsedPage, TextBlock, TableBlock.
- pdftext.py reads the PDF's own text and words with pdfium. safe_parsing.py runs the
  child process, its limits and the window cache. It does not import docling, which only
  the child needs: importing it takes 384 MB, against 37 MB without it.
- quality, numbers, units, printed, tables and chunking are pure functions: no DB, no files.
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
unit_override null; unchecked_reasons text[] default '{}' (migration 0002).
  CHECK value is set if and only if value_kind = number.
  CHECK value is finite: > '-Infinity' and < 'Infinity'.
  CHECK unchecked_reasons <@ (row, column, section, unit, sign, duplicate, no_text_layer).
  <@ also rejects a null in the array. Section 14 explains each reason.
  CHECK only number, dash and not_available may have reasons.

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
- Reject ocr_enabled = true with an error that OCR is not supported yet, until OCR is built.
  The column stays, and must never be ignored.
- PDFs are saved by hand in a browser. The project never downloads filings.

Identity
- doc_key is the stable public identity, pinned to one sha256. A hash mismatch
  is an error. A revised filing is a new doc_key with supersedes set.
- Same sha256 under two doc_keys is allowed with a warning.
- PDF path is always data/pdfs/{doc_key}.pdf. Never read a path from the CSV.
- Hash the PDF again when parsing it, and fail the job on a mismatch: the file may have
  changed after manifest check.
- Removing a manifest line never deletes data. Report it as orphaned.

Fingerprints (sha256 of canonical JSON, computed, never typed by hand)
- parse_fingerprint: docling version, commit hash of every model docling uses
  (layout and table structure), parse options, window size, OCR flag,
  PARSE_CODE_VERSION. For OCR documents, also the OCR engine, its backend and the
  identity of its model files: commit hash, or sha256 of each file if there is none.
  Cache key together with the file sha256. It also holds the versions of docling-core,
  docling-ibm-models, docling-parse, opencv-python-headless, pypdfium2, torch, torchvision and
  transformers, which read the PDF or run the models, and the tolerance for boxes at the page edge.
- index_fingerprint: parse_fingerprint, table and chunk settings, embedding model
  name + revision, INDEX_CODE_VERSION, and the versions of sentence-transformers and tokenizers.
  The settings are read from the modules: every public number written in capitals.
- Skip a document when its stored index_fingerprint matches. A second ingest run
  must add 0 rows to every table, including ingestion_jobs.

Parsing
- One child process per document (multiprocessing "spawn").
- Pin every docling model to a commit hash. In docling 2.159.2 the layout model
  defaults to branch "main" and the table model to a hard-coded tag (v2.3.0), so
  download each model at its hash and point docling's artifacts_path there.
- Settings, chosen by the owner after step 4: ACCURATE tables, 4 threads, 20-page
  windows, OCR off, 6144 MB limit. docs/benchmarks.md has the measurements.
- Parse fixed page windows with docling page_range. Save each window atomically (temp
  file, then rename) under data/cache/. A retry resumes at the first missing window.
- A cache file starts with the sha256 of its content. A file that is cut off, changed or
  holds other pages is ignored and its window is parsed again.
- Hash the PDF at the start and again after each window, before saving that window.
- Verify that page numbers in later windows are original PDF page numbers.
- The parent loop renews the lease, checks a per-window timeout, and reads the
  child's memory from /proc. It kills the child on timeout or memory limit.
- Child memory = VmRSS + VmSwap. RSS alone looks small once pages are swapped out.
- Memory limit: FILINGLENS_PARSE_MEMORY_LIMIT_MB, default 6144. Budget for an 11 GB
  machine (10.7 usable): child 6, Postgres 1, worker with bge 1, system and Docker
  1.5, spare 1.2. Measured: a child peak of 2.7 GB on a 383-page report (step 4) and 3.6 GB
  on a 629-page one (step 6), and 0.9 GB for the worker with bge (step 8).
- Other limits, all settings: 900 s without a finished window, 200 MB, 2,000 pages.
- The first download of the models (about 500 MB) is not timed, because its speed depends on
  the network. A stopped download goes on in the same folder at the next try.
- The child exits when its parent dies, even on kill -9. Otherwise it keeps running
  and holds its memory.
- OCR is DEFERRED and always off. manifest check rejects ocr_enabled = true until then.
  - Reason: the planned engine, RapidOCR with its torch backend, does not work with the
    locked versions (docling 2.159.2, rapidocr 3.10.1, torch 2.16.0). torch refuses to load
    RapidOCR's three model files, because they are in an old file format.
  - Alternative: RapidOCR with its onnxruntime backend. It needs onnxruntime as a new
    dependency, so the owner's approval, and it is not tested here.
  - Whichever is built: name the engine and backend explicitly, never docling's automatic
    choice, and put its model files in artifacts_path. Once that path is set, docling does
    not download them and raises FileNotFoundError.
- Carry the last heading across windows. Flag tables touching a window edge.
- Convert every bounding box to top-left origin, PDF points. Check each box's
  own origin; do not assume text and table boxes match.
- A bounding box is {"l": left, "t": top, "r": right, "b": bottom}: numbers in PDF
  points, top-left origin. l < r, t < b, and the box lies within the page (width_pt,
  height_pt) with 1 point of tolerance on each side.
- If a text block or table breaks this rule, the page is parse_failed: leaving the block
  out would hide the loss. If only a cell breaks it, the cell is kept with a null bbox.
- Validate every bounding box against this rule in code (step 5). The database only
  checks that a table's bbox is an object and that a chunk's bboxes is an array.
- page_no is the 1-based PDF page index, not the printed number.
- Every page gets a row, even if parsing failed (flag parse_failed). Fail the
  document if more than 5% of pages failed. That error is temporary: a retry parses only
  the windows with a failed page again.
- A page failed if docling reports an error for it, does not list it as processed, or
  returns nothing for it although the PDF's text layer has text there or cannot be read.
  docling puts failed pages back into its document as empty pages, so an empty page alone
  proves nothing. A blank page that both libraries can read is not a failure.
- A file that pdfium or docling cannot open raises UnreadablePdfError, a permanent error.
  So does a file in which the two count a different number of pages: docling skips a page
  object it cannot find and numbers every later page one too low, without an error.
  If docling stops on a readable file, the error is not permanent.
- docling joins a paragraph that continues on another page, and converts the box of every
  part with the height of the page where it starts. Undo it with that height.
- If docling gives no usable page size (finite and above 0), flag the page parse_failed and
  store null for both width_pt and height_pt; never invent a size. pdfium's size is not used
  instead: pdfium makes up 612 x 792 if it cannot read one. Such a page stores empty text if
  none could be read, and has no tables or chunks, because its boxes cannot be checked.

Page text
- text = body blocks in reading order joined by newlines. Tables are rendered in
  place, one row per line, cells separated by TAB.
- Reading order is docling's with one repair, because docling can return the bottom of a page before
  the top of its right column: a block goes before an earlier one that it stands wholly above in the
  same columns. Blocks that docling returned one after the other in the same columns move together or
  not at all, so that no list is torn apart. A heading right over the earlier block stays with it. A
  page whose words are printed sideways keeps docling's order.
- Four or more dots in a row, from an entry of a table of contents to its page number, become "...".
- raw_text = text layer read with pypdfium2, independent of docling layout.
- Remove NUL characters before computing any offset.
- Drop a text block only if it lies inside a table's box and the cells under it hold all
  its words, counting repeats. docling returns such text twice when a picture covers the
  table. Count the dropped blocks per page.
- Running headers and footers stay out of text, but use raw_text when looking
  for "Consolidated", "Standalone" and units. A header or footer that stands on one page only, its
  digits not compared, is no running one: it stays in text if it has a letter.

Quality checks
- numeric_recall = share of numeric tokens in raw_text also present in the body, header and
  footer text together, counting repeats. Null if raw_text has no numbers. Headers and
  footers are included because text leaves them out on purpose; comparing with text alone
  would flag good pages.
- A number is left out of numeric_recall only if its position is known and outside the visible
  page, such as in a printer's file name. One with an invalid position counts. raw_text itself
  stays the full text layer. pdfium can join a page number to the text after it ("214" and
  "2." become "2142."), so numbers are read from its words, which are split by position.
- low_text: docling returned fewer than 50 characters, spaces not counted.
- window_edge: the table is the last body block of a window's last page, or the first of a
  window's first page. The document's own start and end do not count.
- Page flags: low_text, parse_failed, numeric_loss (recall < 0.95), ocr_used (deferred
  with OCR), image_table (docling found a table but no rows in it, as in a scanned table
  with OCR off). Such a table is not stored, because n_rows and n_cols must be above 0, and
  the document does not fail.
- Table flags: no_header, window_edge, possible_continuation, ragged_grid,
  missing_cell_bbox (a cell with a number has no bounding box), and those of section 14:
  dropped_words, dropped_number, misplaced_number, unchecked_numbers, merged_values,
  overlapping_cells, signature_block, changed_number (the PDF prints another sign or brackets).
- Do not merge tables across pages. Only flag them.
- Docling has no implemented table confidence score, so do not rely on one.

Tables and numbers
- cells is the source of truth. table_values is only an interpretation.
- Validate the shape of every cell, its bbox included, in code (step 6). The database
  only checks that cells is an array.
- A cell's bbox may be null. If docling gives no box for a cell, keep the cell and store
  null; never invent a box. In docling 2.159.2 this does not happen for the tables we store:
  its table model gives every cell a box. Only a table without rows gets a cell without one,
  and such a table is not stored (image_table). To locate that number on the page, fall
  back to the table's bbox. If a cell with a number has no box, add the table flag
  missing_cell_bbox.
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
  No overlap. A piece without a sentence end is split at a space, or else between two tokens.
- Table chunks hold whole rows. If one row is too long, shorten the prefix
  first, then split by columns and repeat the row label in the prefix.
- The heading path has the headings printed right after each other. It goes on over a page break, but
  not over a page that could not be parsed. docling does not say which heading is above which, so no
  deeper path is made up.
- For a table, its title found on the page replaces the path, unless a sentence right before the table
  names it: then the heading of that sentence is surer.
- A heading, unit line, caption or "... as follows:" right before a table belongs to the table's
  first chunk. That sentence is in the prefix of its other chunks.
- The prefix has at most 150 tokens. Parts are left out whole, never cut: first the outer headings,
  then the sentence, then the last columns, then the path.
- No column headings in the prefix if they may be wrong: for a column whose values have the reason
  column, for one with unparsed values in a table with the flag merged_values, and for a whole table
  with the flag misplaced_number.
- Every token of page.text is in exactly one chunk. A run over the limit is an error, never a cut.

Embeddings
- BAAI/bge-small-en-v1.5, pinned to a revision hash, 384 dims, normalized,
  batched, on CPU. No instruction prefix on passages.
- Raise an error on over-long input. Never allow silent truncation.
- The model is loaded from a local folder that is named after its commit, with
  local_files_only=True, so a run never asks the network. A slow test blocks the network.
- Texts of similar length are embedded together: a batch is padded to its longest text.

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
  Attempts with another fingerprint do not count.
- Lease 5 minutes, renewed at least every minute, including between embedding
  batches. Expired jobs with no attempts left become failed, and the next worker reports them.
- Backoff: random(0, min(900, 30 * 2^attempts)) seconds.
- Permanent errors fail at once: not a PDF, encrypted, hash mismatch, over
  limits. Temporary errors retry: timeout, memory, DB connection, an error of the operating system.
  Any other error is a fault of the program and fails at once.
- SIGINT/SIGTERM: stop claiming, kill the child, return the job to queued and
  give back the attempt. A final write that has begun is finished first. A second signal ends the
  process at once, and the job is free again when its lease ends. Two signals within half a second
  count as one: `timeout` and `uv run` both pass a signal on.
- A worker ends when no job is queued or running. It waits for jobs that are due later and for
  jobs of other workers, because nobody else would take over the job of a killed worker.
- If the lease cannot be renewed because the database is away, the work goes on: the token is
  checked before anything is written. At any other moment the worker waits up to 5 minutes for the
  database.
- The parse child is a new process and reads the code from the disk again. If its parse fingerprint
  is not that of the worker, nothing is parsed: the job is given back and the worker ends.
- error_message and the log never hold text of a filing. docling's own message can quote it, and
  Postgres repeats a refused row, so only their kind and the place in the code are kept. docling's
  log lines are dropped for the same reason.
- ingest commits the sync before it adds the jobs. The sync locks the documents, and adding a job can
  wait for a worker's final write, which needs its document: in one transaction this is a deadlock.
- Commands that only read run their queries in one REPEATABLE READ transaction, so that a filing
  cannot be replaced between two of them.
- One failed document never stops the others. Default is one worker. On an 11 GB
  machine run only one: two 6 GB parse children do not fit.

## 6. CLI
filinglens manifest check [--write-hashes]  (fills empty hashes only)
filinglens ingest [--company SYMBOL] [--retry-failed]  (manifest check, sync, enqueue,
                          drain; stops before sync if the check reports any error)
                          A filing whose last try with the same fingerprint failed is not
                          tried again without --retry-failed. At the end every filing of the
                          manifest that is not stored with this fingerprint is reported, and
                          the exit code is 1. A filing that left the manifest stays as it is,
                          with a warning. --company limits the new jobs and the report, not
                          the drain.
filinglens worker        (drain the queue only; exit code 1 if a job failed or is left)
filinglens stats         (per company + totals: documents, pages, chunks, tables,
                          values, unchecked numbers, failed jobs, flag counts,
                          unknown-basis tables)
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
- valid JSON and schema, no field twice; unique ids; doc_key exists; page within page_count
- answerable: expected_answer and at least 1 evidence item, no unanswerable_reason
- unanswerable: no evidence, null answer and numeric, reason required
- quote is on that page after Unicode NFKC, dash/quote folding and whitespace
  normalization. Search text, then raw_text. A match only in raw_text passes
  with a "parser lost this text" warning. A quote that begins or ends inside a
  number is not on the page.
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
  corrupt, encrypted, blank and two-window files. The first one and its CI job come in
  step 5.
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
  docling really leaves a table cell without a box. Hash the PDF again when parsing it:
  it may change after manifest check. Add the first slow test (real docling models on a
  small made-up PDF) and its CI job with cached models. Build the step 5 checks of
  section 14.
  Verify: uv run pytest -k "parsing or quality" && uv run pytest
6 Numbers and tables, cell validation. A table's title, basis and unit may come after the
  table in the extracted text (seen on infy-ar-fy2026 PDF pages 285-286). Use position on
  the page, not text order. Build the step 6 checks of section 14, then test them once on
  a report from another company, which the owner supplies.
  Verify: uv run pytest -k "numbers or tables" && uv run pytest
7 Chunking. Verify: uv run pytest -k chunking && uv run pytest
8 Embeddings, pipeline, atomic storage.
  Verify: uv run pytest -k "pipeline or embedding" && uv run pytest
9 Worker, ingest, stats, sample-tables. Run 3 pilot companies twice. ingest stops if
  manifest check reports any error: never sync rows whose PDF failed.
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
- The PDF is hashed again at parse time (5, 9): it may change after manifest check, and the
  stored pages would then belong to another file.
- ingest stops if manifest check reports any error (6, 9): check still returns the rows whose
  PDF failed, so syncing them would store a filing that cannot be used.
- Phase 5 must escape source_url (1): the check allows quotes and angle brackets in it.
- Parse settings are ACCURATE tables, 4 threads, 20-page windows, OCR off and a 6 GB limit
  (5): on 1,658 numbers fast got 118 wrong and accurate 37; 8 threads and 10-page windows
  were not faster.
- docling-core is a direct dependency (2): parsing.py imports it, the same reason as
  pypdfium2.
- The slow test with real models and its CI job move from step 4 to step 5 (8, 9).
- Failed pages, unreadable files, repeated table text, tables without rows and paragraphs
  across pages of different heights have rules (5): the step 4 code review showed that
  docling hides each of these cases.
- The checks in section 14 are approved (5, 6, 9, 14), with three changes by the owner: a
  number no rule can judge is unchecked, not correct; a table that lost heading or label
  words is flagged, because its metric may be wrong; and the rules must be tested on
  another company's report, because they were tuned on infy-ar-fy2026.
- OCR is deferred, and ocr_enabled = true is an error (5): torch 2.16 refuses the RapidOCR
  model files, and no filing needs OCR yet. If the flag were ignored, a scanned filing would
  be stored almost empty without a warning.
- pdftext.py and safe_parsing.py are added to the module list (3): the parent process would
  otherwise have to import docling.
- Limits of 900 s per window, 200 MB and 2,000 pages, and low_text below 50 characters (5).

Added 2026-12-30, after the review of step 6:
- A value is unchecked until the page proves every part of it (14). Before, a number was checked
  unless one of many rules found a fault, and the review found wrong units, sections and headings
  that no rule looked for.
- Migration 0002 adds table_values.unchecked_reasons (4): the table flag alone does not say which
  number is doubtful, or why.
- A number without a clear unit is unchecked too (14): 51 without "crore" or "%" is no fact.
- The reason duplicate (4, 14): if two numbers have the same description, nothing tells a reader
  which one is meant, even if the report itself prints the label twice.
- printed.py is added to the module list (3). It holds what the PDF prints; tables.py what
  docling claims.
- The 5% rule also holds for short documents (5): under 20 pages, one failed page fails the
  document.

Step 7 (2026-12-30, chosen by Claude in the long run, open for the owner's review)
- The page text changes (5): on infy-ar-fy2026 docling returned the bottom of some pages before the
  top of their right column, called a question at the top of a page a header, and filled whole
  chunks with the dots of the table of contents. The parsed pages in the cache stay valid.
- The section titles of a table (row_path) are not in the prefix (5). They are in the text of the
  chunk that has the title row. docs/benchmarks.md counts the chunks that begin inside a section.

## 14. CHECKS FOR STEPS 5 AND 6 (APPROVED 2026-12-28; STEP 6 REWRITTEN 2026-12-30)
The counts come from one report, infy-ar-fy2026 (docs/benchmarks.md). No check moves or repairs
a number.

Step 5, words and positions
- Rotated pages: 81 of 383 pages are stored turned by 90 degrees. Turn pdfium's word boxes
  to the page as shown before comparing them with docling's boxes; the checks below depend
  on it. Test 90, 180 and 270 degrees with made-up PDFs, because only 90 was seen.
- Dropped words: compare the words printed inside each table's box with the words in its
  cells and in the text blocks over it. If any is missing, flag the table dropped_words.
  This includes words lost from a heading or label: the table's metric may then be wrong.
  If a missing word has a digit, add dropped_number too. The words stay in raw_text.
  Each word docling returned accounts for one printed word, whole words only, so "1,500" does
  not excuse a lost "500". Words that the two libraries only split differently are matched.
  Seen: 46 words in 19 tables, counted by docling's matcher. The check flags 20 tables for 36
  words, 10 of them for a number. It leaves out marks without a letter or digit, and words that
  docling put in another cell of the table or in a text block over it. One flag is a false
  alarm (page 132): pdfium cannot read the "fi" of "Process-specific".

Step 6, tables and numbers
docling's cells are a claim. The PDF's own words and their places are the evidence.

- A value is unchecked until the page proves every part of it. Each part without proof is one of
  its unchecked_reasons. No reason means checked: the page agrees with every part. It does not
  mean that a person has confirmed it, so no output may call it correct.
  - row: its whole label is printed on its line, and nothing of another row is. No proof: a label
    that lost a word, ends in the middle ("Loans to", an open bracket), goes on in the next row or
    covers several rows with values; an empty label column; another text between label and number;
    a line whose numbers are stored in two rows.
    docling can join a title to the label above or below it, so several printed lines are one
    label only if they start at the same edge and either the next line can only be the rest (a
    small letter, an open bracket, a remark in brackets), or the lines are closer to each other
    than to other rows and the line had no room for the next word.
  - column: a whole heading of this column alone is printed over it, in the nearest header, and no
    other text is. No proof: a heading that lost a word, is missing beside other headings, or
    stands nearer to another column; a heading of its line that is in no cell.
  - section: every title over it surely applies, each is printed between the rows it is stored
    between, and none is lost, also not in the label above it or in the heading of the labels.
  - unit: its own unit, or the unit of the whole table, is printed and clear. Only a number needs
    a unit; a dash or NA does not.
  - sign: the PDF prints exactly its characters, and beside them no sign or word that is in no
    cell. A lost minus sign may stand at the left edge of the column.
  - duplicate: the table has another value with the same section, label and heading.
  - no_text_layer: the page has no words to compare with.
- A number that the page contradicts is unparsed, with its raw_value kept.
  misplaced_number: only labels of other rows are on its line, or its label starts below it, or
  another year or only headings of other columns are printed over it, or docling marked it as a
  header. changed_number: the PDF prints it with another sign or with brackets.
  A dash or NA that is contradicted stays what it is, with the reason.
- unchecked_numbers flags a table with an unchecked number. The count per document is saved in the
  job's metrics. stats counts the stored values themselves.
- A section title is stored in row_path only for the rows that surely belong to it: until the
  indentation ends, until the title's own total ("Total expenses"), or until the next title in the
  middle of the table. After that the section is unsure, so the title is left out and the numbers
  get the reason section. Indentation is measured on the printed words, not on docling's boxes.
- Values that are lost without a sign would be the worst case, so these are kept as unparsed:
  two numbers in one cell, a number that shares its cell with words of a label or heading, a
  header cell with two years side by side (merged_values); a number that overlaps another cell
  (overlapping_cells); a value that is no plain number, such as "45 days", "2.5x" or a lone mark.
- Signature blocks: if a table has "DIN" or "Membership No." beside a job title, and no
  amounts, flag signature_block and write no table_values. Treat docling's document_index (a table
  of contents) the same way.

Units
- unit_override is the unit of a value's own cell, row, section or column: "%", "per share",
  "shares", "number", a measure such as "days", or a unit of money as printed. It wins over the
  unit of the table. NULL means that the table's unit applies.
- It is "unknown" if the text speaks of a unit, or may count something ("Permanent employees"),
  but does not say clearly what the unit of the value is; if row and column disagree; or if the
  currency sign in the cell does not fit.
- The table's unit counts only if it is printed for the whole table: alone on top of it, over its
  labels ("Particulars (₹ in crore)"), in its title, or at most 30 points above it. A line for the
  whole page ("unless otherwise stated") counts if the table has none and no table stands between.
  Two different units, half a unit or one that is not understood leave it unknown. The part after
  "except" is not the unit.
- Unit and basis are never carried over from another page. (Owner, 2026-12-28.)

Other rules
- basis needs evidence from a heading, a running header, the table's own header or the note
  "form an integral part of the ... statements". A sentence that mentions a basis is none.
  A basis printed over some of the columns only leaves the table's basis unknown.
- possible_continuation: the heading says "contd.", or the table opens its page and the page
  before ends with a table of as many columns. no_header: no header text over the values.
  ragged_grid: the rows with values do not all have the same number of values.
- A column of serial numbers (Sl. No.) is reference, like a Note column, below its own heading.
- A header applies until the next header. A row with a label and only values is no header, even if
  docling marks it: its values are unparsed. So is a labelled line of numbers that look like years
  below the header.
- 411,28,14,745 is good grouping: only the crores may have three digits. A number with a
  leading zero, such as a director's number, is unparsed.
- A cell outside the grid or with an impossible box is a permanent error.

Test on a second report (step 6)
- The rules were tuned on infy-ar-fy2026, so its results do not show that they are reliable.
- Finish the rules first, then run them unchanged on an annual report from another company.
  Compare what they flag, and a sample of what they do not flag, with the page images.
- Report the results in their own section of docs/benchmarks.md, never mixed with infy's:
  wrong numbers caught, wrong numbers missed, correct tables flagged, numbers unchecked.
- Do not tune the rules on that report before its results are written down. If they change
  afterwards, it no longer counts as an independent test.
- Until then, do not call the rules reliable anywhere.

Open item, not to be built yet
- The owner may give the page ranges of the consolidated and the standalone statements of each
  document in the manifest, so that fewer tables have an unknown basis. To be decided after the
  test on a second report.

Not covered: a header whose words are all kept but joined to the wrong column, such as
"Amortized" on PDF page 313. The overlap flag happened to catch that one.
