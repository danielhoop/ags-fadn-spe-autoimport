"""Batch order, provenance, diagnostics, and cleanup tests."""

from __future__ import annotations

import hashlib
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from spe_autoimport.batch import (
    ImportBatchConfig,
    ImportBatchConverter,
    ImportMetadata,
    ImportRequest,
    _normalize_table,
)
from spe_autoimport.conversion import ConversionCancelled, ConversionTimedOut


class ControlledConverter:
    """Return deterministic Docling-shaped fixtures without loading Docling."""

    def __init__(self) -> None:
        self.calls: list[Path] = []
        self.limits: list[tuple[int | None, int | None]] = []

    def convert(
        self,
        input_pdf: Path | str,
        output_json: Path | str,
        *,
        cancellation_event: threading.Event | None = None,
        timeout_seconds: float | None = None,
        max_file_bytes: int | None = None,
        max_pages: int | None = None,
    ) -> Path:
        source = Path(input_pdf)
        self.calls.append(source)
        self.limits.append((max_file_bytes, max_pages))
        contents = source.read_bytes().decode("utf-8")
        if contents == "timeout":
            raise ConversionTimedOut("controlled timeout")
        if contents == "cancel":
            raise ConversionCancelled("controlled cancellation")

        text_items = [] if contents in {"empty", "partial-empty"} else [
            {
                "self_ref": "#/texts/0",
                "label": "text",
                "text": contents,
                "prov": [{"page_no": 1}],
            }
        ]
        table_cells = [] if contents in {"empty", "partial-empty"} else [
            {
                "start_row_offset_idx": 0,
                "end_row_offset_idx": 1,
                "start_col_offset_idx": 0,
                "end_col_offset_idx": 1,
                "text": " Account   number ",
            },
            {
                "start_row_offset_idx": 0,
                "end_row_offset_idx": 1,
                "start_col_offset_idx": 1,
                "end_col_offset_idx": 2,
                "text": "Amount",
            },
            {
                "start_row_offset_idx": 1,
                "end_row_offset_idx": 2,
                "start_col_offset_idx": 0,
                "end_col_offset_idx": 1,
                "text": "1000",
            },
            {
                "start_row_offset_idx": 1,
                "end_row_offset_idx": 2,
                "start_col_offset_idx": 1,
                "end_col_offset_idx": 2,
                "text": "1 234.50",
            },
        ]
        table = {
            "self_ref": "#/tables/0",
            "prov": [{"page_no": 1}],
            "data": {
                "num_rows": 2,
                "num_cols": 2,
                "table_cells": table_cells,
            },
        }
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        payload = {
            "schema": "spe-autoimport.docling-document/v1",
            "source": {
                "file_name": source.name,
                "path": str(source.resolve()),
                "sha256": digest,
            },
            "conversion": {
                "engine": "docling",
                "version": "controlled-fixture",
                "status": "partial_success" if contents == "partial-empty" else "success",
                "ocr": {"engine": "rapidocr", "language": "iso:de"},
                "errors": (
                    [{"kind": "page", "message": "one page item was skipped"}]
                    if contents == "warnings"
                    else []
                ),
            },
            "document": {
                "pages": {"1": {"page_number": 1}},
                "texts": text_items,
                "tables": [] if contents in {"empty", "partial-empty"} else [table],
            },
        }
        output = Path(output_json)
        output.write_text(json.dumps(payload), encoding="utf-8")
        return output


