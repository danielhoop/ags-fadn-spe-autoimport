# Task 008: selected-source benchmark evidence

The runs in this report predate the JSONL approximate-matching recovery change.
They remain historical accounting evidence, not live verification of the
current JSONL prompt, partial-output recovery or retry behavior. Re-run the
relevant benchmarks to establish those results for the current request format.

Review update: four corrupted German paraphrases were corrected and a fresh
`python -m tests.task008_coverage --live-api` run passed all 19 synthetic cases.
The separate reviewed Pinus page 8 investment case uses source-transcribed
cells and a live provider via `reviewed_pinus_case`: extraction, approximate
routing and selected final features each matched 1/1; the result requires review.
The first scoring attempt incorrectly checked the post-sign-rule observation
for the original negative amount. The corrected scorer checks the recorded
source amount in the sign-rule diagnostic. Reproduce without new API calls via
`.\.venv\Scripts\python.exe -m tests.task008_coverage --cached-api --reviewed-pinus`.
Evidence is in `artifacts/task008/pinus-reviewed-evaluation.json`. This is not a live PDF conversion.
The self-contained unit suite no longer requires cached OCR. Run
`python -m tests.task008_metrics` separately to score cached OCR; it returns a
failure when that evidence is missing.

Windows verification on 2026-12-19. Workflow acceptance and completion records
are managed separately from this evidence report.

Additional real Docling and OpenAI runs completed for Agro-Office and Lerch.
Each matched 2/2 selected account 1000 amounts at extraction, mapping, and
selected-contribution feature stages. Both full imports have `needs_review`.
Agro-Office used `approximate-matching/v2`; Lerch also used
`header-classification/v1`. Private per-document evidence is in
`artifacts/task008/live-Agro-Office.json` and
`artifacts/task008/live-Lerch_Treuhand_Agro_Office.json`. Whole-import feature
totals are not scored by this selected-account oracle.

Visual review of 2x pypdfium2 renders confirmed the account 1000 amounts on
Agro-Office page 2, Pinus page 1, and Lerch page 2, as well as the derived
scanned Agro-Office page. Lerch's actual order is opening, closing, change;
the synthetic row has been corrected to preserve this order and the change
column. Under the user's explicit period rule, the opening balance dated
01.01.2007 maps to previous (2006), and the closing balance dated 31.12.2007
maps to current (2007); the change column is other. This classification does
not require a prior-year closing label or header fallback. The
rendered images are private artifacts under `artifacts/task008/review/`.

The previous validation checked source amounts and schema membership but did not
separate extraction, mapping and final aggregation accuracy. The new runnable
benchmark uses independent string-valued expected amounts for account 1000 in
Agro-Office (page 2), Pinus (page 1), and Lerch Treuhand (page 2). Source text was
inspected with pypdf and visually reviewed as described above. Pinus also has the earlier reviewed
investment fixture in `tests/fixtures/task007-investment-reviewed.json`.

Replay reconstructs synthetic Docling cells; it does not measure real conversion.
All three cases pass: 6/6 selected extraction values, 6/6 account mappings and
6/6 final feature values. A clear-header replay makes no provider request.
Mapping accuracy checks resolved production references independently of amounts.
Feature accuracy checks the actual aggregated values. Synthetic corruptions of
columns, decimal placement and doubled values fail extraction and feature scores
while retaining correct mapping scores. These are selected assertions, not an
estimate of whole-document accuracy or a duplicate-detection benchmark.

Run from repository root in Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m tests.task008_benchmark
.\.venv\Scripts\python.exe -m unittest tests.test_task008_benchmark -q
.\.venv\Scripts\python.exe -m tests.task008_benchmark --live --pdf Pinus.pdf
```

Omit `--pdf` to evaluate all three PDFs. `--live` forces actual Docling conversion
and refreshes API responses with the existing task 014 provider configuration.
It requires `API_KEY_SPE` and local Docling models, incurs API usage, records
prompt versions, retains final needs_review, and writes private evidence to
Git-ignored `artifacts/task008/live.json` (or `live-<PDF-stem>.json` with `--pdf`).
Replay writes `synthetic-cell-replay.json` there.
Live errors produce a nonzero exit and a blocked case with an exception type;
they are never counted as successful assertions. Detailed conversion diagnostics
remain in the existing private conversion artifacts. Reports contain document
data. No credentials are written by this runner.

Verification completed:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_task007_reviewed tests.test_extraction tests.test_aggregation tests.test_mapping tests.test_import_service tests.test_llm_adapter tests.test_contracts tests.test_batch tests.test_conversion tests.test_integration_cache -q
.\.venv\Scripts\python.exe -m unittest tests.test_task008_benchmark -q
git diff --check
```

