# Task 007 implementation evidence

`ImportService.run` is the synchronous shared application entry point. The new
`import` CLI command accepts ordered repeated `--document` arguments and emits
the final result, after schema and authoritative mapping validation. For example:

```powershell
.\.venv\Scripts\python.exe -m spe_autoimport.cli import --import-id i --farm-id f --financial-year 2025 --document first.pdf --document second.pdf --output result.json
```

`--max-attempts` defaults to 3 (hard maximum 10). `--timeout-seconds` defaults to
600 (maximum 3600). A request scope shares cancellation and the remaining deadline
across all header, semantic and correction requests. Conversion uses the same
remaining batch budget with the production batch converter. Injected conversion
ports must honor their own cancellation and timeout contract. Header validation
failures can trigger a whole-request correction with feedback; exhausted header
corrections fail explicitly. Approximate matching instead requests JSONL and
validates each record independently. It keeps valid rows, retries missing or
invalid rows with up to eight preceding lines from the same table, and splits
remaining targets after an output-token limit. Unresolved rows are retained for
review after bounded attempts. API transport failures, content-filter stops,
cancellation and deadlines propagate instead of being retried as invalid rows.
No observations or failed/partial conversion cannot become a successful import.
Recoverable uncertainty retains observations and produces the existing partial,
needs_review final contract. Supported deterministic values are never submitted
for correction. Direct approximate extraction defaults to three attempts per row
when its provider does not supply `max_attempts`; the shared application service
uses its configured limit and deadline.

Tasks 007 and 014 consistently require the OpenAI API. The application shares
the cancellation event and remaining import deadline across fresh API requests,
including corrections. The adapter retains its existing request cleanup and
resource limits. No Codex subprocess lifecycle is required or used.

Focused Windows verification:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_import_service tests.test_extraction tests.test_aggregation tests.test_llm_adapter tests.test_mapping tests.test_contracts tests.test_batch tests.test_conversion tests.test_integration_cache -q
git diff --check
```

At the time of the original task 007 verification, 129 tests passed and
`git diff --check` passed. The CLI refuses an output path that
would overwrite an input PDF. Pipeline tests cover invalid-feature correction,
header correction exhaustion, and omitted matches retained for review.
New service tests use an injected converter and provider; they
do not establish real PDF conversion, live provider behavior, or accounting
accuracy. Existing extraction and aggregation fixtures check mapping membership,
periods and overlap. The reviewed fixtures below cover selected source rows;
they do not establish semantic correctness across the wider corpus.
No live API call or real PDF end-to-end import was run for this change.

The reviewed fixture `tests/fixtures/task007-reviewed.json` transcribes Pinus.pdf
page 1, account 1000 Kasse: 2019 Berichtsjahr 2'558.95 and 2018 Vorjahr
1'996.25. The regression reconstructs a synthetic table from those values and
checks both authoritative features. PDF text was inspected using pypdf 7.4.2.
Run `.\.venv\Scripts\python.exe -m unittest tests.test_task007_reviewed tests.test_aggregation tests.test_extraction -q`
from the repository root. These tests do not exercise
PDF conversion or a live provider.

The additional `tests/fixtures/task007-investment-reviewed.json` transcribes
Pinus.pdf page 8's investment and disposal sections, including the two identically
named Mobile Sachanlagen rows. The page was rendered with pypdfium2 and visually
inspected: the left/current (2019) investment value is -53'000.00; the right/previous
(2018) value is -68'000.00. The disposal row is blank. Text extraction order alone
would reverse the two amounts. The fixture retains the real dated headers and
section context in a synthetic compact table.

The regression checks current-only provider input, section placement, the selected
investment feature in sign-rule diagnostics, and the final authoritative mapping
amount of 53000.00 under P410_1081_33000. This final routing follows the configured
negative-investment sign rule; it does not relabel the source transaction as a sale.
A deliberate synthetic disposal response uses a valid active feature ID and passes
structural mapping validation, but produces -53000.00 without a sign-rule diagnostic
and fails the reviewed expected-result comparison. Thus the fixture detects semantic
confusion beyond ID membership. It does not claim Python can reject arbitrary
semantically wrong LLM selections, nor does it measure a live model's accuracy.

Narrow verification: 57 tests passed with the command above. This includes the
reviewed period and investment/disposal fixtures plus existing invented-feature,
period-eligibility and total/detail overlap negatives. No source PDFs or mapping
data were changed.

Broader verification also passed (131 tests):

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_task007_reviewed tests.test_import_service tests.test_extraction tests.test_aggregation tests.test_llm_adapter tests.test_mapping tests.test_contracts tests.test_batch tests.test_conversion tests.test_integration_cache -q
git diff --check
```
