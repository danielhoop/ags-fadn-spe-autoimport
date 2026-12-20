"""Bounded correction and shared application boundary without live providers."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spe_autoimport.batch import ImportMetadata, ImportRequest
from spe_autoimport.llm import (StructuredRequest, StructuredResponseError, RequestScope,
                              RequestStopped, CorrectionExhausted, complete_validated)
from spe_autoimport.mapping import MappingCatalog
from spe_autoimport.service import ImportService
from tests.test_extraction import _raw_table


class Provider:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []

    def complete(self, request, **kwargs):
        self.calls.append((request, kwargs))
        value = next(self.outputs)
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(data=value)


class ServiceTests(unittest.TestCase):
    def test_cli_refuses_to_overwrite_source_before_conversion(self):
        from spe_autoimport.cli import main
        with patch("spe_autoimport.service.ImportService.run") as run:
            code = main(["import", "--import-id", "i", "--farm-id", "f",
                         "--financial-year", "2018", "--document", "source.pdf",
                         "--output", "source.pdf"])
        self.assertEqual(code, 2)
        run.assert_not_called()

    def test_full_pipeline_corrects_invalid_mapping_and_preserves_omissions(self):
        artifact = {"status": "succeeded", "document": {"tables": [
            _raw_table(("", "Berichtsjahr 2018"), ("Equipment purchased", "12.30"))]}}
        class Converter:
            def convert(self, request, output, **kwargs):
                Path(output).write_text(json.dumps(artifact), encoding="utf-8")
                return output
        def match(feature):
            return {"matches": [{"row": 1, "feature": feature,
                "candidates": [feature], "kind": "detail", "reason": "Equipment investment."}]}
        with TemporaryDirectory() as directory:
            mapping = Path(directory) / "mapping.json"
            mapping.write_text(json.dumps({"accounts": [], "approximate": [
                {"text": "Investment", "feature_nr": "F"}]}), encoding="utf-8")
            service = ImportService(Converter(), None, catalog=MappingCatalog.load(mapping), max_attempts=2)
            request = ImportRequest(ImportMetadata("i", "f", 2018), ("source.pdf",))
            service.provider = Provider([match("invented"), match("F")])
            result = service.run(request).to_dict()
            self.assertEqual(result["observations"][0]["normalized_amount"], "12.30")
            feedback = service.provider.calls[1][0].input_data["validation_feedback"]
            self.assertIn("Source row 1", feedback)
            self.assertIn("approximate mapping", feedback)
            service.provider = Provider([match("invented")] * 2)
            with self.assertRaises(CorrectionExhausted):
                service.run(request)
            self.assertEqual(len(service.provider.calls), 2)
            service.provider = Provider([{"matches": []}])
            result = service.run(request).to_dict()
            self.assertTrue(result["needs_review"])
            self.assertEqual(result["features"], [])

    def request(self):
        return StructuredRequest("test/v1", "Classify source row 1", {}, {
            "type": "object", "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"], "additionalProperties": False})

    def test_correction_feedback_and_shared_cancellation_deadline(self):
        event = Event()
        provider = Provider([StructuredResponseError("row 1: malformed JSON"), {"ok": True}])
        scope = RequestScope(provider, cancellation_event=event, max_attempts=2)
        self.assertEqual(complete_validated(scope, self.request(), lambda x: x), {"ok": True})
        first, second = provider.calls
        self.assertEqual(first[0].request_id, second[0].request_id)
        self.assertIn("row 1", second[0].input_data["validation_feedback"])
        self.assertIs(second[1]["cancellation_event"], event)
        self.assertLessEqual(second[1]["timeout_seconds"], first[1]["timeout_seconds"])

    def test_exhaustion_types_and_process_failures(self):
        provider = Provider([{"ok": "wrong"}] * 2)
        with self.assertRaises(CorrectionExhausted):
            complete_validated(RequestScope(provider, max_attempts=2), self.request(), lambda x: x)
        self.assertEqual(len(provider.calls), 2)
        provider = Provider([RuntimeError("process failed")])
        with self.assertRaisesRegex(RuntimeError, "process failed"):
            complete_validated(RequestScope(provider), self.request(), lambda x: x)
        self.assertEqual(len(provider.calls), 1)

    def test_cancelled_between_attempts_does_not_retry(self):
        event = Event()
        provider = Provider([{"ok": True}])
        def invalid(data):
            event.set()
            raise StructuredResponseError("row 1: unsupported evidence")
        with self.assertRaises(RequestStopped):
            complete_validated(RequestScope(provider, cancellation_event=event), self.request(), invalid)
        self.assertEqual(len(provider.calls), 1)

    def test_ordered_import_reaches_validated_final_json(self):
        artifact = {"status": "succeeded", "document": {"tables": [
            _raw_table(("", "Berichtsjahr 2018"), ("1000 Cash", "12.30"))]}}
        class Converter:
            def __init__(self):
                self.workspaces = []

            def convert(self, request, output, **kwargs):
                self.documents = request.documents
                self.workspaces.append(Path(output).parent)
                Path(output).write_text(json.dumps(artifact), encoding="utf-8")
                return output
        with TemporaryDirectory() as directory:
            mapping = Path(directory) / "mapping.json"
            mapping.write_text(json.dumps({"accounts": [{"acc_nr": "1000", "feature_nr": "F"}],
                                           "approximate": []}), encoding="utf-8")
            work_root = Path(directory) / "work"
            converter = Converter()
            provider = Provider([])
            service = ImportService(converter, provider, catalog=MappingCatalog.load(mapping),
                                    work_root=work_root)
            request = ImportRequest(ImportMetadata("i", "f", 2018), ("first.pdf", "second.pdf"))
            result = service.run(request)
            self.assertEqual(converter.documents, request.documents)
            self.assertEqual(str(result.to_client_dict()["feature_level"][0]["value"]), "12.30")
            client = service.run_client(request)
            self.assertEqual(str(client["feature_level"][0]["value"]), "12.30")
            self.assertEqual(client["observation_level"], [])
            self.assertEqual(provider.calls, [])
            artifact["status"] = "failed"
            with self.assertRaisesRegex(ValueError, "conversion"):
                service.run(request)
            artifact["status"] = "succeeded"
            artifact["document"]["tables"] = []
            with self.assertRaisesRegex(ValueError, "no usable"):
                service.run(request)
            self.assertEqual(len(converter.workspaces), 4)
            self.assertTrue(all(path.parent == work_root.resolve() for path in converter.workspaces))
            self.assertTrue(all(not path.exists() for path in converter.workspaces))
            self.assertEqual(list(work_root.iterdir()), [])