class TableNormalizationSpanTests(unittest.TestCase):
    def _normalize(self, cells: list[dict], rows: int, columns: int) -> dict:
        return _normalize_table(
            {
                "data": {
                    "num_rows": rows,
                    "num_cols": columns,
                    "table_cells": cells,
                }
            },
            64,
            document_id="doc-test",
            table_id="table-test",
            page_ids=["doc-test:page:00001"],
        )

    def test_column_span_overlap_requires_review(self) -> None:
        normalized = self._normalize(
            [
                {
                    "start_row_offset_idx": 0,
                    "end_row_offset_idx": 1,
                    "start_col_offset_idx": 0,
                    "end_col_offset_idx": 2,
                    "text": "merged heading",
                },
                {
                    "start_row_offset_idx": 0,
                    "end_row_offset_idx": 1,
                    "start_col_offset_idx": 1,
                    "end_col_offset_idx": 2,
                    "text": "amount",
                },
            ],
            rows=1,
            columns=2,
        )

        self.assertEqual(normalized["alignment"]["status"], "uncertain")
        self.assertTrue(normalized["alignment"]["needs_review"])
        diagnostic = next(
            item
            for item in normalized["alignment"]["diagnostics"]
            if item["code"] == "overlapping_cell_alignment"
        )
        self.assertEqual(
            set(diagnostic["cell_ids"]),
            {"table-test:cell:00001", "table-test:cell:00002"},
        )

    def test_row_span_overlap_requires_review(self) -> None:
        normalized = self._normalize(
            [
                {
                    "start_row_offset_idx": 0,
                    "end_row_offset_idx": 2,
                    "start_col_offset_idx": 0,
                    "end_col_offset_idx": 1,
                    "text": "merged row label",
                },
                {
                    "start_row_offset_idx": 1,
                    "end_row_offset_idx": 2,
                    "start_col_offset_idx": 0,
                    "end_col_offset_idx": 1,
                    "text": "conflicting row label",
                },
            ],
            rows=2,
            columns=1,
        )

        self.assertEqual(normalized["alignment"]["status"], "uncertain")
        self.assertTrue(normalized["alignment"]["needs_review"])
        self.assertIn(
            "overlapping_cell_alignment",
            {item["code"] for item in normalized["alignment"]["diagnostics"]},
        )

    def test_touching_rectangles_without_shared_grid_positions_are_not_overlaps(self) -> None:
        normalized = self._normalize(
            [
                {
                    "start_row_offset_idx": 0,
                    "end_row_offset_idx": 2,
                    "start_col_offset_idx": 0,
                    "end_col_offset_idx": 1,
                    "text": "vertical cell",
                },
                {
                    "start_row_offset_idx": 1,
                    "end_row_offset_idx": 2,
                    "start_col_offset_idx": 1,
                    "end_col_offset_idx": 2,
                    "text": "adjacent cell",
                },
            ],
            rows=2,
            columns=2,
        )

        self.assertEqual(normalized["alignment"]["status"], "indexed")
        self.assertFalse(normalized["alignment"]["needs_review"])
        self.assertNotIn(
            "overlapping_cell_alignment",
            {item["code"] for item in normalized["alignment"]["diagnostics"]},
        )


class ImportBatchConverterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory(prefix="spe ordered import ")
        self.root = Path(self.temporary.name)
        self.work_root = self.root / "batch temporary files"
        self.work_root.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _source(self, parent: str, name: str, contents: str) -> Path:
        directory = self.root / parent
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_text(contents, encoding="utf-8")
        return path

    def _metadata(self, *, year: int = 2024, farm_name: str | None = None) -> ImportMetadata:
        return ImportMetadata(
            import_id="import-review-1",
            farm_id="farm-review-1",
            farm_name=farm_name,
            financial_year=year,
        )

    def _batch(self, converter: ControlledConverter) -> ImportBatchConverter:
        return ImportBatchConverter(
            converter,
            ImportBatchConfig(work_root=self.work_root),
        )

    def test_preserves_caller_order_and_distinguishes_same_name_paths(self) -> None:
        first = self._source("farm A", "abschluss.pdf", "Berichtsjahr: 2024")
        second = self._source("farm B", "abschluss.pdf", "Betrieb: Hof Beta")
        converter = ControlledConverter()
        output = self.root / "artifacts" / "batch.json"

        result = self._batch(converter).convert(
            ImportRequest(self._metadata(), (second, first)),
            output,
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        documents = artifact["documents"]
        self.assertEqual(converter.calls, [second.resolve(), first.resolve()])
        self.assertEqual([item["order"] for item in documents], [1, 2])
        self.assertEqual(
            [item["source"]["path"] for item in documents],
            [str(second.resolve()), str(first.resolve())],
        )
        self.assertNotEqual(documents[0]["document_id"], documents[1]["document_id"])
        self.assertNotEqual(documents[0]["pages"][0]["page_id"], documents[1]["pages"][0]["page_id"])
        self.assertEqual(documents[0]["tables"][0]["original"]["self_ref"], "#/tables/0")
        self.assertEqual(
            documents[0]["tables"][0]["normalized"]["rows"][0],
            ["Account number", "Amount"],
        )
        self.assertEqual(documents[0]["tables"][0]["page_ids"], [documents[0]["pages"][0]["page_id"]])
        self.assertEqual(list(self.work_root.iterdir()), [])

        repeated_result = self._batch(ControlledConverter()).convert(
            ImportRequest(self._metadata(), (second, first)),
            self.root / "artifacts" / "batch-repeat.json",
        )
        repeated = json.loads(repeated_result.read_text(encoding="utf-8"))
        self.assertEqual(
            [item["document_id"] for item in documents],
            [item["document_id"] for item in repeated["documents"]],
        )
        self.assertEqual(
            [item["pages"][0]["page_id"] for item in documents],
            [item["pages"][0]["page_id"] for item in repeated["documents"]],
        )

    def test_records_unreadable_empty_timeout_and_continues(self) -> None:
        missing = self.root / "missing input.pdf"
        empty = self._source("empty", "empty.pdf", "empty")
        timeout = self._source("slow", "timeout.pdf", "timeout")
        good = self._source("good", "good.pdf", "readable page text")
        converter = ControlledConverter()

        result = self._batch(converter).convert(
            ImportRequest(self._metadata(), (missing, empty, timeout, good)),
            self.root / "diagnostics.json",
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(
            [document["status"] for document in artifact["documents"]],
            ["failed", "empty", "timed_out", "succeeded"],
        )
        codes = {diagnostic["code"] for diagnostic in artifact["diagnostics"]}
        self.assertTrue({"input_unreadable", "empty_extraction", "document_timeout"}.issubset(codes))
        self.assertTrue(artifact["needs_review"])
        self.assertEqual(converter.calls, [empty.resolve(), timeout.resolve(), good.resolve()])
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_conflicting_labelled_identity_and_year_evidence_need_review(self) -> None:
        source = self._source(
            "mismatch",
            "abschluss.pdf",
            "Gesch\u00e4ftsjahr: 2023\nBetrieb\uFF1A Hof Beta",
        )
        converter = ControlledConverter()

        result = self._batch(converter).convert(
            ImportRequest(self._metadata(farm_name="Hof Alpha"), (source,)),
            self.root / "review.json",
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        codes = {diagnostic["code"] for diagnostic in artifact["diagnostics"]}
        self.assertIn("financial_year_conflict", codes)
        self.assertIn("farm_identity_conflict", codes)
        self.assertTrue(artifact["needs_review"])

    def test_docling_errors_are_review_diagnostics(self) -> None:
        source = self._source("warning", "warning.pdf", "warnings")

        result = self._batch(ControlledConverter()).convert(
            ImportRequest(self._metadata(), (source,)),
            self.root / "warning.json",
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        diagnostic = next(
            item
            for item in artifact["diagnostics"]
            if item["code"] == "docling_conversion_errors"
        )
        self.assertEqual(diagnostic["details"][0]["kind"], "page")
        self.assertTrue(artifact["needs_review"])

    def test_partial_empty_conversion_reports_both_diagnostics(self) -> None:
        source = self._source("partial", "partial.pdf", "partial-empty")
        result = self._batch(ControlledConverter()).convert(
            ImportRequest(self._metadata(), (source,)), self.root / "partial.json"
        )
        artifact = json.loads(result.read_text(encoding="utf-8"))
        codes = {item["code"] for item in artifact["diagnostics"]}
        self.assertTrue({"partial_conversion", "empty_extraction"}.issubset(codes))
        self.assertEqual(artifact["documents"][0]["status"], "empty")
        self.assertEqual(artifact["status"], "failed")

    def test_passes_batch_limits_to_conversion_port(self) -> None:
        source = self._source("limits", "input.pdf", "readable")
        converter = ControlledConverter()
        batch = ImportBatchConverter(
            converter,
            ImportBatchConfig(max_document_bytes=1234, max_pages_per_document=3),
        )
        batch.convert(ImportRequest(self._metadata(), (source,)), self.root / "limits.json")
        self.assertEqual(converter.limits, [(1234, 3)])

    def test_enforces_import_resource_bounds(self) -> None:
        source = self._source("large", "too-large.pdf", "123456789")
        converter = ControlledConverter()
        batch = ImportBatchConverter(
            converter,
            ImportBatchConfig(
                max_document_bytes=4,
                max_total_bytes=16,
                work_root=self.work_root,
            ),
        )

        result = batch.convert(
            ImportRequest(self._metadata(), (source,)),
            self.root / "bounded.json",
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(artifact["documents"][0]["diagnostics"][0]["code"], "document_too_large")
        self.assertEqual(converter.calls, [])
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_pre_cancelled_batch_is_a_structured_cancelled_import(self) -> None:
        source = self._source("cancelled", "cancelled.pdf", "readable")
        cancellation = threading.Event()
        cancellation.set()
        converter = ControlledConverter()

        result = self._batch(converter).convert(
            ImportRequest(self._metadata(), (source,)),
            self.root / "cancelled.json",
            cancellation_event=cancellation,
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "cancelled")
        self.assertEqual(artifact["documents"][0]["status"], "cancelled")
        self.assertEqual(converter.calls, [])
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_cancellation_stops_starting_later_documents(self) -> None:
        cancelled = self._source("cancel", "cancel.pdf", "cancel")
        later = self._source("later", "later.pdf", "readable")
        converter = ControlledConverter()

        result = self._batch(converter).convert(
            ImportRequest(self._metadata(), (cancelled, later)),
            self.root / "cancel-during-import.json",
        )

        artifact = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual([item["status"] for item in artifact["documents"]], ["cancelled", "cancelled"])
        self.assertEqual(converter.calls, [cancelled.resolve()])
        self.assertEqual(list(self.work_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