132 existing tests and 2 new tests passed; diff whitespace check passed.
Existing tests cover spans, column roles, continuation links, fallback rejection,
missing values and overlap; these do not supply separate measured reconstruction
or fallback accuracy for this corpus.

The remaining scoring and negative-case work is now implemented in
`tests/task008_metrics.py` and verified by `tests/test_task008_metrics.py`.
Reconstruction scored 4/4 named synthetic scenarios (coordinates, multiline
headers/missing values, unplaced geometry, continuation links); deterministic
classification 1/1; fallback 3/3 (abstention, conflicting roles, unsupported
evidence); total/detail overlap protection 2/2. Denominators count named regression
scenarios, not cells or statistically sampled documents. The case-level report
lists each scenario and actual errors/failures.

Additional checks scored 4/4 for unknown numbered account abstention without
semantic rescue, missing current amount, reversed columns, and the authorized
opening/closing/change rule. The last two also check exactly two feature
contributions to detect double contribution from compact and per-cell views.

The cached real raster-only scanned Agro-Office conversion scored 2/2 selected
amounts at each extraction, mapping and selected-feature stage. Only account
1000 is selected, retaining source evidence; fixture page 1 is original page 2.
Missing/invalid artifacts fail explicitly without triggering conversion.
This measures selected OCR amounts, not whole-page OCR accuracy.

The 19 synthetic API cases were re-evaluated through schema-validated request
caches: all 19 matched extraction, approximate routing and selected features.
No new API calls were made. Cached mode fails if a response is missing.

```powershell
.\.venv\Scripts\python.exe -m tests.task008_metrics
.\.venv\Scripts\python.exe -m tests.task008_coverage --cached-api
.\.venv\Scripts\python.exe -m unittest tests.test_task008_metrics tests.test_task008_benchmark tests.test_task007_reviewed tests.test_extraction tests.test_aggregation tests.test_mapping tests.test_import_service tests.test_llm_adapter tests.test_contracts tests.test_batch tests.test_conversion tests.test_integration_cache -q
git diff --check
```

138 tests passed, and whitespace validation passed. Reports are private in
`artifacts/task008/metrics.json` and `approximate-cached.json`; original live
evidence is preserved. The scanned regression requires the existing cached
conversion; generate it explicitly with `tests.test_docling_ocr_integration` if
missing. Other local scenario checks use synthetic inputs and fake providers.

The live Pinus run completed successfully with real Docling and API calls.
Selected extraction and mapping scored 2/2 each; selected account-1000 feature
contributions scored 2/2. The whole import requires review (unknown columns,
unsupported mappings and possible overlapping contributions). Prompt versions:
`approximate-matching/v2` and `header-classification/v1`.
The first runner incorrectly compared whole-import liquid-asset totals against
Kasse alone. The scorer was corrected to aggregate selected observations only
and saved live extraction was rescored without repeating paid API calls. The
private report retains the initial invalid comparison for audit. Whole-import
feature accuracy is unscored: other accounts contribute to those same features.
Whole-import accuracy remains unscored. Representative Agro-Office and Lerch
live results are recorded above; approximate semantic measurements below use
explicitly synthetic inputs.

The separate synthetic approximate oracle was also run with real API responses:

```powershell
.\.venv\Scripts\python.exe -m tests.task008_coverage
.\.venv\Scripts\python.exe -m tests.task008_coverage --live-api
```

Both commands passed on Windows. The live run scored 19/19 cases exact for
each of extraction, approximate routing, and selected feature values, including
16 exact-label/paraphrase cases and three abstention cases. All 19 final results
had `needs_review: true`; these are synthetic one-row inputs, not real-document
accuracy measurements. The private case-level evidence is in
`artifacts/task008/approximate-live.json`, with prompt version
`approximate-matching/v2`. The synthetic contract run uses injected responses.
