# FilingLens: notes for coding agents

Cited Q&A over Indian listed companies' filings. **Current phase: 1, ingestion only.**
No search, LLM calls, FastAPI or UI in this phase. The one source of truth is
[docs/phase1-spec.md](docs/phase1-spec.md): read the sections for the step you are on.
Section 9 lists the steps, section 13 the approved changes.

## Commands
- `make install`: `uv sync --locked`
- `make check`: ruff lint + format check, mypy --strict, unit + integration tests (as in CI)
- `make test-slow`: slow tests (real docling + bge)
- `make db-up` / `make db-down`: local Postgres 17 + pgvector on 127.0.0.1:5433
- Add dependencies with `uv add` (dev: `uv add --dev`), in the step that first uses them.

## Working rules
- Build ONE step of section 9 at a time, each on its own branch. Do not start a step until
  the owner has approved the previous one.
- After each step: run its verify command, show the real output, explain the step in at most
  6 simple bullets, list limitations, then STOP.
- Never commit, push, merge or open a PR unless asked. Conventional Commits.
- Never claim something works unless you ran it. Never invent benchmark numbers.
- Never write or suggest eval questions or answers, and never write findings in
  docs/problem.md. The owner does both.
- Check the installed library's source or official docs before using an API you are unsure
  about. If a library behaves differently from the spec, stop and say so.
- Stop and ask in every case listed in section 12 (schema change, new dependency, weakened
  test, anything destructive).
- Use built-in Claude Code tools only: no plugins, skills, custom agents or MCP servers,
  except /plan, /code-review and /security-review.
- Do not reread large files without a reason.
- Never stop or change containers or volumes that belong to other projects.
- Never commit secrets, .env, PDFs, or data/pdfs, data/cache and data/verification.
- Test fixtures use clearly fake companies and data.

## Invariants (do not break; details in sections 4 and 5)
- `page_no` is the 1-based PDF page index, not the printed page number.
- For every chunk: `page.text[char_start:char_end] == chunk.content`. A chunk never crosses a page.
- Embedded text (prefix + content) is at most 450 bge tokens, special tokens included.
- Remove NUL characters from page text before computing offsets.
- Money and table values are `NUMERIC` / `Decimal`, never float. Always keep `raw_value`.
- Never guess a unit or basis. Unknown means NULL or `unknown`. "-" is never zero.
- `period_end` comes from the manifest. Never derive it from fiscal_year.
- No instruction prefix on embedded passages.
- Parse and embed with no transaction open, then write a document in ONE transaction.
- Skip a document only when its stored `index_fingerprint` matches.
- Permanent errors fail a job at once. Only temporary errors are retried.
- Run one worker at a time on an 11 GB machine. The parse child must exit with its parent.

## Settings
App settings use the `FILINGLENS_` prefix (see .env.example).
