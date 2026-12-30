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

## Numbers and tables (step 6, rules of 2026-12-30)

infy-ar-fy2026, read by `check_document` and `interpret_tables` from the parse of step 5. The rules
were written while looking at this report, so these results do not show how they do on another one.
The next section has the test on another company's report.

**What "checked" means:** the words printed on the page agree with every part of a number: its
characters, row, column, section and unit. No person has confirmed it. The owner's audit of 50
random checked numbers is **PENDING**. `uv run python scripts/value_audit.py infy-ar-fy2026` makes
the page for it and prints the counts below.

### Before and after the review

The first rules (2026-12-28) stored a number as checked unless one of them found a fault. A review
on 2026-12-30 found 224 checked numbers in this report that were wrong, or that a reader could not
tell apart. Now a number is unchecked until the page proves every part of it.

| | 2026-12-28 | 2026-12-30 |
|---|---|---|
| Numbers | 9,101 | 9,101 |
| Checked | 6,370 (70.0%) | 3,335 (36.6%) |
| Of the 224 found in the review, still checked | 224 | 0 |

The 224:
- 90 under headings that lost words, such as "As at March 2026" (pages 167, 220, 221, 231, 251,
  256, 258 and 314)
- 40 in crore and in US$ with the same description (page 16)
- 34 with a label that the report itself prints twice (pages 301, 302, 305 and 309)
- 18 totals under the section above them (pages 172, 173 and 176)
- 14 under a heading that lost its year (page 78)
- 13 numbers of employees stored as "%" (page 157)
- 12 numbers of shares under the line of another company (page 226)
- 3 with words of another row in their label (page 290)

The review was cut short, so there may be more wrong numbers that nobody has found.

### Values by kind

| Kind | 2026-12-28 | 2026-12-30 |
|---|---|---|
| number, checked | 6,370 | 3,335 |
| number, unchecked | 2,731 | 5,766 |
| dash | 2,770 | 2,770 |
| unparsed | 330 | 346 |
| not_available | 240 | 240 |
| reference | 107 | 107 |
| all | 12,548 | 12,564 |

Why numbers are unchecked. A number can have several reasons:

| Reason | Numbers | It is the only reason |
|---|---|---|
| unit | 3,038 | 1,549 |
| section | 2,570 | 971 |
| column | 1,168 | 557 |
| row | 1,093 | 256 |
| duplicate | 773 | 69 |
| sign | 7 | 2 |

- unit: mostly tables that go on from the page before. The unit is printed on the first page only,
  and it is never carried over.
- section: nothing on the page shows where the section ends, or a title may be lost.
- duplicate: another number of the table has the same section, label and heading.

### Tables by flag

A table can have several flags. 162 of the 491 have none.

| Flag | Tables |
|---|---|
| unchecked_numbers | 261 |
| possible_continuation | 66 |
| ragged_grid | 53 |
| no_header | 29 |
| dropped_words | 20 |
| merged_values | 17 |
| signature_block | 14 |
| overlapping_cells | 14 |
| dropped_number | 10 |
| misplaced_number | 8 |
| window_edge | 5 |
| document_index | 2 |

- changed_number is on no table: docling changed no sign or bracket in this report.
- One signature_block is a false alarm: the table on page 151. It has no numbers, so nothing is
  lost.

### Unknown units and bases

