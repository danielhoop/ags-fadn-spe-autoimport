"""Isolated local Codex CLI implementation of the provider-neutral LLM port."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

import jsonschema

from spe_autoimport.llm import (
    ProviderDiagnostics,
    StructuredRequest,
    StructuredResponse,
    StructuredResponseError,
    StructuredResponsePort,
    build_header_classification_request,
    parse_header_classification_response,
    render_prompt,
    HeaderClassificationInput,
    HeaderEvidence,
    UnresolvedHeaderColumn,
)

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_REASONING_EFFORT = "high"
_STDOUT_LIMIT = 64 * 1024
_STDERR_LIMIT = 64 * 1024
_RESPONSE_LIMIT = 1024 * 1024
_REQUEST_LIMIT = 1024 * 1024
_STDERR_DIAGNOSTIC_LIMIT = 8 * 1024
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


class CodexAdapterError(RuntimeError):
    """Base class for sanitized local Codex adapter failures."""


class CodexExecutableNotFound(CodexAdapterError):
    """The configured Codex executable could not be launched."""


class CodexLaunchError(CodexAdapterError):
    """The configured Codex executable failed to start."""


class CodexTimeout(CodexAdapterError):
    """A structured request exceeded its deadline."""


class CodexCancelled(CodexAdapterError):
    """The caller cancelled a structured request."""


class CodexProcessError(CodexAdapterError):
    """Codex exited unsuccessfully; stderr is omitted unless explicitly enabled."""

    def __init__(
        self,
        exit_code: int,
        stdout_bytes: int,
        stderr_bytes: int,
        stderr_excerpt: str = "",
    ) -> None:
        self.exit_code = exit_code
        self.stdout_bytes = stdout_bytes
        self.stderr_bytes = stderr_bytes
        self.stderr_excerpt = stderr_excerpt
        message = (
            f"Codex exited with status {exit_code} "
            f"(stdout {stdout_bytes} bytes, stderr {stderr_bytes} bytes)"
        )
        if stderr_excerpt:
            message += f"\nCodex stderr:\n{stderr_excerpt}"
        super().__init__(message)


def _stderr_excerpt(data: bytes, total_bytes: int) -> str:
    """Return a short readable diagnostic without terminal control sequences."""
    text = data.decode("utf-8", errors="replace")
    text = _ANSI_ESCAPE.sub("", text)
    text = "".join(
        char
        for char in text
        if char in "\n\r\t" or (ord(char) >= 32 and ord(char) != 127)
    )
    text = text.strip()
    truncated = total_bytes > len(data)
    if len(text) > _STDERR_DIAGNOSTIC_LIMIT:
        text = text[:_STDERR_DIAGNOSTIC_LIMIT].rstrip()
        truncated = True
    if truncated:
        text += "\n[stderr excerpt truncated]"
    return text


class CodexOutputError(CodexAdapterError):
    """Codex returned missing, oversized, invalid, or schema-invalid JSON."""


class _BoundedCapture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.total = 0
        self._parts: list[bytes] = []
        self._kept = 0
        self._lock = threading.Lock()

    def read_stream(self, stream: Any) -> None:
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                with self._lock:
                    self.total += len(chunk)
                    keep = min(len(chunk), self.limit - self._kept)
                    if keep > 0:
                        self._parts.append(chunk[:keep])
                        self._kept += keep
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def bytes(self) -> bytes:
        with self._lock:
            return b"".join(self._parts)


@dataclass(frozen=True)
class CodexAdapterConfig:
    executable: str = "codex"
    model: str = DEFAULT_MODEL
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    timeout_seconds: float = 300.0
    max_concurrency: int = 2
    include_stderr_excerpt: bool = False
    work_root: Path | None = None
    request_limit_bytes: int = _REQUEST_LIMIT
    response_limit_bytes: int = _RESPONSE_LIMIT
    stdout_limit_bytes: int = _STDOUT_LIMIT
    stderr_limit_bytes: int = _STDERR_LIMIT
    poll_interval_seconds: float = 0.05
    terminate_grace_seconds: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.executable, str) or not self.executable.strip():
            raise ValueError("executable must be a non-empty command or path")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        if self.reasoning_effort not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("unsupported Codex reasoning effort")
        if isinstance(self.timeout_seconds, bool) or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if (
            isinstance(self.max_concurrency, bool)
            or not isinstance(self.max_concurrency, int)
            or self.max_concurrency < 1
        ):
            raise ValueError("max_concurrency must be a positive integer")
        if not isinstance(self.include_stderr_excerpt, bool):
            raise ValueError("include_stderr_excerpt must be a boolean")
        for name in (
            "request_limit_bytes", "response_limit_bytes", "stdout_limit_bytes", "stderr_limit_bytes"
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            not math.isfinite(self.poll_interval_seconds)
            or not math.isfinite(self.terminate_grace_seconds)
            or self.poll_interval_seconds <= 0
            or self.terminate_grace_seconds < 0
        ):
            raise ValueError("process polling and termination grace must be non-negative")
        if self.work_root is not None:
            object.__setattr__(self, "work_root", Path(self.work_root))

    @classmethod
    def from_environment(cls, **overrides: Any) -> "CodexAdapterConfig":
        """Load the executable override without accepting shell fragments."""
        overrides.setdefault(
            "executable", os.environ.get("SPE_AUTOIMPORT_CODEX_EXECUTABLE", "codex")
        )
        resolved = shutil.which(overrides["executable"])
        if resolved is not None:
            overrides["executable"] = resolved
        return cls(**overrides)


class LocalCodexProvider(StructuredResponsePort):
    """Run each request in a new ephemeral, read-only Codex CLI process."""

    def __init__(
        self,
        config: CodexAdapterConfig | None = None,
        *,
        process_factory: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self.config = config or CodexAdapterConfig.from_environment()
        self._process_factory = process_factory
        self._slots = threading.BoundedSemaphore(self.config.max_concurrency)

    def _argv(self, schema_path: Path, response_path: Path) -> list[str]:
        # Every option is a separate argv item. The prompt and document evidence
        # travel only on stdin; no request text is interpolated into arguments.
        return [
            self.config.executable,
            "--ask-for-approval",
            "never",
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--disable",
            "shell_tool",
            "--model",
            self.config.model,
            "-c",
            f"model_reasoning_effort={self.config.reasoning_effort}",
            "--sandbox",
            "read-only",
            "--output-schema",
            str(schema_path),
            "--json",
            "--output-last-message",
            str(response_path),
            "-",
        ]

    @staticmethod
    def _cancelled(cancellation_event: Any | None) -> bool:
        return cancellation_event is not None and cancellation_event.is_set()

    def _acquire_slot(
        self, deadline: float, cancellation_event: Any | None, request_id: str
    ) -> None:
        while True:
            if self._cancelled(cancellation_event):
                raise CodexCancelled(f"Codex request {request_id} was cancelled before launch")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexTimeout(f"Codex request {request_id} timed out waiting for capacity")
            if self._slots.acquire(timeout=min(self.config.poll_interval_seconds, remaining)):
                return

    @staticmethod
    def _stop_process(process: Any, grace_seconds: float) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt" and getattr(process, "pid", None) is not None:
            taskkill = shutil.which("taskkill")
            if taskkill is not None:
                try:
                    subprocess.run(
                        [taskkill, "/PID", str(process.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        shell=False,
                        timeout=max(1.0, grace_seconds),
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if process.poll() is not None:
                    return
        try:
            process.terminate()
        except (OSError, ProcessLookupError):
            pass
        try:
            process.wait(timeout=grace_seconds)
            return
        except (subprocess.TimeoutExpired, TimeoutError):
            pass
        try:
            process.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            process.wait(timeout=max(grace_seconds, 0.1))
        except (subprocess.TimeoutExpired, TimeoutError):
            pass

    def complete(
        self,
        request: StructuredRequest,
        *,
        cancellation_event: Any | None = None,
        timeout_seconds: float | None = None,
    ) -> StructuredResponse:
        if not isinstance(request, StructuredRequest):
            raise TypeError("request must be StructuredRequest")
        timeout = self.config.timeout_seconds if timeout_seconds is None else timeout_seconds
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        started = time.monotonic()
        deadline = started + timeout
        self._acquire_slot(deadline, cancellation_event, request.request_id)
        process: Any | None = None
        try:
            if self._cancelled(cancellation_event):
                raise CodexCancelled(f"Codex request {request.request_id} was cancelled before launch")
            prompt = render_prompt(request).encode("utf-8")
            if len(prompt) > self.config.request_limit_bytes:
                raise CodexOutputError(
                    f"Codex request {request.request_id} exceeds the configured input size limit"
                )
            input_json = json.dumps(
                dict(request.input_data), ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
            work_root = self.config.work_root
            if work_root is not None:
                work_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="spe-autoimport-codex-", dir=work_root) as temp_name:
                temp_dir = Path(temp_name)
                schema_path = temp_dir / "output.schema.json"
                response_path = temp_dir / "response.json"
                schema_path.write_text(
                    json.dumps(dict(request.output_schema), ensure_ascii=False), encoding="utf-8"
                )
                argv = self._argv(schema_path, response_path)
                creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                try:
                    process = self._process_factory(
                        argv,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        shell=False,
                        cwd=temp_dir,
                        creationflags=creationflags,
                    )
                except FileNotFoundError as exc:
                    raise CodexExecutableNotFound(
                        f"Codex executable {self.config.executable!r} was not found"
                    ) from exc
                except OSError as exc:
                    raise CodexLaunchError(
                        f"Could not launch Codex executable {self.config.executable!r}: {exc.strerror}"
                    ) from exc

                stdout_capture = _BoundedCapture(self.config.stdout_limit_bytes)
                stderr_capture = _BoundedCapture(self.config.stderr_limit_bytes)
                stdout_thread = threading.Thread(
                    target=stdout_capture.read_stream, args=(process.stdout,), daemon=True
                )
                stderr_thread = threading.Thread(
                    target=stderr_capture.read_stream, args=(process.stderr,), daemon=True
                )
                stdout_thread.start()
                stderr_thread.start()

                def send_prompt() -> None:
                    try:
                        process.stdin.write(prompt)
                        process.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        pass
                    finally:
                        try:
                            process.stdin.close()
                        except OSError:
                            pass

                stdin_thread = threading.Thread(target=send_prompt, daemon=True)
                stdin_thread.start()
                try:
                    while process.poll() is None:
                        if self._cancelled(cancellation_event):
                            self._stop_process(process, self.config.terminate_grace_seconds)
                            raise CodexCancelled(f"Codex request {request.request_id} was cancelled")
                        if time.monotonic() >= deadline:
                            self._stop_process(process, self.config.terminate_grace_seconds)
                            raise CodexTimeout(f"Codex request {request.request_id} exceeded its deadline")
                        time.sleep(min(self.config.poll_interval_seconds, max(0.001, deadline - time.monotonic())))
                except BaseException:
                    if process.poll() is None:
                        self._stop_process(process, self.config.terminate_grace_seconds)
                    for thread in (stdin_thread, stdout_thread, stderr_thread):
                        thread.join(timeout=max(1.0, self.config.terminate_grace_seconds))
                    raise
                exit_code = process.wait()
                for thread in (stdin_thread, stdout_thread, stderr_thread):
                    thread.join(timeout=max(1.0, self.config.terminate_grace_seconds))
                if any(thread.is_alive() for thread in (stdin_thread, stdout_thread, stderr_thread)):
                    self._stop_process(process, self.config.terminate_grace_seconds)
                    raise CodexAdapterError(f"Codex request {request.request_id} did not close its pipes")
                if time.monotonic() > deadline:
                    raise CodexTimeout(f"Codex request {request.request_id} exceeded its deadline")

                stdout_bytes = stdout_capture.total
                stderr_bytes = stderr_capture.total
                if exit_code != 0:
                    stderr_excerpt = (
                        _stderr_excerpt(stderr_capture.bytes(), stderr_bytes)
                        if self.config.include_stderr_excerpt
                        else ""
                    )
                    raise CodexProcessError(
                        exit_code,
                        stdout_bytes,
                        stderr_bytes,
                        stderr_excerpt,
                    )
                if not response_path.is_file():
                    raise CodexOutputError(f"Codex request {request.request_id} produced no structured output")
                response_size = response_path.stat().st_size
                if response_size > min(self.config.response_limit_bytes, _RESPONSE_LIMIT):
                    raise CodexOutputError(
                        f"Codex response for {request.request_id} exceeds the configured output size limit"
                    )
                response_bytes = response_path.read_bytes()
                try:
                    response_data = json.loads(response_bytes)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CodexOutputError(
                        f"Codex request {request.request_id} returned invalid JSON"
                    ) from exc
                if not isinstance(response_data, Mapping):
                    raise CodexOutputError("Codex structured output must be a JSON object")
                schema_violation_at: str | None = None
                try:
                    jsonschema.Draft202012Validator(dict(request.output_schema)).validate(response_data)
                except jsonschema.ValidationError as exc:
                    schema_violation_at = ".".join(map(str, exc.absolute_path)) or "$"
                if schema_violation_at is not None:
                    raise StructuredResponseError(
                        f"Codex output schema violation at {schema_violation_at}; "
                        "response does not satisfy the schema"
                    )
                diagnostics = ProviderDiagnostics(
                    provider="local-codex",
                    request_id=request.request_id,
                    prompt_version=request.prompt_version,
                    model=self.config.model,
                    reasoning_effort=self.config.reasoning_effort,
                    input_sha256=hashlib.sha256(input_json).hexdigest(),
                    input_bytes=len(input_json),
                    output_sha256=hashlib.sha256(response_bytes).hexdigest(),
                    output_bytes=len(response_bytes),
                    stdout_bytes=stdout_bytes,
                    stderr_bytes=stderr_bytes,
                    elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
                    exit_code=exit_code,
                    output_schema_id=request.output_schema.get("$id"),
                    ephemeral_session=True,
                )
                return StructuredResponse(data=response_data, diagnostics=diagnostics)
        finally:
            self._slots.release()


def _smoke() -> int:
    """Run a small synthetic header request and print sanitized diagnostics."""
    request_input = HeaderClassificationInput(
        reporting_year=2018,
        unresolved_columns=(
            UnresolvedHeaderColumn(
                column_id="smoke-current",
                header_text="Berichtsjahr 2018",
                section_context=("Bilanz",),
                evidence=(HeaderEvidence("smoke-header-current", "Berichtsjahr 2018"),),
            ),
        ),
    )
    request = build_header_classification_request(request_input)
    response = LocalCodexProvider().complete(request)
    result = parse_header_classification_response(response.data, request_input)
    print(
        json.dumps(
            {
                "status": "ok",
                "provider": response.diagnostics.provider,
                "model": response.diagnostics.model,
                "reasoning_effort": response.diagnostics.reasoning_effort,
                "prompt_version": response.diagnostics.prompt_version,
                "classifications": [
                    {"column_id": item.column_id, "role": item.role.value, "year": item.year}
                    for item in result.column_classifications
                ],
                "diagnostics": {
                    "request_id": response.diagnostics.request_id,
                    "input_bytes": response.diagnostics.input_bytes,
                    "output_bytes": response.diagnostics.output_bytes,
                    "elapsed_ms": response.diagnostics.elapsed_ms,
                    "ephemeral_session": response.diagnostics.ephemeral_session,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_smoke())
