"""Timeout-bounded, request-isolated PDF conversion adapter."""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from spe_autoimport._docling_worker import convert_pdf_worker

DEFAULT_TIMEOUT_SECONDS = 600.0
MAX_TIMEOUT_SECONDS = 3600.0
DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_PAGES = 1000
DOCUMENT_SUFFIXES = frozenset({".pdf", ".png", ".jpg", ".jpeg"})
HARD_MAX_FILE_BYTES = 1024 * 1024 * 1024
HARD_MAX_PAGES = 10_000
WORKER_STOP_GRACE_SECONDS = 2.0
POLL_INTERVAL_SECONDS = 0.1


def _run_in_workspace(worker_target: Callable, workspace: str, args: tuple, quiet: bool) -> None:
    """Direct worker and library temporary files into the request workspace."""
    os.chdir(workspace)
    for name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[name] = workspace
    tempfile.tempdir = workspace
    if quiet:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            worker_target(*args)
    else:
        worker_target(*args)


class ConversionError(RuntimeError):
    """Base class for actionable conversion failures."""


class DoclingRuntimeMissing(ConversionError):
    """Raised when the configured Python environment has no usable Docling."""


class ConversionFailed(ConversionError):
    """Raised when Docling cannot convert or serialize the input PDF."""


class ConversionTimedOut(ConversionError):
    """Raised after the isolated worker is stopped at its time limit."""


class ConversionCancelled(ConversionError):
    """Raised after a caller cancels and the isolated worker is stopped."""


class ConversionWorkerFailed(ConversionError):
    """Raised when the worker exits without returning a conversion result."""


