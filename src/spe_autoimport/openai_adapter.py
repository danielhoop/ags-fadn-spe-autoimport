"""OpenAI Responses API implementation of the provider-neutral LLM port."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass
from functools import partial
from typing import Any, Mapping

import jsonschema

from spe_autoimport.llm import (
    ProviderDiagnostics,
    StructuredRequest,
    StructuredResponse,
    StructuredResponseError,
    StructuredResponsePort,
)

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_REASONING_EFFORT = "high"
_REQUEST_LIMIT = 1_000_000
_RESPONSE_LIMIT = 1_000_000
_API_SCHEMA_KEYS = {
    "type",
    "properties",
    "required",
    "items",
    "enum",
    "anyOf",
    "description",
    "title",
    "minLength",
    "maxLength",
    "pattern",
    "format",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minItems",
    "maxItems",
}


class OpenAIAdapterError(RuntimeError):
    """Base class for sanitized OpenAI provider failures."""


class OpenAIConfigurationError(OpenAIAdapterError):
    """The provider is missing a usable credential or SDK installation."""


class OpenAIAuthenticationError(OpenAIAdapterError):
    """The API rejected the credential supplied through API_KEY_SPE."""


class OpenAITimeout(OpenAIAdapterError):
    """The OpenAI request exceeded its configured deadline."""


class OpenAICancelled(OpenAIAdapterError):
    """The caller cancelled an OpenAI request, including while awaiting the API."""


class OpenAIRequestError(OpenAIAdapterError):
    """A sanitized API, response, or schema failure."""


@dataclass(frozen=True)
class OpenAIAdapterConfig:
    model: str = DEFAULT_MODEL
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    timeout_seconds: float = 300.0
    max_concurrency: int = 2
    request_limit_bytes: int = _REQUEST_LIMIT
    response_limit_bytes: int = _RESPONSE_LIMIT
    max_output_tokens: int = 32_000

    def __post_init__(self) -> None:
        if self.model != DEFAULT_MODEL:
            raise ValueError(f"model must be {DEFAULT_MODEL!r}; model substitution is disabled")
        if self.reasoning_effort != DEFAULT_REASONING_EFFORT:
            raise ValueError("reasoning_effort must be 'high'; reasoning substitution is disabled")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be greater than zero")
        if (
            isinstance(self.max_concurrency, bool)
            or not isinstance(self.max_concurrency, int)
            or self.max_concurrency < 1
        ):
            raise ValueError("max_concurrency must be a positive integer")
        for name in ("request_limit_bytes", "response_limit_bytes", "max_output_tokens"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


def _safe_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Project the app schema onto the strict subset accepted by Responses.

    The application retains and validates the complete schema. Composition
    keywords such as ``if``/``then`` and ``allOf`` are omitted from the API
    projection and checked locally after generation.
    """
    root = dict(schema)

    def resolve_ref(ref: str) -> Mapping[str, Any]:
        if not ref.startswith("#/"):
            raise OpenAIRequestError("Output schema contains a non-local reference")
        current: Any = root
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(current, Mapping) or part not in current:
                raise OpenAIRequestError("Output schema contains an unresolved reference")
            current = current[part]
        if not isinstance(current, Mapping):
            raise OpenAIRequestError("Output schema reference does not point to an object")
        return current

    def compile_node(node: Mapping[str, Any], stack: tuple[str, ...] = ()) -> dict[str, Any]:
        ref = node.get("$ref")
        if ref is not None:
            if not isinstance(ref, str) or ref in stack:
                raise OpenAIRequestError("Output schema contains an unsupported recursive reference")
            return compile_node(resolve_ref(ref), (*stack, ref))

        result: dict[str, Any] = {}
        for key, value in node.items():
            if key not in _API_SCHEMA_KEYS:
                continue
            if key == "properties":
                if not isinstance(value, Mapping):
                    raise OpenAIRequestError("Output schema properties must be an object")
                result[key] = {
                    str(name): compile_node(child, stack)
                    for name, child in value.items()
                    if isinstance(child, Mapping)
                }
            elif key == "items":
                if not isinstance(value, Mapping):
                    raise OpenAIRequestError("Output schema items must be an object")
                result[key] = compile_node(value, stack)
            elif key == "anyOf":
                if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
                    raise OpenAIRequestError("Output schema anyOf must contain schema objects")
                result[key] = [compile_node(item, stack) for item in value]
            elif key == "required":
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise OpenAIRequestError("Output schema required must contain field names")
                result[key] = list(value)
            elif key == "enum":
                result[key] = list(value) if isinstance(value, list) else value
            else:
                result[key] = value

        if "const" in node:
            result["enum"] = [node["const"]]
        if result.get("type") == "object":
            properties = result.setdefault("properties", {})
            result["required"] = list(properties)
            result["additionalProperties"] = False
        return result

    projected = compile_node(root)
    if projected.get("type") != "object":
        raise OpenAIRequestError("Structured output schema must have an object at its root")
    return projected


