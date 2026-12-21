# SpE autoimport: local Docling conversion

This local conversion slice accepts one PDF or an explicitly ordered PDF batch
and invokes Docling's Python API. It retains the complete structured
`DoclingDocument`, document boundaries, headings, tables, pages, and item
provenance. The SAIMo HTTP service adds ordered PDF, PNG and JPEG uploads and
returns final import JSON. See the [HTTP guide](doc/saimo-http-contract.md) for
startup, limits, and response examples.

## Supported environment and dependency versions

- Python 3.13 (the project environment requirement; Docling 2.159.0 supports
  Python 3.13).
- `docling[rapidocr]==2.159.0`, pinned in `pyproject.toml`. The `rapidocr`
  extra installs RapidOCR with its ONNX Runtime backend, which the PDF pipeline
  selects explicitly. OCR defaults to German (`iso:de`) and can be changed
  with `--ocr-language`.
- `scripts/constraints-py313.txt` pins the Docling runtime dependency versions
  for the supported Python 3.13 environment. `scripts/requirements.txt` applies
  these constraints during installation.
- Windows uses `.venv`; Linux and WSL setup use `.venv-wsl` so the
  environments cannot overwrite one another. The [Linux compatibility
  guide](doc/linux-compatibility.md) records setup instructions and current
  verification status.

## Set up for first use

For the supported Windows environment, the setup script creates the project
virtual environment, installs the constrained dependencies (including ONNX
Runtime), and downloads Docling models into the ignored project-local
`docling-models/` directory. It reuses that directory only when its versioned
manifest is valid and all recorded files still match their downloaded sizes.
An incomplete or changed cache is downloaded again. Setup does not install
Python packages globally. First setup needs network access to the package
index and model repository.

Windows Server, from the repository root in Command Prompt or PowerShell:

```powershell
.\scripts\setup-windows.cmd
```

The Linux setup script at `scripts/setup-linux.sh` uses its own `.venv-wsl`.
For Linux or WSL setup and startup, follow the [Linux compatibility guide](doc/linux-compatibility.md).

Python 3.13 must already be installed. To refresh already-downloaded models,
rerun the Windows script with `--refresh-models`. The root-level
`/docling-models/` ignore rule keeps the model files out of version control.

## Convert the sample PDF

```powershell
.\.venv\Scripts\spe-autoimport.exe convert "tests/data/abschluesse/Agro-Office.pdf" `
  --output "artifacts/Agro-Office.docling.json" `
  --ocr-language "iso:de" `
  --artifacts-path ".\docling-models" `
  --timeout-seconds 600 `
  --work-root ".tmp/docling"
```

Output parent directories are created as needed. The output is replaced
atomically only after a successful conversion. Open the resulting JSON and
inspect `conversion.version`, `document.texts`, `document.tables`,
`document.pages`, and each item's `prov` entries for page references.

The artifact envelope records the input file name, server-local path, SHA-256,
conversion status, and actual Docling package version. `document` is the full
lossless Docling export, which retains table grids and layout provenance for
later extraction and LLM steps.

## Ordered import batches

One import represents one farm and financial year. Supply its identity and
reporting year explicitly, then repeat `--document` once per PDF in the order
to preserve. `--farm-name` is optional context for identity conflict checks.
Use the reviewed farm ID and financial year for the import; the sample command
leaves those values as placeholders so it does not assign metadata to the
source statement.

```powershell
.\.venv\Scripts\spe-autoimport.exe convert-import `
  --import-id "<stable-import-id>" `
  --farm-id "<reviewed-farm-id>" `
  --farm-name "<reviewed-farm-name>" `
  --financial-year <reviewed-year> `
  --document "tests/data/abschluesse/Agro-Office.pdf" `
  --document "<second-pdf-for-the-same-farm-and-year>" `
  --output "artifacts/import.docling.json" `
  --ocr-language "iso:de" `
  --artifacts-path ".\docling-models" `
  --timeout-seconds 600 `
  --max-batch-seconds 3600 `
  --work-root ".tmp/docling"
