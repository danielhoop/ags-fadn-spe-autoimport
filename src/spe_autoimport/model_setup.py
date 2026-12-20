"""Download and verify the local Docling model cache used by setup scripts."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence

MANIFEST_NAME = ".spe-autoimport-models.json"
MANIFEST_SCHEMA = 1
REQUIRED_OCR_MODELS = (
    "RapidOcr/PP-OCRv6_det_small.onnx",
    "RapidOcr/PP-OCRv6_rec_small.onnx",
    "RapidOcr/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
)


class ModelSetupError(RuntimeError):
    """Raised when the Docling model download is incomplete or fails."""


def _download_metadata(path: Path) -> bool:
    parts = path.parts
    return any(parts[index:index + 2] == (".cache", "huggingface") for index in range(len(parts) - 1))


def _expected_manifest(model_directory: Path) -> dict[str, object] | None:
    manifest_path = model_directory / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None

    if not isinstance(manifest, dict):
        return None
    if manifest.get("schema") != MANIFEST_SCHEMA:
        return None
    if manifest.get("docling_version") != importlib.metadata.version("docling"):
        return None

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return None

    for relative_path, expected_size in files.items():
        if not isinstance(relative_path, str):
            return None
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            return None
        if _download_metadata(relative):
            continue
        if not isinstance(expected_size, int) or expected_size <= 0:
            return None
        candidate = model_directory / relative
        try:
            if not candidate.is_file() or candidate.stat().st_size != expected_size:
                return None
        except OSError:
            return None

    if any(relative_path not in files for relative_path in REQUIRED_OCR_MODELS):
        return None
    return manifest


def _file_inventory(model_directory: Path) -> dict[str, int]:
    inventory: dict[str, int] = {}
    for path in model_directory.rglob("*"):
        if not path.is_file() or path.name.startswith(f"{MANIFEST_NAME}.") or _download_metadata(path.relative_to(model_directory)):
            continue
        try:
            inventory[path.relative_to(model_directory).as_posix()] = path.stat().st_size
        except OSError as exc:
            raise ModelSetupError(f"Could not inspect downloaded model file {path}: {exc}") from exc
    return inventory


def _write_manifest(model_directory: Path, files: dict[str, int]) -> None:
    missing = [
        relative_path
        for relative_path in REQUIRED_OCR_MODELS
        if files.get(relative_path, 0) <= 0
    ]
    if missing:
        missing_list = ", ".join(missing)
        raise ModelSetupError(
            "Docling model download returned success but required German RapidOCR "
            f"models are missing: {missing_list}. Rerun setup with model repository access."
        )

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "docling_version": importlib.metadata.version("docling"),
        "ocr_profile": "onnxruntime:de",
        "files": files,
    }
    manifest_path = model_directory / MANIFEST_NAME
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{MANIFEST_NAME}.", suffix=".tmp", dir=model_directory
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="\n") as output:
            json.dump(manifest, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.write("\n")
        os.replace(temporary_name, manifest_path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def ensure_models(
    model_directory: Path,
    docling_tools: Path,
    *,
    refresh: bool = False,
    run_command=None,
) -> bool:
    """Ensure models are present; return True when an existing cache was reused."""
    model_directory = model_directory.expanduser().resolve()
    docling_tools = docling_tools.expanduser().resolve()
    model_directory.mkdir(parents=True, exist_ok=True)
    manifest_path = model_directory / MANIFEST_NAME

    if not refresh and _expected_manifest(model_directory) is not None:
        print("Verified Docling model manifest; skipping download.")
        return True

    try:
        manifest_path.unlink(missing_ok=True)
    except OSError as exc:
        raise ModelSetupError(f"Could not invalidate the old model manifest: {exc}") from exc

    command = [
        str(docling_tools),
        "models",
        "download",
        "--force",
        "--output-dir",
        str(model_directory),
        "--rapidocr-backend-lang",
        "onnxruntime:de",
    ]
    print("Downloading Docling models and German RapidOCR assets...")
    try:
        command_runner = run_command or subprocess.run
        result = command_runner(command, check=False)
    except OSError as exc:
        raise ModelSetupError(
            f"Could not start Docling model download with {docling_tools}: {exc}"
        ) from exc
    if result.returncode != 0:
        raise ModelSetupError(
            "Docling model download failed. Check model-repository connectivity and rerun setup."
        )

    files = _file_inventory(model_directory)
    if not files:
        raise ModelSetupError(
            "Docling model download returned success but no model files were found. "
            "Rerun setup with model repository access."
        )
    _write_manifest(model_directory, files)
    print(f"Verified {len(files)} downloaded model files.")
    return False


def _parse_args(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-directory", required=True, type=Path)
    parser.add_argument("--docling-tools", required=True, type=Path)
    parser.add_argument("--refresh", action="store_true")
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    options = _parse_args(arguments)
    try:
        ensure_models(
            options.model_directory,
            options.docling_tools,
            refresh=options.refresh,
        )
    except (ModelSetupError, importlib.metadata.PackageNotFoundError) as exc:
        print(f"Model setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
