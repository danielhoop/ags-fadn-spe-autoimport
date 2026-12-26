"""Shared synchronous application boundary for CLI and HTTP callers."""
import json
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from spe_autoimport.batch import ImportBatchConverter
from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.contracts import validate_json
from spe_autoimport.conversion import ConversionTimedOut
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.llm import RequestScope
from spe_autoimport.mapping import MappingCatalog
from spe_autoimport.source_locations import build_locations


class ImportConversionFailed(ValueError):
    """No document could be converted successfully."""


class NoUsableObservations(ValueError):
    """Conversion succeeded but did not yield usable observations."""


class ImportService:
    def run_client(self, request, *, cancellation_event=None, timing_callback=None):
        return self.run(request, cancellation_event=cancellation_event,
                        timing_callback=timing_callback).to_client_dict()

    def __init__(self, converter, provider, *, catalog=None, max_attempts=3,
                 timeout_seconds=600, work_root=None):
        self.converter = converter
        self.provider = provider
        self.catalog = catalog or MappingCatalog.load_authoritative()
        self.max_attempts = max_attempts
        self.timeout_seconds = timeout_seconds
        self.work_root = None if work_root is None else Path(work_root).expanduser().resolve()
        if self.work_root is not None:
            self.work_root.mkdir(parents=True, exist_ok=True)

    def run(self, request, *, cancellation_event=None, timing_callback=None, reporting_year=None):
        scope = RequestScope(self.provider, cancellation_event=cancellation_event,
                             max_attempts=self.max_attempts,
                             timeout_seconds=self.timeout_seconds)
        with TemporaryDirectory(prefix="spe-import-", dir=self.work_root) as directory:
            remaining = scope.check()
            converter = self.converter
            if isinstance(converter, ImportBatchConverter):
                converter = ImportBatchConverter(converter.converter, replace(
                    converter.config, max_batch_duration_seconds=min(
                        converter.config.max_batch_duration_seconds, remaining)))
            artifact_path = self._timed(
                "docling_conversion", timing_callback,
                lambda: converter.convert(
                    request, Path(directory) / "conversion.json",
                    cancellation_event=cancellation_event))
            scope.check()
            artifact = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
            return self._extract(artifact, request.metadata, scope, timing_callback,
                                 reporting_year=reporting_year)

    @staticmethod
    def _timed(stage, callback, operation):
        started = time.perf_counter()
        status = "ok"
        try:
            return operation()
        except Exception:
            status = "failed"
            raise
        finally:
            if callback is not None:
                callback(stage, (time.perf_counter() - started) * 1000, status)

    def _extract(self, artifact, metadata, scope, timing_callback=None, *, reporting_year=None):
        if artifact.get("status") == "timed_out":
            raise ConversionTimedOut("Import conversion timed out")
        documents = artifact.get("documents")
        if documents and all(document.get("status") == "empty" for document in documents):
            raise NoUsableObservations("Import contains no usable observations")
        if artifact.get("status") not in {"succeeded", "needs_review", "partial"}:
            raise ImportConversionFailed("Import conversion did not complete successfully")
        reporting_year = metadata.financial_year if reporting_year is None else reporting_year
        tables = self._timed(
            "compact_table_reconstruction", timing_callback,
            lambda: reconstruct_compact_tables(artifact, reporting_year))
        response = self._timed(
            "extraction_and_header_classification", timing_callback,
            lambda: extract_tables(tables, import_id=metadata.import_id,
                                   farm_id=metadata.farm_id,
                                   reporting_year=reporting_year,
                                   catalog=self.catalog, provider=scope))
        scope.check()
        if not response.observations:
            raise NoUsableObservations("Import contains no usable observations")
        if artifact.get("needs_review"):
            response = replace(response, needs_review=True,
                               review_reasons=(*response.review_reasons,
                                               "Conversion or document metadata requires review."))
        def validate_and_aggregate():
            validate_json(response.to_dict(), "extraction-response")
            self.catalog.validate_extraction_response(response)
            result = aggregate_observations(response, import_id=metadata.import_id,
                                            catalog=self.catalog)
            validate_json(result.to_dict(), "final-result")
            self.catalog.validate_import_result(result)
            return result

        result = self._timed("validation_and_aggregation", timing_callback,
                             validate_and_aggregate)
        _, locations = build_locations(artifact, tables)
        result = replace(result, source_locations=locations)
        scope.check()
        return result
