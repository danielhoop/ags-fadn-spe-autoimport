"""Command line interface for local Docling conversion."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from spe_autoimport.conversion import (
    ConversionAdapter,
    ConversionConfig,
    ConversionError,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spe-autoimport",
        description="Convert a server-local PDF to a structured Docling JSON artifact.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    convert_parser = subparsers.add_parser("convert", help="convert one local PDF")
    convert_parser.add_argument("input_pdf", type=Path, help="path to a local PDF")
    convert_parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="destination .json artifact path",
    )
    convert_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=f"hard worker timeout, from greater than 0 to {MAX_TIMEOUT_SECONDS:g} "
        f"(default: {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    convert_parser.add_argument(
        "--ocr-language",
        default="iso:de",
        help="RapidOCR language tag (default: iso:de for German-language statements)",
    )
    convert_parser.add_argument(
        "--work-root",
        type=Path,
        help="parent directory for private per-conversion temporary files",
    )
    convert_parser.add_argument(
        "--artifacts-path",
        type=Path,
        help="pre-downloaded Docling model artifacts directory for offline use",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "convert":
        try:
            adapter = ConversionAdapter(
                ConversionConfig(
                    timeout_seconds=args.timeout_seconds,
                    ocr_language=args.ocr_language,
                    work_root=args.work_root,
                    artifacts_path=args.artifacts_path,
                )
            )
            artifact = adapter.convert(args.input_pdf, args.output)
        except (ConversionError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Wrote structured Docling artifact: {artifact}")
        return 0

    parser.error(f"unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