```

The example's metadata placeholders must be replaced with the import's reviewed
values. Each document keeps its caller order, path, content hash, stable
document ID, and page IDs. The ID combines its resolved path and content hash;
repeated identical inputs from the same path receive separate occurrence IDs.
Page text evidence points to Docling text item references. Each table retains
its original Docling item and a whitespace-normalized cell grid with table and
page IDs. The raw `docling_document` remains intact in the artifact.

Conversion failures, unreadable files, timeouts, partial results, and empty
extraction are represented as per-document diagnostics; later documents still
run when an earlier one fails. The import has `needs_review: true` whenever
diagnostics are present. Resource defaults cap a batch at 20 PDFs, 50 MiB per
PDF, 100 MiB total input, 1,000 pages per PDF, 600 seconds per PDF, and 3,600
seconds per import. A normalized table is limited to 100,000 cells; an oversized
normalized view is marked truncated while its original table is retained.
The batch deadline is checked between documents and bounds each worker's
remaining conversion time; input preflight and artifact serialization are not
independently interrupted by that deadline.

## Mapping and extraction contracts

`data/account_mapping.json` is the read-only production mapping. The typed
loader in `spe_autoimport.mapping` keeps the top-level `accounts` and
`approximate` arrays separate, assigns stable JSON Pointer entry references,
and records the file's SHA-256 as its mapping version. Missing `type` means
`current`; only explicit `previous` entries map previous-period values. Account
lookups retain every mapping relationship and expose multi-feature lookups as
ambiguous. Approximate candidates are accepted only by entry reference, mapping
version, an unnumbered source row, and a period matching the candidate type.
Software detection remains diagnostic context; it does not select or restrict
mapping groups. An unidentified program carries a review reason, while the
shared mapping remains available.

The confirmed rule for the later aggregation stage is to sum distinct
contributing accounts mapped to the same feature and type. Do not double-count
duplicate observations or add a total to the detail rows it covers; preserve
uncertain overlaps for review.

The provider-neutral dataclasses and schemas in `spe_autoimport.contracts`
define compact source tables, extraction observations, final feature results,
and review diagnostics. Financial amounts stay as `Decimal` values in Python
and serialize only as fixed-point JSON strings, preserving missing values as
`null` separately from zero in the internal contracts. The final client response
uses decimal JSON numbers for values and decimal strings for source amounts.
Schemas are packaged with the application and
can be printed for an LLM or HTTP boundary:

```powershell
.\.venv\Scripts\spe-autoimport.exe schema extraction-response
.\.venv\Scripts\spe-autoimport.exe schema compact-table
.\.venv\Scripts\spe-autoimport.exe schema final-result
```

Run the focused mapping and contract checks with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_contracts.py"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_mapping.py"
```

Year conflict checks only treat explicitly labelled `Berichtsjahr`,
`Geschäftsjahr`, or `Rechnungsjahr` values as current-year evidence. Entity
checks use explicitly labelled lines such as `Betrieb:` or `Firma:`. Candidates
retain their source item and page references. These checks are conservative
signals for review, not a complete extraction of year or farm identity; absence
of a candidate does not establish a match. OCR text is preserved with page
references and the configured OCR language. Docling does not provide a
per-character confidence score in this artifact, so OCR output still needs
human review where the source is unclear.

## OpenAI response provider

The provider-neutral port in `spe_autoimport.llm` accepts versioned
instructions, compact JSON input, an output schema and a response format. `OpenAIProvider`
implements it with one stateless Responses API request per completion. It
always selects `gpt-6-luna` with `reasoning.effort=high`; neither setting can be
silently overridden. The model supports Responses, structured outputs, and
high reasoning effort.

Set `API_KEY_SPE` in the process environment or a deployment secret manager.
The provider reads no other credential variable and passes the key explicitly
to the official OpenAI Python SDK. Do not place the key in source control,
command arguments, fixtures, or logs. To enter it without echoing it in a
PowerShell session:

~~~powershell
$secret = Read-Host -Prompt "OpenAI API key" -AsSecureString
$env:API_KEY_SPE = [System.Net.NetworkCredential]::new("", $secret).Password
Remove-Variable secret
~~~

The SDK setup is included in `scripts/requirements.txt`. Requests use the
Responses API with `store=false`, no tools, and separate developer instructions
and untrusted user data. Header classification uses a strict API JSON Schema;
the provider also validates the complete application schema locally. Since the
API accepts a narrower schema subset, the provider projects the schema for the
API while retaining the full local validator.

Approximate matching requests JSONL text, one JSON object per source row. The
provider extracts parseable objects, including from output-token-limited
responses; the extraction layer validates each object and its mapping references
before using it. API errors are surfaced without including credentials, document
text, or returned values.

