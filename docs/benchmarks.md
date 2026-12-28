# Benchmarks

Only measured numbers. The one estimate is marked as an estimate.

## Parsing (step 4, 2026-12-28)

**Chosen by the owner:** accurate tables, 4 threads, 20-page windows, OCR off, 6,144 MB limit.

**Machine:** Intel i5-13420H, WSL2 with 10.7 GB of RAM and 8 GB of swap. No GPU used.
**Software:** docling 2.159.2, torch 2.16.0+cpu, Python 3.12. No NVIDIA package in uv.lock or in
the environment.
**Models:** loaded from local copies; a run with networking disabled worked.
- layout: docling-project/docling-layout-heron at `8f39ad3c0b4c58e9c2d2c84a38465abf757272d8`
- tables: docling-project/docling-models at `fc0f2d45e2218ea24bce5045f58a389aed16dc23`

**Document:** infy-ar-fy2026, 383 PDF pages. OCR off. Each run used a new child process with a
6,144 MB limit, one run at a time, with Postgres and two containers of another project running.

### Speed and memory

| Pages | Tables | Threads | Window | Seconds per page | Peak RAM + swap | Failed pages | Tables found | Model load |
|---|---|---|---|---|---|---|---|---|
| 280-319 | accurate | 4 | 20 | 5.69 | 2,280 MB | 0 | 62 | 5.1 s |
| 280-319 | accurate (repeat) | 4 | 20 | 5.75 | 2,408 MB | 0 | 62 | 5.5 s |
| 280-319 | fast | 4 | 20 | 2.81 | 2,286 MB | 0 | 62 | 5.3 s |
| 280-319 | accurate | 8 | 20 | 6.54 | 2,400 MB | 0 | 62 | 5.0 s |
| 280-319 | accurate | 4 | 10 | 5.89 | 2,191 MB | 0 | 62 | 5.3 s |
| 1-383 | accurate | 4 | 20 | 4.06 | 2,725 MB | 0 | 491 | 4.7 s |

- Seconds per page leaves out model load, which includes importing docling.
- Failed pages: the first version of the parser could not see a failed page, because docling
  returns it as an empty one, so its counter proved nothing. The zeros were checked again from
  the saved results. A failed page has no content, and in the 40-page runs every page has some.
  In the full run only page 1 has none; it has no text in the PDF, and docling reported no error
  when it was parsed again with the corrected parser.
- Peak is the kernel's highest RAM figure for the child plus its swap. No run used swap.
- The full run took 1,554 s. Memory after each window stayed between 1,805 and 2,247 MB.
- The lowest memory left on the machine was 6,797 MB in the 40-page runs and 7,419 MB in the
  full run. Postgres used 37 MB while idle.
- The table cells had the same text in the same places with 4 threads, 8 threads, 10-page
  windows and the repeat run.

### Table quality: fast against accurate

Pages 280-319, 62 tables. The truth is the PDF's own text layer, read with pdfium. Each of the
1,658 numbers that stand free on their line must be alone in its cell, in the row and column of
its neighbours, and in the row of its printed label. Years and footnote marks are not counted.

| | Fast | Accurate |
|---|---|---|
| Wrong numbers | 118 (7.1%) | 37 (2.2%) |
| Tables with a wrong number | 9 | 5 |
| Numbers in no cell | 0 | 0 |
| Words docling dropped | 2 | 5 |

37 of the 62 tables differ. Compared with the page images: accurate is right in 15, fast in 10,
both are acceptable in 6, both are wrong in 6. (First reported as 11 and 5: on page 302 fast
marks the first data row, 814 and 293, as a header, so that table is wrong in both.)

| PDF page | Numbers checked | Wrong, fast | Wrong, accurate |
|---|---|---|---|
| 287 profit and loss | 66 | 4 | 0 |
| 289 changes in equity | 48 | 23 | 16 |
| 290 changes in equity | 39 | 28 | 0 |
| 291 changes in equity | 53 | 14 | 3 |
| 292 changes in equity | 51 | 30 | 5 |
| 298 | 15 | 3 | 0 |
| 301, second table | 32 | 2 | 0 |
| 312 | 65 | 2 | 0 |
| 315, second table | 26 | 12 | 0 |
| 316 | 9 | 0 | 9 |
| 319, first table | 4 | 0 | 4 |

