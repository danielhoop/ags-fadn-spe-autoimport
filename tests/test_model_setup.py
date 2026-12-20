"""Model cache completion tests with a controlled downloader."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spe_autoimport import model_setup


class ModelSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="spe model setup ")
        self.root = Path(self.temporary.name)
        self.models = self.root / "partial model cache"
        self.models.mkdir()
        self.tools = self.root / "venv" / "docling-tools"
        self.tools.parent.mkdir()
        self.tools.touch()
        self.version_patch = patch(
            "spe_autoimport.model_setup.importlib.metadata.version",
            return_value="2.159.0",
        )
        self.version_patch.start()
        self.addCleanup(self.version_patch.stop)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _write_required_models(self, directory: Path) -> None:
        for relative_path in model_setup.REQUIRED_OCR_MODELS:
            model_path = directory / relative_path
            model_path.parent.mkdir(parents=True, exist_ok=True)
            model_path.write_bytes(b"controlled model weights")

    def test_partial_nonempty_directory_is_downloaded_and_manifested(self) -> None:
        (self.models / "leftover.partial").write_bytes(b"interrupted download")
        commands: list[list[str]] = []

        def downloader(command: list[str], *, check: bool) -> subprocess.CompletedProcess:
            commands.append(command)
            self._write_required_models(self.models)
            return subprocess.CompletedProcess(command, 0)

        reused = model_setup.ensure_models(
            self.models,
            self.tools,
            run_command=downloader,
        )

        self.assertFalse(reused)
        self.assertEqual(len(commands), 1)
        self.assertTrue((self.models / model_setup.MANIFEST_NAME).is_file())
        manifest = json.loads(
            (self.models / model_setup.MANIFEST_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["docling_version"], "2.159.0")
        self.assertEqual(manifest["ocr_profile"], "onnxruntime:de")
        self.assertTrue(all(path in manifest["files"] for path in model_setup.REQUIRED_OCR_MODELS))

    def test_verified_manifest_skips_and_changed_file_forces_redownload(self) -> None:
        def downloader(command: list[str], *, check: bool) -> subprocess.CompletedProcess:
            self._write_required_models(self.models)
            return subprocess.CompletedProcess(command, 0)

        model_setup.ensure_models(self.models, self.tools, run_command=downloader)
        with patch("spe_autoimport.model_setup.subprocess.run") as run_command:
            reused = model_setup.ensure_models(self.models, self.tools)
        self.assertTrue(reused)
        run_command.assert_not_called()

        (self.models / model_setup.REQUIRED_OCR_MODELS[0]).unlink()
        with patch("spe_autoimport.model_setup.subprocess.run", side_effect=downloader) as run_command:
            reused = model_setup.ensure_models(self.models, self.tools)
        self.assertFalse(reused)
        run_command.assert_called_once()

    def test_huggingface_lock_files_do_not_invalidate_model_cache(self) -> None:
        lock = self.models / "model" / ".cache" / "huggingface" / "download" / "weights.lock"

        def downloader(command: list[str], *, check: bool) -> subprocess.CompletedProcess:
            self._write_required_models(self.models)
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.touch()
            return subprocess.CompletedProcess(command, 0)

        model_setup.ensure_models(self.models, self.tools, run_command=downloader)
        manifest_path = self.models / model_setup.MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        lock_path = lock.relative_to(self.models).as_posix()
        self.assertNotIn(lock_path, manifest["files"])
        manifest["files"][lock_path] = 0  # Manifest written by older versions.
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        lock.unlink()
        with patch("spe_autoimport.model_setup.subprocess.run") as run_command:
            self.assertTrue(model_setup.ensure_models(self.models, self.tools))
        run_command.assert_not_called()

    def test_changed_size_ocr_model_is_replaced_before_new_manifest_is_written(self) -> None:
        def initial_downloader(
            command: list[str], *, check: bool
        ) -> subprocess.CompletedProcess:
            self._write_required_models(self.models)
            return subprocess.CompletedProcess(command, 0)

        model_setup.ensure_models(
            self.models,
            self.tools,
            run_command=initial_downloader,
        )

        changed_model = self.models / model_setup.REQUIRED_OCR_MODELS[0]
        truncated_bytes = b"truncated checkpoint"
        repaired_bytes = b"complete repaired OCR checkpoint"
        changed_model.write_bytes(truncated_bytes)
        self.assertNotEqual(len(truncated_bytes), len(repaired_bytes))

        def force_downloader(
            command: list[str], *, check: bool
        ) -> subprocess.CompletedProcess:
            self.assertIn("--force", command)
            self.assertFalse((self.models / model_setup.MANIFEST_NAME).exists())
            self.assertEqual(changed_model.read_bytes(), truncated_bytes)
            changed_model.write_bytes(repaired_bytes)
            return subprocess.CompletedProcess(command, 0)

        reused = model_setup.ensure_models(
            self.models,
            self.tools,
            run_command=force_downloader,
        )

        self.assertFalse(reused)
        self.assertEqual(changed_model.read_bytes(), repaired_bytes)
        manifest = json.loads(
            (self.models / model_setup.MANIFEST_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(
            manifest["files"][model_setup.REQUIRED_OCR_MODELS[0]],
            len(repaired_bytes),
        )

        with patch("spe_autoimport.model_setup.subprocess.run") as run_command:
            self.assertTrue(model_setup.ensure_models(self.models, self.tools))
        run_command.assert_not_called()

    def test_incomplete_or_failed_download_never_writes_completion_manifest(self) -> None:
        def incomplete_downloader(
            command: list[str], *, check: bool
        ) -> subprocess.CompletedProcess:
            model_path = self.models / model_setup.REQUIRED_OCR_MODELS[0]
            model_path.parent.mkdir(parents=True, exist_ok=True)
            model_path.write_bytes(b"one model only")
            return subprocess.CompletedProcess(command, 0)

        with self.assertRaisesRegex(model_setup.ModelSetupError, "required German RapidOCR"):
            model_setup.ensure_models(
                self.models,
                self.tools,
                run_command=incomplete_downloader,
            )
        self.assertFalse((self.models / model_setup.MANIFEST_NAME).exists())

        def failed_downloader(
            command: list[str], *, check: bool
        ) -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(command, 1)

        with self.assertRaisesRegex(model_setup.ModelSetupError, "download failed"):
            model_setup.ensure_models(
                self.models,
                self.tools,
                run_command=failed_downloader,
            )
        self.assertFalse((self.models / model_setup.MANIFEST_NAME).exists())

    def test_refresh_forces_download_of_a_verified_cache(self) -> None:
        def downloader(command: list[str], *, check: bool) -> subprocess.CompletedProcess:
            self.assertIn("--force", command)
            self._write_required_models(self.models)
            return subprocess.CompletedProcess(command, 0)

        model_setup.ensure_models(self.models, self.tools, run_command=downloader)
        with patch("spe_autoimport.model_setup.subprocess.run", side_effect=downloader) as run_command:
            reused = model_setup.ensure_models(self.models, self.tools, refresh=True)
        self.assertFalse(reused)
        run_command.assert_called_once()


if __name__ == "__main__":
    unittest.main()
