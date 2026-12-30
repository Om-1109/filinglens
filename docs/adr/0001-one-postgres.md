# 0001: One Postgres for everything

Status: accepted, 2026-12

## Context
FilingLens has to store pages, tables, numbers, text chunks, vectors and a job queue. An answer must
cite a page and a quote that belong together, so all parts of a filing have to change together. The
project has about 20 companies and runs on one computer with 11 GB of RAM.

## Decision
One PostgreSQL 17 with pgvector holds all of it, the vectors and the job queue included.

## Rejected
- **A vector database beside Postgres** (Qdrant, Weaviate, Pinecone). A filing would then live in two
  systems without a common transaction. After a crash between the two writes, a search could return
  a chunk whose page no longer exists.
- **Redis with Celery for the queue.** One more server to run. A job could be marked done although
  its rows were rolled back, or the other way round. In Postgres both are one commit.
- **SQLite with files for the vectors.** No `SKIP LOCKED`, and only one writer at a time.

## Consequences
- Replacing a filing is one transaction: readers see the old version or the new one, never a mix.
- The database itself refuses wrong rows: a chunk whose table is on another page, a number without
  a value, a job that runs without a lease.
- The queue asks the database for work again and again. That is fine for hundreds of jobs, not for
  thousands per second.
- A scan over all vectors is exact but gets slower with their number. An index is left for phase 2,
  when there are searches to measure.

## What would change it
More than some millions of chunks, or a search that is too slow even with an index.
