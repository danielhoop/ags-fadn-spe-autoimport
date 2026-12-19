# SAIMo HTTP import contract

The [OpenAPI 3.1 contract](saimo-openapi.json) defines the Windows HTTP service. The service accepts PDF, PNG and JPEG uploads and uses the shared Python pipeline and authoritative account mapping. Run it on a protected network. SAIMo clients do not need credentials to call the service. The server reads `API_KEY_SPE` for its outbound OpenAI requests.

Install the project dependencies from the repository root using the Windows virtual environment and start the server after configuring `API_KEY_SPE`:

```powershell
.\.venv\Scripts\python.exe -m pip install -r scripts/requirements.txt
.\.venv\Scripts\python.exe -m spe_autoimport.http
```

The default listener is `127.0.0.1:8000`. Set `SPE_HTTP_HOST` and `SPE_HTTP_PORT` to change it. Set `SPE_DOCLING_ARTIFACTS_PATH` to use a local Docling model directory. `GET /healthz` checks that the process responds. `GET /readyz` returns 200 when the service has initialized its local configuration and 503 when it cannot accept imports. Neither route validates provider credentials by making a network call or initializes Docling models.

`POST /v1/imports` accepts one multipart request per farm and financial year. `metadata` is exactly one application/json part. `documents` is one or more file parts with the same field name. Each file must have a nonempty, unique filename; `document_order` lists those filenames exactly once each, in processing order. Match names case-sensitively, independently of multipart arrival order; reject missing, extra, or duplicate names and duplicate metadata parts with 400. Filenames are identifiers only, never filesystem paths. Validate both declared media type and content; accept application/pdf, image/png and image/jpeg only. Reject mismatches with 415.

Multi-page PDFs are accepted. Pages within each PDF are processed in their original order.

Example (PowerShell curl.exe):

```powershell
curl.exe -X POST http://localhost:8000/v1/imports -F 'metadata={"import_id":"import-1","farm_id":"farm-1","financial_year":2024,"document_order":["first.pdf","second.png"]};type=application/json' -F 'documents=@first.pdf;type=application/pdf' -F 'documents=@second.png;type=image/png'
```

| Environment variable | Default |
| --- | --- |
| `SPE_HTTP_MAX_DOCUMENTS` | 10 |
| `SPE_HTTP_MAX_DOCUMENT_BYTES` | 25 MiB, expressed in bytes |
| `SPE_HTTP_MAX_BODY_BYTES` | 100 MiB, expressed in bytes |
| `SPE_HTTP_TIMEOUT_SECONDS` | 600 |
| `SPE_HTTP_MAX_CONCURRENT` | 1 per server process |
| `SPE_HTTP_RETRY_AFTER_SECONDS` | 1 |

Counts and byte limits are enforced during upload. Metadata is limited to 64 KiB, and each image must contain one frame of up to 40 million pixels. Imports reserve a concurrency slot from upload through cleanup. At capacity the service returns 503 and `Retry-After` without queuing the request. The processing deadline starts after multipart intake and order validation. A deadline expiry signals cancellation and returns 504 after active work and cleanup finish. Configure client and reverse proxy limits to allow the upload, processing deadline, cleanup, and response transfer. Proxies can generate their own errors.

A 200 response contains `feature_level` and `observation_level` arrays. Feature entries have `feature`, numeric `value`, and a `source` array with `row`, `col` and decimal-string `amount`. Source amounts are normalized after the one mapping sign-rule step. Clean contributions sum by feature alone; if any contribution needs review, all contributions for that feature stay separate, with individual flags retained. Group-level overlap risks also prevent summation. Unmapped observations go in `observation_level` with `needs_review: true`; unreadable values remain null with `raw_amount` in the source. Numeric values require decimal-aware parsing; use `ImportResult.to_client_json()` for exact JSON number serialization. The internal `to_dict()` remains a diagnostic intermediate with observation references and no feature totals. `ImportService.run_client()` exposes the client payload as a Decimal-bearing dictionary.

Document, page, table and cell provenance is retained internally. The public response follows task 009: sources provide row, column and amount; public document IDs and raw provenance references are not required. Review-required results use 200 with applicable entry-level `needs_review` flags. Errors use the OpenAPI Error schema for malformed requests (400), limits (413), unsupported media (415), no usable observations (422), conversion or internal failures (500), provider failures (502), saturation (503), and processing deadlines (504).

If an unavailable amount has no original source text at all, the client transformation raises a conversion error instead of inventing text or returning a successful result. An empty original string remains a valid retained source string.

The server signals cancellation when it detects a disconnect or begins a graceful shutdown. It waits for local conversion and provider request cleanup before releasing the import slot. A proxy can obscure a client disconnect, and the provider can already have received the request. Clients should record their import ID and reconcile downstream effects before retrying. A retry may run the import again and incur provider costs. Retry 503 after `Retry-After`. Retry transient 502, 504, or network failures only with bounded backoff and reconciliation. Correct the request before retrying 400, 413, 415, or 422. The service has no idempotency or result lookup endpoint.

Run the HTTP and schema checks on Windows:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py tests/test_saimo_http.py -q
```

The HTTP tests exercise the shared pipeline with controlled conversion and provider inputs. To also run real PNG and JPEG OCR against the scanned statement fixture, set `SPE_RUN_HTTP_IMAGE_OCR=1` before running the same command. The OCR tests default to the repository's `docling-models` directory and accept `SPE_DOCLING_ARTIFACTS_PATH` as an override. These checks use no live OpenAI calls.
