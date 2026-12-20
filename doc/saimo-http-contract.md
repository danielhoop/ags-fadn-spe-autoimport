# SAIMo HTTP import contract

The [OpenAPI 3.1 contract](saimo-openapi.json) defines the Windows HTTP service. The service accepts PDF, PNG and JPEG uploads and uses the shared Python pipeline and authoritative account mapping. Run it on a protected network. SAIMo clients do not need credentials to call the service. The server reads `API_KEY_SPE` for its outbound OpenAI requests.

## Windows Server setup and startup

Use Windows Server 2022 or later with 64-bit CPython 3.13 installed and available through the Windows `py` launcher. Install Python and the current x64 Microsoft Visual C++ v14 Redistributable (2019 or later) before setup; Windows ONNX Runtime builds require the Visual C++ 2019 runtime, and Microsoft recommends the latest supported v14 package ([ONNX Runtime requirements](https://onnxruntime.ai/docs/install/), [Microsoft Redistributable downloads](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)). The setup script does not modify system packages, require administrator rights, or install a compiler. It verifies the native ONNX Runtime import and exits with an actionable error if the host runtime is incomplete. Use a writable project checkout and allow outbound HTTPS access to the configured Python package index and Hugging Face model repository during setup. Runtime extraction also needs outbound HTTPS access to `api.openai.com`. Docling, RapidOCR and ONNX Runtime Python packages are installed in the project virtual environment; no separate OCR executable or database is required.

From the repository root in Command Prompt or PowerShell, one command creates `.venv`, installs the pinned project dependencies, imports ONNX Runtime, and downloads or reuses the German Docling/RapidOCR models under `docling-models/`:

```powershell
.\scripts\setup-windows.cmd
```

Rerunning the command is safe. It reuses a model directory only when its versioned manifest and recorded file sizes are valid. Use `--refresh-models` to download again. Setup and runtime artifacts are Git-ignored. Do not use a WSL environment for this Windows virtual environment.

Provision `API_KEY_SPE` in the process environment or a deployment secret manager. For an interactive session, enter it without echoing:

```powershell
$secret = Read-Host -Prompt "OpenAI API key" -AsSecureString
$env:API_KEY_SPE = [System.Net.NetworkCredential]::new("", $secret).Password
Remove-Variable secret
```

Start the single Python service from the repository root:

```powershell
.\.venv\Scripts\python.exe -m spe_autoimport.http
```

The default listener is `127.0.0.1:8000`; keep it behind an appropriately restricted reverse proxy or on a protected network. Set `SPE_HTTP_HOST` and `SPE_HTTP_PORT` to change the bind address. `GET /healthz` checks process liveness. `GET /readyz` checks local Python packages, model assets, mapping and API credential configuration; it makes no network request to OpenAI and does not initialize Docling models. A 503 readiness response includes an actionable `diagnostics` array. The provider does not substitute a model: extraction uses `gpt-6-luna` with high reasoning. API account access and remote model availability are confirmed only by a real API request.

`POST /v1/imports` accepts one multipart request per farm and financial year. `metadata` is exactly one application/json part. `documents` is one or more file parts with the same field name. Each file must have a nonempty, unique filename; `document_order` lists those filenames exactly once each, in processing order. Match names case-sensitively, independently of multipart arrival order; reject missing, extra, or duplicate names and duplicate metadata parts with 400. Filenames are identifiers only, never filesystem paths. Validate both declared media type and content; accept application/pdf, image/png and image/jpeg only. Reject mismatches with 415.

Multi-page PDFs are accepted. Pages within each PDF are processed in their original order.

Example (PowerShell curl.exe):

```powershell
curl.exe -X POST http://localhost:8000/v1/imports -F 'metadata={"import_id":"import-1","farm_id":"farm-1","financial_year":2024,"document_order":["first.pdf","second.png"]};type=application/json' -F 'documents=@first.pdf;type=application/pdf' -F 'documents=@second.png;type=image/png'
```

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `SPE_HTTP_MAX_DOCUMENTS` | 10 | Maximum documents per import. |
| `SPE_HTTP_MAX_DOCUMENT_BYTES` | 25 MiB, expressed in bytes | Maximum size per document. |
| `SPE_HTTP_MAX_BODY_BYTES` | 100 MiB, expressed in bytes | Maximum multipart request size. |
| `SPE_HTTP_TIMEOUT_SECONDS` | 600 | Processing deadline and per-document conversion bound. |
| `SPE_HTTP_MAX_CONCURRENT` | 1 per server process | Concurrent imports; saturation returns 503 without queuing. |
| `SPE_HTTP_RETRY_AFTER_SECONDS` | 1 | Retry-After value on saturation. |
| `SPE_HTTP_WORK_ROOT` | System temporary directory | Parent for every request-specific HTTP, service, batch and Docling workspace. |
| `SPE_MAPPING_PATH` | `data/account_mapping.json` | Read-only authoritative mapping file. |
| `SPE_DOCLING_ARTIFACTS_PATH` | `docling-models/` | Local Docling and OCR model assets. |
| `SPE_DOCLING_OCR_LANGUAGE` | `iso:de` | RapidOCR language tag. |

The provider model and reasoning are fixed to `gpt-6-luna` and `high` by task 014. Its default request timeout is 300 seconds with two provider requests allowed internally; the HTTP service defaults to one active import. No PDF or image is sent to OpenAI. Docling converts each upload locally first; only compact reconstructed table evidence and eligible compact rows are sent for focused header classification or semantic extraction.

Counts and byte limits are enforced during upload. Metadata is limited to 64 KiB, and each image must contain one frame of up to 40 million pixels. Imports reserve a concurrency slot from upload through cleanup. At capacity the service returns 503 and `Retry-After` without queuing the request. The processing deadline starts after multipart intake and order validation. A deadline expiry signals cancellation and returns 504 after active work and cleanup finish. Configure client and reverse proxy limits to allow the upload, processing deadline, cleanup, and response transfer. Proxies can generate their own errors. Every import response includes `X-Request-ID`; server logs emit that ID with upload, media validation, Docling conversion, compact-table reconstruction, extraction/header-classification, validation/aggregation and total elapsed times. Logs contain timing and status only, not document text, credentials or amounts.

Processing converts files locally with Docling, reconstructs compact ordered table rows, classifies headers deterministically first, and uses the focused header fallback only for unresolved columns. Semantic extraction receives eligible compact rows and active feature names. Python retains file/page/table/cell provenance, validates returned references, applies mappings and sign rules, and aggregates decimal values. Difference and percentage columns do not become current/previous values by position. Unresolved roles or mappings remain flagged for review instead of fabricating matches. Readiness diagnostics identify missing local model assets, mapping configuration and `API_KEY_SPE`. Remote authentication, quota or model-access errors are returned as sanitized provider errors with the request ID for correlation.

A 200 response contains `feature_level` and `observation_level` arrays. Feature entries have `feature`, numeric `value`, and a `source` array with `row`, `col` and decimal-string `amount`. Source amounts are normalized after the one mapping sign-rule step. Clean contributions sum by feature alone; if any contribution needs review, all contributions for that feature stay separate, with individual flags retained. Group-level overlap risks also prevent summation. Unmapped observations go in `observation_level` with `needs_review: true`; unreadable values remain null with `raw_amount` in the source. Numeric values require decimal-aware parsing; use `ImportResult.to_client_json()` for exact JSON number serialization. The internal `to_dict()` remains a diagnostic intermediate with observation references and no feature totals. `ImportService.run_client()` exposes the client payload as a Decimal-bearing dictionary.

Document, page, table and cell provenance is retained internally. The public response follows task 009: sources provide row, column and amount; public document IDs and raw provenance references are not required. Review-required results use 200 with applicable entry-level `needs_review` flags. Errors use the OpenAPI Error schema for malformed requests (400), limits (413), unsupported media (415), no usable observations (422), conversion or internal failures (500), provider failures (502), service not ready or saturation (503), and processing deadlines (504). Import responses include an `X-Request-ID`; use it to correlate redacted error responses with timing-only server logs.

If an unavailable amount has no original source text at all, the client transformation raises a conversion error instead of inventing text or returning a successful result. An empty original string remains a valid retained source string.

The server signals cancellation when it detects a disconnect or begins a graceful shutdown. It waits for local conversion and provider request cleanup before releasing the import slot. A proxy can obscure a client disconnect, and the provider can already have received the request. Clients should record their import ID and reconcile downstream effects before retrying. A retry may run the import again and incur provider costs. Retry 503 after `Retry-After`. Retry transient 502, 504, or network failures only with bounded backoff and reconciliation. Correct the request before retrying 400, 413, 415, or 422. The service has no idempotency or result lookup endpoint.

When `SPE_HTTP_WORK_ROOT` is set, all request-specific directories are created directly under it: `spe-http-*` for upload intake, `spe-import-*` for the service artifact, `spe-autoimport-import-*` for batch conversion, and `spe-autoimport-docling-*` for each isolated Docling worker. If it is unset, these same prefixes use the operating system temporary directory. The service removes these workspaces after success, failure, timeout, disconnect and graceful shutdown. After an abrupt machine or process failure, stop the service, inspect the configured root (or the OS temporary directory when unset), and remove stale directories with all four prefixes. Size host memory and CPU for the configured import concurrency and Docling model load. Graceful shutdown cancels active imports and waits for conversion and provider cleanup; configure the service manager's shutdown grace period longer than the processing deadline.

## Verification record

The CMD entry point was run on Windows with an existing Python 3.13 environment and model cache: dependency installation completed, ONNX Runtime 1.32.0 imported, and the model manifest was verified and reused. Subsequently the operator reported a successful reinstall after renaming `.venv` and `docling-models`; the new environment reports Python 3.13.12, Docling 2.159.0 and ONNX Runtime 1.32.0, and its model manifest validates. The operator reported that the running server returned `{"status":"ready"}` from `/readyz`; the HTTP status and setup output were not supplied. This is not a separate clean checkout.

Focused offline checks from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py tests/test_saimo_http.py tests/test_model_setup.py -q
.\.venv\Scripts\python.exe -m unittest tests.test_llm_adapter -v
.\.venv\Scripts\python.exe -m compileall -q src/spe_autoimport
git diff --check
```

The focused test run reported 17 passed and 2 skipped; all 17 OpenAI adapter unit tests passed. A separate opt-in PNG/JPEG OCR run reported 2 passed. `compileall` and `git diff --check` passed. The available environment reports Python 3.13.12, Docling 2.159.0 and ONNX Runtime 1.32.0, and `import onnxruntime` succeeds. Installing `scripts/requirements.txt` through the project virtual environment succeeded after setting the process temporary directory under `.tmp/`; the default sandbox temporary path caused an editable-wheel build error. The existing 107-file local model cache passed real PNG/JPEG OCR, received a size manifest, and the model setup helper verified and reused it. A temporary CMD rerun also completed dependency installation, Python and ONNX checks, and model-cache reuse. ASGI `/readyz` returned 200 with a placeholder credential and local configuration. Earlier, the operator reported executing the PowerShell setup script, but its output and starting conditions were not observed. The tool session could not open a service socket (`WinError 10013`); the operator's subsequent live readiness result is recorded above. No live API request was made. Readiness checks local configuration only and does not prove outbound API credentials, quota or model access.

Run the HTTP and schema checks on Windows:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py tests/test_saimo_http.py -q
```

The HTTP tests exercise the shared pipeline with controlled conversion and provider inputs. To also run real PNG and JPEG OCR against the scanned statement fixture, set `SPE_RUN_HTTP_IMAGE_OCR=1` before running the same command. The OCR tests default to the repository's `docling-models` directory and accept `SPE_DOCLING_ARTIFACTS_PATH` as an override. These checks use no live OpenAI calls.
