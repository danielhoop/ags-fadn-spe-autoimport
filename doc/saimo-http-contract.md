# SAIMo HTTP import contract

The proposed OpenAPI 3.1 contract is [saimo-openapi.json](saimo-openapi.json). This milestone specifies an interface; it does not implement an HTTP server. Run it on Windows in a protected network. There is no service authentication or API key. Restrict network access at deployment. The service uses the existing Python pipeline and authoritative mapping; the HTTP milestone must add PDF, PNG and JPEG input handling.

`POST /v1/imports` accepts one multipart request per farm and financial year. `metadata` is exactly one application/json part. `documents` is one or more file parts with the same field name. Each file must have a nonempty, unique filename; `document_order` lists those filenames exactly once each, in processing order. Match names case-sensitively, independently of multipart arrival order; reject missing, extra, or duplicate names and duplicate metadata parts with 400. Filenames are identifiers only, never filesystem paths. Validate both declared media type and content; accept application/pdf, image/png and image/jpeg only. Reject mismatches with 415.

Multi-page PDFs are accepted. Pages within each PDF are processed in their original order.

Example (PowerShell curl.exe):

```powershell
curl.exe -X POST http://localhost:8000/v1/imports -F 'metadata={"import_id":"import-1","farm_id":"farm-1","financial_year":2024,"document_order":["first.pdf","second.png"]};type=application/json' -F 'documents=@first.pdf;type=application/pdf' -F 'documents=@second.png;type=image/png'
```

Limits are deployment configuration, with initial defaults: maximum 10 documents, 25 MiB per document, 100 MiB total multipart body, 600 seconds processing time, and one active import per service instance. Operators may lower or raise these limits and must communicate effective values to clients; enforce counts and byte limits before processing and return 413. Do not queue requests beyond the configured concurrency: return 503 with `Retry-After` in seconds. The processing deadline starts after the complete request is accepted; a deadline expiry returns 504 when a response can still be sent. Configure client and reverse-proxy upload limits and timeouts to allow the complete upload plus the configured processing deadline and response transfer. Proxies can generate their own non-contract errors.

A 200 response contains `feature_level` and `observation_level` arrays. Feature entries have `feature`, numeric `value`, and a `source` array with `row`, `col` and decimal-string `amount`. Source amounts are normalized after the one mapping sign-rule step. Clean contributions sum by feature alone; if any contribution needs review, all contributions for that feature stay separate, with individual flags retained. Group-level overlap risks also prevent summation. Unmapped observations go in `observation_level` with `needs_review: true`; unreadable values remain null with `raw_amount` in the source. Numeric values require decimal-aware parsing; use `ImportResult.to_client_json()` for exact JSON number serialization. The internal `to_dict()` remains a diagnostic intermediate with observation references and no feature totals. `ImportService.run_client()` exposes the client payload as a Decimal-bearing dictionary.

Review-required results are successful 200 responses. Errors use the Error schema: 400 malformed input, 413 limits, 415 media type, 422 unprocessable input/no usable observations, 500 conversion/internal failure, 502 provider failure, 503 saturation and 504 deadline. This milestone defines the contract and Python transformation; it does not implement the HTTP server.

If an unavailable amount has no original source text at all, the client transformation raises a conversion error instead of inventing text or returning a successful result. An empty original string remains a valid retained source string.

There is no exactly-once guarantee or idempotency mechanism. A disconnect or client/proxy timeout leaves the outcome unknown, and the service may continue processing. Clients should record their import ID and reconcile downstream effects before retrying; a retry may run the import again and incur provider costs. Do not automatically apply results twice. Retry 503 after `Retry-After`; retry transient 502/504 or network failures only with bounded backoff and reconciliation. Correct the request before retrying 400, 413, 415 or 422. No result lookup endpoint is specified.

Verification on Windows: `.\.venv\Scripts\python.exe -m pytest tests/test_saimo_contract.py`. These checks validate examples against the established JSON schemas and inspect contract invariants; they do not exercise a server, multipart parser, image conversion, deployment limits, or live provider.
