"""Isolated child process that invokes Docling's Python API directly."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import re
import traceback
from pathlib import Path
from typing import Any


_SKIP_HEADING = re.compile(
    r"(?:^|:)\s*(?:anhang|kennzahlen|annexes?|ratios?|indicateurs?|allegat[oi]|indici|indicatori)\b"
    r"|\b(?:verzeichnis|anlageinventar|r[eé]pertoire|listes?|elenchi|elenco|registre|registro)\b"
    r"|\binventaire\s+(?:des\s+|d['’]\s*)immobilis\w*"
    r"|\binventario\s+(?:delle|dei|degli)\s+(?:immobilizzazioni|beni\s+strumentali)\b"
    r"|\bkumuliert\w*.*?abschreib\w*|\babschreib\w*.*?kumuliert\w*"
    r"|\bamortissements?\b.*?\b(?:cumul\w*|accumul\w*)"
    r"|\b(?:cumul\w*|accumul\w*).*?\bamortissements?\b"
    r"|\bammortament[oi]\b.*?\b(?:cumul\w*|accumul\w*)"
    r"|\b(?:cumul\w*|accumul\w*).*?\bammortament[oi]\b", re.I)
_STATEMENT_HEADING = re.compile(
    r"(?:^|:)\s*(?:geldflussrechnung|kapitalrechnung|tableau\s+des\s+flux\s+de\s+tr[eé]sorerie|rendiconto\s+finanziario)\b", re.I)


def _ocr_headers(source: Path, artifacts_path: str | None) -> list[list[str]]:
    import numpy as np
    import pypdfium2 as pdfium
    from rapidocr import RapidOCR

    params = {}
    if artifacts_path:
        root = Path(artifacts_path) / "RapidOcr"
        params = {"Det.model_path": str(root / "PP-OCRv6_det_small.onnx"),
                  "Rec.model_path": str(root / "PP-OCRv6_rec_small.onnx"),
                  "Cls.model_path": str(root / "ch_ppocr_mobile_v2.0_cls_mobile.onnx")}
    ocr = RapidOCR(params=params)
    pdf = pdfium.PdfDocument(source)
    headers = []
    try:
        for page in pdf:
            try:
                _, height = page.get_size()
                image = page.render(scale=2, crop=(0, height * .8, 0, 0)).to_pil().convert("RGB")
                result = ocr(np.asarray(image), use_cls=False)
                pairs = list(zip(result.txts if result.txts is not None else [],
                                 result.scores if result.scores is not None else []))[:5]
                headers.append([text for text, score in pairs if score >= .8])
            finally:
                page.close()
    finally:
        pdf.close()
    return headers


def _prepare_pages(source: Path, output: Path, max_pages: int, *,
                   screen_ocr: bool = False, artifacts_path: str | None = None) -> tuple[Path, list[int], list[int]]:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(source)
    if len(reader.pages) > max_pages:
        raise ValueError(f"Input PDF exceeds the configured limit of {max_pages} pages")
    texts = [page.extract_text() or "" for page in reader.pages]
    headers = [[line for line in text.splitlines() if line.strip()][:5] for text in texts]
    if screen_ocr and not any(text.strip() for text in texts):
        try:
            headers = _ocr_headers(source, artifacts_path)
        except Exception:
            headers = [[] for _ in texts]  # Retain every page if screening fails.
    kept, skipped = [], []
    for number, lines in enumerate(headers, 1):
        matches = any(_SKIP_HEADING.search(line) and not _STATEMENT_HEADING.search(line)
                      for line in lines)
        (skipped if matches else kept).append(number)
    if skipped and kept:
        writer = PdfWriter()
        for number in kept:
            writer.add_page(reader.pages[number - 1])
        with output.open("wb") as stream:
            writer.write(stream)
        return output, kept, skipped
    return source, kept, skipped


def _restore_pages(document: dict, kept: list[int]) -> None:
    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "page_no" and isinstance(child, int) and 1 <= child <= len(kept):
                    value[key] = kept[child - 1]
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(document)
    pages = document.get("pages")
    if isinstance(pages, dict):
        document["pages"] = {str(kept[int(key) - 1]): value for key, value in pages.items()}


def convert_pdf_worker(
    input_path: str,
    artifact_path: str,
    error_path: str,
    timeout_seconds: float,
    ocr_language: str,
    artifacts_path: str | None,
    max_pages: int,
    max_file_bytes: int,
    screen_ocr: bool = True,
) -> None:
    """Convert one PDF or image and serialize Docling's document structure."""
    source = Path(input_path)
    output = Path(artifact_path)
    error_output = Path(error_path)

    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
        from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

        docling_version = importlib.metadata.version("docling")
    except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
        _write_error(error_output, "missing_runtime", exc)
        return

    try:
        if source.suffix.lower() == ".pdf":
            prepared, kept, skipped = _prepare_pages(
                source, output.parent / "filtered.pdf", max_pages,
                screen_ocr=screen_ocr, artifacts_path=artifacts_path,
            )
            input_format, format_option = InputFormat.PDF, PdfFormatOption
        else:
            prepared, kept, skipped = source, [1], []
            input_format, format_option = InputFormat.IMAGE, ImageFormatOption
        pipeline_options = PdfPipelineOptions(
            do_ocr=True,
            do_table_structure=True,
            document_timeout=timeout_seconds,
            ocr_options=RapidOcrOptions(lang=[ocr_language]),
        )
        if artifacts_path is not None:
            pipeline_options.artifacts_path = Path(artifacts_path)

        converter = DocumentConverter(
            allowed_formats=[input_format],
            format_options={input_format: format_option(pipeline_options=pipeline_options)},
        )
        if kept:
            result = converter.convert(
                prepared,
                max_num_pages=max_pages,
                max_file_size=max_file_bytes,
            )
            status = _status_name(result.status)
            document = result.document.export_to_dict()
            errors = _serialize_errors(getattr(result, "errors", []))
            if skipped:
                _restore_pages(document, kept)
        else:
            from docling_core.types.doc import DoclingDocument
            status = "success"
            document = DoclingDocument(name=source.stem).export_to_dict()
            errors = []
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
                "limits": {
                    "timeout_seconds": timeout_seconds,
                    "max_pages": max_pages,
                    "max_file_bytes": max_file_bytes,
                },
                "errors": errors,
                "skipped_pages": skipped,
            },
            # Docling's complete typed document export retains ordered text,
            # section headings, table cells, page map, and item provenance.
            "document": document,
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


def _serialize_errors(errors: object) -> list[object]:
    serialized: list[object] = []
    if not isinstance(errors, (list, tuple)):
        return serialized
    for error in errors:
        if hasattr(error, "model_dump"):
            serialized.append(error.model_dump(mode="json"))
        else:
            serialized.append(str(error))
    return serialized


def _write_error(path: Path, kind: str, error: BaseException) -> None:
    details = f"{type(error).__name__}: {error}"
    # Keep the traceback in the private request workspace for diagnostics; the
    # CLI reports the concise actionable message.
    payload = {"kind": kind, "message": details, "traceback": traceback.format_exc()}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

