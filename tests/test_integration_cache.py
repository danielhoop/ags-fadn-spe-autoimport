"""Verify the integration-test cache and refresh policy without external calls."""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from spe_autoimport.llm import StructuredRequest, StructuredResponse
from tests.integration_cache import CachedOpenAIProvider, docling_artifact, pdf_artifact_dir


class CachePolicyTests(unittest.TestCase):
    def test_docling_reuses_valid_artifact_and_refreshes_or_creates_when_missing(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source.pdf", root / "artifact.json"
            source.write_bytes(b"synthetic pdf")
            calls = []
            class FakeConverter:
                def __init__(self, config): pass
                def convert(self, source, output):
                    calls.append(source)
                    digest = hashlib.sha256(source.read_bytes()).hexdigest()
                    output.write_text(json.dumps({"schema": "spe-autoimport.docling-document/v1",
                        "source": {"sha256": digest}, "conversion": {"status": "success"},
                        "document": {}}), encoding="utf-8")
            with patch("tests.integration_cache.ConversionAdapter", FakeConverter):
                docling_artifact(source, output, refresh=False)
                self.assertEqual(len(calls), 1)
                docling_artifact(source, output, refresh=False)
                self.assertEqual(len(calls), 1)
                with patch.dict(os.environ, {"SPE_RUN_DOCLING_INTEGRATION": "1"}):
                    docling_artifact(source, output)
                self.assertEqual(len(calls), 2)
                source.write_bytes(b"changed pdf")
                docling_artifact(source, output, refresh=False)
                self.assertEqual(len(calls), 3)

    def test_pdf_names_and_content_have_separate_artifact_directories(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            a, b, c = root / "a" / "Pinus.pdf", root / "b" / "Pinus.pdf", root / "Agro.pdf"
            a.parent.mkdir()
            b.parent.mkdir()
            a.write_bytes(b"first PDF")
            b.write_bytes(b"different PDF")
            c.write_bytes(b"first PDF")
            paths = [pdf_artifact_dir(source, root=root) for source in (a, b, c)]
            self.assertEqual(len(set(paths)), 3)
            self.assertTrue(paths[0].name.startswith("Pinus-"))
            self.assertTrue(paths[2].name.startswith("Agro-"))
            self.assertEqual(pdf_artifact_dir(a, root=root), paths[0])

    def test_api_cache_reuses_content_ignores_request_uuid_and_refreshes(self) -> None:
        schema = {"type": "object", "properties": {"value": {"type": "string"}},
                  "required": ["value"], "additionalProperties": False}
        calls = []
        class FakeProvider:
            def complete(self, request, **kwargs):
                calls.append(request)
                return StructuredResponse({"value": "ok"}, None)
        with TemporaryDirectory() as directory:
            cache = Path(directory)
            def request(value):
                return StructuredRequest("test/v1", "Test.", {"input": value}, schema)
            first = CachedOpenAIProvider(cache, refresh=False, provider_factory=FakeProvider)
            first.complete(request("a"))
            self.assertEqual(first.live_calls, 1)
            def no_network():
                raise AssertionError("A cache hit must not initialize the API provider")
            replay = CachedOpenAIProvider(cache, refresh=False, provider_factory=no_network)
            replay.complete(request("a"))
            self.assertEqual(replay.cache_hits, 1)
            self.assertEqual(len(calls), 1)
            missing = CachedOpenAIProvider(cache, refresh=False, provider_factory=FakeProvider)
            missing.complete(request("b"))
            self.assertEqual(len(calls), 2)
            with patch.dict(os.environ, {"SPE_RUN_API_INTEGRATION": "1"}):
                refreshed = CachedOpenAIProvider(cache, provider_factory=FakeProvider)
                refreshed.complete(request("a"))
            self.assertEqual(len(calls), 3)
            self.assertEqual(refreshed.live_calls, 1)


if __name__ == "__main__":
    unittest.main()
