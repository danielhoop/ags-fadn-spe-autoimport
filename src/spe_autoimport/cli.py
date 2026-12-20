"""Command line interface for local Docling conversion."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from spe_autoimport.batch import (
    DEFAULT_MAX_DOCUMENTS,
    DEFAULT_MAX_TOTAL_BYTES,
    ImportBatchConfig,
    ImportBatchConverter,
    ImportMetadata,
    ImportRequest,
)
from spe_autoimport.conversion import (
    ConversionAdapter,
    ConversionConfig,
    ConversionError,
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_PAGES,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
)
from spe_autoimport.contracts import load_schema, schema_names
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spe-autoimport",
        description="Convert a server-local PDF to a structured Docling JSON artifact.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    schema_parser = subparsers.add_parser(
        "schema",
        help="print a shared extraction or result JSON Schema",
    )
    schema_parser.add_argument(
        "schema_name",
        choices=schema_names(),
        help="contract to print",
    )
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

    batch_parser = subparsers.add_parser(
        "convert-import",
        help="convert an ordered document list for one farm and financial year",
    )
    batch_parser.add_argument("--import-id", required=True)
    batch_parser.add_argument("--farm-id", required=True)
    batch_parser.add_argument("--farm-name")
    batch_parser.add_argument("--financial-year", required=True, type=int)
    batch_parser.add_argument(
        "--document",
        dest="documents",
        action="append",
        required=True,
        type=Path,
        help="local PDF in caller order; repeat once per document",
    )
    batch_parser.add_argument("--output", required=True, type=Path)
    batch_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="hard per-document timeout (default: 600)",
    )
    batch_parser.add_argument(
        "--max-batch-seconds",
        type=float,
        default=3600.0,
        help="batch conversion deadline in seconds (default: 3600)",
    )
    batch_parser.add_argument(
        "--ocr-language",
        default="iso:de",
        help="RapidOCR language tag (default: iso:de)",
    )
    batch_parser.add_argument("--work-root", type=Path)
    batch_parser.add_argument("--artifacts-path", type=Path)
    batch_parser.add_argument(
        "--max-documents",
        type=int,
        default=DEFAULT_MAX_DOCUMENTS,
    )
    batch_parser.add_argument(
        "--max-document-bytes",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
    )
    batch_parser.add_argument(
        "--max-total-bytes",
        type=int,
        default=DEFAULT_MAX_TOTAL_BYTES,
    )
    batch_parser.add_argument(
        "--max-pages-per-document",
        type=int,
        default=DEFAULT_MAX_PAGES,
    )

    import_parser = subparsers.add_parser("import", help="import ordered PDFs to final feature JSON")
    import_parser.add_argument("--import-id", required=True)
    import_parser.add_argument("--farm-id", required=True)
    import_parser.add_argument("--financial-year", required=True, type=int)
    import_parser.add_argument("--document", dest="documents", action="append", required=True, type=Path)
    import_parser.add_argument("--output", required=True, type=Path)
    import_parser.add_argument("--max-attempts", type=int, default=3)
    import_parser.add_argument("--timeout-seconds", type=float, default=600)
    import_parser.add_argument("--artifacts-path", type=Path)

    extract_parser = subparsers.add_parser(
        "extract",
        help="extract evidence-backed observations from a Docling import artifact",
    )
    extract_parser.add_argument("--artifact", required=True, type=Path)
    extract_parser.add_argument("--import-id", required=True)
    extract_parser.add_argument("--farm-id", required=True)
    extract_parser.add_argument("--financial-year", required=True, type=int)
    extract_parser.add_argument("--output", required=True, type=Path)
    extract_parser.add_argument("--max-rows-per-request", type=int, default=30)
    extract_parser.add_argument("--max-request-bytes", type=int, default=750_000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "schema":
        print(json.dumps(load_schema(args.schema_name), ensure_ascii=False, indent=2))
        return 0
    if args.command == "import":
        from spe_autoimport.service import ImportService
        from spe_autoimport.openai_adapter import OpenAIProvider, OpenAIAdapterError
        from spe_autoimport.llm import CorrectionExhausted, RequestStopped
        try:
            if args.output.resolve() in {path.resolve() for path in args.documents}:
                raise ValueError("Import output must not overwrite an input PDF")
            request = ImportRequest(ImportMetadata(args.import_id, args.farm_id, args.financial_year), tuple(args.documents))
            converter = ImportBatchConverter(ConversionAdapter(ConversionConfig(
                artifacts_path=args.artifacts_path, timeout_seconds=args.timeout_seconds)),
                ImportBatchConfig(max_batch_duration_seconds=args.timeout_seconds))
            service = ImportService(converter, OpenAIProvider(), max_attempts=args.max_attempts,
                                    timeout_seconds=args.timeout_seconds)
            result = service.run(request)
            args.output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except (ValueError, OSError, ConversionError, OpenAIAdapterError, CorrectionExhausted, RequestStopped) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.command == "extract":
        try:
            from spe_autoimport.openai_adapter import OpenAIAdapterError, OpenAIProvider

            artifact = json.loads(args.artifact.read_text(encoding="utf-8"))
            catalog = MappingCatalog.load_authoritative()
            tables = reconstruct_compact_tables(artifact, args.financial_year)

            class RecordingProvider:
                def __init__(self) -> None:
                    self.provider = OpenAIProvider()
                    self.diagnostics = []
                    self.prompt_versions = []

                def complete(self, request, **kwargs):
                    response = self.provider.complete(request, **kwargs)
                    self.prompt_versions.append(request.prompt_version)
                    self.diagnostics.append(response.diagnostics.__dict__)
                    return response

            recorder = RecordingProvider()
            result = extract_tables(
                tables, import_id=args.import_id, farm_id=args.farm_id,
                reporting_year=args.financial_year, catalog=catalog,
                provider=recorder, max_rows=args.max_rows_per_request,
                max_input_bytes=args.max_request_bytes,
            )
            output = args.output.expanduser().resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            evidence = {
                "schema": "https://saimo.example/spe-autoimport/extraction-run/v1",
                "import_metadata": {"import_id": args.import_id, "farm_id": args.farm_id,
                                    "reporting_year": args.financial_year},
                "mapping": catalog.identity.to_dict(),
                "prompt_versions": list(dict.fromkeys(recorder.prompt_versions)),
                "provider_diagnostics": recorder.diagnostics,
                "result": result.to_dict(),
            }
            output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except (OSError, json.JSONDecodeError, ValueError, ConversionError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:
            # Adapter and provider failures are surfaced without document contents.
            from spe_autoimport.openai_adapter import OpenAIAdapterError
            if isinstance(exc, OpenAIAdapterError):
                print(f"error: {exc}", file=sys.stderr)
                return 2
            raise
        print(f"Wrote extraction evidence: {output}")
        return 0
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

    if args.command == "convert-import":
        try:
            limits = ImportBatchConfig(
                document_timeout_seconds=args.timeout_seconds,
                max_batch_duration_seconds=args.max_batch_seconds,
                max_documents=args.max_documents,
                max_document_bytes=args.max_document_bytes,
                max_total_bytes=args.max_total_bytes,
                max_pages_per_document=args.max_pages_per_document,
                work_root=args.work_root,
            )
            adapter = ConversionAdapter(
                ConversionConfig(
                    timeout_seconds=args.timeout_seconds,
                    ocr_language=args.ocr_language,
                    work_root=args.work_root,
                    artifacts_path=args.artifacts_path,
                    max_file_bytes=limits.max_document_bytes,
                    max_pages=limits.max_pages_per_document,
                )
            )
            request = ImportRequest(
                metadata=ImportMetadata(
                    import_id=args.import_id,
                    farm_id=args.farm_id,
                    farm_name=args.farm_name,
                    financial_year=args.financial_year,
                ),
                documents=tuple(args.documents),
            )
            artifact = ImportBatchConverter(adapter, limits).convert(
                request,
                args.output,
            )
            payload = json.loads(artifact.read_text(encoding="utf-8"))
        except (ConversionError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(
            f"Wrote ordered import artifact ({payload.get('status', 'unknown')}): "
            f"{artifact}"
        )
        return 2 if payload.get("status") in {"failed", "timed_out", "cancelled"} else 0

    parser.error(f"unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