The default request timeout is 300 seconds and concurrency limit is two.
Timeouts cover capacity waits and the API call. The synchronous provider runs
the async SDK in a joined request thread with a private event loop and client.
Cancellation is polled at most every 50 ms while awaiting the API; cancellation
and deadlines cancel and await the SDK task, then close the owned client before
releasing concurrency capacity. Injected async clients remain caller-owned.
Transport cleanup can extend return latency; no request worker is abandoned.
The cancellation update was verified with the Python 3.13 command
`python -m unittest tests.test_llm_adapter tests.test_task014_integration tests.test_integration_cache -v`:
21 tests passed with refresh flags and `API_KEY_SPE` removed from the test process
(API: live=0, cached=1). Coverage includes a pending HTTP response through the
installed SDK, transport closure, deadline cancellation, and capacity retention
until cleanup finishes. `git diff --check` also passed.
Closing the local connection does not guarantee that remote generation stops
or that API usage is refunded. No Codex
home, Codex CLI, subprocess approval, or request temporary directory is used.

Run a synthetic provider smoke check from the repository root after setting
`API_KEY_SPE`:

~~~powershell
.\.venv\Scripts\python.exe -m spe_autoimport.openai_adapter
~~~

It sends only a synthetic Berichtsjahr 2018 header request and prints
sanitized classifications and diagnostics. It does not submit source PDFs.
After the operator funded the account, the live synthetic smoke passed with
`gpt-6-luna` and high reasoning, correctly classifying the 2018 header. The live
Docling extraction attempt subsequently failed overlap-reference validation;
no extraction artifact was written. See `doc/task-005-evaluation.md` for evidence.

Before funding, the live synthetic smoke reached the API but returned HTTP
429 without a model response. A follow-up synthetic request identified error type
`insufficient_quota`; the operator must check API billing, credits, and project
usage limits for `API_KEY_SPE` before retrying. The provider recognizes this known
type/code and reports a fixed actionable error. It omits the response body to keep
errors free of credentials and document data, so this run does not establish
model availability. Check API quota and request limits before retrying; the
current result is recorded in `doc/task-005-evaluation.md`.

The header fallback prompt is in
`src/spe_autoimport/prompts/header-classification-v1.md`; the active compact
semantic prompt is defined in `src/spe_autoimport/extraction.py`. Both keep
document evidence in a distinct JSON data block and treat it as untrusted.
Provider tests use a fake API client and make no network request.

Focused provider and extraction checks:

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_llm_adapter.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_extraction.py -v
.\.venv\Scripts\spe-autoimport.exe extract --help
~~~

## Timeouts, cancellation, and errors

Each conversion runs in its own spawned Python worker process with a private
working directory and temporary-file environment. The default hard timeout is 600 seconds and the CLI
accepts values greater than zero through 3600 seconds. The PDF pipeline also
receives the same timeout. When the caller cancels or the hard limit expires,
the parent terminates the worker, escalates to a process kill if needed, waits
for exit, and then removes that request's temporary directory. `Ctrl+C` follows
the cancellation path. Input PDFs are read in place and never modified.

The CLI returns a nonzero exit code with an actionable error when Docling is
missing, conversion fails, the worker crashes, or conversion times out. A
partial-success Docling result is retained with its status in the artifact so
downstream code can distinguish it from a full success.

## Focused verification

On 2026-12-15, Windows with Python 3.13.12 and Docling 2.159.0 converted the
sample successfully with no conversion errors: 18 pages, 30 tables, and 86
text items. The first table has page 2 provenance and its cells retain row and
column indexes, spans, and bounding boxes. The artifact and local model cache
are ignored by Git. That conversion used the previously downloaded local model
cache.

After adding the constraints file, model manifest checks, span-aware table
overlap detection, and the derived OCR fixture, the constrained
`pip install -r scripts/requirements.txt` completed in the project Python
3.13.12 environment; `pip check` found no broken requirements. The focused
suite ran 22 tests and all passed, including real Docling OCR on the derived
fixture. This was run from the working tree, not a separate clean checkout, and
did not repeat the model repository download. The sandbox's default temporary
path caused setuptools to fail on braces in its path; setting `TEMP` and `TMP`
to the project-local `.tmp` directory allowed the install to complete. To
repeat the focused checks from the repository root:

```powershell
$env:TEMP = Join-Path (Get-Location) ".tmp"
$env:TMP = Join-Path (Get-Location) ".tmp"
.\scripts\setup-windows.ps1
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\spe-autoimport.exe convert "tests/data/abschluesse/Agro-Office.pdf" --output "artifacts/Agro-Office.docling.json" --artifacts-path ".\docling-models" --timeout-seconds 600 --work-root ".tmp/docling"
```

