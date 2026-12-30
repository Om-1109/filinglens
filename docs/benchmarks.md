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

**Numbers marked as headers:** accurate marks 18 values as column headers (16 on page 289, 2 on page
213). The wrong-number counts above do not include this error. Corrected in step 6: this line said
8, because the script had cut its list to 6 for each table.

### Estimate for 18,000 pages

At 4.06 seconds per page: 20.3 hours, plus about 5 seconds of model load per document. At the
3.40 seconds of the step 5 run below: 17.0 hours. This assumes that other reports look like this
one; only one report was measured.

## Safe parsing (step 5, 2026-12-28)

All 383 pages of infy-ar-fy2026 through `parse_document`, on the same machine and with the same
settings and models as above. The parent was stopped with `kill -9` partway, then started again.

| | Step 5, both tries | Step 4 full run |
|---|---|---|
| Total time | 1,342 s (256 + 1,086) | 1,558 s |
| Seconds per page, without model load | 3.40 | 4.06 |
| Model load | 2.3 s and 2.5 s | 4.7 s |
| Peak RAM + swap of the child | 2,689 MB | 2,725 MB |
| Failed pages | 0 | 0 |
| Tables | 491 | 491 |

- The total includes about 30 s of work on the sixth window that the kill threw away. Why this
  run was faster was not examined.
- No swap was used. The parent used at most 132 MB. The lowest memory left on the machine was
  7,336 MB.
- The slowest window took 116 s (pages 221-240). The limit is 900 s.

### Kill and resume

- The parent was killed 30 s after the fifth window (pages 81-100) was saved. The child was gone
  0.01 s later, and no temporary file was left.
- The second try started at page 101. The five saved windows kept the same content and time stamp.

### Compared with the step 4 full run

- The same: all 383 pages and their sizes, 491 tables, 21,859 cells (text, place in the table,
  header marks and boxes) and 6,827 text blocks.
- 257 text blocks on 12 pages are gone. These are the repeats of table text described above,
  which the parser has dropped since the step 4 review.
- Table boxes moved by at most 0.0002 points.

### Flags

| Flag | Count | Where (PDF page) |
|---|---|---|
| dropped_words | 20 tables, 36 words | 132, 167, 213, 237, 240, 251, 257, 258 (3), 259, 273, 302, 303, 314, 339, 340 (2), 341 (2) |
| dropped_number | 10 of these tables | 251, 257, 258 (3), 259, 340 (2), 341 (2) |
| window_edge | 5 tables | 100, 141, 180, 181, 340 |
| low_text | 2 pages | 1, 383 |
| numeric_loss | 0 pages | |

- Every dropped number is the "31," of "March 31," in a column heading, as in step 4.
- The flag on page 132 is a false alarm: pdfium cannot read the "fi" of "Process-specific".
- 381 pages have numbers. numeric_recall is 1 on 372 of them, and the lowest is 0.959 (page 258).
- To test the dropped-word rule, 1,400 numbers were deleted from table cells one at a time: 700
  that stand alone in their cell and 700 beside other words. The rule noticed all 1,400. This
  covers lost numbers only, not numbers in the wrong cell.

OpenCV was added to the parse fingerprint after this run. That does not change what is parsed.

## Numbers and tables (step 6, 2026-12-28)

infy-ar-fy2026 was parsed again for the new fingerprint, then read by `check_document` and
`interpret_tables`. The rules were written while looking at this report, so these results do not
show how they do on another one. That test is still to be done.

A code review on the same day found 23 faults in the first version of the rules. All are fixed.
"Before" below means the version that was reviewed.

- The new parse took 1,394 s with other work running beside it, so it is no speed measurement.
  No page failed. All text, cells and words are the same as in step 5. Table boxes moved by at
  most 0.0002 points.
- Reading all 491 tables takes about 6 s, `check_document` included.

### Values by kind

| Kind | Before | Now |
|---|---|---|
| number | 9,101 | 9,101 |
| of these, unchecked | 704 | 2,731 |
| dash | 2,770 | 2,770 |
| unparsed | 322 | 330 |
| not_available | 240 | 240 |
| reference | 107 | 107 |
| all | 12,540 | 12,548 |

- The 11 new unparsed values are cells such as "1,218 crore 47.8%" on page 37, which were lost
  before. 3 pieces of dates ("31,") are now part of their heading and no longer values.
- An unchecked number is kept, but something about it is not confirmed: its row, its column, its
  section or its heading. 30% of the numbers are unchecked now, 8% before.
