"""Persistent test artifacts for Docling and OpenAI integration checks."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable

import jsonschema

from spe_autoimport.conversion import ConversionAdapter, ConversionConfig
from spe_autoimport.llm import StructuredRequest, StructuredResponse
from spe_autoimport.openai_adapter import OpenAIAdapterConfig, OpenAIProvider

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"
TEST_ARTIFACTS = ARTIFACTS / "test-cache"


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".integration-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            file.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def pdf_artifact_dir(source: Path, *, root: Path = TEST_ARTIFACTS) -> Path:
    """Give each PDF name and content its own persistent artifact directory."""
    with source.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    return root / f"{source.stem}-{digest[:16]}"


def _copy_artifact(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".integration-", suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def _matches_pdf_artifact(output: Path, digest: str) -> bool:
    if not output.is_file():
        return False
    try:
        artifact = json.loads(output.read_text(encoding="utf-8"))
        return (artifact.get("schema") == "spe-autoimport.docling-document/v1"
                and artifact.get("source", {}).get("sha256") == digest
                and artifact.get("conversion", {}).get("status") == "success"
                and isinstance(artifact.get("document"), dict))
    except (OSError, ValueError, AttributeError):
        return False


def docling_artifact(source: Path, output: Path | None = None, *, refresh: bool | None = None,
                     legacy_paths: tuple[Path, ...] = ()) -> Path:
    """Reuse a successful artifact for the same PDF, otherwise run Docling."""
    if refresh is None:
        refresh = os.environ.get("SPE_RUN_DOCLING_INTEGRATION") == "1"
    with source.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if output is None:
        output = pdf_artifact_dir(source) / f"{source.stem}.docling.json"
    if not refresh:
        if _matches_pdf_artifact(output, digest):
            return output
        for legacy in legacy_paths:
            if _matches_pdf_artifact(legacy, digest):
                _copy_artifact(legacy, output)
                return output
    output.parent.mkdir(parents=True, exist_ok=True)
    work_root = ROOT / ".tmp" / "integration-docling"
    work_root.mkdir(parents=True, exist_ok=True)
    ConversionAdapter(ConversionConfig(work_root=work_root, artifacts_path=ROOT / "docling-models")) \
        .convert(source, output)
    return output


class CachedOpenAIProvider:
    """Cache schema-validated responses by request content, not random request ID."""

    def __init__(self, directory: Path = TEST_ARTIFACTS / "api", *, refresh: bool | None = None,
                 provider_factory: Callable[[], object] = OpenAIProvider,
                 legacy_directory: Path | None = None, artifact_prefix: str = "") -> None:
        self.directory = directory
        self.legacy_directory = legacy_directory
        self.artifact_prefix = artifact_prefix
        self.refresh = os.environ.get("SPE_RUN_API_INTEGRATION") == "1" if refresh is None else refresh
        self.provider_factory = provider_factory
        self._provider = None
        self.cache_hits = 0
        self.live_calls = 0
        self.artifacts: list[Path] = []

    def complete(self, request: StructuredRequest, **kwargs: object) -> StructuredResponse:
        config = OpenAIAdapterConfig()
        identity = {"cache_version": 1, "model": config.model, "reasoning": config.reasoning_effort,
                    "max_output_tokens": config.max_output_tokens,
                    "prompt_version": request.prompt_version, "instructions": request.instructions,
                    "input_data": dict(request.input_data), "output_schema": dict(request.output_schema)}
        if request.response_format != "json_schema":
            identity["response_format"] = request.response_format
        encoded = json.dumps(identity, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        key = hashlib.sha256(encoded).hexdigest()
        filename = f"{self.artifact_prefix}-{key}.json" if self.artifact_prefix else f"{key}.json"
        artifact = self.directory / filename
        self.artifacts.append(artifact)
        if not self.refresh and not artifact.is_file() and self.legacy_directory is not None:
            legacy = self.legacy_directory / f"{key}.json"
            if legacy.is_file():
                cached_legacy = json.loads(legacy.read_text(encoding="utf-8"))
                if cached_legacy.get("request_sha256") != key:
                    raise ValueError(f"Cached API response identity mismatch: {legacy}")
                jsonschema.Draft202012Validator(dict(request.output_schema)).validate(cached_legacy["response"])
                _copy_artifact(legacy, artifact)
        if not self.refresh and artifact.is_file():
            cached = json.loads(artifact.read_text(encoding="utf-8"))
            if cached.get("request_sha256") != key:
                raise ValueError(f"Cached API response identity mismatch: {artifact}")
            if request.response_format == "json_schema":
                jsonschema.Draft202012Validator(dict(request.output_schema)).validate(cached["response"])
            if "request" not in cached:
                cached["request"] = identity
                _write_json(artifact, cached)
            self.cache_hits += 1
            return StructuredResponse(cached["response"], None)
        if self._provider is None:
            self._provider = self.provider_factory()
        response = self._provider.complete(request, **kwargs)
        if request.response_format == "json_schema":
            jsonschema.Draft202012Validator(dict(request.output_schema)).validate(response.data)
        _write_json(artifact, {"request_sha256": key, "model": config.model,
                              "prompt_version": request.prompt_version, "request": identity,
                              "response": dict(response.data)})
        self.live_calls += 1
        return response