@dataclass(frozen=True)
class ConversionConfig:
    """Runtime limits and storage locations for one conversion."""

    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    ocr_language: str = "iso:de"
    work_root: Path | None = None
    artifacts_path: Path | None = None
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_pages: int = DEFAULT_MAX_PAGES
    screen_ocr: bool = True
    quiet_worker: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.screen_ocr, bool):
            raise ValueError("screen_ocr must be a boolean")
        timeout = self.timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("timeout_seconds must be a number between 0 and 3600")
        if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT_SECONDS:
            raise ValueError("timeout_seconds must be greater than 0 and at most 3600")
        if not isinstance(self.ocr_language, str) or not self.ocr_language.strip():
            raise ValueError("ocr_language must be a non-empty Docling language tag")
        for field_name in ("max_file_bytes", "max_pages"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.max_file_bytes > HARD_MAX_FILE_BYTES:
            raise ValueError(f"max_file_bytes must not exceed {HARD_MAX_FILE_BYTES}")
        if self.max_pages > HARD_MAX_PAGES:
            raise ValueError(f"max_pages must not exceed {HARD_MAX_PAGES}")


class PdfConversionPort(Protocol):
    """Replaceable boundary for converting one local PDF to structured JSON."""

    def convert(
        self,
        input_pdf: Path | str,
        output_json: Path | str,
        *,
        cancellation_event: threading.Event | None = None,
        timeout_seconds: float | None = None,
        max_file_bytes: int | None = None,
        max_pages: int | None = None,
    ) -> Path: ...


class ConversionAdapter(PdfConversionPort):
    """Convert a local PDF into a structured JSON artifact in a worker process.

    The child process isolates Docling's native libraries and model execution.
    Its temporary working directory is unique to this conversion and is removed
    only after the worker has exited.
    """

    def __init__(
        self,
        config: ConversionConfig | None = None,
        *,
        worker_target: Callable[..., None] = convert_pdf_worker,
    ) -> None:
        self.config = config or ConversionConfig()
        self._worker_target = worker_target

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
        """Convert ``input_pdf`` and atomically write a Docling JSON artifact."""
        timeout = (
            self.config.timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
            or timeout > MAX_TIMEOUT_SECONDS
        ):
            raise ValueError(
                f"timeout_seconds must be greater than 0 and at most {MAX_TIMEOUT_SECONDS:g}"
            )
        for name, value in (("max_file_bytes", max_file_bytes), ("max_pages", max_pages)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ValueError(f"{name} must be a positive integer")
        file_limit = min(self.config.max_file_bytes, max_file_bytes or self.config.max_file_bytes)
        page_limit = min(self.config.max_pages, max_pages or self.config.max_pages)
        source = Path(input_pdf).expanduser().resolve()
        destination = Path(output_json).expanduser().resolve()
        self._validate_paths(source, destination)
        try:
            file_size = source.stat().st_size
        except OSError as exc:
            raise ConversionFailed(f"Could not inspect input PDF {source}: {exc}") from exc
        if file_size > file_limit:
            raise ConversionFailed(
                f"Input PDF is {file_size} bytes; the configured limit is "
                f"{file_limit} bytes: {source}"
            )

        work_root = self.config.work_root
        if work_root is not None:
            work_root = Path(work_root).expanduser().resolve()
            work_root.mkdir(parents=True, exist_ok=True)

        temporary_directory = tempfile.TemporaryDirectory(
            prefix="spe-autoimport-docling-",
            dir=work_root,
        )
        workspace = Path(temporary_directory.name)
        artifact_path = workspace / "document.json"
        error_path = workspace / "worker-error.json"
        artifacts_path = (
            str(Path(self.config.artifacts_path).expanduser().resolve())
            if self.config.artifacts_path is not None
            else None
        )
        process = multiprocessing.get_context("spawn").Process(
            target=_run_in_workspace,
            args=(
                self._worker_target,
                str(workspace),
                (
                    str(source),
                    str(artifact_path),
                    str(error_path),
                    timeout,
                    self.config.ocr_language,
                    artifacts_path,
                    page_limit,
                    file_limit,
                ) + ((self.config.screen_ocr,) if self._worker_target is convert_pdf_worker else ()),
                self.config.quiet_worker,
            ),
            name="spe-autoimport-docling-worker",
        )

        deadline = time.monotonic() + timeout
        try:
            process.start()
        except Exception as exc:
            temporary_directory.cleanup()
            raise ConversionWorkerFailed(
                f"Could not start the isolated Docling worker: {exc}"
            ) from exc

        try:
            while process.is_alive():
                if cancellation_event is not None and cancellation_event.is_set():
                    self._stop_worker(process)
                    raise ConversionCancelled("PDF conversion was cancelled")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._stop_worker(process)
                    raise ConversionTimedOut(
                        "Docling exceeded the configured conversion timeout "
                        f"of {timeout:g} seconds; the worker "
                        "was stopped and its temporary files were removed"
                    )
                process.join(min(remaining, POLL_INTERVAL_SECONDS))

            if cancellation_event is not None and cancellation_event.is_set():
                raise ConversionCancelled("PDF conversion was cancelled")
            if time.monotonic() >= deadline:
                raise ConversionTimedOut(
                    "Docling completed after the configured conversion timeout "
                    f"of {timeout:g} seconds"
                )
            if error_path.is_file():
                self._raise_worker_error(error_path, process.exitcode)
            if process.exitcode != 0:
                self._raise_worker_error(error_path, process.exitcode)
            if not artifact_path.is_file():
                self._raise_worker_error(error_path, process.exitcode)

            self._publish_artifact(artifact_path, destination)
            return destination
        except KeyboardInterrupt as exc:
            self._stop_worker(process)
            raise ConversionCancelled(
                "PDF conversion was interrupted; the worker was stopped"
            ) from exc
        finally:
            if process.is_alive():
                self._stop_worker(process)
            process.close()
            temporary_directory.cleanup()

    @staticmethod
    def _validate_paths(source: Path, destination: Path) -> None:
        if not source.exists():
            raise ConversionFailed(f"Input PDF does not exist: {source}")
        if not source.is_file():
            raise ConversionFailed(f"Input PDF is not a file: {source}")
        if source.suffix.lower() not in DOCUMENT_SUFFIXES:
            raise ConversionFailed(f"Input must be a PDF, PNG or JPEG file: {source}")
        if destination.suffix.lower() != ".json":
            raise ConversionFailed(
                f"Output artifact must use a .json extension: {destination}"
            )
        if source == destination:
            raise ConversionFailed("Input PDF and output artifact must be different files")

    @staticmethod
    def _stop_worker(process: multiprocessing.Process) -> None:
        if not process.is_alive():
            return
        process.terminate()
        process.join(WORKER_STOP_GRACE_SECONDS)
        if process.is_alive():
            process.kill()
            process.join(WORKER_STOP_GRACE_SECONDS)
        if process.is_alive():
            raise ConversionWorkerFailed(
                "The Docling worker did not stop after terminate and kill"
            )

    @staticmethod
    def _raise_worker_error(error_path: Path, exit_code: int | None) -> None:
        try:
            error = json.loads(error_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise ConversionWorkerFailed(
                "The Docling worker exited without a readable result "
                f"(exit code {exit_code})"
            ) from None

        message = str(error.get("message") or "No error details were returned")
        if error.get("kind") == "missing_runtime":
            raise DoclingRuntimeMissing(
                "Docling is unavailable in the active Python environment. "
                "Install the project from the repository root with `python -m pip install -r scripts/requirements.txt`. "
                f"Details: {message}"
            )
        if error.get("kind") == "conversion_failure":
            raise ConversionFailed(f"Docling could not convert the PDF: {message}")
        raise ConversionWorkerFailed(
            f"Docling worker failed (exit code {exit_code}): {message}"
        )

    @staticmethod
    def _publish_artifact(artifact_path: Path, destination: Path) -> None:
        temporary_output: str | None = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_output = tempfile.mkstemp(
                prefix=f".{destination.name}.",
                suffix=".tmp",
                dir=destination.parent,
            )
            with (
                os.fdopen(descriptor, "wb") as target,
                artifact_path.open("rb") as source,
            ):
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary_output, destination)
        except OSError as exc:
            raise ConversionFailed(
                f"Could not write the structured artifact to {destination}: {exc}"
            ) from exc
        finally:
            if temporary_output is not None:
                try:
                    os.unlink(temporary_output)
                except FileNotFoundError:
                    pass

