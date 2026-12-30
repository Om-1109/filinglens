# Design of phase 1

This page explains why ingestion works the way it does. The rules themselves are in
[phase1-spec.md](phase1-spec.md), the measurements in [benchmarks.md](benchmarks.md), and the four
largest decisions in [adr/](adr).

## The goal decides the design

A later phase answers questions with a page and an exact quote, or says "not found". A wrong number
with a confident citation is worse than no answer. Three rules follow from that:

1. **Everything can be traced to a place in the PDF.** Pages keep the PDF's own page index. Chunks
   are exact pieces of the stored page text. Table cells keep their boxes.
2. **Nothing is guessed.** An unknown unit is stored as unknown, "-" is not zero, and a number that
   cannot be read is stored as unread, with the characters that were printed.
3. **Doubt is stored, not hidden.** Failed pages, damaged tables and unproven numbers stay in the
   database with a flag or a reason. A later phase can skip them, and a person can count them.

## The path of a filing

manifest → job → parse → quality checks → tables → chunks → vectors → one transaction

- **The manifest is written by a person.** Company, period and address of a filing are facts that a
  program would have to guess from the PDF. The sha256 pins the file.
- **Parsing is slow, uncertain and separate.** It runs in a child process with limits, and its
  results are saved every 20 pages ([ADR 0002](adr/0002-docling-in-a-child-process.md)).
- **Quality checks, tables and chunks are pure functions.** They need no database, no files and no
  model, so they are tested with small made-up pages in milliseconds.
- **The slow work happens before the transaction.** Otherwise one transaction would stay open for half
  an hour. All its locks would be held that long, and Postgres could not remove old rows meanwhile.
- **A filing is replaced as a whole.** A query sees the old version or the new one. A reader that needs
  several queries has to run them in one `REPEATABLE READ` transaction, or else a filing can change
  between two of them.

## Two readings of the same page

docling finds paragraphs and tables, but it sometimes drops a number, or puts it into the wrong row.
Nothing in its output shows that. The PDF itself also says which words stand where, without any
structure. FilingLens uses the second reading to check the first one:

- For each page it counts how many of the printed numbers docling returned (`numeric_recall`).
- For each table value it asks whether the printed words prove the characters, the row, the column,
  the section and the unit. A value is unchecked until all of that is proven, and each missing proof
  is stored as a reason.

The first version worked the other way round: a value was fine unless a rule objected. Reviews kept
finding wrong numbers that no rule had thought of. With the logic turned around, a case that nobody
thought of ends as "unchecked" and not as "right". The price is high: on both reports most numbers
are unchecked, many of them although they are right.

What this does not cover: both readings come from the same PDF. If its text layer is wrong, both are.

## Money is never a float

Values are `NUMERIC` in the database and `Decimal` in Python, and the printed characters are kept
beside them. The unit is stored with its multiplier, but the value is not multiplied: a person can
compare it with the page, and a wrongly read unit can be corrected without touching the number.

## Text for people, prefix for the model

The model needs the headings to understand a row, but a citation must not quote words from another
place. So headings, title and unit go into a prefix that is embedded and never quoted
([ADR 0003](adr/0003-one-page-chunks.md)).

## Why a queue for so few filings

A report takes many minutes, so something will go wrong while it runs: a crash, a full memory, a
closed laptop. A job in the database says what is done and what is not:

- A worker borrows a job for five minutes and keeps renewing that lease while it works. If it dies,
  the lease ends and the next worker takes over. Nobody has to notice or clean up.
- The transaction that stores a filing also checks the lease and finishes the job. So a worker that
  was frozen and lost its job cannot write over newer rows.
- Only errors that can go away are tried again, later and at a random moment: a timeout, a full memory,
  a lost connection. A damaged PDF fails at once, and so does a fault in the program: the next try
  would give the same result.

This is one table and a few queries, not a new server ([ADR 0001](adr/0001-one-postgres.md)).

## Doing nothing twice

A second `ingest` adds no rows. Fingerprints decide what has to be done again
([ADR 0004](adr/0004-identity-and-fingerprints.md)): a new chunk size reads the saved pages and takes
minutes, a new docling version parses everything again and takes much longer.

## What phase 1 leaves open

- There is no search, so nobody has measured yet whether the chunks are good for answers. The owner's
  questions in [evals.md](evals.md) are the first step to that.
- Vectors have no index. It is built when there are searches to measure it with.
- Scanned pages are not read. The manifest check refuses `ocr_enabled`, and pages without a text
  layer get a flag.
- Known limits of the table rules and of the chunks are listed in [benchmarks.md](benchmarks.md).
