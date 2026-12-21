# FilingLens: notes for coding agents

Cited Q&A over Indian listed companies' filings. **Current phase: ingestion only.**
No LLM API calls, retrieval, FastAPI or UI in this phase. The full plan is in
docs/plans/weeks5-6.md.

## Commands
- `make install`: `uv sync --locked`
- `make check`: ruff lint + format check, mypy --strict, fast tests (what CI runs)
- `make test-slow`: real docling + bge model tests
- `make db-up` / `make db-down`: local Postgres 16 + pgvector via Docker Compose
- Add dependencies with `uv add` (dev: `uv add --dev`). Never hand-edit versions.

## Workflow rules
- One milestone per branch and PR. Stop after each milestone for review.
- Conventional Commits. No placeholder messages.
- Never commit secrets, .env, PDFs or anything under data/raw/.
- Check current library docs (especially docling) before using an API. Do not guess.
- Never write or suggest eval questions. evals/questions.jsonl belongs to the owner.
- Test fixtures use clearly fake companies and data.

## Invariants (do not break)
- `page_no` is the physical PDF page, starting at 1, not the printed page number.
- For every chunk: `page.text[char_start:char_end] == chunk.text`. A chunk never crosses a page.
- A chunk is at most 512 bge tokens, counting special tokens and any heading. The heading is
  stored separately from text.
- Remove NUL characters from page text before computing offsets.
- Money and table values are `NUMERIC` / `Decimal`, never float. Always keep `raw_value`.
- Never guess a unit, currency, basis or period. Unknown means NULL or `unknown`.
- `period_end` from the manifest is the source of truth. Never derive it from fiscal_year.
- The bge query instruction is for queries only, never for passages.
- Parse and embed outside the DB transaction, then write a document in ONE transaction.
- Skip if sha256 and pipeline_version both match. Otherwise replace that document's content.
- Permanent errors fail a job at once. Only temporary errors are retried.

## Stack
Python 3.12, uv, Pydantic v2, pydantic-settings, SQLAlchemy 2, Alembic, docling,
sentence-transformers (BAAI/bge-small-en-v1.5), Typer, ruff, mypy --strict, pytest,
Testcontainers, GitHub Actions, Postgres 16 + pgvector. PyTorch is CPU-only, from the
`pytorch-cpu` index in pyproject.toml.

## Settings
All environment variables use the `FILINGLENS_` prefix (see .env.example).
