# Mapping and final reduction

Feature records are now intermediate observation references with mapping evidence, without summed amounts. The single sign-rule application is in extraction after feature selection. `client_result` performs the only summation, by feature alone, collecting row/column/amount sources. Review groups remain separate; unmapped values appear in observation_level. See doc/saimo-http-contract.md and tests/test_client_result.py.

Historical verification notes below describe the earlier intermediate contract and are superseded by this boundary.

# Observation aggregation

Call `aggregate_observations(response, import_id=..., catalog=catalog)` from
`spe_autoimport.aggregation` after extraction. It returns the existing
`ImportResult` contract. Only cell observations enter aggregation; compact rows
must not also be supplied as contributions. Mapping identity must match.

Distinct account contributions sum by authoritative feature and period. Missing
types default to current in the catalog. Decimal precision is sized to the input
coefficients and exponents, independently of the caller's decimal precision.
Explicit sign rules reuse extraction's documented positive target reassignment;
already transformed observations retain their diagnostic and are not transformed
again. Decimal sign changes use `copy_negate()` to avoid context rounding.

Feature observation IDs link to retained raw text, source references, row kinds,
mapping methods and candidate evidence. Mapping references identify the selected
relationships. Unmatched observations and extraction diagnostics remain visible.
Approximate candidates require a unique eligible entry, reason, unnumbered label,
source evidence and matching period/version. Ambiguity does not select a value.

An unresolved contributing observation makes the whole feature amount null,
rather than returning a partial sum. Equal or conflicting repeated accounts,
shared source cells, conflicting years, extraction overlap flags, totals with
other contributions and mixed numbered/unnumbered representations require review.
Equal amounts alone do not prove which occurrence is authoritative. Distinct
unnumbered detail labels can contribute together; unknown row kinds cannot
establish non-overlap. These are conservative review rules, not inferred
account hierarchies or automatic accounting reconciliation.

Windows verification from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_aggregation tests.test_mapping tests.test_extraction tests.test_task005_integration tests.test_docling_ocr_integration tests.test_integration_cache -v
```

The initial run passed 77 tests. Agro-Office reused two API artifacts and Pinus
four; no live API calls were made. Aggregation expectations are synthetic except
for the authoritative account 1000 current/previous mapping assertions. Existing
PDF integration checks verify extraction, not full final accounting correctness.
The extraction batch early-stop and nearby-row exclusion limitations documented
in task 005 remain: aggregation cannot recover observations not extracted.
