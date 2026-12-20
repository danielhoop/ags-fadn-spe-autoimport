"""Task 014 OpenAI provider integration check with persistent artifacts."""

from __future__ import annotations

import unittest

from spe_autoimport.contracts import ColumnRole
from spe_autoimport.llm import (
    HeaderClassificationInput, HeaderEvidence, UnresolvedHeaderColumn,
    build_header_classification_request, parse_header_classification_response,
)
from tests.integration_cache import TEST_ARTIFACTS, CachedOpenAIProvider


class Task014IntegrationTests(unittest.TestCase):
    def test_task_014_openai_header_classification(self) -> None:
        header = HeaderClassificationInput(reporting_year=2018, unresolved_columns=(
            UnresolvedHeaderColumn("smoke-current", "Berichtsjahr 2018",
                (HeaderEvidence("smoke-header", "Berichtsjahr 2018"),)),))
        request = build_header_classification_request(header)
        provider = CachedOpenAIProvider(TEST_ARTIFACTS / "provider-smoke" / "api",
                                        legacy_directory=TEST_ARTIFACTS / "api", artifact_prefix="header-smoke")
        response = provider.complete(request)
        parsed = parse_header_classification_response(response.data, header)
        self.assertEqual(parsed.column_classifications[0].role, ColumnRole.CURRENT)
        self.assertEqual(parsed.column_classifications[0].year, 2018)
        print(f"task 014 API: live={provider.live_calls}, cached={provider.cache_hits}")


if __name__ == "__main__":
    unittest.main()