The model setup tests use a controlled downloader to check incomplete caches,
changed-size OCR model repair with forced download, manifest validation,
refreshes, and failed downloads. The PowerShell parser check passed. Linux
compatibility checks are deferred with the Linux platform scope.

The controlled adapter and batch tests cover success, ordering, same-name
provenance, conversion errors, timeout/cancellation, table evidence, and
temporary-directory cleanup with paths containing spaces.

## Compact tables and semantic extraction

`spe_autoimport.extraction` reconstructs compact tables from raw Docling output
or the ordered batch artifact. It keeps stable source IDs, file/document/page,
table, row, column and Docling item references, raw cell strings, spans and
section text. Cells with missing or conflicting alignment remain isolated and
marked for review. It does not join them by proximity. For batch artifacts,
geometry assisted placements retain the batch alignment review flag.

Clear header rules run in Python first. `Berichtsjahr` maps to current,
`Vorjahr` to previous, and explicit 31 December closing dates are checked
against the requested year. Difference, change, budget, plan and percentage
columns remain other. The focused header prompt is called only for columns the
rules cannot resolve; unsupported, duplicate or conflicting assignments remain
unknown with review. Numeric values never establish a period.

Continuation headers are inherited only when the source artifact explicitly
links the table to a preceding table with `continuation_of` and the column
layouts agree. The compact request retains the original header cell references
and records the continuation context; page adjacency alone never carries a
period forward.

Before Docling conversion, the first five non-empty lines of each page's embedded
PDF text are checked for appendix, ratio and inventory headings. Matching pages
are removed from the temporary conversion input. For PDFs with no embedded text
on any page, a preliminary header OCR screen is enabled by default; disable it
with `ConversionConfig(screen_ocr=False)`. If screening fails, all pages proceed
to Docling. PDFs containing any embedded text do not use the preliminary OCR.
The artifact records skipped original page numbers in
`conversion.skipped_pages` and preserves original page numbers for retained pages.

Before header fallback and extraction, pages whose Docling page headers explicitly
identify appendix, ratio, directory, fixed-asset inventory or cumulative-depreciation
sections are skipped and recorded in informational
`detail_section_skipped` diagnostics. The recognized headings cover common
German, French and Italian labels; pages with missing or unrecognized headings are
kept, appendix tables with clear current and previous columns remain eligible,
and a later main statement can still be processed. This is a page-section
heuristic, so review the diagnostics if an appendix may contain needed data.

Mapping entries may specify `"active": false` to disable them without removing
their source records. Entries without `active` remain active. Inactive entries
are excluded from account lookups, approximate requests and feature validation.

Numbered rows are mapped locally. Before approximate matching, an unnumbered row
is excluded if a row with a leading account number occurs within the preceding
or following three reconstructed rows on the same page. The `aggregate_lookahead_excluded`
diagnostic records each excluded row and the numbered row that triggered it.

Configured `sign_rules` are evaluated locally after a feature is selected. A
negative amount redirects a matching source feature to its configured target
when an active target mapping exists for the same period; the mapped amount is
positive and the original signed source text remains available. The result records the source, target and rule in a
`sign_rule_applied` diagnostic. Missing targets remain unmatched for review.
Sign rules are not included in semantic requests.

For remaining unnumbered rows, semantic requests pack up
to 30 ordered lines, with context-only lines and Python-classified current-year
raw values. Previous-year-only lines provide context without their amounts;
previous amounts are not sent or used for approximate mapping. They include feature numbers and labels (including aliases),
but no source IDs, account catalog, few-shot examples or duplicate full schema.
Each JSONL response record identifies a value row and candidate feature. Python
validates records independently, retains raw amounts and source references locally,
and checks mapping and period eligibility. New blocks and retries include up to
eight preceding lines from the same table, within the configured byte limit;
stable row numbers let Python discard repeat results for accepted rows. Missing
or invalid rows are retried within a bounded attempt budget. If output reaches
the token limit, usable records are kept and remaining targets are split into
smaller requests. Unresolved rows remain unmatched for review. A single input
row exceeding the configured byte limit fails visibly. Unresolved periods and
mappings require review.
Approximate matching stops sending batches once every distinct active current
approximate feature has a validated match on a non-review source. Later rows are
reported in an `approximate_features_complete` diagnostic. This intentionally
assumes one match per approximate feature; exact account mapping still retains
all contributing accounts for the final reduction. Completion tracks the matched
source feature and does not apply sign rules a second time.

