# FilingLens ingestion phase: plan (M1–M8), final (approved)

## Starting state and cleanup
- The repo has no commits; origin is Om-1109/filinglens. uv 0.14, Python 3.12, Docker and gh are all installed.
- Delete: package.json, package-lock.json, node_modules/. Nothing else.
- Keep but gitignore: .mcp.json and .claude/settings.local.json (it's your machine-local Claude config).
- One commit directly on main: .gitignore + a short README. Every later change goes through a branch and a PR (feat/m1-skeleton … docs/m8-docs).

## Working rules
- I stop after every milestone with the verify command, the expected output and the key decisions.
- Before writing code against a library I check its current docs (docling, pgvector-python, testcontainers, sentence-transformers). Versions are pinned in uv.lock.
- CPU-only torch is installed from the PyTorch CPU index via `[tool.uv.sources]`, both locally and in CI.
- Enum-like columns are `text` + CHECK rather than PG ENUM, so adding a value later is a one-line migration.
- All PKs are `bigint GENERATED ALWAYS AS IDENTITY`. Every table gets `created_at timestamptz NOT NULL DEFAULT now()`.

## M1 Skeleton
- src/filinglens/, tests/, pyproject (ruff, mypy --strict, pytest markers `slow` and `db`), Makefile, .env.example (DATABASE_URL, FILINGLENS_TEST_PDF), CLAUDE.md, docker-compose.yml with pgvector/pgvector:pg16.
- CI runs ruff, mypy and the non-slow tests, with a uv cache. .gitignore covers data/raw/, .env, .mcp.json, *.pdf and node_modules/.
- Save the final approved plan as docs/plans/weeks5-6.md.

## M2 Schema (Alembic; tests on Testcontainers Postgres)
- Migration 0001 runs `CREATE EXTENSION IF NOT EXISTS vector`. Tests check upgrade → downgrade → upgrade.
- companies
  - id bigint PK
  - ticker text NOT NULL UNIQUE, CHECK ticker = upper(ticker)
  - name text NOT NULL
  - sector text NULL
- documents
  - id bigint PK
  - doc_key text NOT NULL UNIQUE
  - company_id bigint NOT NULL FK companies(id) ON DELETE RESTRICT
  - doc_type text NOT NULL CHECK IN (annual_report, quarterly_result, transcript)
  - fiscal_year smallint NOT NULL CHECK BETWEEN 2000 AND 2100
  - quarter smallint NULL CHECK BETWEEN 1 AND 4
  - CHECK: annual_report requires quarter IS NULL; quarterly_result requires quarter IS NOT NULL; transcript allows either
  - period_end date NOT NULL (source of truth; never derived from fiscal_year)
  - source_url text NOT NULL
  - file_name text NOT NULL
  - sha256 char(64) NULL, UNIQUE (constraint uq_documents_sha256), CHECK sha256 ~ '^[0-9a-f]{64}$'. Set only inside the content transaction.
  - page_count int NULL CHECK > 0
  - pipeline_version text NULL
  - CHECK sha256, page_count and pipeline_version are all NULL (row created at enqueue, no content yet) or all NOT NULL
  - ingested_at timestamptz NULL
- pages
  - id bigint PK
  - document_id bigint NOT NULL FK documents ON DELETE CASCADE
  - page_no int NOT NULL CHECK >= 1 (physical PDF page)
  - text text NOT NULL (canonical page text, tables included, NUL-free)
  - possibly_scanned boolean NOT NULL DEFAULT false
  - UNIQUE (document_id, page_no)
- chunks
  - id bigint PK
  - document_id bigint NOT NULL; page_no int NOT NULL
  - FK (document_id, page_no) → pages(document_id, page_no) ON DELETE CASCADE, so a chunk must sit on a real page
  - chunk_index int NOT NULL CHECK >= 0, UNIQUE (document_id, chunk_index)
  - heading text NULL (kept apart from text; holds the repeated table headers for continuation chunks)
  - text text NOT NULL CHECK length > 0
  - char_start int NOT NULL CHECK >= 0; char_end int NOT NULL
  - CHECK char_end > char_start AND char_length(text) = char_end - char_start
  - token_count int NOT NULL CHECK BETWEEN 1 AND 512 (special tokens and heading included)
  - embedding vector(384) NOT NULL
  - tsv tsvector GENERATED ALWAYS AS (setweight(to_tsvector('english', coalesce(heading,'')),'A') || setweight(to_tsvector('english', text),'B')) STORED
  - GIN index on tsv; btree on (document_id, page_no). No HNSW index.
- extracted_tables
  - id bigint PK
  - document_id bigint NOT NULL; page_no int NOT NULL; FK (document_id, page_no) → pages ON DELETE CASCADE
  - table_index int NOT NULL CHECK >= 0, UNIQUE (document_id, page_no, table_index)
  - caption text NULL
  - cells jsonb NOT NULL CHECK jsonb_typeof(cells) = 'array' (raw rows of cell strings)
  - char_start int NOT NULL, char_end int NOT NULL, CHECK char_end > char_start: where the table's rendered text sits in pages.text
- table_rows
  - id bigint PK
  - table_id bigint NOT NULL FK extracted_tables ON DELETE CASCADE
  - row_index int NOT NULL CHECK >= 0
  - column_index int NOT NULL CHECK >= 0
  - UNIQUE (table_id, row_index, column_index)
  - metric text NOT NULL
  - period_raw text NOT NULL (header exactly as printed; empty string if the header is blank)
  - period_end date NULL
  - period_type text NOT NULL DEFAULT 'unknown' CHECK IN (quarter, half_year, nine_months, full_year, point_in_time, unknown)
  - basis text NOT NULL DEFAULT 'unknown' CHECK IN (consolidated, standalone, unknown)
  - value numeric NULL (unconstrained NUMERIC; NULL when parsing fails or the cell is "-")
  - raw_value text NOT NULL (always kept)
  - currency text NULL CHECK IN (INR, USD, other). NULL if not stated.
  - unit text NULL CHECK IN (ones, thousand, lakh, crore, million, billion, percent, per_share, count). NULL if not stated. The value is stored in its stated unit, not scaled.
  - unit_raw text NULL (unit text exactly as printed, e.g. "₹ in crore")
  - currency and unit are never guessed
  - page_no int NOT NULL (copy of the table's page; the app sets it)
  - btree on metric
- ingest_jobs
  - id bigint PK
  - document_id bigint NOT NULL FK documents ON DELETE CASCADE
  - status text NOT NULL DEFAULT 'queued' CHECK IN (queued, running, succeeded, failed)
  - attempts int NOT NULL DEFAULT 0 CHECK >= 0
  - max_attempts int NOT NULL DEFAULT 5 CHECK > 0, plus CHECK attempts <= max_attempts
  - next_run_at timestamptz NOT NULL DEFAULT now()
  - locked_until timestamptz NULL; locked_by text NULL (claim token: worker id + uuid for each claim)
  - last_error text NULL; updated_at timestamptz NOT NULL DEFAULT now()
  - Partial UNIQUE (document_id) WHERE status IN (queued, running): at most one active job per document
  - Partial index on (next_run_at) WHERE status IN (queued, running), used by the claim query

## M3 Manifest loader
- Columns: doc_key, ticker, company_name, sector, doc_type, fiscal_year, quarter, period_end, source_url, file_name.
- Each row is checked with a Pydantic model: doc_type in the allowed set, the quarter/doc_type rule, ISO period_end, http(s) URL, a doc_key unique within the file, consistent company_name/sector per ticker, and that file_name exists under data/raw/.
- All errors are collected with their CSV line numbers and raised together in one ManifestError.

## M4 Parse and chunk
- docling converter with OCR off (option name to be confirmed in the docs). Pages below a char threshold get possibly_scanned = true and are reported. They are never skipped.
- One canonical text per page, built from docling's items in reading order, tables included. Each table is rendered as plain text rows ("cell | cell | cell") in its reading position, and its span is recorded in extracted_tables.char_start/char_end.
- NUL characters (\x00) are removed while the page text is built, before any offset is computed. A test checks that no page text contains NUL.
- The chunker works on bge tokenizer offset mappings, stays inside one page, and fits within 512 tokens including specials and the heading.
- When a table spans several chunks, every continuation chunk gets the table's column header row in heading, never in text. Its tokens count toward the 512 limit.
- Invariant tested for every chunk, table chunks included: page.text[char_start:char_end] == chunk.text.
- Number parser: 1,23,456.78, (123) as negative, "-" as NULL, and units lakh/crore/million. The period parser fills period_end/period_type only when unambiguous, otherwise NULL/unknown.
- Basis, currency and unit are taken per row from the table's caption, header or column labels only. Anything not stated stays unknown/NULL. unit_raw keeps the printed text.

## M5 Embed, store, retry
- An Embedder protocol with two implementations: BgeEmbedder (batched, normalized, no query instruction on passages) and FakeEmbedder (deterministic, for tests).
- Parsing and embedding happen outside the DB, while a heartbeat thread on its own connection extends locked_until every lease/3. The heartbeat's UPDATE matches on id + locked_by + attempts + status = running. If it updates 0 rows, the lease is lost and the worker stops early.
- Content transaction, in this order:
  1. SELECT the job row FOR UPDATE.
  2. Check that status = running and that locked_by and attempts still equal this worker's claim. If not, roll back and raise LeaseLost.
  3. Delete the document's old pages, chunks and tables, then insert the new ones.
  4. Set sha256, page_count, pipeline_version and ingested_at on the document.
  5. Mark the job succeeded and commit.
- Skip if the file's sha256 and the pipeline_version both match what is stored. Replace if pipeline_version differs.
- Same doc_key but the PDF changed: log a warning naming the old and new sha256, then replace the content.
- Same PDF under two doc_keys: a pre-check finds the other doc_key and raises DuplicatePdfError("<file> has the same sha256 as <other doc_key>"). If a race gets past the pre-check, the IntegrityError on uq_documents_sha256 is mapped to the same error.
- Claim: one transaction with two statements.
  1. Reap: running jobs whose lease has expired and whose attempts >= max_attempts become failed, with last_error "lease expired on final attempt N/M (last worker X); presumed crashed".
  2. Claim with SKIP LOCKED: jobs that are (queued and due) or (running with an expired lease), and that have attempts < max_attempts. The claim sets running, attempts + 1, a new locked_by token and locked_until = now() + lease.
- Errors fall into two classes:
  - Permanent: PermanentIngestError subclasses DuplicatePdfError, SourceFileMissingError, CorruptPdfError and EncryptedPdfError. The job is marked failed at once, whatever attempts are left, with last_error "permanent: <ErrorClass>: <message>".
  - Temporary: everything else (DB connection drops, timeouts, unexpected exceptions). The job is requeued with exponential backoff and full jitter, or marked failed with last_error "temporary, attempts exhausted N/M: <message>" once attempts reach max_attempts.

## M6 CLI (Typer)
- `ingest [--doc-key] [--ticker] [--limit]` prints the time per document and a final added/skipped/failed count.
- `stats` prints, per company: documents, pages, chunks, tables, rows, failed jobs and possibly-scanned pages. `show-chunk <id>` prints the chunk with its page context.

## M7 Eval schema and validator
- Pydantic model for evals/questions.jsonl; evidence is doc_key + page_no + quote, never chunk ids.
- Checks: unique ids, known doc_keys, page within page_count, the quote appears on that page after normalization, and unanswerable questions have no evidence. Fixtures use clearly fake data; questions.jsonl ships empty.
- Normalization runs on both the quote and the page text: NFKC; curly quotes ‘ ’ “ ” become ' and "; the dashes – — ‒ ― and the minus sign − become -; whitespace is collapsed.

## M8 Docs
- docs/design.md with a mermaid diagram, README v0 with no invented numbers, ADRs 0001–0003.

## Tests
- Every test you listed lives in the milestone it belongs to. Fast tests use FakeEmbedder, and two-worker tests use two real connections.
- New tests:
  - An exhausted job with an expired lease is marked failed, and a queued job is still claimed in the same cycle.
  - Worker A loses its lease, B claims and succeeds, then A's content transaction raises LeaseLost and writes nothing.
  - A changed PDF under the same doc_key logs a warning and replaces the content.
  - A duplicate PDF under another doc_key raises DuplicatePdfError.
  - A table split across chunks keeps the offset invariant and repeats its headers in heading.
  - Page text never contains NUL.
  - Quote normalization handles NFKC, curly quotes and dashes.
  - Each permanent error (duplicate PDF, missing file, corrupt PDF, encrypted PDF) marks the job failed on its first attempt, with no retry and a clear last_error.
  - A temporary error is retried with backoff and fails only after max_attempts.
- The slow synthetic test builds a tiny PDF at test time. The slow real-PDF test reads FILINGLENS_TEST_PDF and skips with a clear message if the variable is unset or the file is missing.
