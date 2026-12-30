"""Measure how fast bge embeds the chunks of one filing, and how much memory it takes.

    uv run python scripts/bench_embed.py infy-ar-fy2026

Every batch size gets a new process and the same chunks: every fourth one of the filing.
"""

import argparse
import multiprocessing
import resource
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor

import torch
from value_audit import load_checked_pages

from filinglens import embedding
from filinglens.chunking import chunk_document
from filinglens.embedding import Embedder, local_model
from filinglens.tables import interpret_tables

BATCH_SIZES = (1, 4, 8, 16, 32, 64, 128)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("doc_key")
    args = parser.parse_args()

    spawn = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(1, mp_context=spawn, max_tasks_per_child=1) as pool:
        texts = pool.submit(chunk_texts, args.doc_key).result()
        print(f"{len(texts)} chunks, {torch.get_num_threads()} threads")
        print("| Batch size | Seconds | Chunks per second | Peak memory (MB) |")
        print("|---|---|---|---|")
        for size in BATCH_SIZES:
            seconds, peak = pool.submit(measure, texts, size).result()
            print(f"| {size} | {seconds:.1f} | {len(texts) / seconds:.1f} | {peak:,.0f} |")
    return 0


def chunk_texts(doc_key: str) -> list[str]:
    pages = load_checked_pages(doc_key)
    tables = [
        interpret_tables(each.page, before.page if before else None)
        for before, each in zip([None, *pages], pages, strict=False)
    ]
    chunks = chunk_document(pages, tables, Embedder(local_model()).token_spans)
    return [chunk.embedded_text for chunk in chunks[::4]]


def measure(texts: Sequence[str], batch_size: int) -> tuple[float, float]:
    """Seconds, without loading the model, and the peak memory of the process."""
    embedding.BATCH_SIZE = batch_size
    embedder = Embedder(local_model())
    embedder.embed(texts[:4])  # the first call prepares things
    start = time.perf_counter()
    embedder.embed(texts)
    seconds = time.perf_counter() - start
    return seconds, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


if __name__ == "__main__":
    sys.exit(main())
