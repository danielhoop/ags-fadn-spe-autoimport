"""Ordered local-document imports with provenance and review diagnostics."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import tempfile
import threading
import time
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from spe_autoimport.conversion import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_PAGES,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENT_SUFFIXES,
    HARD_MAX_FILE_BYTES,
    HARD_MAX_PAGES,
    MAX_TIMEOUT_SECONDS,
    ConversionCancelled,
    ConversionError,
    ConversionFailed,
    ConversionTimedOut,
    PdfConversionPort,
)

DEFAULT_MAX_DOCUMENTS = 20
DEFAULT_MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_NORMALIZED_TABLE_CELLS = 100_000
MAX_ALIGNMENT_DIAGNOSTIC_CELL_IDS = 100
MAX_SPAN_OVERLAP_SCAN_POSITIONS = 1_000_000
HARD_MAX_DOCUMENTS = 100
HARD_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
HARD_MAX_NORMALIZED_TABLE_CELLS = 100_000
_YEAR_EVIDENCE = re.compile(
    r"\b(?:Berichtsjahr|Gesch\u00e4ftsjahr|Rechnungsjahr)\s*[:=]?\s*((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_ENTITY_EVIDENCE = re.compile(
    r"^\s*(?:Betriebsname|Unternehmensname|Betrieb|Unternehmen|Firma)\s*[:\uFF1A]\s*(.{2,100}?)\s*$",
    re.IGNORECASE,
)
_WHITESPACE = re.compile(r"\s+")


class ImportLimitExceeded(ConversionError):
    """Raised when a batch request exceeds its configured resource limits."""


@dataclass(frozen=True)
class ImportMetadata:
    """Explicit identity and reporting year for one farm import."""

    import_id: str
    farm_id: str
    financial_year: int
    farm_name: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("import_id", "farm_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        if isinstance(self.financial_year, bool) or not isinstance(self.financial_year, int):
            raise ValueError("financial_year must be an integer year")
        if not 1900 <= self.financial_year <= 2200:
            raise ValueError("financial_year must be between 1900 and 2200")
        if self.farm_name is not None and (
            not isinstance(self.farm_name, str) or not self.farm_name.strip()
        ):
            raise ValueError("farm_name must be omitted or a non-empty string")


@dataclass(frozen=True)
class ImportRequest:
    """An import's metadata and explicitly ordered local document paths."""

    metadata: ImportMetadata
    documents: tuple[Path | str, ...]
    ordered_document_ids: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, ImportMetadata):
            raise ValueError("metadata must be an ImportMetadata value")
        ordered_documents = tuple(self.documents)
        if not ordered_documents:
            raise ValueError("an import must contain at least one document")
        object.__setattr__(self, "documents", ordered_documents)