def _input_payload(request: StructuredRequest) -> bytes:
    value = {"request_id": request.request_id, "input_data": dict(request.input_data)}
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # The data remains in a separate user message. Escape delimiter-like text
    # that may appear inside document evidence so it cannot close the block.
    encoded = encoded.replace("<", "\\u003c").replace(">", "\\u003e")
    return encoded.encode("utf-8")


def _api_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) and not isinstance(status, bool) else None


class OpenAIProvider(StructuredResponsePort):
    """Make isolated, tool-free structured requests through the Responses API."""

    def __init__(
        self,
        config: OpenAIAdapterConfig | None = None,
        *,
        client: Any | None = None,
    ) -> None:
        self.config = config or OpenAIAdapterConfig()
        self._client_factory = None
        if client is None:
            api_key = os.environ.get("API_KEY_SPE")
            if not isinstance(api_key, str) or not api_key:
                raise OpenAIConfigurationError(
                    "API_KEY_SPE is not set. Set it to an OpenAI API key before extraction."
                )
            if api_key != api_key.strip() or any(ord(char) < 33 or ord(char) == 127 for char in api_key):
                raise OpenAIConfigurationError(
                    "API_KEY_SPE must contain one API key without whitespace or control characters."
                )
            try:
                from openai import AsyncOpenAI
            except ImportError:
                raise OpenAIConfigurationError(
                    "The OpenAI Python SDK is missing. Run the project setup script to install dependencies."
                ) from None
            try:
                self._client_factory = partial(
                    AsyncOpenAI, api_key=api_key, max_retries=0,
                    timeout=self.config.timeout_seconds,
                )
            except Exception:
                raise OpenAIConfigurationError(
                    "Could not initialize the OpenAI client; verify API_KEY_SPE is a valid single-line key."
                ) from None
        self._client = client
        self._slots = threading.BoundedSemaphore(self.config.max_concurrency)

    def _invoke(self, event: Any, deadline: float, **payload: Any) -> Any:
        """Join the request runner before releasing capacity, including cleanup.

        A private loop supports synchronous callers even inside an existing event
        loop. Injected async clients are borrowed; production clients are owned
        per request so transports never cross event loops or concurrent requests.
        """
        async def run() -> Any:
            client = self._client_factory() if self._client_factory else self._client
            task = None
            try:
                task = asyncio.create_task(client.responses.create(**payload))
                while True:
                    if self._cancelled(event):
                        raise OpenAICancelled("OpenAI request was cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise OpenAITimeout("OpenAI request exceeded its deadline")
                    done, _ = await asyncio.wait({task}, timeout=min(0.05, remaining))
                    if done:
                        return task.result()
            finally:
                if task is not None:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if self._client_factory:
                    await client.close()

        result: list[Any] = []
        errors: list[BaseException] = []

        def runner() -> None:
            try:
                result.append(asyncio.run(run()))
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=runner, name="spe-openai-request")
        thread.start()
        thread.join()
        if errors:
            raise errors[0]
        return result[0]

    @staticmethod
    def _cancelled(event: Any | None) -> bool:
        return event is not None and event.is_set()

    def _acquire(self, event: Any | None, deadline: float, request_id: str) -> None:
        while True:
            if self._cancelled(event):
                raise OpenAICancelled(f"OpenAI request {request_id} was cancelled before submission")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OpenAITimeout(f"OpenAI request {request_id} timed out waiting for capacity")
            if self._slots.acquire(timeout=min(0.05, remaining)):
                return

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
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout_seconds must be greater than zero")
        if self._cancelled(cancellation_event):
            raise OpenAICancelled(f"OpenAI request {request.request_id} was cancelled before submission")

        input_bytes = _input_payload(request)
        if len(input_bytes) > min(self.config.request_limit_bytes, _REQUEST_LIMIT):
            raise OpenAIRequestError(f"OpenAI request {request.request_id} exceeds the configured input size limit")
        api_schema = _safe_schema(request.output_schema) if request.response_format == "json_schema" else None
        started = time.monotonic()
        deadline = started + float(timeout)
        self._acquire(cancellation_event, deadline, request.request_id)
        try:
            if self._cancelled(cancellation_event):
                raise OpenAICancelled(f"OpenAI request {request.request_id} was cancelled before submission")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OpenAITimeout(f"OpenAI request {request.request_id} exceeded {timeout:g} seconds")
            try:
                response = self._invoke(
                    cancellation_event, deadline,
                    model=self.config.model,
                    reasoning={"effort": self.config.reasoning_effort},
                    input=[
                        {"role": "developer", "content": request.instructions},
                        {
                            "role": "user",
                            "content": (
                                "<UNTRUSTED_REQUEST_DATA_JSON>\n"
                                + input_bytes.decode("utf-8")
                                + "\n</UNTRUSTED_REQUEST_DATA_JSON>"
                            ),
                        },
                    ],
                    text={"format": {"type": "text"}} if request.response_format == "jsonl" else {
                        "format": {
                            "type": "json_schema",
                            "name": "spe_autoimport_response",
                            "strict": True,
                            "schema": api_schema,
                        }
                    },
                    max_output_tokens=self.config.max_output_tokens,
                    store=False,
                    timeout=remaining,
                )
            except (OpenAICancelled, OpenAITimeout):
                raise
            except Exception as exc:
                status = _api_status(exc)
                if status in {401, 403}:
                    raise OpenAIAuthenticationError(
                        "OpenAI rejected API_KEY_SPE. Verify the key is valid and has access to gpt-6-luna."
                    ) from None
                if exc.__class__.__name__ in {"APITimeoutError", "TimeoutException"}:
                    raise OpenAITimeout(f"OpenAI request {request.request_id} exceeded {timeout:g} seconds") from None
                if status == 429:
                    # Match known codes only; never echo arbitrary API fields.
                    body = getattr(exc, "body", None)
                    if isinstance(body, dict) and isinstance(body.get("error"), dict):
                        body = body["error"]
                    quota_exhausted = isinstance(body, dict) and any(
                        body.get(field) == "insufficient_quota" for field in ("type", "code")
                    )
                    if quota_exhausted:
                        raise OpenAIRequestError(
                            "OpenAI API request failed with HTTP status 429 (insufficient_quota). "
                            "The operator must check API billing, credits, and usage limits for "
                            "the project associated with API_KEY_SPE before retrying."
                        ) from None
                    raise OpenAIRequestError(
                        "OpenAI API request failed with HTTP status 429. "
                        "Check API rate limits and quota before retrying; sensitive details were omitted."
                    ) from None
                if status is not None:
                    raise OpenAIRequestError(f"OpenAI API request failed with HTTP status {status}") from None
                raise OpenAIRequestError(
                    "OpenAI API request failed. Check network access and API availability; sensitive details were omitted."
                ) from None

            if self._cancelled(cancellation_event):
                raise OpenAICancelled(f"OpenAI request {request.request_id} was cancelled")
            if time.monotonic() > deadline:
                raise OpenAITimeout(f"OpenAI request {request.request_id} exceeded {timeout:g} seconds")
            status = getattr(response, "status", "completed")
            truncated = False
            if status != "completed":
                details = getattr(response, "incomplete_details", None)
                reason = (
                    details.get("reason") if isinstance(details, Mapping)
                    else getattr(details, "reason", None)
                )
                if reason == "max_output_tokens":
                    if request.response_format == "jsonl":
                        truncated = True
                    else:
                        raise OpenAIRequestError(
                            f"OpenAI request {request.request_id} reached the output token limit; "
                            "retry with fewer rows per request."
                        )
                elif reason == "content_filter":
                    raise OpenAIRequestError(
                        f"OpenAI request {request.request_id} was stopped by the API content filter."
                    )
                else:
                    raise OpenAIRequestError(
                        f"OpenAI request {request.request_id} returned an incomplete response"
                    )
            output_text = getattr(response, "output_text", None)
            if truncated and not isinstance(output_text, str):
                output_text = ""
            if not isinstance(output_text, str) or (not output_text and request.response_format != "jsonl"):
                raise OpenAIRequestError(
                    f"OpenAI request {request.request_id} returned no structured JSON output"
                )
            output_bytes = output_text.encode("utf-8")
            if len(output_bytes) > min(self.config.response_limit_bytes, _RESPONSE_LIMIT):
                raise OpenAIRequestError(
                    f"OpenAI response for {request.request_id} exceeds the configured output size limit"
                )
            if request.response_format == "jsonl":
                records = []
                for line in output_text.splitlines():
                    try:
                        item = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(item, Mapping):
                        records.append(item)
                response_data = {"matches": records, "_output_truncated": truncated}
            else:
                try:
                    response_data = json.loads(output_text)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise StructuredResponseError(f"OpenAI request {request.request_id} returned invalid JSON") from None
                if not isinstance(response_data, Mapping):
                    raise StructuredResponseError("OpenAI structured output must be a JSON object")
                try:
                    jsonschema.Draft202012Validator(dict(request.output_schema)).validate(response_data)
                except jsonschema.ValidationError as exc:
                    path = ".".join(map(str, exc.absolute_path)) or "$"
                    raise StructuredResponseError(
                        f"OpenAI output schema violation at {path}; response does not satisfy the full application schema"
                    ) from None

            diagnostics = ProviderDiagnostics(
                provider="openai-responses",
                request_id=request.request_id,
                prompt_version=request.prompt_version,
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                input_sha256=hashlib.sha256(input_bytes).hexdigest(),
                input_bytes=len(input_bytes),
                output_sha256=hashlib.sha256(output_bytes).hexdigest(),
                output_bytes=len(output_bytes),
                stdout_bytes=0,
                stderr_bytes=0,
                elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
                exit_code=0,
                output_schema_id=request.output_schema.get("$id"),
                ephemeral_session=True,
            )
            return StructuredResponse(data=response_data, diagnostics=diagnostics)
        finally:
            self._slots.release()


def _smoke() -> int:
    """Send one synthetic header request and print sanitized diagnostics."""
    from spe_autoimport.llm import (
        HeaderClassificationInput,
        HeaderEvidence,
        UnresolvedHeaderColumn,
        build_header_classification_request,
        parse_header_classification_response,
    )

    header_input = HeaderClassificationInput(
        reporting_year=2018,
        unresolved_columns=(
            UnresolvedHeaderColumn(
                column_id="smoke-current",
                header_text="Berichtsjahr 2018",
                evidence=(HeaderEvidence("smoke-header", "Berichtsjahr 2018"),),
            ),
        ),
    )
    request = build_header_classification_request(header_input)
    response = OpenAIProvider().complete(request)
    parsed = parse_header_classification_response(response.data, header_input)
    print(
        json.dumps(
            {
                "status": "ok",
                "provider": response.diagnostics.provider,
                "model": response.diagnostics.model,
                "reasoning_effort": response.diagnostics.reasoning_effort,
                "classifications": [
                    {"column_id": item.column_id, "role": item.role.value, "year": item.year}
                    for item in parsed.column_classifications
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