Same check on the full accurate run: it flags 185 of 9,793 numbers in 27 of 491 tables. 138 share
a cell with other text and 44 are not in the row of their printed label. The flagged tables were
then compared with the page images:

| Flagged tables | Tables | Numbers |
|---|---|---|
| Really wrong | 15 | 121 |
| Bar charts and a graphic read as tables (pages 37, 122) | 4 | 20 |
| Correct, flagged by mistake | 8 | 44 |

A second rule found 4 more wrong numbers, so at least 125 of 9,793 are wrong (1.3%).

### Structure

- **Page numbers:** docling returns original PDF page numbers in every window. All 382 pages with
  text match the text layer of the PDF page with the same number, 363 of them after the first
  window. Page 1 has no text.
- **Box origin:** text blocks and tables use bottom left, table cells use top left.
- **Cells without a box:** 0 of 21,859 cells. Where a table position is empty, docling returns no
  cell at all.
- **Rotated pages:** 81 of the 383 pages are stored with a 90 degree rotation. docling's boxes are
  on the page as shown; pdfium's text boxes are on the unrotated page.
- **Repeated text:** docling returned 257 text blocks on 12 pages that repeat the table cells
  under them, 96 of them on page 123. The parser now drops them. Counted by applying its rule to
  the saved full run; a new run of pages 121-140 dropped 132, on pages 123 and 132.
- **Boxes outside the page:** none in the full run, with 1 point of tolerance.
- **Overlapping cells:** 14 of 491 tables have two cells that cover the same position.
- **Dropped words:** in the full run docling logged 46 dropped words in 19 tables.

### Follow-up questions

**1. Is any of the 46 dropped words a number?** Yes, 12, and all 12 are the same: the "31," of
"March 31," in a column heading. No amount and no year was dropped. All are still in the PDF text
layer. Pages: 251, 257, 258 (4 times), 259, 340 (twice), 341 (3 times).

**2. Can the position check run on every table?** Yes. It needs only the PDF's words and docling's
boxes, and took under 20 seconds for all 491 tables.
- It flags all 44 wrong-row numbers, but the 44 were found by this same check, so that proves
  little. They are on pages 213 (22), 214 (4), 289 (15) and 356 (3).
- It missed at least 4: 111 and 551 on page 227, and 3,600 and 37,608 on page 356. Each sits
  beside the label printed below it. A stricter rule (the row's label must not start below the
  number) finds all 4. That rule was written after seeing them, so it needs a second report.
- Correct tables flagged by mistake: 0 by the row rule and 8 by the "shares a cell" rule (pages
  66, 97, 100, 149, 189, 194, 204, 275), such as a postal code inside an address. The stricter rule
  also flags 4 correct numbers on page 168, in a table that has another real error.
- 788 numbers (8%) have no label on their line or in their row, so no row rule can judge them.
  They are unchecked, not correct.
- Rotated pages: 7 of their 123 tables are wrong, against 8 of 368 on normal pages.

**3. What was wrong where fast was right and accurate was not?** Of the 10 tables, 2 have wrong
numbers (316 and the first on 319). In the other 8 every number is in the right place, but words
in headings or labels are not:

| PDF page | Problem in accurate | Can it change the meaning? |
|---|---|---|
| 313 | "Amortized cost" became "cost"; "Amortized" moved to the next heading | Yes, the metric |
| 303, second table | "To be completed in" is lost | Yes: the table above it has the same columns for the age of projects |
| 299, second table | (511) keeps only "on intangible assets" of "Deferred tax liabilities on intangible assets" | Yes, the metric |
| 314 | "Fair value measurement at end of the reporting period using" is scrambled; Level 1, 2, 3 stay | Unlikely |
| 319, third table | "31," is in the 2025 column | No, both years stay |
| 299, first table | One heading is split over two rows | No |
| 286, 288 | Job titles mixed up in signature blocks | No numbers |

**Year:** in the full run 4,048 numbers stand under a printed year, and none is in the column of
another year. For 13 the year is unclear, because 2026 and 2025 share one cell: pages 316 (9) and
319 (4).

**Numbers marked as headers:** accurate marks 8 values as column headers (6 on page 289, 2 on page
213). The wrong-number counts above do not include this error.

### Estimate for 18,000 pages

At 4.06 seconds per page: 20.3 hours, plus about 5 seconds of model load per document. This
assumes that other reports look like this one; only one report was measured.
