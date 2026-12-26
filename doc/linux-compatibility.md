# Linux and WSL setup and verification

This guide describes the Linux environment and the checks required before
claiming Linux compatibility. Windows remains supported with its own `.venv`;
Linux and WSL use `.venv-wsl`. Do not copy or reuse virtual environments across
operating systems.

## Prerequisites

- A 64-bit Linux host or WSL distribution with CPython 3.13 and `venv` support.
- A writable checkout, disk space for the Python packages and Docling models,
  and outbound HTTPS access to the configured Python package index and Hugging
  Face model repository during setup.
- Outbound HTTPS access to `api.openai.com` for imports that need a live API
  request. The service reads `API_KEY_SPE` from its process environment.

For WSL, keep the Linux checkout and `.venv-wsl` inside the distribution's
Linux filesystem. The Windows `.venv` is a separate environment.

## Setup and rerun

From the repository root, run:

```bash
bash scripts/setup-linux.sh
```

The script creates `.venv-wsl` with Python 3.13 when needed, installs
`scripts/requirements.txt`, imports ONNX Runtime, and downloads or verifies the
Docling model files in `docling-models/`. The versioned model manifest checks
the installed Docling version and file sizes, including the required German
RapidOCR models. Repeating setup reuses a valid cache. Use
`bash scripts/setup-linux.sh --refresh-models` to refresh it.

## Start the service

Provision `API_KEY_SPE` with the deployment's secret manager or process
environment, then start the service from the repository root:

```bash
export API_KEY_SPE
./.venv-wsl/bin/python -m spe_autoimport.http
```

The service defaults to `127.0.0.1:8000`. The same settings documented in the
[HTTP contract](saimo-http-contract.md) apply, including `SPE_HTTP_HOST`,
`SPE_HTTP_PORT`, the resource limits, `SPE_HTTP_WORK_ROOT`,
`SPE_DOCLING_ARTIFACTS_PATH`, `SPE_DOCLING_OCR_LANGUAGE`, and `SPE_MAPPING_PATH`.
Use `/healthz` for liveness and `/readyz` for local configuration readiness.
Readiness does not make an OpenAI request.

## Focused checks

Run these from the repository root in the Linux environment after setup:

```bash
./.venv-wsl/bin/python -m pip install -r scripts/tests/requirements-test.txt
./.venv-wsl/bin/python -m pip check
./.venv-wsl/bin/python -m pytest tests/test_conversion.py tests/test_batch.py tests/test_model_setup.py tests/test_llm_adapter.py tests/test_saimo_contract.py tests/test_saimo_http.py tests/test_saimo_http_acceptance.py tests/test_integration_cache.py -q
```

These cover isolated conversion success, timeout, cancellation and cleanup;
ordered batch processing; model cache reuse; the fake-client OpenAI adapter;
and HTTP behavior. The integration-cache tests use controlled providers and do
not require an API key. The API smoke test in `tests.test_task014_integration`
can make a live request if its persistent artifact is missing. Run it only when
`API_KEY_SPE` is provisioned and that API use is intended.

Convert the real sample PDF with local Docling and model assets:

```bash
mkdir -p artifacts/linux-verification
./.venv-wsl/bin/spe-autoimport convert tests/data/abschluesse/Agro-Office.pdf \
  --output artifacts/linux-verification/Agro-Office.docling.json \
  --artifacts-path ./docling-models --timeout-seconds 600 \
  --work-root .tmp/linux-docling
```

For representative upload-to-JSON evidence, use the real HTTP acceptance runner
after provisioning `API_KEY_SPE` and model assets:

```bash
./.venv-wsl/bin/python -m tests.saimo_http_acceptance
```

That runner sends real PDF and image uploads through the packaged application,
validates the response schema and benchmark values, and writes a redacted
report under the ignored `artifacts/` directory. A passing transport check
alone does not establish semantic correctness; review the report and source
provenance as well.

## Verification record

On a subsequent WSL session, a fresh export of tracked files with the current
uncommitted changes applied was used to try setup without existing environments
or generated package metadata. Python 3.13.18 created `.venv-wsl`, but package
installation failed because the restricted sandbox could not resolve
`pypi.org`. A request for network-enabled execution was rejected by automatic
approval review. This export is not a checkout of a final commit, and setup
and its rerun therefore remain unverified from a clean checkout.

