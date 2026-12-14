# SpE autoimport: local Docling conversion

This first vertical slice converts one existing server-local PDF through
Docling's Python API. It writes the complete structured `DoclingDocument` JSON,
including reading order, headings, tables, pages, and item provenance. It does
not flatten the source to plain text or start an HTTP service.

## Supported environment and dependency versions

- Python 3.13 (the project environment requirement; Docling 2.159.0 supports
  Python 3.13).
- Docling 2.159.0, pinned in `pyproject.toml`. The standard Docling package
  includes RapidOCR, selected explicitly for the PDF pipeline. OCR defaults to
  German (`iso:de`) and can be changed with `--ocr-language`.
- Windows, Linux, and macOS are supported by Docling; the project run commands
  below use Windows PowerShell.

Docling downloads PDF layout, table, and OCR model assets on first use. That
first conversion needs network access to the model repository unless assets
were fetched ahead of time. The default cache is shared at the user level, not
inside the request workspace or the output artifact. For an explicit offline
setup, prefetch the assets and pass their directory to `--artifacts-path`:

```powershell
docling-tools models download --output-dir "C:\Docling Models" --rapidocr-backend-lang onnxruntime:de
```

The exact model set may vary with Docling defaults. Keep this cache outside the
repository; `.gitignore` excludes generated artifacts and model caches.

## Clean checkout installation

From the repository root in Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` installs this package in editable mode. The package metadata
pins Docling; the isolated worker runs with the same `.venv` interpreter as the
CLI.

## Convert the sample PDF

```powershell
.\.venv\Scripts\spe-autoimport.exe convert "tests/data/abschluesse/Agro-Office.pdf" `
  --output "artifacts/Agro-Office.docling.json" `
  --ocr-language "iso:de" `
  --timeout-seconds 600 `
  --work-root ".tmp/docling"
```

Use `--artifacts-path "C:\Docling Models"` for a preloaded cache. Output parent
directories are created as needed. The output is replaced atomically only
after a successful conversion. Open the resulting JSON and inspect
`conversion.version`, `document.texts`, `document.tables`, `document.pages`, and
each item's `prov` entries for page references.

The artifact envelope records the input file name, server-local path, SHA-256,
conversion status, and actual Docling package version. `document` is the full
lossless Docling export, which retains table grids and layout provenance for
later extraction and LLM steps.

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
.\.venv\Scripts\spe-autoimport.exe convert "tests/data/abschluesse/Agro-Office.pdf" --output "artifacts/Agro-Office.docling.json" --timeout-seconds 600 --work-root ".tmp/docling"
```

The tests use controlled worker fixtures and cover success, conversion errors,
timeout, cancellation, temporary-directory cleanup, and paths containing
spaces. The real-PDF command must be run separately to record observed Docling
version, environment, elapsed time, and page/table evidence. That runtime
evidence is pending; no generated artifact or model cache is committed.

