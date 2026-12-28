"""Measure docling on one PDF: time, memory, failed pages and tables.

    uv run python scripts/bench_parse.py data/pdfs/infy-ar-fy2026.pdf

The defaults are the first benchmark run. Each run uses a new child process, killed above
the memory limit. Numbers and extracted pages go to data/verification/bench/ as JSON;
compare_tables.py shows the tables of two runs beside the PDF.
"""

import argparse
import ctypes
import dataclasses
import json
import multiprocessing
import signal
import sys
import time
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pypdfium2

from filinglens.types import ParsedPage, TableBlock

OUT_DIR = Path("data/verification")
MEMORY_LIMIT_MB = 6144
SAMPLE_SECONDS = 0.2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--pages", default="280-319", help="first-last, or all")
    parser.add_argument("--window", type=int, default=20)
    parser.add_argument("--tables", choices=["accurate", "fast"], default="accurate")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()

    with pypdfium2.PdfDocument(args.pdf) as pdf:
        page_count = len(pdf)
    first, last = (1, page_count) if args.pages == "all" else map(int, args.pages.split("-"))
    if not 1 <= first <= last <= page_count:
        parser.error(f"--pages must be within 1-{page_count}")

    result, pages = run(args.pdf, first, last, args.window, args.tables, args.threads)
    name = f"{args.pdf.stem}-p{first}-{last}-w{args.window}-{args.tables}-t{args.threads}"
    out = OUT_DIR / "bench" / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({**result, "pages": [dataclasses.asdict(p) for p in pages]}))
    print(json.dumps({"run": name, **result}, indent=1))
    return 1 if result["killed"] or result["exit_code"] else 0


def run(
    pdf: Path, first: int, last: int, window: int, tables: str, threads: int
) -> tuple[dict[str, Any], list[ParsedPage]]:
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=parse, args=(sender, pdf, first, last, window, tables, threads))
    child.start()
    sender.close()  # so that the end of the child ends the pipe

    pages: list[ParsedPage] = []
    failed: list[int] = []
    windows: list[dict[str, Any]] = []
    load_seconds = peak_mb = 0.0
    lowest_free_mb = float("inf")
    swap_used_mb = 0.0
    killed = False
    while True:
        memory = proc_mb(Path(f"/proc/{child.pid}/status"))
        # VmHWM is the kernel's own record of the highest VmRSS, so no short peak is missed.
        peak_mb = max(peak_mb, memory.get("VmHWM", 0) + memory.get("VmSwap", 0))
        now_mb = memory.get("VmRSS", 0) + memory.get("VmSwap", 0)
        machine = proc_mb(Path("/proc/meminfo"))
        lowest_free_mb = min(lowest_free_mb, machine["MemAvailable"])
        swap_used_mb = max(swap_used_mb, machine["SwapTotal"] - machine["SwapFree"])
        if now_mb > MEMORY_LIMIT_MB:
            child.kill()
            killed = True
            break
        if not receiver.poll(SAMPLE_SECONDS):
            continue
        try:
            message = receiver.recv()
        except EOFError:
            break
        if isinstance(message, float):
            load_seconds = message
            continue
        start, end, seconds, document = message
        pages += document.pages
        failed += document.failed_pages
        windows.append(
            {
                "pages": f"{start}-{end}",
                "seconds": round(seconds, 1),
                "memory_after_mb": round(now_mb),
                "peak_so_far_mb": round(peak_mb),
            }
        )
        print(windows[-1], file=sys.stderr)
    child.join()

    seconds = sum(w["seconds"] for w in windows)
    found = [block for page in pages for block in page.blocks if isinstance(block, TableBlock)]
    result = {
        "load_seconds": round(load_seconds, 1),
        "parse_seconds": round(seconds, 1),
        "seconds_per_page": round(seconds / max(len(pages) + len(failed), 1), 2),
        "peak_mb": round(peak_mb),
        "machine_lowest_available_mb": round(lowest_free_mb),
        "machine_highest_swap_mb": round(swap_used_mb),
        "pages_parsed": len(pages),
        "failed_pages": failed,
        "tables": len(found),
        "dropped_repeats": sum(page.dropped_repeats for page in pages),
        "image_table_pages": [page.page_no for page in pages if "image_table" in page.flags],
        "pages_with_a_box_outside": [page.page_no for page in pages if box_outside(page)],
        "killed": killed,
        "exit_code": child.exitcode,
        "windows": windows,
    }
    return result, pages


def box_outside(page: ParsedPage) -> bool:
    """Whether a text, table or cell box leaves the page by more than 1 point."""
    boxes = [block.bbox for block in page.blocks]
    for block in page.blocks:
        if isinstance(block, TableBlock):
            boxes += [cell.bbox for cell in block.cells if cell.bbox is not None]
    return any(
        min(box.l, box.t) < -1 or box.r > page.width_pt + 1 or box.b > page.height_pt + 1
        for box in boxes
    )


def parse(
    sender: Connection, pdf: Path, first: int, last: int, window: int, tables: Any, threads: int
) -> None:
    """The child: load the models, then send one message per window."""
    # Linux: kill this process if the parent dies, so it cannot keep its memory.
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # 1 is PR_SET_PDEATHSIG
    start = time.perf_counter()
    from filinglens.parsing import DoclingParser, local_models

    parser = DoclingParser(local_models(), table_mode=tables, threads=threads)
    sender.send(time.perf_counter() - start)
    for page_no in range(first, last + 1, window):
        end = min(page_no + window - 1, last)
        start = time.perf_counter()
        document = parser.parse(pdf, page_no, end)
        sender.send((page_no, end, time.perf_counter() - start, document))


def proc_mb(path: Path) -> dict[str, float]:
    """The "Name:  123 kB" lines of a /proc file, in MB. Empty once the process is gone."""
    try:
        lines = path.read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return {}
    fields = (line.split() for line in lines if line.endswith(" kB"))
    return {name.rstrip(":"): int(value) / 1024 for name, value, _ in fields}


if __name__ == "__main__":
    sys.exit(main())