After producing an ordered Docling artifact, run semantic extraction with the
requested OpenAI API model:

```powershell
.\.venv\Scripts\python.exe -m spe_autoimport.cli extract `
  --artifact "artifacts/import.docling.json" `
  --import-id "<reviewed-import-id>" `
  --farm-id "<reviewed-farm-id>" `
  --financial-year <reviewed-year> `
  --output "artifacts/import.extraction.json"
```

The extraction evidence file records the mapping hash, prompt versions,
sanitized provider diagnostics and structured observations. It does not store
full prompt input or raw model logs. Extraction requires network access and
API_KEY_SPE. Integration tests reuse locally cached API responses when available;
a missing response requires live API access.

Focused extraction checks:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_extraction.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_llm_adapter.py" -v
.\.venv\Scripts\python.exe -m spe_autoimport.cli extract --help
```

The active compact prompt and response schema are defined in
`src/spe_autoimport/extraction.py` as `_COMPACT_INSTRUCTIONS` and
`_COMPACT_SCHEMA`. The older `extraction-v1.md` prompt and its examples remain
available for compatibility with the legacy response-validation helpers; they
are not included in compact semantic requests.

The Windows Docling preview, candidate row inspection, and live API verification
status are recorded in `doc/task-005-evaluation.md`.

Amounts with uncertain grouping or signs are kept raw, normalized to null and
marked for review. A dash is not treated as zero unless the document supplies a
clear convention. The parser handles apostrophe/space grouping, comma decimals,
parentheses and trailing minus; it deliberately does not guess when separators
conflict. No OCR confidence score is available in Docling, so uncertain source
text still needs review.

The repeatable OCR fixture at
`tests/fixtures/scanned-agro-office-page-2.pdf` is a one-page raster rendering
of page 2 from `tests/data/abschluesse/Agro-Office.pdf`. The fixture contains no
embedded text characters. The integration tests reuse Docling output and
API responses in `artifacts/`; they still run reconstruction, mapping, local
response validation and assertions every time. If a required artifact
is missing or the PDF has changed, the corresponding Docling conversion or live
API call runs automatically. A missing API response therefore requires
`API_KEY_SPE` and incurs API usage. API responses are cached by request content,
model, reasoning effort, schema and response format, excluding the random request ID.

Run the focused task 005 and 014 tests, including the OCR check, from the project
root:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_extraction tests.test_llm_adapter tests.test_task005_integration tests.test_task014_integration tests.test_docling_ocr_integration tests.test_integration_cache -v
```

Set either flag to `1` to repeat only that expensive operation even when its
artifact exists; unset flags to reuse matching artifacts:

```powershell
$env:SPE_RUN_DOCLING_INTEGRATION = "1" # Repeat Docling conversion/OCR.
$env:SPE_RUN_API_INTEGRATION = "1"     # Repeat live API calls.
.\.venv\Scripts\python.exe -m unittest tests.test_task005_integration tests.test_task014_integration tests.test_docling_ocr_integration -v
Remove-Item Env:SPE_RUN_DOCLING_INTEGRATION, Env:SPE_RUN_API_INTEGRATION
```

Use `.venv-wsl/bin/python` with equivalent environment variables under WSL.
Each PDF uses `artifacts/test-cache/<PDF-name>-<content-hash>/`, with a
PDF-named Docling artifact, an `api/` directory of PDF-named request/response
artifacts and a PDF-named task 005 result. The content hash separates different
PDFs with the same filename. The synthetic task 014 smoke test has its own
`provider-smoke/` directory.

The cache contains extracted source text and model responses, so it remains in
the Git-ignored `artifacts/` directory; it persists locally across test runs but
is not shared by Git. Credentials are not stored in the cache.

The fixture represents one scanned statement page. Docling does not provide a
per-character OCR confidence score, so ambiguous source text still requires
human review.



## Final client response

`ImportService.run()` retains a validated diagnostic intermediate; feature records reference observations and do not sum their amounts. `run_client()` and `ImportResult.to_client_dict()` produce `feature_level` and `observation_level`. The final transformation sums only clean contributions by feature, combining source row, column and signed amount. A review issue keeps all contributions for that feature separate. Unmapped observations remain in observation_level. Sign rules run once during extraction after mapping, never during reduction. Use `ImportResult.to_client_json()` to serialize numeric Decimal values exactly without float conversion; the dictionary intentionally contains Decimal objects. The public schema is `schemas/client-result.schema.json`; see `doc/saimo-http-contract.md` for the upload contract and examples.