- For 1,825 of the 2,731 the only reason is the section. Its title stands at the same left edge as
  the rows below it, and nothing on the page shows where the section ends. Before, such a title was
  given to all rows after it. On page 33 that put "Profit before tax" under "Exceptional items".
- Unit overrides of the numbers now: 1,028 "%", 757 a unit of money of their own row or column, 121
  "shares", 57 "per share" and 66 "unknown". Before, the 757 and the 66 were not marked.

### Tables by flag

A table can have several flags. 216 of the 491 have none (250 before).

| Flag | Before | Now |
|---|---|---|
| unchecked_numbers | 106 | 163 |
| possible_continuation | 66 | 66 |
| ragged_grid | 56 | 53 |
| no_header | 26 | 29 |
| dropped_words | 20 | 20 |
| merged_values | 16 | 16 |
| signature_block | 14 | 14 |
| overlapping_cells | 14 | 14 |
| dropped_number | 10 | 10 |
| misplaced_number | 7 | 7 (pages 47, 168, 213, 214, 227, 289, 356) |
| window_edge | 5 | 5 |
| document_index | 2 | 2 |
| changed_number (new) | - | 0 |

- changed_number means that the PDF prints the number with other brackets or another sign. docling
  made no such error in this report.
- One signature_block is a false alarm: the table on page 151. It has no numbers, so nothing is
  lost. The two on pages 101 and 105 are real and were missed in step 4.
- Step 4 counted 788 unchecked numbers, by the row only. It looked for a label in the first column
  only, and counted serial numbers and tables of contents too.

### Unknown units and bases

