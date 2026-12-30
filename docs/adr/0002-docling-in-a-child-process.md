# 0002: docling runs in a child process and saves 20 pages at a time

Status: accepted, 2026-12

## Context
docling finds tables with their rows and columns, which a plain text tool does not. But it is heavy:
2.5 to 4 seconds per page, so about 25 minutes per annual report, and up to 3.6 GB of RAM
([benchmarks.md](../benchmarks.md)). The PDFs come from outside, and a damaged file can make a parser
hang, use all memory or crash the whole process. A crash after 25 minutes must not mean 25 minutes of
work again.

## Decision
Each PDF is parsed in its own child process. The parent watches its time and memory and kills it over
the limit. Every 20 pages are saved to disk as soon as they are done, under the hash of the PDF and
the fingerprint of everything that decides the result.

## Rejected
- **docling inside the worker.** Python cannot stop a call that hangs in C++ code, and memory that
  docling once took is not all given back. One bad PDF would end the worker.
- **A thread.** The same: it shares the memory and cannot be killed.
- **One container per PDF.** Better separated, but it needs access to Docker and brings nothing more
  for files that the owner chose by hand.
- **Saving only the finished document.** Any crash would cost the whole run.

## Consequences
- A stopped run goes on at the first missing 20 pages.
- A new chunk size or a new rule for tables needs no parsing: the saved pages are read again.
- The child also dies when the worker is killed with `kill -9`. This needs Linux (`prctl`).
- The models are loaded again for every PDF, which takes 2 to 5 seconds.
- The child is a new process, so it reads the code from the disk again. If that was changed during a run,
  the new pages would be saved under the old fingerprint. So the child compares the fingerprint first,
  and refuses to parse if it is not the one of the worker.
- A paragraph or table over the edge of two windows is not joined. Such tables get a flag.

## What would change it
Files from strangers would need a real sandbox. Many more filings would need a queue over several
computers, and the saved pages would have to move from the local disk to shared storage.
