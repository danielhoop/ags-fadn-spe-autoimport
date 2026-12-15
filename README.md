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
- Windows, Linux, and macOS are supported by Docling; the project run commands
  below use Windows PowerShell.

## Set up for first use

Use one setup command for the server's operating system. Each script creates
the project virtual environment, installs the pinned dependencies (including
ONNX Runtime), and downloads Docling models into the ignored project-local
`docling-models/` directory if it is empty. It does not install Python packages
globally. The first setup needs network access to the package index and model
repository.

Windows Server, from the repository root in PowerShell:

```powershell
.\scripts\setup-windows.ps1
```

Linux server, from the repository root:

```bash
bash ./scripts/setup-linux.sh
```

Python 3.13 must already be installed. The Linux server also needs Python's
`venv` support. If you want to refresh already-downloaded models, rerun the
Windows script with `-RefreshModels` or the Linux script with
`--refresh-models`. The root-level `/docling-models/` ignore rule keeps the
model files out of version control.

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

Year conflict checks only treat explicitly labelled `Berichtsjahr`,
`Geschäftsjahr`, or `Rechnungsjahr` values as current-year evidence. Entity
checks use explicitly labelled lines such as `Betrieb:` or `Firma:`. Candidates
retain their source item and page references. These checks are conservative
signals for review, not a complete extraction of year or farm identity; absence
of a candidate does not establish a match. OCR text is preserved with page
references and the configured OCR language. Docling does not provide a
per-character confidence score in this artifact, so OCR output still needs
human review where the source is unclear.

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

## Focused verification for a later runtime-enabled run

This implementation phase did not run tests, install dependencies, or execute
Docling. Once runtime verification is authorized, use these commands from the
repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\spe-autoimport.exe convert "tests/data/abschluesse/Agro-Office.pdf" --output "artifacts/Agro-Office.docling.json" --artifacts-path ".\docling-models" --timeout-seconds 600 --work-root ".tmp/docling"
```

The controlled adapter and batch tests cover success, ordering, same-name
provenance, conversion errors, timeout/cancellation, table evidence, and
temporary-directory cleanup with paths containing spaces. The real scanned-PDF
OCR check is opt-in and requires a source PDF that has first been confirmed to
be image-only:

```powershell
$env:SPE_AUTOIMPORT_SCANNED_PDF = "<reviewed-image-only-pdf-path>"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_docling_ocr_integration.py"
```

The real-PDF commands must be run separately to record the actual Docling
version, environment, elapsed time, page/table counts, OCR text evidence, and
the source's image-only status. Runtime verification and that evidence are
pending; no generated artifact or model cache is committed.

