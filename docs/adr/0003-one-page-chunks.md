# 0003: A chunk is an exact piece of one page

Status: accepted, 2026-12

## Context
An answer has to cite a page and the exact words on it, and a program has to be able to check that
citation later. The embedding model reads at most 512 tokens. Annual reports are half tables, and a
row such as "Total 5,076 4,921" means nothing without its headings and its unit.

## Decision
- A chunk lies on one page, and `page.text[char_start:char_end] == content` holds for every chunk.
- What the piece needs to be understood (headings, table title, unit, column headings, the label of
  a cut row) goes into a separate `context_prefix`. It is embedded but never quoted.
- Prefix and content together have at most 450 tokens, counted with the model's own tokenizer.
- Tables are cut only between rows. There is no overlap between chunks.

## Rejected
- **Chunks across pages.** A sentence that goes on would stay whole, but the citation would name two
  pages, and neither offsets nor boxes would be simple any more.
- **Cleaned or summarised content.** Better to read, but a quote from it is not in the filing.
- **The headings inside the content.** The offsets would be wrong, and a citation could quote words
  that stand somewhere else on the page.
- **Overlap.** It repairs cuts in the middle of a thought, but stores the same number twice, and
  search results fill up with near copies. Chunks are cut at paragraphs, rows and sentences instead.
- **Counting characters or words.** A word needs 1.3 tokens in the text of our two reports, 1.7 in
  their tables, and up to 16 in single chunks. The model would silently ignore the end of some.

## Consequences
- One SQL query proves the offset rule for all chunks. The database checks the length as well.
- A sentence over a page break is in two chunks, and each half may be harder to find.
- Text of the prefix that is also in the content counts twice for the embedding.
- The text of a page is fixed by its parts: a better reading order moves the offsets, so all chunks
  of the filing are replaced together with the page.

## What would change it
Measured questions that fail because the answer goes over a page break. Then the neighbour chunk
could be added when searching, without touching what is stored.
