"""Task 005 PDF extraction integration checks with persistent artifacts."""

from __future__ import annotations

import json
import unittest

from spe_autoimport.contracts import ColumnRole, validate_json
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog
from tests.integration_cache import (
    ARTIFACTS, ROOT, TEST_ARTIFACTS, CachedOpenAIProvider, _write_json,
    docling_artifact, pdf_artifact_dir,
)


class Task005IntegrationTests(unittest.TestCase):
    def _check_task_005_pdf(self, filename: str, year: int, current: str, previous: str | None) -> None:
        source = ROOT / "tests" / "data" / "abschluesse" / filename
        path = docling_artifact(source, legacy_paths=(ARTIFACTS / f"{source.stem}.docling.json",))
        artifact = json.loads(path.read_text(encoding="utf-8"))
        tables = reconstruct_compact_tables(artifact, year)
        artifact_dir = pdf_artifact_dir(source)
        provider = CachedOpenAIProvider(artifact_dir / "api", legacy_directory=TEST_ARTIFACTS / "api",
                                        artifact_prefix=source.stem)
        catalog = MappingCatalog.load_authoritative()
        result = extract_tables(tables, import_id=f"task-005-{source.stem}", farm_id="synthetic-review",
                                reporting_year=year, catalog=catalog, provider=provider)
        validate_json(result.to_dict(), "extraction-response")
        catalog.validate_extraction_response(result)
        kasse = {item.column_role: item for item in result.observations if item.account_nr == "1000"}
        self.assertEqual(str(kasse[ColumnRole.CURRENT].normalized_amount), current)
        if previous is None:
            self.assertNotIn(ColumnRole.PREVIOUS, kasse)
        else:
            self.assertEqual(str(kasse[ColumnRole.PREVIOUS].normalized_amount), previous)
        self.assertTrue(kasse[ColumnRole.CURRENT].source_refs)
        self.assertTrue(provider.artifacts, "The integration case must exercise the API boundary")
        _write_json(artifact_dir / f"{source.stem}.task-005-result.json", {
            "source_pdf": filename,
            "mapping_version": catalog.identity.version,
            "api_response_artifacts": [str(path.relative_to(ROOT)) for path in provider.artifacts],
            "result": result.to_dict(),
        })
        print(f"task 005 {filename}: API live={provider.live_calls}, cached={provider.cache_hits}")

    def test_task_005_agro_office_end_to_end(self) -> None:
        self._check_task_005_pdf("Agro-Office.pdf", 2018, "2735.25", "2006.85")

    def test_task_005_pinus_end_to_end(self) -> None:
        self._check_task_005_pdf("Pinus.pdf", 2019, "2558.95", "1996.25")

    def test_task_005_lerch_treuhand_end_to_end(self) -> None:
        # Page 2: the opening balance maps to previous features.
        self._check_task_005_pdf("Lerch_Treuhand_Agro_Office.pdf", 2007, "6738.25", "1605.50")


if __name__ == "__main__":
    unittest.main()
