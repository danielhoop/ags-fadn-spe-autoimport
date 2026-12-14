"""Adapter lifecycle tests with controlled worker processes."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from spe_autoimport.conversion import (
    ConversionAdapter,
    ConversionCancelled,
    ConversionConfig,
    ConversionFailed,
    ConversionTimedOut,
)


def successful_worker(
    input_path: str,
    artifact_path: str,
    error_path: str,
    timeout_seconds: float,
    ocr_language: str,
    artifacts_path: str | None,
    max_pages: int,
    max_file_bytes: int,
) -> None:
    Path(artifact_path).write_text(
        json.dumps({
            "source": Path(input_path).name,
            "structured": True,
            "workspace_is_cwd": Path.cwd() == Path(artifact_path).parent,
            "workspace_is_temp": Path(tempfile.gettempdir()) == Path.cwd(),
            "workspace_is_env_temp": Path(os.environ["TEMP"]) == Path.cwd(),
        }),
        encoding="utf-8",
    )


def failing_worker(
    input_path: str,
    artifact_path: str,
    error_path: str,
    timeout_seconds: float,
    ocr_language: str,
    artifacts_path: str | None,
    max_pages: int,
    max_file_bytes: int,
) -> None:
    Path(error_path).write_text(
        json.dumps({"kind": "conversion_failure", "message": "controlled failure"}),
        encoding="utf-8",
    )
    raise SystemExit(1)


def slow_worker(
    input_path: str,
    artifact_path: str,
    error_path: str,
    timeout_seconds: float,
    ocr_language: str,
    artifacts_path: str | None,
    max_pages: int,
    max_file_bytes: int,
) -> None:
    time.sleep(60)


class ConversionAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory(prefix="spe autoimport tests ")
        self.root = Path(self.temporary.name)
        self.input_pdf = self.root / "source folder" / "Agro Office.pdf"
        self.input_pdf.parent.mkdir()
        self.input_pdf.write_bytes(b"controlled fixture, no Docling runtime required")
        self.work_root = self.root / "temporary work"
        self.work_root.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _adapter(self, worker, timeout: float = 2.0) -> ConversionAdapter:
        return ConversionAdapter(
            ConversionConfig(timeout_seconds=timeout, work_root=self.work_root),
            worker_target=worker,
        )

    def test_success_writes_artifact_and_cleans_request_directory(self) -> None:
        output = self.root / "output folder" / "result.json"

        result = self._adapter(successful_worker).convert(self.input_pdf, output)

        self.assertEqual(result, output.resolve())
        artifact = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(artifact["source"], "Agro Office.pdf")
        self.assertTrue(artifact["workspace_is_cwd"])
        self.assertTrue(artifact["workspace_is_temp"])
        self.assertTrue(artifact["workspace_is_env_temp"])
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_conversion_exception_is_actionable_and_cleans_request_directory(self) -> None:
        with self.assertRaisesRegex(ConversionFailed, "controlled failure"):
            self._adapter(failing_worker).convert(self.input_pdf, self.root / "failed.json")
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_timeout_stops_worker_and_cleans_request_directory(self) -> None:
        with self.assertRaises(ConversionTimedOut):
            self._adapter(slow_worker, timeout=0.2).convert(
                self.input_pdf, self.root / "timed out.json"
            )
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_cancellation_stops_worker_and_cleans_request_directory(self) -> None:
        cancellation = threading.Event()
        timer = threading.Timer(0.2, cancellation.set)
        timer.start()

        with self.assertRaises(ConversionCancelled):
            self._adapter(slow_worker, timeout=5).convert(
                self.input_pdf,
                self.root / "cancelled.json",
                cancellation_event=cancellation,
            )
        timer.join()
        self.assertEqual(list(self.work_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

