"""Isolated child process that invokes Docling's Python API directly."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import traceback
from pathlib import Path
from typing import Any


def convert_pdf_worker(
    input_path: str,
    artifact_path: str,
    error_path: str,
    timeout_seconds: float,
    ocr_language: str,
    artifacts_path: str | None,
) -> None:
    """Convert one PDF and serialize the lossless Docling document structure."""
    source = Path(input_path)
    output = Path(artifact_path)
    error_output = Path(error_path)

    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        docling_version = importlib.metadata.version("docling")
    except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
        _write_error(error_output, "missing_runtime", exc)
        return

    try:
        pipeline_options = PdfPipelineOptions(
            do_ocr=True,
            do_table_structure=True,
            document_timeout=timeout_seconds,
            ocr_options=RapidOcrOptions(lang=[ocr_language]),
        )
        if artifacts_path is not None:
            pipeline_options.artifacts_path = Path(artifacts_path)

        converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
            },
        )
        result = converter.convert(source)
        status = _status_name(result.status)
        if status not in {"success", "partial_success"}:
            raise RuntimeError(f"Docling returned conversion status {status!r}")

        payload: dict[str, Any] = {
            "schema": "spe-autoimport.docling-document/v1",
            "source": {
                "file_name": source.name,
                "path": str(source),
                "sha256": _sha256_file(source),
            },
            "conversion": {
                "engine": "docling",
                "version": docling_version,
                "status": status,
                "ocr": {"engine": "rapidocr", "language": ocr_language},
            },
            # Docling's complete typed document export retains ordered text,
            # section headings, table cells, page map, and item provenance.
            "document": result.document.export_to_dict(),
        }
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    except ImportError as exc:
        _write_error(error_output, "missing_runtime", exc)
    except Exception as exc:
        _write_error(error_output, "conversion_failure", exc)


def _status_name(status: object) -> str:
    value = getattr(status, "value", status)
    name = getattr(status, "name", value)
    return str(name).rsplit(".", maxsplit=1)[-1].lower()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_error(path: Path, kind: str, error: BaseException) -> None:
    details = f"{type(error).__name__}: {error}"
    # Keep the traceback in the private request workspace for diagnostics; the
    # CLI reports the concise actionable message.
    payload = {"kind": kind, "message": details, "traceback": traceback.format_exc()}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