Using the previously installed Linux environment against the current working
tree, the conversion, batch, model setup, adapter, contract, integration-cache,
header geometry and extraction tests passed with one adapter test excluded:
93 passed, 1 deselected and 76 subtests passed. The excluded
`test_sdk_pending_http_response_is_cancelled_and_transport_closed` failed
because its worker was still alive after the three-second join, and the test
process required interruption. Investigation found that the sandbox denies
`send` on a local socket pair with `EPERM`; even a standalone
`asyncio.to_thread` program hangs there. A thread dump showed the adapter's
event loop waiting during default executor shutdown. This reproduces an
environment limitation independently of the adapter, although it does not
establish how the test behaves outside this sandbox. A broader run including
HTTP tests was also interrupted after stalling. These runs used
`PYTHONPATH=src`, `TMPDIR=/tmp` and pytest's `-p no:cacheprovider` option.
The 93-test offline run was repeated with the same result. A real Agro-Office
PDF conversion also succeeded with the current working tree and the previously
downloaded Linux models, producing
`artifacts/linux-verification/Agro-Office.docling.json` with network access
disabled. This uses an existing environment rather than a clean installation.
The live upload was not repeated in this session: no API key was present in
the process environment and network access was restricted.

Linux runtime verification remains incomplete. On 2026-12-20, Ubuntu 26.04.1
under WSL 2 was accessible outside the restricted execution sandbox. A
checksum-verified standalone Python 3.13.18 was used with a separate
working-tree snapshot. An initial attempt under `/tmp` failed during package
installation with `OSError: [Errno 28] No space left on device`; `/tmp` was a
3.8 GB tmpfs. Moving the checkout, runtime and `TMPDIR` to the Linux home
filesystem allowed setup to complete and verify 150 model files.

The setup rerun initially downloaded the models again because the manifest
included empty Hugging Face lock files. After the cache fix, setup reported
`Verified Docling model manifest; skipping download`. ONNX Runtime 1.32.0
imported, `pip check` reported no broken requirements, and the focused pytest
command above returned 58 passed, 2 skipped and 5 subtests passed in 6.59 s.
The documented Agro-Office PDF conversion completed and wrote a Docling JSON
artifact under `artifacts/linux-verification/` in that snapshot. RapidOCR
reported CUDA unavailable and selected an available provider.

The live upload acceptance runner was subsequently run with the existing
Windows `API_KEY_SPE` passed through WSLENV. It returned a successful HTTP
response that passed the client-result schema check, but exited with an
assertion failure: the current account 1000 benchmark `2558.95` was not found
in ordered PDF document `doc-2`. The runner did not report a redacted artifact
path for this failed assertion. A second diagnostic run found `2558.95` in
`doc-2` with role `other`, and `1996.25` in `doc-2` with role `previous`;
it failed the same current-period assertion. A local Docling reconstruction of
the PDF identified a header alignment defect on page 1, table 1: the raw
`Berichtsjahr 31.12.2019` and `%` header boxes align with value columns 2 and
3, while their reported column indices are 1 and 2. The current amount
`2'558.95` uses column index 2 and was consequently assigned the `%` header.
The previous-year header and value both use column 4. A conservative header
geometry correction retains body indices and flags corrected or ambiguous
alignment for review. Offline reconstruction of the saved Linux artifact via
both raw and normalized paths classified `2558.95` as current, `1996.25` as
previous and `0.32` as other. After the final ambiguous-header safeguard, the
expanded Linux focused suite returned 107 passed, 2 skipped and 76 subtests
passed in 10.85 s.

One subsequent live acceptance run passed the runner assertions with HTTP 200
and a valid response schema. It preceded the final ambiguous-header safeguard,
which was subsequently checked offline. The result was partial and review-required; this
is selected benchmark evidence, not whole-import accuracy. Its redacted report
is at `artifacts/http-acceptance/pinus-ordered-scan-redacted.json` inside the
Linux verification snapshot. The snapshot was copied from the working tree,
including local fixtures and generated package metadata, rather than a clean
checkout. It is not evidence of a clean-checkout run.

In the restricted sandbox, the WSL entry point returned
`Wsl/E_ACCESSDENIED` for `wsl --status`, so this environment could not create a
Linux virtual environment or run Linux tests directly. A separate Git Bash syntax-check attempt was
also denied while creating its MSYS runtime object (`0xC0000022`). The Docker
CLI is installed, but `docker info --format '{{.OSType}} {{.OperatingSystem}}'`
could not connect because `//./pipe/dockerDesktopLinuxEngine` was not present.
No Linux engine was available through Docker. Windows results do not count as
Linux evidence. Do not claim Linux compatibility until the commands above have
been run on Linux or WSL and the actual outputs and any runtime/model blockers
have been recorded here.

The focused Windows regression run on 2026-12-20 used Python 3.13.12 and
pytest 9.2.0:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_conversion.py tests/test_batch.py tests/test_model_setup.py tests/test_llm_adapter.py tests/test_saimo_contract.py tests/test_saimo_http.py tests/test_saimo_http_acceptance.py tests/test_integration_cache.py -q
```

After the cache fix, result: 58 passed, 2 skipped, and 5 subtests passed in
12.76 seconds. This
checks the shared Windows behavior, not Linux compatibility.
