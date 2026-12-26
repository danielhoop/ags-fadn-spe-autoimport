# SAIMo HTTP import contract

The [OpenAPI 3.1 contract](saimo-openapi.json) defines the platform-neutral HTTP service. The service accepts PDF, PNG and JPEG uploads and uses the shared Python pipeline and authoritative account mapping. Run it on a protected network. SAIMo clients do not need credentials to call the service. The server reads `API_KEY_SPE` for its outbound OpenAI requests.

## Windows Server setup and startup

Use Windows Server 2022 or later with 64-bit CPython 3.13 installed and available through the Windows `py` launcher. Install Python and the current x64 Microsoft Visual C++ v14 Redistributable (2019 or later) before setup; Windows ONNX Runtime builds require the Visual C++ 2019 runtime, and Microsoft recommends the latest supported v14 package ([ONNX Runtime requirements](https://onnxruntime.ai/docs/install/), [Microsoft Redistributable downloads](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)). The setup script does not modify system packages, require administrator rights, or install a compiler. It verifies the native ONNX Runtime import and exits with an actionable error if the host runtime is incomplete. Use a writable project checkout and allow outbound HTTPS access to the configured Python package index and Hugging Face model repository during setup. Runtime extraction also needs outbound HTTPS access to `api.openai.com`. Docling, RapidOCR and ONNX Runtime Python packages are installed in the project virtual environment; no separate OCR executable or database is required.

From the repository root in Command Prompt or PowerShell, one command creates `.venv`, installs the pinned project dependencies, imports ONNX Runtime, and downloads or reuses the German Docling/RapidOCR models under `docling-models/`:

```powershell
.\scripts\setup-windows.cmd
```

Rerunning the command is safe. It reuses a model directory only when its versioned manifest and recorded file sizes are valid. Use `--refresh-models` to download again. Setup and runtime artifacts are Git-ignored. Do not use a WSL environment for this Windows virtual environment.

## Linux and WSL setup and startup

Use a Linux host with 64-bit CPython 3.13 and its `venv` support. Allow
outbound HTTPS access to the configured Python package index and Hugging Face
model repository during setup, and to `api.openai.com` during imports. Run the
Linux setup script from the repository root:

```bash
bash scripts/setup-linux.sh
```

The script creates a Linux-only `.venv-wsl`, installs the constrained project
dependencies, imports ONNX Runtime, and downloads or validates Docling and
German RapidOCR model assets under `docling-models/`. Repeating the command
reuses the cache only when the Docling version, required OCR files and recorded
file sizes match. Use `bash scripts/setup-linux.sh --refresh-models` to fetch
the assets again. The Linux virtual environment and model directory are
project-local and Git-ignored; they are separate from the Windows `.venv`.

Provision `API_KEY_SPE` in the service process environment or a deployment
secret manager. For an interactive Bash session, export the key using your
normal secret-entry method without placing it in shell history. Start the
service from the repository root:

```bash
export API_KEY_SPE
./.venv-wsl/bin/python -m spe_autoimport.http
```

The listener and service configuration use the same `SPE_HTTP_*`,
`SPE_DOCLING_*`, and `SPE_MAPPING_PATH` variables described below. Keep the
service on a protected network. The `spe-autoimport-http` executable is also
installed in `.venv-wsl/bin/`.

For WSL, use a Linux distribution with Python 3.13 and keep its checkout and
`.venv-wsl` in the Linux filesystem. Do not reuse the Windows `.venv` from
`/mnt/c` or copy a virtual environment between Windows and Linux. Windows
applications can reach the WSL service through the WSL networking configuration
provided by the installed WSL version; verify the chosen bind address and
network exposure in that deployment.

## Platform-neutral service configuration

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

For a one-document smoke request in PowerShell or Linux, see the
[quick smoke test](api-request-response.md#quick-smoke-test). No service
authentication header is needed.

For an ordered multi-file upload, send every file as a `documents` part and list
the exact uploaded filenames in `document_order`. Clients can preserve order
without relying on multipart arrival order. Set the caller's real import and
farm identifiers for a real import.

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

A 200 response contains `documents`, `feature_level` and `observation_level` arrays. Document IDs start at 1 and follow the requested document order. Each source's `source_refs` separates label and amount locations; `doc` references a document ID, `p` is a one-based page, and `x` and `y` are normalized minimum/maximum coordinates with a top-left origin. Unavailable geometry is null. Feature entries have `feature`, numeric `value`, and a `source` array with `row`, `col` and decimal-string `amount`. Source amounts are normalized after the one mapping sign-rule step. Clean contributions sum by feature alone; if any contribution needs review, all contributions for that feature stay separate, with individual flags retained. Group-level overlap risks also prevent summation. Unmapped observations go in `observation_level` with `needs_review: true`; unreadable values remain null with `raw_amount` in the source. Numeric values require decimal-aware parsing; use `ImportResult.to_client_json()` for exact JSON number serialization. The internal `to_dict()` remains a diagnostic intermediate with observation references and no feature totals. `ImportService.run_client()` exposes the client payload as a Decimal-bearing dictionary.

Treat a schema-valid 200 as an extraction result, not as approval to post data.
An entry-level or response-level `needs_review` flag means the client should
present the source values for user review and preserve all separate sources.
For example, a clean result may look like:

```json
{
  "feature_level": [{
    "feature": "P410_1100_21000",
    "value": 2558.95,
    "source": [{"row": "1000 Kasse", "col": "Berichtsjahr 2019", "amount": "2558.95"}]
  }],
  "observation_level": []
}
```

A review-required 200 keeps uncertainty explicit and may return multiple
single-source entries for one feature:

```json
{
  "needs_review": true,
  "review_reasons": ["Unresolved extraction evidence requires review."],
  "feature_level": [{
    "feature": "P410_1100_21000",
    "value": 2558.95,
    "source": [{"row": "1000 Kasse", "col": "Berichtsjahr 2019", "amount": "2558.95"}],
    "needs_review": true
  }],
  "observation_level": [{
    "value": null,
    "source": [{"row": "Unresolved row", "col": "Konti", "amount": null, "raw_amount": "unreadable"}],
    "needs_review": true
  }]
}
```

HTTP errors are non-200 responses with the OpenAPI `Error` body. Use the status
and `code` to distinguish a correctable upload (`400`, `413`, `415`), a document
with no usable observations (`422`), a runtime or provider issue (`500`, `502`),
readiness/capacity (`503`), and a deadline (`504`). Every import response also
has an `X-Request-ID` for support correlation; do not retry provider or timeout
errors without reconciling possible downstream processing and API charges.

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

The focused test run reported 17 passed and 2 skipped; all 17 OpenAI adapter unit tests passed. A separate opt-in PNG/JPEG OCR run reported 2 passed. `compileall` and `git diff --check` passed. The available environment reports Python 3.13.12, Docling 2.159.0 and ONNX Runtime 1.32.0, and `import onnxruntime` succeeds. Installing `scripts/requirements.txt` through the project virtual environment succeeded after setting the process temporary directory under `.tmp/`; the default sandbox temporary path caused an editable-wheel build error. The existing 107-file local model cache passed real PNG/JPEG OCR, received a size manifest, and the model setup helper verified and reused it. A temporary CMD rerun also completed dependency installation, Python and ONNX checks, and model-cache reuse. ASGI `/readyz` returned 200 with a placeholder credential and local configuration. Earlier, the operator reported executing the PowerShell setup script, but its output and starting conditions were not observed. The tool session could not open a service socket (`WinError 10013`); the operator's subsequent live readiness result is recorded above. No live API request was made in that earlier HTTP verification. Readiness checks local configuration only and does not prove outbound API credentials, quota or model access.

### Task 012 live upload acceptance

On Windows with Python 3.13.12, the pinned Docling environment and local model
assets, `API_KEY_SPE` was present in the process environment. The acceptance
runner started the packaged app with Uvicorn on loopback and sent a real
multipart HTTP request to `POST /v1/imports` without a service-authentication
header. It uploaded `Pinus.pdf` first and a 2x PNG raster of its first page
second, while `document_order` placed the PNG first. The response was HTTP 200,
had an `X-Request-ID`, and passed `client-result.schema.json` validation.
Docling converted both documents locally and the configured OpenAI API provider
handled the unresolved-header and compact-row requests.

#### Historical runs under the previous approximate target

An earlier successful ordered run matched the reviewed account-1000 benchmark
in the PDF (`doc-2`): current feature `P410_1100_21000` was `2558.95`, and
previous feature `P410_1020_21000` was `1996.25`. It also mapped the page-7
`Lohneinkommen` amount `25200.00` to `P450_1110_31000`. A stricter rerun under
that same target passed HTTP/schema, account-benchmark, and scanned-source
checks but failed the approximate assertion. A later isolated page-7 live
request passed the source and header checks but did not link the observation to
a feature result. These failures predate the current mapping target.

The historical local diagnostic ruled out missing Docling data: the full-PDF
compact table contains row `Lohneinkommen`, `Konti` value `2821`, current and
previous amounts `25200.00`, and difference `0.00`. The current and previous
headers classify deterministically; `Konti` remains unresolved and review
marked. The unnumbered row is eligible for approximate matching. Replaying the
retained task-005 response under the previous mapping selected
`/approximate/13` (`P450_1110_31000`) for the current amount. The one-page
conversion also retained the row and amount cells; its upload provenance is
`doc-1:page:00001`, table `doc-1:table:0001`, row
`doc-1:table:0001:row:0007`, label cell `doc-1:table:0001:cell:00028`, and
current amount cell `doc-1:table:0001:cell:00031`.

#### Current mapping live run

After the `Lohneinkommen` alias target was corrected to the Betriebsleiter
feature `P530_1120_13013`, the ordered PDF/PNG request was run again through the
packaged service and configured OpenAI provider. It returned HTTP 200, passed
the client-result schema, and passed the account-benchmark, scanned-source,
approximate-mapping, provenance, review-flag, and unresolved-header assertions.
The approximate example is the page-7 `Lohneinkommen` row at `25200.00`, mapped
by `approximate` to `P530_1120_13013` with internal and public
`needs_review: true`. Its source references identify `doc-2`, page 7, table 7,
row 7, label cell `cell:00028`, and amount cell `cell:00031`. Current account
1000 was `P410_1100_21000` at `2558.95`; previous account 1000 was
`P410_1020_21000` at `1996.25`. The LLM header fallback left one header
unknown and marked for review rather than inferring a period from its position.

The latest overall result is `partial` and review-required, with 125 feature
entries and 695 unmatched observation entries. The scanned PNG contributed 130
source-backed observations under `doc-1`. These counts and selected benchmarks
do not establish whole-import accuracy. SAIMo application source is absent, so
client wiring and behavior remain unverified.

The runner also posts the fixture's `ambiguous-assets` row as a separately
labeled synthetic HTTP case through the same client schema and service result
boundary. Its controlled response returns two valid candidate features and no
selected feature. The check requires a review-marked `observation_level` item,
empty mapping/proposed references, and no `feature_level` entry. This contract
case uses an injected provider and is distinct from the live OpenAI request; it
does not claim that the live model returned this synthetic ambiguity.

Reproduce the live HTTP request from the repository root (the request incurs
OpenAI API usage and requires `API_KEY_SPE`):

```powershell
.\.venv\Scripts\python.exe -m tests.saimo_http_acceptance
```

The isolated page-7 diagnostic uses the same packaged service and live provider
and is available as a separate focused command (it makes another live request):

```powershell
.\.venv\Scripts\python.exe -m tests.saimo_http_acceptance --focused-page7
```

The current redacted report is for the successful ordered PDF/PNG run, not the
isolated-page diagnostic. The runner overwrote the report after the mapping
correction, so it no longer contains the earlier failed attempts. References
above to `P450_1110_31000`, including the cached replay, describe the previous
mapping target and are historical evidence only.

The actual SAIMo application source is not present in this repository. The
multipart contract and packaged Python HTTP service are verified; wiring and
runtime behavior inside SAIMo itself remain unverified.

The redacted report retains the latest successful request ID, HTTP/schema
status, selected account benchmarks, approximate feature/value, mapping method,
review flags and source coordinates, scan counts, unresolved-header summary,
and synthetic ambiguous case. It omits raw documents, prompts, and provider
response bodies. The offline harness tests require exact source-cell
provenance, Decimal amount, expected approximate mapping reference, and
internal/public `needs_review` flags. They also verify that a constructed
public approximate entry with a wrong source page is rejected.

Offline and regression verification from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py tests/test_saimo_http.py -q
.\.venv\Scripts\python.exe -m pytest -q
```

The configured-provider full suite reported 200 passed, 2 skipped and 158
subtests passed. An earlier run with `API_KEY_SPE` deliberately unset had three
cache-miss failures; the subsequent configured-provider run passed. The live
acceptance command above is separate because it uses Docling models and the
external OpenAI API. Integration tests may use cached results or make live
provider requests when required artifacts are missing.

Run the HTTP and schema checks on Windows:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py tests/test_saimo_http.py -q
```

The HTTP tests exercise the shared pipeline with controlled conversion and provider inputs. To also run real PNG and JPEG OCR against the scanned statement fixture, set `SPE_RUN_HTTP_IMAGE_OCR=1` before running the same command. The OCR tests default to the repository's `docling-models` directory and accept `SPE_DOCLING_ARTIFACTS_PATH` as an override. These checks use no live OpenAI calls.

### Financial year conflicts and tickets

PDFs with embedded text are checked for explicit named report date ranges before
conversion. Images and PDFs without usable embedded text follow the normal
pipeline. The end year is compared with `financial_year`; ambiguous or differing
periods are not rejected. On a potential conflict, `POST /v1/imports` returns
**409** with `code: financial_year_conflict`, the supplied year, evidence
(document filename, one-based page, matched text and year), and an opaque
`ticket`. Processing continues in the background with the supplied metadata,
using the single document year identified in the evidence to classify current
and previous columns.

Call `GET /v1/imports/tickets/{ticket}` to wait for and consume the normal result
or processing error. The endpoint checks the shared database every two seconds.
An unknown, expired or consumed ticket returns 404. If multiple clients wait for
the same ticket, only one can consume the result; the others receive 404. An
`in_progress` database record is created before background processing starts;
the result is written when processing finishes and removed atomically when
retrieved. Stored results expire 60 minutes after completion. Expired results are
removed when a ticket is created or requested. A waiting client that disconnects
does not cancel processing. Ticket values grant access to results and must be
treated as secrets; use a protected connection and restrict database file access.

`SPE_HTTP_TICKET_DB` sets the database path (default
`.tmp/import-tickets.sqlite3`, relative to the service working directory). All
service processes must use the same SQLite database on a filesystem that supports
SQLite locking. Tickets can be retrieved through any of those processes.
Completed tickets survive a restart, but in-progress analysis does not. If a
worker crashes, its ticket becomes a retrievable 503 error after the processing
timeout plus 60 seconds. A graceful shutdown also stores an error where possible.
Database contents can include financial results and should be protected and
managed accordingly.
