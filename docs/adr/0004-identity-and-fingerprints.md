# 0004: A filing is its file, and a fingerprint says how it was read

Status: accepted, 2026-12

## Context
Answers and evaluation questions point to a page of a filing. A company can put a corrected report
under the same address, and then those pointers become wrong without anybody noticing. And if only
some filings are read again after a change of the settings, nobody can say any more which rows came
from which rules.

## Decision
- A `doc_key` such as `infy-ar-fy2026` is a public name that is pinned to one sha256 for good. A
  corrected report gets a new `doc_key`, which names the one it replaces in `supersedes`.
- Two fingerprints are computed, never typed. The parse fingerprint covers the versions of all
  libraries and models that read the PDF, and their options. The index fingerprint adds the table and
  chunk settings and the embedding model. A filing is read again only when its fingerprint changed.

## Rejected
- **The file name or the web address as identity.** Both stay the same when the content changes.
- **The sha256 as the only name.** Nobody can read it or type it into an evaluation question.
- **A version number raised by hand.** It is forgotten once, and then old and new results are mixed.
- **Always reading everything again.** About 25 minutes per annual report on this computer.

## Consequences
- A second run of `ingest` adds no rows.
- After a library update, every filing is parsed again. That is slow, but the alternative is not to
  know which rows came from which version.
- A change in this project's own code is not noticed by itself: `PARSE_CODE_VERSION` or
  `INDEX_CODE_VERSION` must be raised by hand when a change alters the result. Tests cannot prove
  that this was done.
- Limits that only decide if a filing is accepted, such as at most 5% failed pages, are not part of a
  fingerprint. A stricter limit does not remove a filing that is stored already.

## What would change it
If parsing everything again after an update becomes too expensive, the parse fingerprint could be
limited to versions that were shown to change the result.
