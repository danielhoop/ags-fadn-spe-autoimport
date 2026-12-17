# SpE autoimport: local Docling conversion

This local conversion slice accepts one PDF or an explicitly ordered PDF batch
and invokes Docling's Python API. It retains the complete structured
`DoclingDocument`, document boundaries, headings, tables, pages, and item
provenance. It does not flatten the source to plain text or start an HTTP
service.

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
- This task's supported setup and acceptance environment is Windows with Python
  3.13. Linux and WSL compatibility are deferred to the final Linux
  compatibility task; the existing Linux setup script is preserved.

## Set up for first use

For the supported Windows environment, the setup script creates the project
virtual environment, installs the constrained dependencies (including ONNX
Runtime), and downloads Docling models into the ignored project-local
`docling-models/` directory. It reuses that directory only when its versioned
manifest is valid and all recorded files still match their downloaded sizes.
An incomplete or changed cache is downloaded again. Setup does not install
Python packages globally. First setup needs network access to the package
index and model repository.

Windows Server, from the repository root in PowerShell:

```powershell
.\scripts\setup-windows.ps1
```

The existing Linux setup script is retained at `scripts/setup-linux.sh`.
Linux setup and compatibility verification are deferred to the final Linux
compatibility task.

Python 3.13 must already be installed. To refresh already-downloaded models,
rerun the Windows script with `-RefreshModels`. The root-level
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
`null` separately from zero. Schemas are packaged with the application and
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

## Local Codex structured response adapter

The provider-neutral port in `spe_autoimport.llm` accepts a versioned prompt,
compact JSON input, and a JSON Schema. `LocalCodexProvider` implements that
port with one new Codex process for every request. Each process runs from a
private temporary directory, receives the request on stdin, and uses
`--ephemeral`; it never resumes another request. Request diagnostics expose
the input/output hashes and byte counts, model, prompt version, elapsed time,
and process status. Successful request diagnostics do not include document
text or raw process output.
When Codex exits unsuccessfully, `CodexProcessError` includes the exit status
and captured byte counts; stderr and stdout content are omitted by default.
Set `CodexAdapterConfig(include_stderr_excerpt=True)` only for a controlled
debug session if an excerpt is needed. The excerpt is capped at 8 KiB and may
contain document content echoed by the CLI, so treat it as sensitive. Schema
validation failures report the failing response path without echoing returned
values.
The default concurrency limit is two requests and can be lowered or raised in
`CodexAdapterConfig`.

On Windows, install the Codex CLI if needed and authenticate interactively:

```powershell
npm install -g @openai/codex
codex login
codex login status
```

No API key or access token belongs in the project or its logs. The adapter
uses `codex` from `PATH` by default. To select a different installed executable
(including a path containing spaces), set
`SPE_AUTOIMPORT_CODEX_EXECUTABLE` to the executable path; it is passed as one
argument and is not split into command options. Request text travels through
stdin only.

The Codex CLI help exposed `--output-schema`, `--output-last-message`,
`--ephemeral`, `--ignore-user-config`, `--skip-git-repo-check`, `--disable`,
`--sandbox`, `--model`, and `-c`. The adapter supplies both settings explicitly
on each request and does not rely on the user's configured model. Compatibility
was checked against CLI 0.177.4 during initial implementation and CLI 0.178.0
during the live smoke. Each adapter request runs the equivalent of:

```text
codex --ask-for-approval never exec --ephemeral \
  --ignore-user-config --skip-git-repo-check \
  --disable shell_tool \
  --model gpt-6-luna -c model_reasoning_effort=high \
  --sandbox read-only \
  --output-schema <private-schema-file> --json \
  --output-last-message <private-response-file> -
```

The final `-` reads the prompt from stdin. Codex's output schema is checked
again by the adapter before the response crosses the provider-neutral port.
The child invocation explicitly uses `--ask-for-approval never` to request
noninteractive execution without changing the user's saved reviewer policy.
The read-only sandbox and disabled shell tool remain in effect. A thread or
managed policy that still requires a human reviewer can reject `codex exec`;
in that case, no live extraction result is available.
The adapter disables the shell tool, ignores user configuration (including
user MCP setup), and runs in a read-only sandbox. It does not enable network or
search tools and does not use the CLI's dangerous approval and sandbox bypass.
These controls keep the extraction model from receiving document execution or
write tools. The prompt places compact document evidence in a distinct JSON
data block and tells the model to treat it as untrusted.

