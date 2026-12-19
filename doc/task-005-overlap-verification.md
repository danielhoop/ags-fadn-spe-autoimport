# Task 005 overlap verification

The active extraction path now checks all merged local and compact semantic
observations after sign-rule application. A total/subtotal and another amount
mapped to the same feature, column period and year are possible alternate
representations. Both retain their amounts, mapping references and provenance;
both receive source overlap links and review reasons. The import requires review.
The check spans tables, semantic batches and documents; amount equality is not
required. Ordinary detail/detail contributions and different periods are not
flagged by this check. Existing overlap links are preserved.

This is a conservative risk heuristic, not a determination of component accounts.
Numbered rows now receive local row-kind recognition after removing the account
prefix. Whole-word summary prefixes (`Total`, `Totale`, `Summe`, `Somme`,
`Gesamttotal`, `Gesamtsumme`, `Zwischentotal`, `Zwischensumme`, `Subtotal`,
`Subtotale`, `Sous-total`/`Sous total`) identify totals/subtotals and feed the same
merged overlap check. Account code ranges, amount equality and model inference
are not used. Numbered rows still use exact mapping only, with no API calls.
Whole-word matching avoids treating `TotalEnergies` as a summary. Summary words
elsewhere in a label, unlabelled totals and OCR-damaged prefixes are not detected.
It can flag independent contributions and cannot detect every mislabeled total,
unknown mapping or overlap between different features. It deliberately does not
remove values or choose a representation.

No task 006 aggregation implementation currently exists in this tree. The
existing `ImportResult` contract rejects a clean result containing review-marked
observations; the active-path regression verifies this boundary. Future
aggregation must resolve or withhold flagged contributions rather than combine
totals and details automatically. No numeric aggregation behavior is claimed.

Verification on Windows Python 3.13, from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_extraction tests.test_mapping tests.test_task005_integration tests.test_docling_ocr_integration tests.test_integration_cache
```

66 tests passed with `API_KEY_SPE` and both refresh flags removed from the test
process. Agro-Office reused two API responses; Pinus reused four. No live API calls
were made. Cached OCR, local reconstruction and all assertions ran.
`git diff --check` passed. The regression covers active-path total/subtotal versus
numbered detail across tables, unequal amounts, same-feature previous-period
isolation, ordinary details, retained evidence and final-result review propagation.
The numbered-total regression exercises German, French and Italian explicit
prefixes through active extraction across tables, verifies no model calls,
retains source amounts and exact mapping references, links both affected rows,
and checks that the final result cannot be marked clean. Prefix counterexamples
and period isolation remain covered.