| | Tables | of these, with numbers | Numbers in them |
|---|---|---|---|
| No unit found | 298 | 186 | 5,025 |
| Unit found, but it has no multiplier: (In %), (In `), Amount in USD | 17 | 16 | 129 |
| Basis unknown | 461 | 358 | 8,448 |

- 14 tables are consolidated and 16 standalone. Of the 461, 357 are on pages where neither word is
  printed and 17 on pages with both.
- A number in a table without a unit can still have the unit of its own row, column or cell.

### The wrong numbers of step 4

Step 4 found 121 wrong numbers in 15 tables, and 4 more on pages 227 and 356. None of these 125 is
stored as checked. 121 are unparsed, and 4 are unchecked numbers:

| PDF page | Number | Stored as | Reasons | What went wrong |
|---|---|---|---|---|
| 123, second table | 100 | Total, "% to holders" | column | It is the next column's; the cell beside it holds "27,48,596 100" |
| 213 | 54 | Changes in equity for the year | row, column, section | It is the balance of April 1, 2025; docling joined the two labels |
| 213 | 2,076 | Changes in equity for the year | row, section | The same |
| 168 | 2.85 | Board of Directors, female median pay | column | Nothing: step 4 was wrong, the number is right |

The column check found 10 wrong numbers that step 4 had missed. All are unparsed:
- 9 on page 168, where docling put the headings one column off. For example, 47,630 women stood
  under "Median remuneration (in crore)".
- the "1" of "1 EUR = 105.47" on page 47, which stood under "Date of acquisition".

### Making errors on purpose

`uv run python scripts/move_tests.py infy-ar-fy2026` makes every possible error of 18 kinds, one at
a time, in the cells that docling returned. The words of the PDF stay the same. It counts all
numbers that are checked without the error and that the error touches, whatever their row. "Missed"
means that a number is still checked although its value, label, section, heading or unit is now
another one. A heading that lost only its unit words counts as the same if the number still has the
right unit.

| Error | Errors made | Numbers affected | Unparsed | Unchecked | Missed | Lost |
|---|---|---|---|---|---|---|
| "%" lost in the cell | 147 | 66 | 0 | 66 | 0 | 0 |
| Brackets added to a number | 8,074 | 2,883 | 2,881 | 2 | 0 | 0 |
| Number in the next column | 4,580 | 3,506 | 3,500 | 6 | 0 | 0 |
| Number in the next row | 5,884 | 39,320 | 4,689 | 34,631 | 0 | 0 |
| One of several label cells swapped | 833 | 985 | 6 | 979 | 0 | 0 |
| Row labels swapped | 2,684 | 10,209 | 5,230 | 4,979 | 0 | 0 |
| Section title and row label in one cell | 1,014 | 7,011 | 306 | 6,695 | 10 | 0 |
| Section title one row too high | 221 | 1,065 | 0 | 1,065 | 0 | 0 |
| Section title one row too low | 296 | 1,817 | 0 | 1,817 | 0 | 0 |
| Sign of a negative number lost | 1,027 | 454 | 454 | 0 | 0 | 0 |
| Two headings swapped | 1,248 | 5,654 | 4,351 | 1,303 | 0 | 0 |
| Two row labels in one cell | 4,276 | 40,732 | 4,870 | 35,862 | 0 | 0 |
| Two section titles in one cell | 174 | 1,064 | 0 | 1,064 | 0 | 0 |
| Two section titles swapped | 291 | 1,790 | 0 | 1,790 | 0 | 0 |
| Unit lost in a heading | 304 | 865 | 0 | 865 | 0 | 0 |
| Unit lost in a row label | 63 | 84 | 0 | 84 | 0 | 0 |
| Unit lost in a section title | 9 | 16 | 0 | 16 | 0 | 0 |
| Unit moved to the next heading | 100 | 727 | 0 | 727 | 0 | 0 |

- "Unparsed" means that the value was rejected, "lost" that the number is gone without a trace.
- The 10 missed ones are in 2 places, where two printed lines look exactly like one label:
  - page 167, 8 numbers: the title "Employees" stands as close to its first row, "Permanent", as
    the two lines of one label, and the column has no room for the next word.
  - page 168, 2 numbers: a remark below the table was joined to the end of the last label.
  In the report itself docling did not make these two errors.
- The three "in one cell" kinds were added at the end, because docling really joins two printed
  lines into one cell, as on pages 213, 227 and 290 of this report.
- Many of the "unchecked" numbers are unchecked because the whole table then has a doubtful section
  or label, not because the rules found the wrong cell.
- These errors are still simpler than docling's own. They were also made in the report that the
  rules were written on. "Checked" does not mean "correct".

### Corrections

Earlier versions of this page made these wrong claims:
- **"No rule can see" the 2,076 on page 213.** One can: numbers printed on one line are stored in
  two rows. This rule exists now, and the number has the reason row.
- **0 numbers missed when a section title is one row too low, one row too high or swapped.** That
  run counted only some of the rows that the error touches. With all rows counted, the rules of
  2026-12-28 missed 428, 66 and 6.
- **0 missed when row labels are swapped, and 2 when a unit moves to the next heading.** With all
  rows counted it was 11 and 13.
- **"This report has only one such table"**, with a second header below its first rows. There are
  more, on pages 16 and 176. On page 16 the second header was not noticed, which made the 40 wrong
  descriptions above.
- **"No correct number was wrongly flagged."** That counted only the numbers rejected as misplaced.
  59 correct numbers were unparsed for other reasons, such as a footnote mark, and most of the
  unchecked numbers are not known to be wrong.

### Small changes to the code

2,798 small changes were made to the rules, one at a time, such as `<` instead of `<=` or a word left
out of a pattern. The unit tests catch every change that alters a stored value of this report. They
do not catch 749 others, which alter nothing that is stored for this report. In another report some
of these could matter.

### Known limits of the rules

- "Checked" compares docling's cells with the words of the PDF. If the PDF's own text layer is wrong,
  the number is wrong too, and nothing shows it.
- Units and sections are never carried over from the page before. All numbers of a table that goes on
  without repeating its unit are unchecked.
- A row, section or heading that the reader knows from bold type or colour is not seen. Only words
  and their places are read.
- A title printed as close to its first row as the two lines of one label cannot be told from it.
- A label with a line break in the middle of a sentence is unchecked if the break has no visible
  reason. All rows below it then have the reason section.
- A heading that docling stretched over too many columns is not noticed if its line has no other one.
- "(US$ million)" alone over the last column counts for the whole table if no other unit is printed.
- A small number in a row that docling marked as a header can be left out.
- A header row without words, such as "2026 (1)", is taken for a row of values, and is unchecked.

## Test on another company's report (step 6, hdfcbank-ar-fy2026)

**Frozen rules:** commit `2e6931c`. This line was committed before the report was read for the first
time. The rules run once on it, and no rule is changed because of what it shows.

### Parsing

| | hdfcbank-ar-fy2026 | infy-ar-fy2026 (step 5) |
|---|---|---|
| Pages | 629 | 383 |
| Failed pages | 0 | 0 |
| Total time | 1,538 s | 1,342 s |
| Seconds per page, model load included | 2.45 | 3.50 |
| Peak RAM + swap of the child | 3,606 MB | 2,689 MB |
| Lowest memory left on the machine | 6,062 MB | 7,336 MB |
| Tables | 487 | 491 |
| Pages with low_text | 5 (625-629) | 2 |
| Pages with numeric_loss | 0 | 0 |

- The slowest window took 195 s (pages 381-400).
- 623 pages have numbers. numeric_recall is 1 on 619 of them, and the lowest is 0.963 (page 611).
- docling gave up on the structure of both tables of page 384, which are printed sideways. Each is
  stored as one empty cell. Their 144 numbers are in the text of the page, but not in
  `table_values`. Only the flag no_header hints at it.

### Values

| | hdfcbank-ar-fy2026 | infy-ar-fy2026 |
|---|---|---|
| Numbers | 7,456 | 9,101 |
| Checked | 2,363 (31.7%) | 3,335 (36.6%) |
| dash | 1,538 | 2,770 |
| unparsed | 675 | 346 |
| not_available | 123 | 240 |
| reference | 0 | 107 |
| Numbers that share their description with another number of the table | 1,968 | 775 |
| Tables with such numbers | 75 | 52 |

Why numbers are unchecked. A number can have several reasons:

| Reason | hdfcbank-ar-fy2026 | the only reason | infy-ar-fy2026 | the only reason |
|---|---|---|---|---|
| section | 3,217 | 881 | 2,570 | 971 |
| unit | 2,585 | 573 | 3,038 | 1,549 |
| duplicate | 1,943 | 203 | 773 | 69 |
| row | 1,694 | 270 | 1,093 | 256 |
| column | 1,662 | 189 | 1,168 | 557 |
| sign | 7 | 0 | 7 | 2 |

Two or more numbers with one description can only be checked if they are the same number. That
happens in 5 groups on pages 520, 521 and 525.

### Tables, units and bases

| Flag | hdfcbank-ar-fy2026 | infy-ar-fy2026 |
|---|---|---|
| none | 158 | 162 |
| unchecked_numbers | 248 | 261 |
| ragged_grid | 64 | 53 |
| no_header | 50 | 29 |
| dropped_words | 43 | 20 |
| merged_values | 30 | 17 |
| possible_continuation | 29 | 66 |
| misplaced_number | 18 | 8 |
| overlapping_cells | 14 | 14 |
| window_edge | 13 | 5 |
| signature_block | 7 | 14 |
| dropped_number | 4 | 10 |
| changed_number | 3 | 0 |
| document_index | 1 | 2 |

- Of the 372 tables with numbers, 124 have only checked numbers, 97 some and 151 none.
- 366 tables have no unit: 253 of them have numbers, 5,114 in all. 5 have a unit without a
  multiplier (4 with 114 numbers).
- The basis of 340 tables is unknown (239 with 5,080 numbers), 74 are consolidated and 73 standalone.

### Making errors on purpose

25,893 errors of the 18 kinds, 41,776 numbers affected: 17,370 were unparsed, 24,401 unchecked, 0 lost
and **5 missed**. All 5 are "Two headings swapped" on pages 391 and 392. One of the two headings is
printed on two lines, and the other one stands on a line of its own between them. The rule that looks
for a nearer heading only compares headings that are printed on the same line.

### 100 checked numbers against the page

**Checked by Claude, not by a person.** 100 of the 2,363 checked numbers were picked at random
(seed 20261230). A reviewer that did not know the code read each one from the image of its page, wrote
that down, and only then saw what is stored. Every case called wrong or unclear was looked at again.

| Part | Right | Wrong | Unclear |
|---|---|---|---|
| value | 100 | 0 | 0 |
| section | 100 | 0 | 0 |
| column | 99 | 1 | 0 |
| label | 95 | 2 | 3 |
| unit | 53 | 4 | 43 |

40 units are unclear only because the PDF's own text has "`" where the page shows "₹", so "(` crore)" is
stored. If that is accepted, 89 of the 100 numbers are right in every part, 5 are unclear and **6 are
wrong**:

| PDF page | Number | What is wrong | Why the rules did not see it |
|---|---|---|---|
| 308 | 4 | It is no value: the row "1, 2, 2.a, 3, 4, 5, 6" numbers the columns. Stored as 4 % of "1" | No rule knows such a row |
| 613 | 96.17 | The label is "2", but the row is the range from "2" to "5,000" | The second half of the range is read as a value of its own |
| 537 | 5.78 | The heading is "2026", without "Years ended March 31," above it | docling cut that heading into pieces over the inner columns. They are unchecked, the outer two are not |
| 362 | 422,628,768 | The unit is "in '000)", without the rupee sign | The PDF's text has "C" for the sign, which is taken for a word of the heading |
| 485 | 3,125.61 | The unit is "in crore)", without the rupee sign | The same |
| 617 | 15.50 | The unit is "per share", without the rupee sign | The PDF's text has "`" for the sign |

- With 100 numbers the true share of wrong ones can be anywhere from about 3% to 13%.
- The same five faults were then counted in all 2,363 checked numbers: 12 in rows that number the
  columns, 8 with half a range as their label, 10 under the cut heading of page 537, 111 with the cut
  unit and 25 per share without a currency. That is 166, or 7.0%. For 30 of them (1.3%) the
  description itself is wrong. The other 136 have the right scale, but no currency.
- Unclear: two numbers of hours with the unit "number" (page 175), a label without the words "Quarter
  ended" that stand over the labels (page 390), and two labels that end with the words of the next
  text column, as in "HDFC Sales Private Limited Subsidiary" (pages 486 and 559).
- The title and the period of a table are not part of "checked". One title belongs to another table
  (page 575). 43 of the 100 numbers have no year in their label, section, heading or title. For at
  least 18 of them the year is printed only in the text above the table, so nothing that is stored
  with the number says which year it is for.

### 40 unchecked numbers against the page

**Checked by Claude, not by a person**, in the same way, with 40 of the 5,093 unchecked numbers. This
shows whether the reasons are worth something.

| | Numbers |
|---|---|
| A part is wrong, such as another heading as the label | 17 |
| No part is wrong, but one is missing, such as the section or the unit | 14 |
| The label is right, but other rows have the same one | 2 |
| Right in every part, so unchecked without need | 7 |

The value itself is right for all 40.

The owner's audit of 50 other checked numbers is **PENDING**.
`uv run python scripts/value_audit.py hdfcbank-ar-fy2026` makes the page for it.

### What failed, and why

None of this was changed, because the rules were frozen. It is a list for later work.

- **None of the 293 numbers of the six main statements is checked** (pages 353-355 and 471-473). Their
  section titles start at the same edge as the rows below them, so nothing shows where a section
  ends. This alone is enough. On five of the six pages the unit is missing too: the PDF's text has a
  "C" for the rupee sign, and "(C in '000)" is not known as a unit line (pages 354 and 471), or
  docling put it into the heading of the last column, so it counts for that column only (pages 353,
  472 and 473). In infy-ar-fy2026, 170 of the 513 numbers of the same statements are checked.
- **Rows that number the columns** ("1, 2, 3, 4") are stored as values (pages 308 and 418).
- **A column named "Schedule"** is not known to hold references. Its 32 schedule numbers on four pages
  are stored as numbers, all unchecked.
- **A heading that docling cut into pieces** makes the columns below the pieces unchecked, but not the
  outer columns, which lost it completely (page 537).
- **Labels with several columns of text** are joined without a separator, and a range "from 2 to 5,000"
  keeps only its first number.
- **The rupee sign** is "`" or "C" in the text of this PDF. "`" is known as the sign, "C" is not, and the
  stored unit then has only a part of the printed one.
- **Tables printed sideways** get their column heading as the label (pages 385-388 and 552) or are lost
  as tables (page 384). The numbers of the former are unchecked.
- **Wide tables over 13 to 26 columns** without a header that docling knows are unchecked as a whole
  (pages 293-295 and 385-388).
- **Two swapped headings** can be missed if one of them is printed on two lines (pages 391 and 392).

## Chunks (step 7, 2026-12-30)

`uv run python scripts/chunk_report.py DOC_KEY` cuts a parsed report into chunks and checks them.
A chunk is a piece of one page. What is embedded is its prefix and its text, at most 450 tokens
together, special tokens included.

| | infy-ar-fy2026 | hdfcbank-ar-fy2026 |
|---|---|---|
| Pages | 383 | 629 |
| Chunks | 1,737 | 2,555 |
| of text | 1,173 | 1,987 |
| of tables | 564 | 568 |
| Time, without parsing | 1.3 s | 1.7 s |
| `page.text[char_start:char_end] == content` | 1,737 of 1,737 | 2,555 of 2,555 |
| Token count right and at most 450 | 1,737 of 1,737 | 2,555 of 2,555 |
| Tokens of the body text | 269,054 | 378,729 |
| Tokens of the body text in a chunk | 269,054 | 378,729 |
| Pages without a chunk | 1 (page 1, no text) | 1 (page 628, no text) |

Tokens per chunk, prefix included:

| | Median | Mean | 10% are below | 10% are above | Longest |
|---|---|---|---|---|---|
| infy-ar-fy2026, text | 111 | 155 | 33 | 383 | 450 (page 5) |
| infy-ar-fy2026, tables | 194 | 223 | 82 | 418 | 450 |
| hdfcbank-ar-fy2026, text | 108 | 147 | 29 | 349 | 450 (page 192) |
| hdfcbank-ar-fy2026, tables | 196 | 225 | 93 | 403 | 450 |

- 73 (infy-ar-fy2026) and 82 (hdfcbank-ar-fy2026) table chunks are not the first one of their table.
  Tables are cut before a title if the chunk is at least half full then. 1 and 2 chunks still have
  rows whose known title stands only in the chunk before. For 22 and 35 the page does not show
  whether they do.
- Reading order: docling returned 1,084 and 1,188 pairs of blocks with the lower one first, though
  both stand in the same columns, on 52 and 73 pages. The repair leaves 366 and 314, on 18 and 24
  pages, nearly all of them with charts, diagrams or panels. It turned round 16 pairs that were right, on pages 92 and 131
  of infy-ar-fy2026, two diagrams. The 10 pages printed sideways are not counted.
- White space and control characters give no token, so "every token is in a chunk" means that every
  letter, digit and sign of the text is in exactly one chunk.

### Known limits

- docling does not say which heading is above which. The path has only the headings printed right
  after each other, so an outer heading can be missing.
- The reading order is still wrong on some pages with several columns, for example on pages 205, 206
  and 268-272 of infy-ar-fy2026, and it goes across the two halves of its 31 double-width pages. The
  text of a chart can get the heading of the chart beside it.
- The rupee sign is "`" in the text of both PDFs, and so in the chunks. A search for the sign itself
  finds nothing.
- If the headings change inside a chunk of a table, "Columns:" has the first ones only. The new
  headings are in the text of the chunk.
- A row that is too long is cut between its cells. The later pieces have the label of the row, which
  says little if it is only a serial number.
- In a call transcript, words belong to the last heading. If docling marks only some speakers as
  headings, a chunk can have the name of the wrong speaker. No transcript was tested with docling.
- Tables of contents and signature blocks are chunks like all others. A table of contents has the flag
  document_index, so a search can leave it out. The flag signature_block is not safe enough for that.
- Many chunks are short: a tenth of the text chunks has at most 33 and 29 tokens.


## Embedding and storage (step 8, 2026-12-30)

bge-small-en-v1.5 on the CPU of the same machine, torch with 6 threads, one process, nothing else
running.

### Batch size

`uv run python scripts/bench_embed.py infy-ar-fy2026` embeds every fourth chunk of the report, 435 in
all, with each batch size in a new process. Loading the model is not in the time, and the peak memory
is that of the whole process.

| Batch size | Chunks per second, smallest size first | Largest size first | Peak memory |
|---|---|---|---|
| 1 | 24.0 | 24.1 | 655 MB |
| 4 | 27.5 | 27.4 | 712 MB |
| **8** | **27.5** | **27.1** | **769 MB** |
| 16 | 26.7 | 26.2 | 867 MB |
| 32 | 25.5 | 25.5 | 1,020 MB |
| 64 | 23.3 | 23.6 | 1,077 MB |
| 128 | 19.8 | 20.1 | 1,522 MB |

Measured in both directions, because a laptop gets slower as it warms up. Chosen: 8, in the middle of
the flat top from 4 to 16. A batch of 32 is 7% slower and needs 250 MB more.

### Both reports in the development database

Read from the parse cache, with the code of this step. Each report was stored at least twice with
nothing else running, and this is the last run. The runs differ by up to 4%.

| | infy-ar-fy2026 | hdfcbank-ar-fy2026 |
|---|---|---|
| Pages, tables | 383, 491 | 629, 487 |
| Table values, of them unchecked numbers | 12,564, 5,766 | 9,792, 5,093 |
| Chunks with a vector | 1,737 | 2,555 |
| Read the parse cache | 4.6 s | 4.7 s |
| Interpret the tables | 6.4 s | 5.0 s |
| Chunk | 1.3 s | 1.7 s |
| Embed | 61.3 s (28 chunks per second) | 87.0 s (29 chunks per second) |
| Final transaction | 1.5 s | 1.4 s |
| Together | 75.1 s | 99.9 s |

- The second run stored nothing and added 0 rows to every table. It took less than 0.01 s per report.
- A changed setting needs no docling: with a limit of 300 tokens instead of 450, infy-ar-fy2026 was
  indexed again in 76 s, as 2,017 chunks, with a docling loader in place that fails when it is called.
- `uv run python scripts/check_index.py` runs 9 checks in SQL on every stored filing: the number of
  pages, every chunk against its place in the page, all text of a page in its chunks, at most 450
  tokens, no overlap, no missing chunk number, vectors with 384 dimensions and length 1, no table with
  text but without a chunk, and every value against its cell. It found 0 faults in both. It cannot see
  a number that was read wrong or the vector of another text. Tests check the second.
- The process that embeds needs about 900 MB of RAM, with both reports in one run.

## Queue and commands (step 9, 2026-12-30)

### Both reports with `filinglens ingest`

In the development database, with both filings marked as stored with other settings, the pages in the parse
cache and nothing else running.

| | infy-ar-fy2026 | hdfcbank-ar-fy2026 |
|---|---|---|
| Read the parse cache | 1.2 s | 1.4 s |
| Interpret the tables | 6.5 s | 5.0 s |
| Chunk | 1.3 s | 1.8 s |
| Embed | 62.6 s | 84.0 s |
| The whole job | 73 s | 94 s |

- The whole command took 172 s, and its largest process used about 900 MB of RAM.
- Every stored field is the same as in step 8, compared by a digest of all rows without ids and times.
- A second `ingest` took 0.6 s. It added 0 rows to every table, the jobs included.

### Killed on purpose

With throw-away scripts on a Postgres of their own. The same rules also have tests, with small made-up PDFs.

- **`kill -9` on the real command**, with both reports and the real embedding model: once after 30 s, while
  it embedded, and once in the middle of the final write. No row of the filing was left behind either
  time. The lease was then ended by hand instead of waiting 5 minutes. The next `ingest` stored both filings,
  and `check_index.py` found 0 faults.
- **64 kills, freezes and stop signals at random moments** on two workers with five small filings. After each
  one a query looked for filings that are half stored or mixed: none. At the end every filing was stored
  and no process was left.
- **One stop signal at a random moment** for each of 32 workers: all ended within 0.3 s, and no job was left
  running.
- **Everything at once for 45 s** on 12 filings: four workers, two processes that add jobs, one that changes
  the manifest and one that reads. 1,343 jobs were done. No deadlock, and no half filing was seen.

### Known limits

- **A database that hangs** without closing its connections, such as a frozen virtual machine: the worker
  waits for its answer. Meanwhile nobody watches the time and the memory of the parser. A second Ctrl+C ends
  the worker.
- **A change of the code during a run** is noticed only if it changes the fingerprint. An edit without a
  new `PARSE_CODE_VERSION` or `INDEX_CODE_VERSION` is not seen, now or later.
- **A closed terminal** ends the worker without giving the job back. The attempt counts, and the job is
  free again after 5 minutes.
- **After `kill -9`** the next worker also waits for the rest of these 5 minutes, because it cannot know that
  the other one is dead.
- **docling's own messages are not kept**, because they can quote the filing. The log has the pages, the kind
  of the error and its place in the code.

## The README in a fresh clone (2026-12-30)

A new clone in a temporary folder with its own Postgres, following the README. Only the PDF of
infy-ar-fy2026 was copied, and the line of the other filing was removed from the manifest. On the same
machine. Only short commands, such as a look at the logs, ran beside the ingestion.

| Step | Result |
|---|---|
| `make check` | 1,424 tests passed, together with lint and types in 153 s |
| `ingest`, Ctrl+C on pages 21-40 | ended after 2.0 s, the job was given back and no attempt was counted |
| `ingest`, `kill -9` after page 100 | the parser ended too; 5 windows of 20 pages were saved, no rows stored |
| `ingest` | waited 276 s for the lease, went on at page 101, stored the filing after 1,211 s |
| `ingest` | 0 new jobs, 0 rows added, 0.5 s |

- From the first `ingest` to the stored report: 31 minutes, with the download of the models (about 1
  minute), the two stops and the wait for the lease.
- `check_index.py` found 0 faults.
- **docling does not give exactly the same boxes every time.** The development database holds the same
  report, parsed on 2026-12-28. All text, values, cells, chunks and vectors are the same, but the outer box
  of 80 of the 491 tables differs, by at most 0.00025 points.
