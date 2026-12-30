# Evaluation questions

`evals/questions.jsonl` holds the questions that later phases are measured with. The owner writes
them by hand from the PDFs. Nothing else may add to the file: a question written from what the
parser stored would only test whether the parser agrees with itself.

Check the file after every change:

```
uv run filinglens validate-evals
```

It needs the database, because it looks up every quote on its page. It prints every error with its
line number, then the number of questions per type, split and company.

## Format

One JSON object per line. Every field must be there; the ones that do not apply are `null`, or `[]`
for `evidence`. An unknown field and a field that is there twice are errors, so that a typing mistake
cannot hide.

| Field | What to write |
|---|---|
| `id` | `q001`, `q002`, ... Never use one twice, also not after deleting a question |
| `question` | What a reader would ask. Name the company, the year, and consolidated or standalone if both exist |
| `type` | `single_fact`, `table_lookup`, `comparison`, `management_said` or `unanswerable` |
| `split` | `dev` to try things out, `test` only for the final measurement |
| `expected_answer` | The shortest complete answer |
| `numeric` | `value`, `unit` and `basis` if the answer is one number, else `null` |
| `evidence` | Where the answer is: `doc_key`, `page` and `quote`, one or more |
| `unanswerable_reason` | For `unanswerable`: why no filing answers it. Else `null` |
| `notes` | Anything for the next reader, or `null` |

This example is made up. Fakeco does not exist, so do not copy it into the file:

```json
{"id": "q001", "question": "How many widgets did Fakeco sell in fiscal 2024?", "type": "table_lookup", "split": "dev", "expected_answer": "1,234 widgets", "numeric": {"value": "1234", "unit": "widgets", "basis": "unknown"}, "evidence": [{"doc_key": "fakeco-ar-fy2024", "page": 12, "quote": "Widgets sold 1,234"}], "unanswerable_reason": null, "notes": null}
```

It is on one line in the file.

## How to label

1. **Read the PDF, not the database.** Open the page in a PDF viewer and copy from there.
2. **`page` is the position of the page in the file**: the first page of the PDF is 1, also if it is a
   cover. It is often not the number that is printed on the page. Some viewers show the printed number
   or a letter instead, such as "A (1 of 629)". Then the number in brackets is the right one.
3. **`quote` must be on that page, word for word.** Different dashes, quotation marks, bullets, spaces
   and line breaks do not matter. It must not begin or end inside a number. Keep it short, but long
   enough that it is on the page only once. In a table, take the row label and the number beside it.
4. **`numeric.value` is a string with digits only**, as printed: `"1234.50"`, `"-12"`. No commas, no
   brackets, no unit. Do not convert it: for "₹ 1,234 crore" write `"1234"` and the unit `₹ crore`.
5. **`basis`** is `consolidated` or `standalone` if the filing says so, else `unknown`.
6. **`comparison`** needs one piece of evidence for each side.
7. **`management_said`** is for what a person or the company claims, such as a target. The answer
   names who said it.
8. **`unanswerable`** has no evidence, answer or number, only a reason. Choose questions that sound
   normal but that the filings do not answer. They test whether the system says "not found".
9. **Choose the split before you measure anything**, and never move a question from `test` to `dev`
   or change it because the system got it wrong. Fix a question only if the label is wrong, and say
   so in `notes`.

## Messages of the validator

- `the quote is not on page ...`: compare the page number first. Then look at the first and the last
  number: none of their digits may be missing. Then look for a word that was copied differently, such
  as "longterm" for a "long-term" that is broken at the end of a line. Leave out the sign ₹: the text
  inside many PDFs has another character in its place, such as "`".
- `warning: the parser lost this text ...`: the label is right, but the text was lost when the PDF was
  parsed. Keep the question. It shows a real weakness.
- `... is not an indexed filing`: the filing is not in the manifest, or it has not been ingested yet.
