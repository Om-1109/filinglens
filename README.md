# FilingLens

Cited question answering over the filings of Indian listed companies: annual reports, quarterly
results and earnings call transcripts. The goal is an answer with its page and exact quote, or a clear
"not found".

**Status:** phase 1 of 5, ingestion. FilingLens reads PDFs, checks its own tables against the printed
page, and stores text, numbers and vectors in Postgres. There is no search and no answering yet.

## What makes it different

- **Every piece of text can be traced.** Each chunk is an exact piece of one PDF page, proven by a
  database query for all chunks.
- **Numbers are checked, not trusted.** Tables are read by a model, and models make mistakes. A number
  counts as checked only if the words printed on the page prove its value, row, column, section and
  unit. Everything else is stored with the reason why not.
- **It survives crashes.** A killed run goes on where it stopped, and a filing is replaced in one
  transaction or not at all.

## Setup

You need Linux or WSL2, [uv](https://docs.astral.sh/uv/), Docker with Compose, about 11 GB of RAM and
10 GB of free disk space. A GPU is not needed.

```bash
uv sync --locked              # Python 3.12 and all libraries, the CPU version of torch
cp .env.example .env          # settings; the defaults fit the next step
make db-up                    # Postgres 17 with pgvector on 127.0.0.1:5433
uv run alembic upgrade head   # creates the tables
make check                    # lint, types and tests; needs Docker, takes about 3 minutes
```

If port 5433 is taken, change it in `.env` in both places: `POSTGRES_PORT` and
`FILINGLENS_DATABASE_URL`.

## Ingestion

FilingLens downloads no filings. Save each PDF yourself as `data/pdfs/DOC_KEY.pdf` and describe it in
[data/manifest.csv](data/manifest.csv). The `source_url` of a line says where its PDF comes from.

```bash
uv run filinglens manifest check   # --write-hashes fills the sha256 of new lines
uv run filinglens ingest           # reads and stores everything that is not stored yet
uv run filinglens stats            # what is in the database now
```

The manifest pins each filing to one file by its sha256. If your PDF is another version, the check
stops you. A filing that you do not have needs its line removed from your copy of the manifest.

- **First run:** it downloads the models (about 630 MB), then needs about 25 minutes
  per annual report of 400 to 600 pages on a computer with 6 cores.
- **Stopping:** Ctrl+C gives the job back. The next `ingest` goes on at the first missing 20 pages.
- **Second run:** it adds nothing, unless a setting, a library version or the manifest changed.
- **Errors:** a damaged PDF fails alone, and the others go on. `ingest --retry-failed` tries it again.
- **Memory:** run one `ingest` or `worker` at a time on a computer with 11 GB of RAM.

Other commands:

```bash
uv run filinglens worker                   # goes on with waiting jobs, without reading the manifest
uv run filinglens sample-tables --seed 1   # a page with stored tables beside the PDF
uv run filinglens validate-evals           # checks evals/questions.jsonl
```

## Measured results

Two annual reports of fiscal 2026, on a computer with 6 cores and 11 GB of RAM. The table rules were
written on the first one and then run on the second one without a change.

| | Infosys | HDFC Bank |
|---|---|---|
| Pages, failed | 383, 0 | 629, 0 |
| Parsing | 1,342 s | 1,538 s |
| Numbers read from tables | 9,101 | 7,456 |
| of these checked | 3,335 (36.6%) | 2,363 (31.7%) |
| Chunks, all exact pieces of their page | 1,737 | 2,555 |
| Everything after parsing: tables, chunks, vectors, storing | 73 s | 94 s |

- **Checked is not the same as correct.** Claude compared 100 random checked numbers of the second
  report with the page: all 100 values are right, but 6 have a wrong label, heading or unit. A check by
  a person is still open.
- **Most numbers are unchecked**, many of them although they are right. None of the 293 numbers in the
  main statements of HDFC Bank is checked. [docs/benchmarks.md](docs/benchmarks.md) says why.

All numbers, and how they were measured, are in [docs/benchmarks.md](docs/benchmarks.md).

## Documents

- [docs/design.md](docs/design.md): why it is built this way
- [docs/adr/](docs/adr): the four largest decisions, with what was rejected
- [docs/evals.md](docs/evals.md): the format of the evaluation questions and how to label them
- [docs/phase1-spec.md](docs/phase1-spec.md): the exact rules