@dataclass(frozen=True)
class ImportBatchConfig:
    """Whole-import resource limits; each document retains its own hard timeout."""

    document_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_batch_duration_seconds: float = MAX_TIMEOUT_SECONDS
    max_documents: int = DEFAULT_MAX_DOCUMENTS
    max_document_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    max_pages_per_document: int = DEFAULT_MAX_PAGES
    max_normalized_table_cells: int = MAX_NORMALIZED_TABLE_CELLS
    work_root: Path | None = None

    def __post_init__(self) -> None:
        for name in ("document_timeout_seconds", "max_batch_duration_seconds"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
                or value > MAX_TIMEOUT_SECONDS
            ):
                raise ValueError(f"{name} must be greater than 0 and at most 3600")
        for name in (
            "max_documents",
            "max_document_bytes",
            "max_total_bytes",
            "max_pages_per_document",
            "max_normalized_table_cells",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.max_documents > HARD_MAX_DOCUMENTS:
            raise ValueError(f"max_documents must not exceed {HARD_MAX_DOCUMENTS}")
        if self.max_document_bytes > HARD_MAX_FILE_BYTES:
            raise ValueError(f"max_document_bytes must not exceed {HARD_MAX_FILE_BYTES}")
        if self.max_pages_per_document > HARD_MAX_PAGES:
            raise ValueError(
                f"max_pages_per_document must not exceed {HARD_MAX_PAGES}"
            )
        if self.max_total_bytes > HARD_MAX_TOTAL_BYTES:
            raise ValueError(f"max_total_bytes must not exceed {HARD_MAX_TOTAL_BYTES}")
        if self.max_normalized_table_cells > HARD_MAX_NORMALIZED_TABLE_CELLS:
            raise ValueError(
                "max_normalized_table_cells must not exceed "
                f"{HARD_MAX_NORMALIZED_TABLE_CELLS}"
            )


class ImportBatchConverter:
    """Convert each document in caller order and retain its own provenance."""

    def __init__(
        self,
        converter: PdfConversionPort,
        config: ImportBatchConfig | None = None,
    ) -> None:
        self.converter = converter
        self.config = config or ImportBatchConfig()

    def convert(
        self,
        request: ImportRequest,
        output_json: Path | str,
        *,
        cancellation_event: threading.Event | None = None,
    ) -> Path:
        """Write a structured import artifact, including failures and evidence."""
        if len(request.documents) > self.config.max_documents:
            raise ImportLimitExceeded(
                f"Import has {len(request.documents)} documents; the configured "
                f"limit is {self.config.max_documents}"
            )

        deadline = time.monotonic() + self.config.max_batch_duration_seconds
        destination = Path(output_json).expanduser().resolve()
        documents, input_bytes = self._prepare_documents(
            request.documents, ordered_ids=request.ordered_document_ids,
        )
        if any(document.path == destination for document in documents):
            raise ConversionFailed("Import output must not overwrite an input PDF")

        work_root = self.config.work_root
        if work_root is not None:
            work_root = Path(work_root).expanduser().resolve()
            work_root.mkdir(parents=True, exist_ok=True)

        diagnostics: list[dict[str, Any]] = []
        converted: list[dict[str, Any]] = []
        cancellation_requested = False
        with tempfile.TemporaryDirectory(
            prefix="spe-autoimport-import-",
            dir=work_root,
        ) as workspace_name:
            workspace = Path(workspace_name)
            for source in documents:
                if source.problem is not None:
                    converted.append(
                        self._failed_document(
                            source,
                            code=source.problem_code or "input_unreadable",
                            message=source.problem,
                        )
                    )
                    continue

                if cancellation_requested or (
                    cancellation_event is not None and cancellation_event.is_set()
                ):
                    converted.append(
                        self._failed_document(
                            source,
                            code="conversion_cancelled",
                            message="Import conversion was cancelled before this document started",
                            status="cancelled",
                        )
                    )
                    continue

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    converted.append(
                        self._failed_document(
                            source,
                            code="batch_timeout",
                            message="The whole-import time limit expired before this document started",
                            status="timed_out",
                        )
                    )
                    continue

                target = workspace / f"document-{source.order:04d}.json"
                timeout = min(self.config.document_timeout_seconds, remaining)
                try:
                    self.converter.convert(
                        source.path,
                        target,
                        cancellation_event=cancellation_event,
                        timeout_seconds=timeout,
                        max_file_bytes=self.config.max_document_bytes,
                        max_pages=self.config.max_pages_per_document,
                    )
                    artifact = json.loads(target.read_text(encoding="utf-8"))
                    converted.append(self._document_result(source, artifact))
                except ConversionTimedOut as exc:
                    converted.append(
                        self._failed_document(
                            source,
                            code="document_timeout",
                            message=str(exc),
                            status="timed_out",
                        )
                    )
                except ConversionCancelled as exc:
                    cancellation_requested = True
                    converted.append(
                        self._failed_document(
                            source,
                            code="conversion_cancelled",
                            message=str(exc),
                            status="cancelled",
                        )
                    )
                except Exception as exc:
                    converted.append(
                        self._failed_document(
                            source,
                            code="conversion_failed",
                            message=f"{type(exc).__name__}: {exc}",
                        )
                    )

        for item in converted:
            diagnostics.extend(item.get("diagnostics", []))
        metadata_evidence = self._metadata_conflicts(request.metadata, converted)
        diagnostics.extend(metadata_evidence["diagnostics"])

        states = [item["status"] for item in converted]
        if all(state == "succeeded" for state in states):
            status = "succeeded"
        elif any(state in {"succeeded", "partial"} for state in states):
            status = "partial"
        elif states and all(state == "cancelled" for state in states):
            status = "cancelled"
        elif states and all(state == "timed_out" for state in states):
            status = "timed_out"
        else:
            status = "failed"

        payload = {
            "schema": "spe-autoimport.local-import/v1",
            "import": {
                "import_id": request.metadata.import_id,
                "farm_id": request.metadata.farm_id,
                "farm_name": request.metadata.farm_name,
                "financial_year": request.metadata.financial_year,
                "document_count": len(converted),
                "input_bytes": input_bytes,
            },
            "status": status,
            "needs_review": bool(diagnostics),
            "metadata_evidence": metadata_evidence["evidence"],
            "documents": converted,
            "diagnostics": diagnostics,
            "limits": {
                "max_documents": self.config.max_documents,
                "max_document_bytes": self.config.max_document_bytes,
                "max_total_bytes": self.config.max_total_bytes,
                "max_pages_per_document": self.config.max_pages_per_document,
                "max_normalized_table_cells": self.config.max_normalized_table_cells,
                "document_timeout_seconds": self.config.document_timeout_seconds,
                "max_batch_duration_seconds": self.config.max_batch_duration_seconds,
            },
        }
        self._write_artifact(payload, destination)
        return destination

    def _prepare_documents(
        self,
        paths: tuple[Path | str, ...],
        *,
        ordered_ids: bool = False,
    ) -> tuple[list[_SourceDocument], int]:
        candidates: list[tuple[int, Path, int, str | None, str | None]] = []
        total_bytes = 0
        for order, input_path in enumerate(paths, start=1):
            try:
                path = Path(input_path).expanduser().resolve()
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                try:
                    path = Path(str(input_path)).expanduser().absolute()
                except (OSError, RuntimeError, TypeError, ValueError):
                    path = Path(f"invalid-input-{order}.pdf").absolute()
                candidates.append((order, path, 0, str(exc), "input_unreadable"))
                continue
            problem: str | None = None
            problem_code: str | None = None
            size = 0
            try:
                if path.suffix.lower() not in DOCUMENT_SUFFIXES:
                    raise ValueError(f"Input must be a PDF, PNG or JPEG file: {path}")
                if not path.is_file():
                    raise FileNotFoundError(f"Input PDF is not a file: {path}")
                size = path.stat().st_size
                total_bytes += size
                if size > self.config.max_document_bytes:
                    problem_code = "document_too_large"
                    problem = (
                        f"Input PDF is {size} bytes; the per-document limit is "
                        f"{self.config.max_document_bytes} bytes"
                    )
            except (OSError, ValueError) as exc:
                problem_code = "input_unreadable"
                problem = str(exc)

            candidates.append((order, path, size, problem, problem_code))

        if total_bytes > self.config.max_total_bytes:
            raise ImportLimitExceeded(
                f"Import inputs total {total_bytes} bytes; the configured total "
                f"limit is {self.config.max_total_bytes} bytes"
            )

        prepared: list[_SourceDocument] = []
        occurrences: dict[tuple[str, str], int] = {}
        for order, path, size, problem, problem_code in candidates:
            digest: str | None = None
            if problem is None:
                try:
                    digest = _sha256_file(path)
                except OSError as exc:
                    problem_code = "input_unreadable"
                    problem = str(exc)

            fingerprint = digest or f"unreadable:{problem_code}:{problem}"
            occurrence_key = (str(path), fingerprint)
            occurrence = occurrences.get(occurrence_key, 0)
            occurrences[occurrence_key] = occurrence + 1
            stable_input = f"{path}\0{fingerprint}\0{occurrence}"
            document_id = (f"doc-{order}" if ordered_ids else
                           "doc-" + hashlib.sha256(stable_input.encode("utf-8")).hexdigest()[:24])
            prepared.append(
                _SourceDocument(
                    order=order,
                    path=path,
                    document_id=document_id,
                    size_bytes=size,
                    sha256=digest,
                    problem=problem,
                    problem_code=problem_code,
                )
            )
        return prepared, total_bytes

    def _document_result(
        self,
        source: _SourceDocument,
        artifact: object,
    ) -> dict[str, Any]:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("document"), dict):
            raise ConversionFailed("Converter artifact did not contain a structured Docling document")
        if not isinstance(artifact.get("conversion"), dict):
            raise ConversionFailed("Converter artifact did not contain conversion metadata")

        document = artifact["document"]
        conversion = artifact["conversion"]
        original_tables = document.get("tables", [])
        raw_texts = document.get("texts", [])
        if not isinstance(original_tables, list):
            original_tables = []
        if not isinstance(raw_texts, list):
            raw_texts = []

        pages, text_items = self._page_evidence(source.document_id, document, raw_texts)
        table_evidence = self._table_evidence(source.document_id, original_tables)
        for table in table_evidence:
            for page_id in table["page_ids"]:
                page_number = _page_number_from_id(source.document_id, page_id)
                if page_number is not None and page_number not in pages:
                    pages[page_number] = _page_record(
                        source.document_id,
                        page_number,
                        None,
                    )
                if page_number is not None:
                    pages[page_number]["table_ids"].append(table["table_id"])

        has_text = any(item["text"].strip() for item in text_items)
        has_table_text = any(
            _raw_table_has_text(table.get("original", {}))
            for table in table_evidence
        )
        raw_status = str(conversion.get("status", "unknown")).lower()
        diagnostics: list[dict[str, Any]] = []
        worker_source = artifact.get("source", {})
        worker_sha = worker_source.get("sha256") if isinstance(worker_source, dict) else None
        if source.sha256 is not None and worker_sha is not None and worker_sha != source.sha256:
            diagnostics.append(
                _diagnostic(
                    "input_changed_during_conversion",
                    "Input PDF content changed between batch preflight and conversion",
                    source,
                    details={"preflight_sha256": source.sha256, "worker_sha256": worker_sha},
                )
            )
        if raw_status == "partial_success":
            status = "partial"
            diagnostics.append(
                _diagnostic(
                    "partial_conversion",
                    "Docling returned a partial conversion; inspect the retained page and error evidence",
                    source,
                    details=conversion.get("errors", []),
                )
            )
        elif raw_status != "success":
            raise ConversionFailed(f"Converter returned unexpected status {raw_status!r}")
        else:
            status = "succeeded"
        if not has_text and not has_table_text:
            status = "empty"
            diagnostics.append(
                _diagnostic(
                    "empty_extraction",
                    "Docling produced no non-empty text items or table cells",
                    source,
                )
            )
        conversion_errors = conversion.get("errors", [])
        if (
            raw_status != "partial_success"
            and isinstance(conversion_errors, list)
            and conversion_errors
        ):
            diagnostics.append(
                _diagnostic(
                    "docling_conversion_errors",
                    "Docling reported conversion errors; inspect the retained error details and page evidence",
                    source,
                    details=conversion_errors,
                )
            )
        if any(table["normalized"].get("truncated") for table in table_evidence):
            diagnostics.append(
                _diagnostic(
                    "table_normalization_truncated",
                    "At least one normalized table exceeded the configured cell bound; its complete original table remains available",
                    source,
                )
            )
        for table in table_evidence:
            alignment = table["normalized"].get("alignment", {})
            if isinstance(alignment, dict) and alignment.get("needs_review"):
                diagnostics.append(
                    _diagnostic(
                        "table_alignment_uncertain",
                        "At least one normalized table cell has inferred or unresolved alignment; inspect the retained cell geometry and indexes",
                        source,
                        details={
                            "document_id": source.document_id,
                            "table_id": table["table_id"],
                            "page_ids": table["page_ids"],
                            "alignment": alignment,
                        },
                    )
                )

        metadata_evidence = self._document_metadata_evidence(
            source,
            text_items,
        )
        return {
            "document_id": source.document_id,
            "order": source.order,
            "status": status,
            "source": {
                "file_name": source.path.name,
                "path": str(source.path),
                "size_bytes": source.size_bytes,
                "sha256": source.sha256,
                "worker_sha256": worker_sha,
            },
            "conversion": conversion,
            "page_count": len(pages),
            "pages": [pages[number] for number in sorted(pages)],
            "ocr_evidence": {
                **conversion.get("ocr", {}),
                "enabled": True,
                "page_text_item_count": len(text_items),
                "text_items": text_items,
            },
            "tables": table_evidence,
            "metadata_evidence": metadata_evidence,
            "docling_document": document,
            "diagnostics": diagnostics,
        }

    def _page_evidence(
        self,
        document_id: str,
        document: dict[str, Any],
        raw_texts: list[object],
    ) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
        page_objects = document.get("pages", {})
        pages: dict[int, dict[str, Any]] = {}
        if isinstance(page_objects, dict):
            for key, page in page_objects.items():
                number = _to_page_number(key)
                if number is not None:
                    pages[number] = _page_record(document_id, number, page)
        elif isinstance(page_objects, list):
            for number, page in enumerate(page_objects, start=1):
                pages[number] = _page_record(document_id, number, page)

        text_items: list[dict[str, Any]] = []
        for index, raw_item in enumerate(raw_texts, start=1):
            if not isinstance(raw_item, dict):
                continue
            text = raw_item.get("text")
            if not isinstance(text, str):
                continue
            prov = raw_item.get("prov", [])
            if not isinstance(prov, list):
                continue
            item_id = f"{document_id}:text:{index:05d}"
            text_item = {
                "item_id": item_id,
                "self_ref": raw_item.get("self_ref"),
                "label": raw_item.get("label"),
                "text": text,
                "page_ids": [],
            }
            for provenance in prov:
                if not isinstance(provenance, dict):
                    continue
                number = _to_page_number(provenance.get("page_no"))
                if number is None:
                    continue
                if number not in pages:
                    pages[number] = _page_record(document_id, number, None)
                page_id = pages[number]["page_id"]
                text_item["page_ids"].append(page_id)
                pages[number]["text_item_ids"].append(item_id)
            text_items.append(text_item)
        return pages, text_items

    def _table_evidence(
        self,
        document_id: str,
        tables: list[object],
    ) -> list[dict[str, Any]]:
        evidence: list[dict[str, Any]] = []
        for index, table in enumerate(tables, start=1):
            if not isinstance(table, dict):
                continue
            table_id = f"{document_id}:table:{index:04d}"
            provenance = table.get("prov", [])
            page_ids: list[str] = []
            if isinstance(provenance, list):
                for item in provenance:
                    if isinstance(item, dict):
                        page_number = _to_page_number(item.get("page_no"))
                        if page_number is not None:
                            page_ids.append(_page_id(document_id, page_number))
            evidence.append(
                {
                    "table_id": table_id,
                    "order": index,
                    "self_ref": table.get("self_ref"),
                    "page_ids": list(dict.fromkeys(page_ids)),
                    "original": table,
                    "normalized": _normalize_table(
                        table,
                        self.config.max_normalized_table_cells,
                        document_id=document_id,
                        table_id=table_id,
                        page_ids=list(dict.fromkeys(page_ids)),
                    ),
                }
            )
        return evidence

    def _document_metadata_evidence(
        self,
        source: _SourceDocument,
        text_items: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        years: list[dict[str, Any]] = []
        entities: list[dict[str, Any]] = []
        for item in text_items:
            for line in item["text"].splitlines() or [item["text"]]:
                for match in _YEAR_EVIDENCE.finditer(line):
                    years.append(
                        {
                            "value": int(match.group(1)),
                            "source_item_ref": item["self_ref"],
                            "page_ids": item["page_ids"],
                            "text": line.strip(),
                        }
                    )
                match = _ENTITY_EVIDENCE.match(line)
                if match:
                    entities.append(
                        {
                            "value": match.group(1).strip(),
                            "source_item_ref": item["self_ref"],
                            "page_ids": item["page_ids"],
                            "text": line.strip(),
                        }
                    )
        return {"financial_year_candidates": years, "entity_candidates": entities}

    def _metadata_conflicts(
        self,
        metadata: ImportMetadata,
        documents: list[dict[str, Any]],
    ) -> dict[str, Any]:
        year_evidence: list[dict[str, Any]] = []
        entity_evidence: list[dict[str, Any]] = []
        for document in documents:
            doc_evidence = document.get("metadata_evidence", {})
            for candidate in doc_evidence.get("financial_year_candidates", []):
                year_evidence.append({**candidate, "document_id": document["document_id"]})
            for candidate in doc_evidence.get("entity_candidates", []):
                entity_evidence.append({**candidate, "document_id": document["document_id"]})

        diagnostics: list[dict[str, Any]] = []
        observed_years = sorted({item["value"] for item in year_evidence})
        if observed_years and (
            any(year != metadata.financial_year for year in observed_years)
            or len(observed_years) > 1
        ):
            diagnostics.append(
                {
                    "code": "financial_year_conflict",
                    "severity": "warning",
                    "message": "Explicitly labelled document year evidence conflicts with the import year or across documents",
                    "expected_financial_year": metadata.financial_year,
                    "observed_financial_years": observed_years,
                    "evidence": year_evidence,
                }
            )

        observed_entities = sorted({item["value"] for item in entity_evidence}, key=str.casefold)
        normalized_entities = {_normalize_identity(value) for value in observed_entities}
        expected_entity = (
            _normalize_identity(metadata.farm_name)
            if metadata.farm_name is not None
            else None
        )
        entity_mismatch = expected_entity is not None and any(
            _normalize_identity(candidate["value"]) != expected_entity
            for candidate in entity_evidence
        )
        entity_conflict = expected_entity is None and len(normalized_entities) > 1
        if entity_mismatch or entity_conflict:
            diagnostics.append(
                {
                    "code": "farm_identity_conflict",
                    "severity": "warning",
                    "message": "Explicitly labelled document entity evidence conflicts with the import farm or across documents",
                    "expected_farm_name": metadata.farm_name,
                    "observed_entities": observed_entities,
                    "evidence": entity_evidence,
                }
            )

        return {
            "evidence": {
                "financial_year_candidates": year_evidence,
                "entity_candidates": entity_evidence,
            },
            "diagnostics": diagnostics,
        }

    @staticmethod
    def _failed_document(
        source: _SourceDocument,
        *,
        code: str,
        message: str,
        status: str = "failed",
    ) -> dict[str, Any]:
        diagnostic = _diagnostic(code, message, source)
        return {
            "document_id": source.document_id,
            "order": source.order,
            "status": status,
            "source": {
                "file_name": source.path.name,
                "path": str(source.path),
                "size_bytes": source.size_bytes,
                "sha256": source.sha256,
            },
            "page_count": 0,
            "pages": [],
            "ocr_evidence": None,
            "tables": [],
            "metadata_evidence": {
                "financial_year_candidates": [],
                "entity_candidates": [],
            },
            "docling_document": None,
            "diagnostics": [diagnostic],
        }

    @staticmethod
    def _write_artifact(payload: dict[str, Any], destination: Path) -> None:
        temporary: str | None = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{destination.name}.",
                suffix=".tmp",
                dir=destination.parent,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        except (OSError, TypeError, ValueError) as exc:
            raise ConversionFailed(
                f"Could not write structured import artifact to {destination}: {exc}"
            ) from exc
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass


@dataclass(frozen=True)
class _SourceDocument:
    order: int
    path: Path
    document_id: str
    size_bytes: int
    sha256: str | None
    problem: str | None
    problem_code: str | None


def _page_record(document_id: str, page_number: int, page: object) -> dict[str, Any]:
    return {
        "page_id": _page_id(document_id, page_number),
        "page_number": page_number,
        "text_item_ids": [],
        "table_ids": [],
        "docling_page": page,
    }


def _page_id(document_id: str, page_number: int) -> str:
    return f"{document_id}:page:{page_number:05d}"


def _page_number_from_id(document_id: str, page_id: str) -> int | None:
    prefix = f"{document_id}:page:"
    if not page_id.startswith(prefix):
        return None
    try:
        return int(page_id[len(prefix):])
    except ValueError:
        return None


def _to_page_number(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _normalize_table(
    table: dict[str, Any],
    max_cells: int,
    *,
    document_id: str,
    table_id: str,
    page_ids: list[str],
) -> dict[str, Any]:
    data = table.get("data", {})
    if not isinstance(data, dict):
        data = {}
    cells = data.get("table_cells", [])
    if not isinstance(cells, list):
        cells = []
    row_count = _optional_nonnegative_int(data.get("num_rows")) or 0
    column_count = _optional_nonnegative_int(data.get("num_cols")) or 0
    if len(cells) > max_cells:
        return {
            "document_id": document_id,
            "table_id": table_id,
            "page_ids": page_ids,
            "row_count": row_count,
            "column_count": column_count,
            "rows": [],
            "cells": [],
            "truncated": True,
            "alignment": {
                "status": "truncated",
                "needs_review": True,
                "diagnostics": [
                    {
                        "code": "table_cell_limit_exceeded",
                        "message": "The source table contains more cells than the configured normalization limit",
                    }
                ],
            },
            "reason": (
                "source table exceeds the configured cell bound; "
                "the complete original table remains in original"
            ),
        }

    cell_records: list[dict[str, Any]] = []
    for index, cell in enumerate(cells, start=1):
        if not isinstance(cell, dict):
            continue
        row = _first_nonnegative_int(
            cell.get("start_row_offset_idx"),
            cell.get("row_idx"),
        )
        column = _first_nonnegative_int(
            cell.get("start_col_offset_idx"),
            cell.get("col_idx"),
        )
        row_end = _optional_nonnegative_int(cell.get("end_row_offset_idx"))
        column_end = _optional_nonnegative_int(cell.get("end_col_offset_idx"))
        row_span = _cell_span(cell.get("row_span"), row, row_end)
        column_span = _cell_span(cell.get("col_span"), column, column_end)
        bbox = cell.get("bbox") if isinstance(cell.get("bbox"), dict) else None
        row_position, row_extent, column_position, column_extent = _cell_geometry(bbox)
        cell_id = f"{table_id}:cell:{index:05d}"
        cell_records.append(
            {
                "source": cell,
                "cell_id": cell_id,
                "source_cell_ref": cell.get("self_ref"),
                "row_index": row,
                "column_index": column,
                "row_span": row_span,
                "column_span": column_span,
                "raw_text": cell.get("text") if isinstance(cell.get("text"), str) else "",
                "bbox": bbox,
                "row_position": row_position,
                "row_extent": row_extent,
                "column_position": column_position,
                "column_extent": column_extent,
                "inferred_axes": [],
            }
        )

    inferred_rows, row_conflicts = _geometry_axis_indices(cell_records, "row")
    inferred_columns, column_conflicts = _geometry_axis_indices(cell_records, "column")
    alignment_diagnostics: list[dict[str, Any]] = []
    inferred_cell_ids: list[str] = []
    unresolved_cell_ids: list[str] = []
    conflicting_cell_ids: set[str] = set()

    for index, record in enumerate(cell_records):
        if record["row_index"] is None and index in inferred_rows:
            record["row_index"] = inferred_rows[index]
            record["inferred_axes"].append("row")
        if record["column_index"] is None and index in inferred_columns:
            record["column_index"] = inferred_columns[index]
            record["inferred_axes"].append("column")
        if index in row_conflicts or index in column_conflicts:
            conflicting_cell_ids.add(record["cell_id"])
        if record["inferred_axes"]:
            inferred_cell_ids.append(record["cell_id"])
        if record["row_index"] is None or record["column_index"] is None:
            unresolved_cell_ids.append(record["cell_id"])

    if inferred_cell_ids:
        alignment_diagnostics.append(
            _alignment_diagnostic(
                "geometry_assisted_alignment",
                "Missing row or column indexes were estimated from cell geometry; verify these placements before relying on the grid",
                inferred_cell_ids,
            )
        )
    if conflicting_cell_ids:
        alignment_diagnostics.append(
            _alignment_diagnostic(
                "conflicting_geometry_alignment",
                "Cell geometry clusters conflict with indexed positions; conflicting placements were left unresolved where no unique index could be inferred",
                conflicting_cell_ids,
            )
        )
    if unresolved_cell_ids:
        alignment_diagnostics.append(
            _alignment_diagnostic(
                "incomplete_cell_alignment",
                "Some cells have neither a usable index nor enough geometry to determine their row or column",
                unresolved_cell_ids,
            )
        )

    for record in cell_records:
        row = record["row_index"]
        column = record["column_index"]
        if row is not None:
            row_count = max(row_count, row + record["row_span"])
        if column is not None:
            column_count = max(column_count, column + record["column_span"])

    if row_count > max_cells or column_count > max_cells or row_count * column_count > max_cells:
        return {
            "document_id": document_id,
            "table_id": table_id,
            "page_ids": page_ids,
            "row_count": row_count,
            "column_count": column_count,
            "rows": [],
            "cells": [],
            "truncated": True,
            "alignment": {
                "status": "truncated",
                "needs_review": True,
                "diagnostics": [
                    {
                        "code": "normalized_grid_limit_exceeded",
                        "message": "The normalized grid exceeds the configured dimension or cell limit",
                    }
                ],
            },
            "reason": (
                "normalized table exceeds the configured cell bound; "
                "the complete original table remains in original"
            ),
        }

    rows = [[""] * column_count for _ in range(row_count)]
    normalized_cells: list[dict[str, Any]] = []
    occupied: dict[tuple[int, int], str] = {}
    overlapping_cell_ids: set[str] = set()
    overlap_scan_positions = 0
    overlap_scan_incomplete = False
    for record in cell_records:
        row = record["row_index"]
        column = record["column_index"]
        placed = row is not None and column is not None
        if placed:
            covered_positions = record["row_span"] * record["column_span"]
            if overlap_scan_positions + covered_positions > MAX_SPAN_OVERLAP_SCAN_POSITIONS:
                overlap_scan_incomplete = True
            else:
                overlap_scan_positions += covered_positions
                for covered_row in range(row, min(row + record["row_span"], row_count)):
                    for covered_column in range(
                        column,
                        min(column + record["column_span"], column_count),
                    ):
                        position = (covered_row, covered_column)
                        previous_cell_id = occupied.get(position)
                        if previous_cell_id is not None:
                            overlapping_cell_ids.update(
                                (previous_cell_id, record["cell_id"])
                            )
                        else:
                            occupied[position] = record["cell_id"]
            if row < row_count and column < column_count:
                rows[row][column] = _normalize_text(record["raw_text"])

        source = record["source"]
        if record["inferred_axes"]:
            placement_source = "geometry_assisted"
        elif placed:
            placement_source = "cell_indexes"
        else:
            placement_source = "unresolved"
        normalized_cells.append(
            {
                "document_id": document_id,
                "table_id": table_id,
                "page_ids": page_ids,
                "cell_id": record["cell_id"],
                "source_cell_ref": record["source_cell_ref"],
                "row_index": row,
                "column_index": column,
                "row_span": record["row_span"],
                "column_span": record["column_span"],
                "raw_text": record["raw_text"],
                "column_header": source.get("column_header"),
                "row_header": source.get("row_header"),
                "row_section": source.get("row_section"),
                "fillable": source.get("fillable"),
                "bbox": record["bbox"],
                "placement_source": placement_source,
                "inferred_axes": record["inferred_axes"],
            }
        )

    if overlapping_cell_ids:
        alignment_diagnostics.append(
            _alignment_diagnostic(
                "overlapping_cell_alignment",
                "Multiple cells occupy at least one shared grid position after applying "
                "their full row and column spans; inspect their original geometry",
                overlapping_cell_ids,
            )
        )
    if overlap_scan_incomplete:
        alignment_diagnostics.append(
            _alignment_diagnostic(
                "span_overlap_scan_limit_exceeded",
                "Full cell-span overlap validation exceeded its work limit; verify this grid manually",
                [
                    record["cell_id"]
                    for record in cell_records
                    if record["row_index"] is not None
                    and record["column_index"] is not None
                ],
            )
        )
    alignment_needs_review = bool(
        inferred_cell_ids
        or unresolved_cell_ids
        or conflicting_cell_ids
        or overlapping_cell_ids
        or overlap_scan_incomplete
    )
    if unresolved_cell_ids or conflicting_cell_ids:
        alignment_status = "incomplete"
    elif inferred_cell_ids:
        alignment_status = "geometry_assisted"
    elif overlapping_cell_ids or overlap_scan_incomplete:
        alignment_status = "uncertain"
    else:
        alignment_status = "indexed"
    return {
        "document_id": document_id,
        "table_id": table_id,
        "page_ids": page_ids,
        "row_count": row_count,
        "column_count": column_count,
        "rows": rows,
        "cells": normalized_cells,
        "truncated": False,
        "alignment": {
            "status": alignment_status,
            "needs_review": alignment_needs_review,
            "diagnostics": alignment_diagnostics,
        },
    }


def _first_nonnegative_int(*values: object) -> int | None:
    for value in values:
        result = _optional_nonnegative_int(value)
        if result is not None:
            return result
    return None


def _optional_nonnegative_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _cell_span(value: object, start: int | None, end: int | None) -> int:
    span = _optional_nonnegative_int(value)
    if span is not None and span > 0:
        return span
    if start is not None and end is not None and end > start:
        return end - start
    return 1


def _cell_geometry(
    bbox: dict[str, Any] | None,
) -> tuple[float | None, float | None, float | None, float | None]:
    if bbox is None:
        return None, None, None, None
    try:
        left, top, right, bottom = (
            float(bbox[key]) for key in ("l", "t", "r", "b")
        )
    except (KeyError, TypeError, ValueError):
        return None, None, None, None
    if not all(math.isfinite(value) for value in (left, top, right, bottom)):
        return None, None, None, None
    if right <= left or bottom <= top:
        return None, None, None, None
    origin = str(bbox.get("coord_origin", "TOPLEFT")).upper()
    if origin == "TOPLEFT":
        row_position = top
    elif origin == "BOTTOMLEFT":
        row_position = -bottom
    else:
        row_position = None
    column_position = left
    return row_position, bottom - top, column_position, right - left


def _alignment_diagnostic(
    code: str,
    message: str,
    cell_ids: list[str] | set[str],
) -> dict[str, Any]:
    ordered_ids = sorted(cell_ids) if isinstance(cell_ids, set) else cell_ids
    return {
        "code": code,
        "message": message,
        "affected_cell_count": len(ordered_ids),
        "cell_ids": ordered_ids[:MAX_ALIGNMENT_DIAGNOSTIC_CELL_IDS],
    }


def _geometry_axis_indices(
    cells: list[dict[str, Any]],
    axis: str,
) -> tuple[dict[int, int], set[int]]:
    """Infer missing axis indexes from aligned geometry, retaining conflicts."""
    position_key = f"{axis}_position"
    extent_key = f"{axis}_extent"
    index_key = f"{axis}_index"
    points = [
        (cell[position_key], index, cell[extent_key])
        for index, cell in enumerate(cells)
        if cell[position_key] is not None and cell[extent_key] is not None
    ]
    if not points:
        return {}, set()
    tolerance = max(1.0, statistics.median(point[2] for point in points) * 0.35)
    points.sort(key=lambda point: (point[0], point[1]))
    clusters: list[list[tuple[float, int, float]]] = []
    for point in points:
        if not clusters or point[0] - clusters[-1][0][0] > tolerance:
            clusters.append([point])
        else:
            clusters[-1].append(point)

    cluster_for_cell: dict[int, int] = {}
    cluster_indexes: list[set[int]] = []
    for cluster_index, cluster in enumerate(clusters):
        explicit_indexes = {
            value
            for _, cell_index, _ in cluster
            if (value := cells[cell_index][index_key]) is not None
        }
        cluster_indexes.append(explicit_indexes)
        for _, cell_index, _ in cluster:
            cluster_for_cell[cell_index] = cluster_index

    conflicts = {
        cell_index
        for cluster_index, cluster in enumerate(clusters)
        if len(cluster_indexes[cluster_index]) > 1
        for _, cell_index, _ in cluster
    }
    resolved_by_cluster: dict[int, int] = {}
    for cluster_index, explicit_indexes in enumerate(cluster_indexes):
        if len(explicit_indexes) == 1:
            resolved_by_cluster[cluster_index] = next(iter(explicit_indexes))
    anchors = list(resolved_by_cluster.items())
    anchor_positions = [anchor for anchor, _ in anchors]
    inferred: dict[int, int] = {}
    for cell_index, cluster_index in cluster_for_cell.items():
        if cells[cell_index][index_key] is not None or cell_index in conflicts:
            continue
        if cluster_index in resolved_by_cluster:
            candidate = resolved_by_cluster[cluster_index]
        elif anchors:
            insertion_point = bisect_left(anchor_positions, cluster_index)
            nearby_anchors = anchors[max(0, insertion_point - 1):insertion_point + 1]
            nearest_distance = min(abs(cluster_index - anchor) for anchor, _ in nearby_anchors)
            candidates = {
                index + cluster_index - anchor
                for anchor, index in nearby_anchors
                if abs(cluster_index - anchor) == nearest_distance
            }
            if len(candidates) != 1 or min(candidates) < 0:
                conflicts.add(cell_index)
                continue
            candidate = next(iter(candidates))
        else:
            candidate = cluster_index
        inferred[cell_index] = candidate
    return inferred, conflicts


def _raw_table_has_text(table: object) -> bool:
    if not isinstance(table, dict):
        return False
    data = table.get("data", {})
    cells = data.get("table_cells", []) if isinstance(data, dict) else []
    if not isinstance(cells, list):
        return False
    return any(
        isinstance(cell, dict)
        and isinstance(cell.get("text"), str)
        and bool(cell["text"].strip())
        for cell in cells
    )


def _normalize_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _WHITESPACE.sub(" ", value).strip()


def _normalize_identity(value: str | None) -> str:
    if value is None:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _diagnostic(
    code: str,
    message: str,
    source: _SourceDocument,
    *,
    details: object = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "code": code,
        "severity": "error"
        if code in {
            "conversion_failed",
            "input_unreadable",
            "document_too_large",
            "document_timeout",
            "batch_timeout",
        }
        else "warning",
        "message": message,
        "document_id": source.document_id,
        "document_order": source.order,
        "source_path": str(source.path),
    }
    if details not in (None, [], {}):
        result["details"] = details
    return result