| | Tables | of these, with numbers | Numbers in them |
|---|---|---|---|
| No unit found | 298 | 186 | 5,025 |
| Unit found, but it has no multiplier: (In %), (In `), Amount in USD | 17 | 16 | 129 |
| Basis unknown | 461 (456 before) | 358 | 8,446 |

- The units of the tables are the same as before. The other 176 tables are in crore.
- 14 tables are consolidated (19 before) and 16 standalone. The 5 that changed are on pages 351 to
  355: the word "consolidated" stands over some of their columns only.
- Of the 461, 357 are on pages where neither word is printed and 17 on pages with both. The other
  87 are on pages with one of the words, but not in a place that says what the table is.
- 1,815 of the 5,025 numbers have a unit of their own row, column or cell (996 before).

### The wrong numbers of step 4

Step 4 found 121 wrong numbers in 15 tables, and 4 more on pages 227 and 356. Of these 125, 121
are unparsed and 4 are still stored as numbers, the same as before:

| PDF page | Number | Stored as | State | What went wrong |
|---|---|---|---|---|
| 123, second table | 100 | Total, "% to holders" | unchecked | It is the next column's; the cell beside it holds "27,48,596 100" |
| 213 | 54 | Changes in equity for the year | unchecked | It is the balance of April 1, 2025; docling joined the two labels |
| 213 | 2,076 | Changes in equity for the year | unchecked, **error not noticed** | The same |
| 168 | 2.85 | Board of Directors, female median pay | unchecked | Nothing: step 4 was wrong, the number is right |

**Known undetected error:** 2,076 on page 213 (Equity share capital) is wrong, and no rule notices
it. Before the fixes it was stored as a checked number. It is unchecked now, but only because the
end of its section is not visible. In another table the same error could pass as checked. It is the
"Balance as at April 1, 2025", but its row label is stored as "April 1, 2025 Changes in equity for
the year ended March 31, 2026". Cause: the right label is printed on two lines, and docling joined
the second line to the label of the next row. So "April 1, 2025" really is on the number's line and
in its row, and its column is right too. No rule can see this. The 54 beside it has the same error.

The column check found 10 wrong numbers that step 4 had missed. All are unparsed now:
- 9 on page 168, where docling put the headings one column off. For example, 47,630 women stood
  under "Median remuneration (in crore)".
- the "1" of "1 EUR = 105.47" on page 47, which stood under "Date of acquisition".

59 numbers that were not wrong are unparsed too. Most have a footnote mark, such as 10,117 (1), are
director numbers with leading zeros, or stand two in a cell. 11 of them, on page 37, were lost
before the fixes.

### Making errors on purpose

One error at a time was made in the cells of this report, as docling could make it. The words of the
PDF stay the same. The list of errors is the same for both versions. "Missed" means that a number is
still stored as checked although its place, sign, label, section or unit is now wrong. Some errors
change nothing that is stored, such as a lost unit line that is also read from the page itself. They
are in the last column.

Before the fixes:

| Error | Numbers | Caught (unparsed) | Unchecked | Missed | No effect |
|---|---|---|---|---|---|
| Number in the next row | 11,154 | 10,830 | 321 | 3 | 0 |
| Number in the next column | 8,588 | 8,575 | 13 | 0 | 0 |
| Two headings swapped | 13,250 | 10,626 | 2,596 | 28 | 0 |
| Brackets of a negative number lost | 951 | 0 | 25 | 926 | 0 |
| Brackets added to a number | 7,654 | 1 | 534 | 7,119 | 0 |
| Row labels swapped | 13,451 | 12,579 | 350 | 522 | 0 |
| One of several label cells swapped | 3,960 | 79 | 52 | 3,829 | 0 |
| Section title one row too low | 683 | 0 | 38 | 639 | 6 |
| Section title one row too high | 526 | 0 | 88 | 428 | 10 |
| Two section titles swapped | 3,584 | 0 | 265 | 2,883 | 436 |
| Unit lost in a heading | 2,757 | 0 | 275 | 552 | 1,930 |
| Unit moved to the next heading | 1,671 | 0 | 211 | 746 | 714 |
| Unit lost in a row label | 200 | 0 | 29 | 95 | 76 |
| Unit lost in a section title | 86 | 0 | 22 | 64 | 0 |
| "%" lost in the cell | 147 | 0 | 6 | 141 | 0 |

Now:

| Error | Numbers | Caught (unparsed) | Unchecked | Missed | No effect |
|---|---|---|---|---|---|
| Number in the next row | 11,154 | 10,833 | 321 | 0 | 0 |
| Number in the next column | 8,588 | 8,577 | 11 | 0 | 0 |
| Two headings swapped | 13,250 | 10,630 | 2,613 | 7 | 0 |
| Brackets of a negative number lost | 951 | 930 | 21 | 0 | 0 |
| Brackets added to a number | 7,654 | 7,578 | 76 | 0 | 0 |
| Row labels swapped | 13,451 | 12,926 | 525 | 0 | 0 |
| One of several label cells swapped | 3,960 | 79 | 3,881 | 0 | 0 |
| Section title one row too low | 683 | 0 | 683 | 0 | 0 |
| Section title one row too high | 526 | 0 | 526 | 0 | 0 |
| Two section titles swapped | 3,584 | 0 | 3,584 | 0 | 0 |
| Unit lost in a heading | 2,757 | 0 | 1,965 | 0 | 792 |
| Unit moved to the next heading | 1,671 | 0 | 1,669 | 2 | 0 |
| Unit lost in a row label | 200 | 0 | 200 | 0 | 0 |
| Unit lost in a section title | 86 | 0 | 86 | 0 | 0 |
| "%" lost in the cell | 147 | 0 | 147 | 0 | 0 |

- Part of the "unchecked" is no success of the checks: many of these numbers are unchecked without
  any error too. For example, 1,711 of the 3,584 numbers under swapped section titles were checked
  before the error was made.
- The first runs with the new errors still missed 957 numbers under swapped titles and 2 under a
  moved "%". A rule for the order of the titles was added for this. So the section results were
  used to improve the rules and are no independent test.
- Still missed: 7 numbers under swapped headings (pages 67, 299, 351 and 353), where docling cut the
  headings into pieces, and 2 on page 342, where "%" was added to a heading beside a "0.5%".
- For the first two rows, versions before the column check and the stricter row check missed 5,047
  column moves and 189 row moves.
- No number of this report has a loose minus sign, so losing one was tested only in the unit tests.

### Correct numbers that are flagged

An earlier version of this page said that no correct number was wrongly flagged. That was too strong:
- It counted only the numbers rejected as misplaced. There are 57, the same as before the fixes, and
  all are wrong: 47 of step 4's list and the 10 above.
- It holds for this report only. The review showed a layout where correct numbers were rejected: a
  table with a second header below its first rows. This report has only one such table, so it could
  not show the fault. It is fixed and has a test, but other layouts may have other faults.
- 59 correct numbers are unparsed for other reasons (see above).
- 2,728 numbers that are not known to be wrong are unchecked. It was 702 before the fixes.

These errors are simpler than docling's own, which can join cells or lose words. They were also made
in the report that the rules were written on. "Checked" does not mean "correct".
