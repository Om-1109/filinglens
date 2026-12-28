"""Command line. Exit codes: 0 success, 1 a reported error, 2 wrong usage."""

import argparse
import sys
from collections.abc import Sequence

from filinglens.errors import ManifestError
from filinglens.manifest import MANIFEST_PATH, PDF_DIR, check


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="filinglens")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")
    manifest = commands.add_parser("manifest", help="the list of filings, data/manifest.csv")
    manifest_commands = manifest.add_subparsers(required=True, metavar="COMMAND")
    check_parser = manifest_commands.add_parser("check", help="check the manifest and its PDFs")
    check_parser.add_argument(
        "--write-hashes",
        action="store_true",
        help="fill empty sha256 fields from the PDFs; never replaces an existing one",
    )
    args = parser.parse_args(argv)
    try:
        return _manifest_check(write_hashes=args.write_hashes)
    except (ManifestError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _manifest_check(*, write_hashes: bool) -> int:
    result = check(MANIFEST_PATH, PDF_DIR, write_hashes=write_hashes)
    for doc_key in result.filled:
        print(f"filled sha256 of {doc_key}")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    if result.errors:
        print(f"{MANIFEST_PATH}: errors: {len(result.errors)}", file=sys.stderr)
        return 1
    companies = len({row.symbol for row in result.rows})
    print(f"{MANIFEST_PATH}: OK, documents: {len(result.rows)}, companies: {companies}")
    return 0