Run a real synthetic structured-output smoke check using the requested model
and reasoning setting from the project root:

```powershell
.\.venv\Scripts\python.exe -m spe_autoimport.codex_adapter
```

It checks a small `Berichtsjahr 2018` header request and prints only the
classification and sanitized diagnostics. It does not submit source PDFs.
If this invocation cannot authenticate, find the CLI, access the requested
model, or return schema-valid output, keep that as a concrete verification
blocker; do not substitute another model or provider.

On 2026-12-16, the documented smoke completed successfully with CLI 0.178.0,
`gpt-6-luna`, and high reasoning. The synthetic `Berichtsjahr 2018` header was
returned as current for 2018, and the adapter accepted the schema-valid
structured response. This verifies model availability and authentication for
that invocation. The smoke uses synthetic header evidence only and does not
submit source PDFs.

The compact header fallback request and inspectable prompt are defined in
`spe_autoimport.llm` and `src/spe_autoimport/prompts/header-classification-v1.md`.
It receives unresolved column IDs, headers, section/year/continuation context,
and compact evidence entries with source IDs and text. The model may answer
`unknown`; the adapter requires review for abstentions and validates every
returned column and evidence ID against the request.

Run the controlled adapter and header-contract tests from the project root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_llm_adapter.py -v
```

These tests use a controlled subprocess; the real smoke above separately checks
the installed CLI, authentication, requested model, and structured output.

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

Semantic requests use compact row chunks with shared headers, section context,
stable source references, the actual output schema, all authoritative
approximate entries, and only account mappings relevant to leading numbers in
that chunk. The checked in production mapping currently has 11 approximate
entries; the implementation loads the complete array instead of hard coding a
count. A row larger than the configured request bound fails visibly instead
of being silently truncated. Python checks response schema, source IDs, raw
labels/headers/amounts, role and year consistency, exact account relationships,
approximate membership/type eligibility and decimal normalization. Non-empty
Docling value cells omitted by the model are retained as reviewable observations.
Chunk merging deduplicates identical observation IDs and rejects conflicting
duplicates.

After producing an ordered Docling artifact, run semantic extraction with the
requested local Codex model:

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
full prompt input or raw model logs. The initial provider still requires local
Codex access to its user runtime; if its app-server cannot initialize, the
command fails and no live extraction should be claimed.

Focused extraction checks:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_extraction.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_llm_adapter.py" -v
.\.venv\Scripts\python.exe -m spe_autoimport.cli extract --help
```

The reviewable semantic prompt and synthetic input/response cases are
`src/spe_autoimport/prompts/extraction-v1.md` and
`src/spe_autoimport/prompts/extraction-examples-v1.json`. The fixtures use the
same strict response schema as runtime requests and carry a prompt version.
They cover exact current/previous mapping, investment/disposal distinctions,
ambiguous mobile/immobile labels, unknown numbered accounts, uncertain OCR
prefixes, absent candidates, previous/current-only mismatch, ambiguous amounts
and total/detail overlap. Synthetic IDs in these examples are never evidence
for a real import.

The real Windows Docling preview, candidate row inspection and blocked live
Codex attempt are recorded in `doc/task-005-evaluation.md`.

Amounts with uncertain grouping or signs are kept raw, normalized to null and
marked for review. A dash is not treated as zero unless the document supplies a
clear convention. The parser handles apostrophe/space grouping, comma decimals,
parentheses and trailing minus; it deliberately does not guess when separators
conflict. No OCR confidence score is available in Docling, so uncertain source
text still needs review.

The repeatable OCR fixture at
`tests/fixtures/scanned-agro-office-page-2.pdf` is a one-page raster rendering
of page 2 from `tests/data/abschluesse/Agro-Office.pdf`. The fixture contains no
embedded text characters. With the local Docling models installed, real OCR
recognizes the `Jahresrechnung 01.01.2018-31.12.2018` header and retains page 1
provenance for its text and table evidence. The OCR integration test uses this
fixture by default and runs as part of the focused suite; run it on its own with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_docling_ocr_integration.py"
```

The fixture represents one scanned statement page. Docling does not provide a
per-character OCR confidence score, so ambiguous source text still requires
human review.

