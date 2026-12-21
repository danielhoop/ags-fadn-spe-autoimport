"""Provider-neutral structured LLM contracts and focused header fallback."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from importlib.resources import files
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

import jsonschema

from spe_autoimport.contracts import (
    ClassificationMethod,
    ColumnClassification,
    ColumnRole,
    ContractValidationError,
)

_PROMPT_VERSION = "header-classification/v1"
_SCHEMA_NAME = "header-classification"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
_DATA_START = "<UNTRUSTED_REQUEST_DATA_JSON>"
_DATA_END = "</UNTRUSTED_REQUEST_DATA_JSON>"


class StructuredResponseError(ValueError):
    """A structured provider response does not match its requested contract."""


def _copy_json(value: Any, name: str) -> Any:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise ContractValidationError(f"{name} must contain only JSON-compatible values") from exc


@dataclass(frozen=True)
class StructuredRequest:
    """Provider-independent instructions, serialized input and output schema."""

    prompt_version: str
    instructions: str
    input_data: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    response_format: str = "json_schema"

    def __post_init__(self) -> None:
        if self.response_format not in {"json_schema", "jsonl"}:
            raise ContractValidationError("unsupported response format")
        for name in ("prompt_version", "instructions", "request_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ContractValidationError(f"{name} must be a non-empty string")
        if not _ID.fullmatch(self.request_id):
            raise ContractValidationError("request_id contains unsupported characters")
        if not isinstance(self.input_data, Mapping):
            raise ContractValidationError("input_data must be a JSON object")
        if not isinstance(self.output_schema, Mapping):
            raise ContractValidationError("output_schema must be a JSON Schema object")
        input_copy = _copy_json(dict(self.input_data), "input_data")
        schema_copy = _copy_json(dict(self.output_schema), "output_schema")
        try:
            jsonschema.Draft202012Validator.check_schema(schema_copy)
        except jsonschema.SchemaError as exc:
            raise ContractValidationError(f"output_schema is invalid: {exc.message}") from exc
        object.__setattr__(self, "input_data", MappingProxyType(input_copy))
        object.__setattr__(self, "output_schema", MappingProxyType(schema_copy))


@dataclass(frozen=True)
class ProviderDiagnostics:
    """Small inspectable request metadata; source text is never included."""

    provider: str
    request_id: str
    prompt_version: str
    model: str
    reasoning_effort: str
    input_sha256: str
    input_bytes: int
    output_sha256: str
    output_bytes: int
    stdout_bytes: int
    stderr_bytes: int
    elapsed_ms: int
    exit_code: int
    output_schema_id: str | None
    ephemeral_session: bool


@dataclass(frozen=True)
class StructuredResponse:
    """Provider-independent, schema-validated JSON output and diagnostics."""

    data: Mapping[str, Any]
    diagnostics: ProviderDiagnostics


@runtime_checkable
class StructuredResponsePort(Protocol):
    """Port used by extraction and HTTP orchestration without provider DTOs."""

    def complete(
        self,
        request: StructuredRequest,
        *,
        cancellation_event: Any | None = None,
        timeout_seconds: float | None = None,
    ) -> StructuredResponse:
        """Return one validated response from a fresh provider request."""


@dataclass(frozen=True)
class HeaderEvidence:
    source_id: str
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ContractValidationError("header evidence source_id must be non-empty")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ContractValidationError("header evidence text must be non-empty")


@dataclass(frozen=True)
class UnresolvedHeaderColumn:
    column_id: str
    header_text: str
    evidence: tuple[HeaderEvidence, ...]
    section_context: tuple[str, ...] = ()
    continuation_context: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.column_id, str) or not _ID.fullmatch(self.column_id):
            raise ContractValidationError("header column_id is empty or contains unsupported characters")
        if not isinstance(self.header_text, str):
            raise ContractValidationError("header_text must be a string")
        evidence = tuple(self.evidence)
        if not evidence or not all(isinstance(item, HeaderEvidence) for item in evidence):
            raise ContractValidationError("unresolved columns require evidence with stable source IDs")
        object.__setattr__(self, "evidence", evidence)
        sections = tuple(self.section_context)
        if not all(isinstance(item, str) and item.strip() for item in sections):
            raise ContractValidationError("section_context values must be non-empty strings")
        object.__setattr__(self, "section_context", sections)
        if self.continuation_context is not None and not isinstance(self.continuation_context, str):
            raise ContractValidationError("continuation_context must be a string or null")

    def to_dict(self) -> dict[str, Any]:
        return {
            "column_id": self.column_id,
            "header_text": self.header_text,
            "section_context": list(self.section_context),
            "continuation_context": self.continuation_context,
            "evidence": [
                {"source_id": item.source_id, "text": item.text}
                for item in self.evidence
            ],
        }


@dataclass(frozen=True)
class HeaderClassificationInput:
    reporting_year: int
    unresolved_columns: tuple[UnresolvedHeaderColumn, ...]
    resolved_columns: tuple[ColumnClassification, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.reporting_year, bool) or not isinstance(self.reporting_year, int):
            raise ContractValidationError("reporting_year must be an integer")
        if not 1900 <= self.reporting_year <= 2200:
            raise ContractValidationError("reporting_year must be between 1900 and 2200")
        unresolved = tuple(self.unresolved_columns)
        resolved = tuple(self.resolved_columns)
        if not unresolved or not all(isinstance(item, UnresolvedHeaderColumn) for item in unresolved):
            raise ContractValidationError("header fallback requires at least one unresolved column")
        if not all(isinstance(item, ColumnClassification) for item in resolved):
            raise ContractValidationError("resolved_columns must contain ColumnClassification values")
        ids = [item.column_id for item in unresolved] + [item.column_id for item in resolved]
        if len(set(ids)) != len(ids):
            raise ContractValidationError("resolved and unresolved column IDs must be unique")
        object.__setattr__(self, "unresolved_columns", unresolved)
        object.__setattr__(self, "resolved_columns", resolved)


@dataclass(frozen=True)
class HeaderClassificationResult:
    column_classifications: tuple[ColumnClassification, ...]
    needs_review: bool
    review_reasons: tuple[str, ...]


def load_prompt(name: str) -> str:
    """Load an inspectable versioned prompt resource."""
    if name not in {"header-classification-v1", _PROMPT_VERSION}:
        raise KeyError(f"unknown prompt resource: {name}")
    return files("spe_autoimport").joinpath("prompts", "header-classification-v1.md").read_text(
        encoding="utf-8"
    )


def build_header_classification_request(
    request_input: HeaderClassificationInput,
) -> StructuredRequest:
    """Create a compact fallback request only for already-unresolved columns."""
    if not isinstance(request_input, HeaderClassificationInput):
        raise ContractValidationError("request_input must be HeaderClassificationInput")
    payload = {
        "reporting_year": request_input.reporting_year,
        "unresolved_columns": [item.to_dict() for item in request_input.unresolved_columns],
        "already_resolved_columns": [item.to_dict() for item in request_input.resolved_columns],
    }
    schema = _header_classification_schema()
    return StructuredRequest(
        prompt_version=_PROMPT_VERSION,
        instructions=load_prompt(_PROMPT_VERSION),
        input_data=payload,
        output_schema=schema,
    )


def _header_classification_schema() -> dict[str, Any]:
    schema_path = files("spe_autoimport").joinpath("schemas", f"{_SCHEMA_NAME}.schema.json")
    return json.loads(schema_path.read_text(encoding="utf-8"))


def render_prompt(request: StructuredRequest) -> str:
    """Render static instructions and a separately serialized untrusted JSON block."""
    payload = json.dumps(
        {"request_id": request.request_id, "input_data": dict(request.input_data)},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c").replace(">", "\\u003e")
    return f"{request.instructions.rstrip()}\n\n{_DATA_START}\n{payload}\n{_DATA_END}\n"


def parse_header_classification_response(
    response_data: Mapping[str, Any],
    request_input: HeaderClassificationInput,
) -> HeaderClassificationResult:
    """Validate supplied IDs, evidence, unique period roles, and year consistency."""
    schema = _header_classification_schema()
    schema_violation_at: str | None = None
    try:
        jsonschema.Draft202012Validator(schema).validate(response_data)
    except jsonschema.ValidationError as exc:
        schema_violation_at = ".".join(map(str, exc.absolute_path)) or "$"
    if schema_violation_at is not None:
        raise StructuredResponseError(
            f"Header classification schema violation at {schema_violation_at}; "
            "response does not satisfy the schema"
        )

    supplied = {item.column_id: item for item in request_input.unresolved_columns}
    returned = response_data["column_classifications"]
    returned_ids = [item["column_id"] for item in returned]
    if returned_ids != list(supplied):
        raise StructuredResponseError("Header response must classify each unresolved column once and in request order")
    available_evidence = {
        evidence.source_id
        for column in request_input.unresolved_columns
        for evidence in column.evidence
    }
    available_evidence.update(
        source_id
        for column in request_input.resolved_columns
        for source_id in column.evidence_source_ids
    )
    for item in returned:
        if not item["evidence_source_ids"]:
            raise StructuredResponseError(f"Header response for {item['column_id']} must cite evidence")
        if len(item["evidence_source_ids"]) != len(set(item["evidence_source_ids"])):
            raise StructuredResponseError(f"Header response for {item['column_id']} repeats an evidence ID")
        if not set(item["evidence_source_ids"]).issubset(available_evidence):
            raise StructuredResponseError(
                f"Header response for {item['column_id']} cites evidence outside the request"
            )
        expected_year = (
            request_input.reporting_year
            if item["role"] == ColumnRole.CURRENT.value
            else request_input.reporting_year - 1
            if item["role"] == ColumnRole.PREVIOUS.value
            else None
        )
        if item["year"] != expected_year:
            raise StructuredResponseError(
                f"Header response for {item['column_id']} conflicts with reporting year "
                f"{request_input.reporting_year}"
            )
        if item["role"] == ColumnRole.UNKNOWN.value and not item["needs_review"]:
            raise StructuredResponseError("Unknown header classifications must be marked for review")
        if item["needs_review"] and not item["review_reasons"]:
            raise StructuredResponseError(
                f"Header response for {item['column_id']} needs a review reason"
            )
        if any(not reason.strip() for reason in item["review_reasons"]):
            raise StructuredResponseError(
                f"Header response for {item['column_id']} contains an empty review reason"
            )

    classifications = tuple(
        ColumnClassification(
            column_id=item["column_id"],
            raw_header=supplied[item["column_id"]].header_text,
            role=ColumnRole(item["role"]),
            year=item["year"],
            evidence_source_ids=tuple(item["evidence_source_ids"]),
            method=ClassificationMethod.LLM,
            needs_review=item["needs_review"],
            review_reasons=tuple(item["review_reasons"]),
        )
        for item in returned
    )
    period_roles = [
        item.role
        for item in (*request_input.resolved_columns, *classifications)
        if item.role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}
    ]
    if len(period_roles) != len(set(period_roles)):
        raise StructuredResponseError("Header response assigns a duplicate current or previous role")
    needs_review = response_data["needs_review"]
    if any(item.needs_review for item in classifications) and not needs_review:
        raise StructuredResponseError("Header response must propagate column review to the request level")
    if needs_review and not response_data["review_reasons"]:
        raise StructuredResponseError("Header response needing review must include a review reason")
    if any(not reason.strip() for reason in response_data["review_reasons"]):
        raise StructuredResponseError("Header response contains an empty review reason")
    return HeaderClassificationResult(
        column_classifications=classifications,
        needs_review=needs_review,
        review_reasons=tuple(response_data["review_reasons"]),
    )



class CorrectionExhausted(RuntimeError):
    """Unusable structured output after the configured finite attempts."""


class RequestStopped(RuntimeError):
    """Import cancellation or its shared deadline stopped further work."""


class RequestScope:
    """One import's provider, cancellation and deadline, shared by corrections."""

    def __init__(self, provider, *, cancellation_event=None, timeout_seconds=600,
                 max_attempts=3):
        import math
        import time
        if (isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 10):
            raise ValueError("max_attempts must be between 1 and 10")
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 3600):
            raise ValueError("timeout_seconds must be positive and at most 3600")
        self.provider = provider
        self.cancellation_event = cancellation_event
        self.deadline = time.monotonic() + timeout_seconds
        self.max_attempts = max_attempts

    def check(self):
        import time
        if self.cancellation_event is not None and self.cancellation_event.is_set():
            raise RequestStopped("Import cancelled")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RequestStopped("Import deadline exceeded")
        return remaining

    def complete(self, request, **kwargs):
        remaining = self.check()
        response = self.provider.complete(request, cancellation_event=self.cancellation_event,
                                          timeout_seconds=remaining)
        self.check()
        return response


def complete_validated(provider, request, validator, *, validation_errors=()):
    """Retry only invalid output; transport, cancellation and resource failures escape."""
    from dataclasses import replace
    attempts = getattr(provider, "max_attempts", 1)
    original = request
    for attempt in range(attempts):
        try:
            response = provider.complete(request)
            jsonschema.Draft202012Validator(dict(request.output_schema)).validate(response.data)
            return validator(response.data)
        except (StructuredResponseError, jsonschema.ValidationError, *validation_errors) as exc:
            if attempt + 1 == attempts:
                if not isinstance(provider, RequestScope):
                    raise
                raise CorrectionExhausted(
                    f"{original.prompt_version}: validation failed after {attempts} attempts: {exc}"
                ) from exc
            request = replace(original, input_data={
                **dict(original.input_data),
                "validation_feedback": str(exc)[:2000],
                "correction_instruction": "Correct the failed rule for the identified source. Preserve unknown or ambiguous evidence; do not force a match.",
            })
