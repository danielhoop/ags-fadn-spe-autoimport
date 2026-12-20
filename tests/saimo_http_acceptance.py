"""Live multipart acceptance check for the packaged SAIMo HTTP application.

This intentionally uses the production app factory, Docling converter and
OpenAI provider. It binds a loopback HTTP socket and requires local models plus
API_KEY_SPE. The report contains values and structural provenance only; it
does not persist source documents, extracted labels, prompts or API responses.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path

import httpx
import jsonschema
from pypdf import PdfReader, PdfWriter
from pypdfium2 import PdfDocument
from starlette.testclient import TestClient
import uvicorn

from spe_autoimport import service as service_module
from spe_autoimport.batch import ImportBatchConverter
from spe_autoimport.contracts import ColumnRole, MappingMethod
from spe_autoimport.http import HttpConfig, create_app
from spe_autoimport.llm import StructuredResponse
from spe_autoimport.mapping import MappingCatalog
from spe_autoimport.service import ImportService

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests" / "data" / "abschluesse" / "Pinus.pdf"
REPORT = ROOT / "artifacts" / "http-acceptance" / "pinus-ordered-scan-redacted.json"
EXPECTED = {
    "current": ("P410_1100_21000", "2558.95"),
    "previous": ("P410_1020_21000", "1996.25"),
}
EXPECTED_APPROXIMATE = ("P530_1120_13013", "25200.00")
EXPECTED_APPROXIMATE_ENTRY_REF = "/approximate/13"
FULL_PAGE7_SOURCE = {
    "document_id": "doc-2",
    "page_id": "doc-2:page:00007",
    "table_id": "doc-2:table:0007",
    "row_id": "doc-2:table:0007:row:0007",
    "label_cell_id": "doc-2:table:0007:cell:00028",
    "amount_cell_id": "doc-2:table:0007:cell:00031",
}
ISOLATED_PAGE7_SOURCE = {
    "document_id": "doc-1",
    "page_id": "doc-1:page:00001",
    "table_id": "doc-1:table:0001",
    "row_id": "doc-1:table:0001:row:0007",
    "label_cell_id": "doc-1:table:0001:cell:00028",
    "amount_cell_id": "doc-1:table:0001:cell:00031",
}


def _ensure_workspace_temp_root(root: Path = ROOT) -> Path:
    """Create the ignored task temp parent when running from a clean checkout."""
    temporary_root = root / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    return temporary_root


def _render_first_page(source: Path, target: Path) -> None:
    with PdfDocument(str(source)) as document:
        page = document[0]
        bitmap = page.render(scale=2.0)
        try:
            bitmap.to_pil().convert("RGB").save(target, format="PNG")
        finally:
            bitmap.close()
            page.close()


def _write_report(report: dict[str, object]) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    temporary = REPORT.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(REPORT)


def _source_coordinates(observation) -> list[dict[str, str | None]]:
    return [
        {
            "document_id": ref.document_id,
            "page_id": ref.page_id,
            "table_id": ref.table_id,
            "row_id": ref.row_id,
            "column_id": ref.column_id,
            "cell_id": ref.cell_id,
        }
        for ref in observation.source_refs
    ]


def verify_synthetic_ambiguous_http_case(work_root: Path) -> dict[str, object]:
    """Verify an ambiguous approximate row crosses HTTP into review without mapping."""
    from tests.test_extraction import _raw_table

    fixture_path = ROOT / "tests" / "fixtures" / "task008-approximate.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    case = next(item for item in fixture["cases"] if item["id"] == "ambiguous-assets")
    catalog = MappingCatalog.load_authoritative()

    class SyntheticConverter:
        def convert(self, source, target, **kwargs):
            table = _raw_table(("", "Berichtsjahr 2018"), (case["label"], case["amount"]))
            target.write_text(json.dumps({
                "conversion": {"status": "success"},
                "document": {"tables": [table]},
            }), encoding="utf-8")

    class AmbiguousProvider:
        def complete(self, request, **kwargs):
            if request.prompt_version != "approximate-matching/v2":
                raise AssertionError("synthetic ambiguous case did not use compact approximate matching")
            if case["label"] not in request.input_data["lines"]:
                raise AssertionError("synthetic source line was not in the compact request")
            return StructuredResponse({"matches": [{
                "row": 1,
                "feature": None,
                "candidates": case["candidates"],
                "kind": "unknown",
                "reason": "The investment type is ambiguous between mobile and immobile assets.",
            }]}, None)

    work_root.mkdir(parents=True, exist_ok=True)
    config = HttpConfig(work_root=work_root / "service-work")
    service = ImportService(
        ImportBatchConverter(SyntheticConverter(), config.batch_config()),
        AmbiguousProvider(), catalog=catalog, timeout_seconds=config.timeout_seconds,
        work_root=config.work_root,
    )
    captured = []
    original_run = service.run

    def capture_result(*args, **kwargs):
        result = original_run(*args, **kwargs)
        captured.append(result)
        return result

    service.run = capture_result
    app = create_app(config=config, service=service)
    pdf_buffer = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf_buffer)
    metadata = {
        "import_id": "task-012-ambiguous-synthetic",
        "farm_id": "synthetic-review-case",
        "financial_year": 2018,
        "document_order": ["ambiguous-synthetic.pdf"],
    }
    upload = [
        ("metadata", (None, json.dumps(metadata), "application/json")),
        ("documents", ("ambiguous-synthetic.pdf", pdf_buffer.getvalue(), "application/pdf")),
    ]
    with TestClient(app) as client:
        response = client.post("/v1/imports", files=upload)
    if response.status_code != 200:
        raise AssertionError(f"synthetic ambiguous HTTP case returned {response.status_code}")
    client_result = response.json()
    schema_path = ROOT / "src" / "spe_autoimport" / "schemas" / "client-result.schema.json"
    jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(client_result)
    if len(captured) != 1:
        raise AssertionError("synthetic ambiguous HTTP case did not produce exactly one service result")
    result = captured[0]
    candidate_refs = tuple(
        entry.entry_ref for entry in catalog.approximate
        if entry.active and entry.feature_nr in case["candidates"] and entry.mapping_type == "current"
    )
    ambiguous = [observation for observation in result.observations
                 if observation.account_nr is None
                 and observation.raw_label == case["label"]
                 and observation.normalized_amount is not None
                 and str(observation.normalized_amount) == case["amount"]
                 and observation.mapping_method is MappingMethod.APPROXIMATE
                 and observation.proposed_entry_ref is None
                 and not observation.mapping_entry_refs
                 and set(observation.candidate_entry_refs) == set(candidate_refs)
                 and len(candidate_refs) == 2
                 and observation.needs_review]
    if len(ambiguous) != 1:
        raise AssertionError("ambiguous approximate row was selected, fabricated, or not marked for review")
    if result.features or client_result["feature_level"]:
        raise AssertionError("ambiguous approximate candidates produced an authoritative feature entry")
    if not client_result.get("needs_review"):
        raise AssertionError("public result did not retain the ambiguous case review flag")
    if not any(item.get("needs_review") is True and item.get("value") is not None
               and Decimal(str(item["value"])) == Decimal(case["amount"])
               for item in client_result["observation_level"]):
        raise AssertionError("ambiguous value was not returned in public observation_level for review")
    return {
        "input_kind": "explicitly synthetic compact-table HTTP contract case",
        "case_id": case["id"],
        "http_status": response.status_code,
        "amount": case["amount"],
        "feature": None,
        "candidate_features": case["candidates"],
        "candidate_mapping_refs": list(candidate_refs),
        "proposed_entry_ref": ambiguous[0].proposed_entry_ref,
        "mapping_entry_refs": list(ambiguous[0].mapping_entry_refs),
        "mapping_method": ambiguous[0].mapping_method.value,
        "needs_review": ambiguous[0].needs_review,
        "returned_in_observation_level": True,
        "fabricated_feature_entry": False,
    }


def _verify_reviewed_approximate_result(result, client_result, *, expected_source):
    def internal_source_matches(observation, cell_id):
        return any(
            ref.document_id == expected_source["document_id"]
            and ref.page_id == expected_source["page_id"]
            and ref.table_id == expected_source["table_id"]
            and ref.row_id == expected_source["row_id"]
            and ref.cell_id == cell_id
            for ref in observation.source_refs
        )

    candidates = [observation for observation in result.observations
                  if observation.account_nr is None
                  and observation.raw_label.strip() == "Lohneinkommen"
                  and observation.column_role is ColumnRole.CURRENT
                  and observation.year == 2019
                  and observation.normalized_amount == Decimal(EXPECTED_APPROXIMATE[1])
                  and internal_source_matches(observation, expected_source["label_cell_id"])
                  and internal_source_matches(observation, expected_source["amount_cell_id"])]
    if not candidates:
        raise AssertionError("HTTP import omitted the expected unnumbered source amount")
    approximate = [observation for observation in candidates
                   if observation.mapping_method is MappingMethod.APPROXIMATE]
    if not approximate:
        raise AssertionError("HTTP import did not map the expected source through approximate matching")
    observation = approximate[0]
    feature = next((item.feature_nr for item in result.features
                    if observation.observation_id in item.observation_ids), None)
    if feature != EXPECTED_APPROXIMATE[0]:
        raise AssertionError(f"approximate row mapped to unexpected feature {feature!r}")
    if (observation.proposed_entry_ref != EXPECTED_APPROXIMATE_ENTRY_REF
            or observation.mapping_entry_refs != (EXPECTED_APPROXIMATE_ENTRY_REF,)):
        raise AssertionError("approximate feature entry lacks the expected authoritative mapping reference")
    if not observation.needs_review:
        raise AssertionError("approximate source observation is missing its required needs_review flag")
    public_matches = [entry for entry in client_result["feature_level"]
                      if entry["feature"] == EXPECTED_APPROXIMATE[0]
                      and entry["value"] is not None
                      and Decimal(str(entry["value"])) == Decimal(EXPECTED_APPROXIMATE[1])
                      and any(source.get("row", "").strip() == "Lohneinkommen"
                              and source.get("amount") == EXPECTED_APPROXIMATE[1]
                              and any(ref.get("document_id") == expected_source["document_id"]
                                      and ref.get("page_id") == expected_source["page_id"]
                                      and ref.get("table_id") == expected_source["table_id"]
                                      and ref.get("row_id") == expected_source["row_id"]
                                      and ref.get("cell_id") == expected_source["amount_cell_id"]
                                      for ref in source.get("source_refs", []))
                              for source in entry["source"])]
    if not public_matches:
        raise AssertionError(
            "final HTTP feature JSON omitted the approximate value or source provenance"
        )
    public_reviewed = [entry for entry in public_matches if entry.get("needs_review") is True]
    if not public_reviewed:
        raise AssertionError("public approximate feature entry is missing its required needs_review flag")
    return observation, feature, public_reviewed[0]


def run_acceptance() -> dict[str, object]:
    if not os.environ.get("API_KEY_SPE"):
        raise RuntimeError("API_KEY_SPE is required for the real OpenAI HTTP acceptance check")
    if not SOURCE.is_file():
        raise FileNotFoundError(SOURCE)

    with SOURCE.open("rb") as source_file:
        source_hash = hashlib.file_digest(source_file, "sha256").hexdigest()

    report: dict[str, object] = {
        "source_pdf": SOURCE.name,
        "source_sha256": source_hash,
        "upload_order": ["pinus-page-1.png", SOURCE.name],
        "multipart_arrival_order": [SOURCE.name, "pinus-page-1.png"],
        "image": "first page of the same Pinus PDF rendered to PNG at 2x",
        "expected_account_1000": {
            "current": {"feature": EXPECTED["current"][0], "amount": EXPECTED["current"][1]},
            "previous": {"feature": EXPECTED["previous"][0], "amount": EXPECTED["previous"][1]},
        },
    }

    with tempfile.TemporaryDirectory(prefix="saimo-http-acceptance-", dir=_ensure_workspace_temp_root()) as temporary:
        work = Path(temporary)
        image_path = work / "pinus-page-1.png"
        _render_first_page(SOURCE, image_path)
        image_bytes = image_path.read_bytes()
        pdf_bytes = SOURCE.read_bytes()

        app = create_app(config=HttpConfig(timeout_seconds=600, work_root=work / "work"))
        service = app.state.import_http.service
        if service is None:
            raise RuntimeError("Packaged service is not ready: " + "; ".join(app.state.import_http.readiness_diagnostics))
        captured = []
        captured_extractions = []
        original_run = service.run
        original_extract_tables = service_module.extract_tables

        def capture_result(*args, **kwargs):
            result = original_run(*args, **kwargs)
            captured.append(result)
            return result

        def capture_extraction(*args, **kwargs):
            result = original_extract_tables(*args, **kwargs)
            captured_extractions.append(result)
            return result

        service.run = capture_result
        service_module.extract_tables = capture_extraction
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server = None
        thread = None
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            sock.setblocking(False)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                   lifespan="on", log_level="warning", access_log=False))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 30
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Packaged HTTP server did not become ready on loopback")

            metadata = {
                "import_id": "task-012-pinus-ordered-scan",
                "farm_id": "reviewed-pinus-example",
                "financial_year": 2019,
                "document_order": ["pinus-page-1.png", SOURCE.name],
            }
            files = [
                ("metadata", (None, json.dumps(metadata), "application/json")),
                # Deliberately send in a different order from document_order.
                ("documents", (SOURCE.name, pdf_bytes, "application/pdf")),
                ("documents", ("pinus-page-1.png", image_bytes, "image/png")),
            ]
            with httpx.Client(timeout=660, trust_env=False) as client:
                ready = client.get(f"http://127.0.0.1:{port}/readyz")
                if ready.status_code != 200:
                    raise RuntimeError(f"Packaged service readiness failed with HTTP {ready.status_code}")
                response = client.post(f"http://127.0.0.1:{port}/v1/imports", files=files)

            report.update({"http_status": response.status_code,
                           "request_id": response.headers.get("X-Request-ID"),
                           "response_schema_valid": False})
            if response.status_code != 200:
                body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
                report["error_code"] = body.get("code")
                _write_report(report)
                raise RuntimeError(f"Packaged import returned HTTP {response.status_code} ({body.get('code', 'no error code')})")
            if not report["request_id"]:
                raise AssertionError("successful upload omitted X-Request-ID")

            client_result = response.json()
            schema_path = ROOT / "src" / "spe_autoimport" / "schemas" / "client-result.schema.json"
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            jsonschema.Draft202012Validator(schema).validate(client_result)
            report["response_schema_valid"] = True
            if len(captured) != 1:
                raise AssertionError(f"expected one captured pipeline result, got {len(captured)}")
            if len(captured_extractions) != 1:
                raise AssertionError(f"expected one captured extraction result, got {len(captured_extractions)}")
            result = captured[0]
            extraction = captured_extractions[0]

            account_checks: dict[str, object] = {}
            selected_account = [obs for obs in result.observations if obs.account_nr == "1000"]
            for role_name, (feature, amount) in EXPECTED.items():
                role = ColumnRole(role_name)
                matches = [obs for obs in selected_account
                           if obs.column_role is role and str(obs.normalized_amount) == amount
                           and any(ref.document_id == "doc-2" for ref in obs.source_refs)]
                if not matches:
                    raise AssertionError(f"account 1000 {role_name} benchmark {amount} was not found in ordered PDF doc-2")
                account_checks[role_name] = {
                    "feature": feature,
                    "amount": amount,
                    "mapping_method": matches[0].mapping_method.value,
                    "needs_review": matches[0].needs_review,
                    "source_refs": _source_coordinates(matches[0]),
                }
                final_matches = [entry for entry in client_result["feature_level"]
                                 if entry["feature"] == feature
                                 and entry["value"] is not None
                                 and Decimal(str(entry["value"])) == Decimal(amount)
                                 and any(ref.get("document_id") == "doc-2"
                                         for source in entry["source"]
                                         for ref in source.get("source_refs", []))]
                if not final_matches:
                    raise AssertionError(f"final HTTP feature JSON omitted {feature}={amount} from the ordered PDF")
                account_checks[role_name]["final_feature_json_value"] = amount

            scanned_observations = [obs for obs in result.observations
                                    if any(ref.document_id == "doc-1" for ref in obs.source_refs)]
            if not scanned_observations:
                raise AssertionError("scanned PNG produced no source-backed extraction observations in doc-1")

            report.update({
                "needs_review": bool(client_result.get("needs_review")),
                "result_status": result.status,
                "account_1000_benchmark": account_checks,
                "scanned_document": {
                    "document_id": "doc-1",
                    "source_backed_observations": len(scanned_observations),
                    "provenance_present": all(bool(obs.source_refs) for obs in scanned_observations),
                },
            })
            _write_report(report)
            try:
                approximate_observation, approximate_feature, approximate_client_match = (
                    _verify_reviewed_approximate_result(
                        result, client_result, expected_source=FULL_PAGE7_SOURCE
                    )
                )
            except AssertionError as exc:
                report["approximate_check"] = {
                    "passed": False,
                    "expected_feature": EXPECTED_APPROXIMATE[0],
                    "expected_amount": EXPECTED_APPROXIMATE[1],
                    "reason": str(exc),
                }
                _write_report(report)
                raise

            unresolved_headers = [column for column in extraction.column_classifications
                                  if column.role is ColumnRole.UNKNOWN and column.needs_review]
            fallback_headers = [column for column in unresolved_headers if column.method.value == "llm"]
            if not fallback_headers:
                raise AssertionError("LLM header fallback did not retain an unresolved header as unknown and marked for review")
            if not client_result.get("needs_review"):
                raise AssertionError("ambiguous extraction did not remain marked needs_review")

            report.update({
                "approximate_check": {"passed": True},
                "needs_review": bool(client_result.get("needs_review")),
                "result_status": result.status,
                "account_1000_benchmark": account_checks,
                "scanned_document": {
                    "document_id": "doc-1",
                    "source_backed_observations": len(scanned_observations),
                    "provenance_present": all(bool(obs.source_refs) for obs in scanned_observations),
                },
                "approximate_example": {
                    "feature": approximate_feature,
                    "amount": str(approximate_observation.normalized_amount),
                    "mapping_method": approximate_observation.mapping_method.value,
                    "needs_review": approximate_observation.needs_review,
                    "public_needs_review": approximate_client_match.get("needs_review") is True,
                    "source_refs": _source_coordinates(approximate_observation),
                },
                "unresolved_header": {
                    "count": len(fallback_headers),
                    "evidence": [{
                        "column_id": column.column_id,
                        "header_sha256": hashlib.sha256(column.raw_header.encode("utf-8")).hexdigest(),
                        "role": column.role.value,
                        "method": column.method.value,
                        "needs_review": column.needs_review,
                        "source_ids": list(column.evidence_source_ids),
                    } for column in fallback_headers],
                },
                "diagnostic_codes": dict(sorted(Counter(diagnostic.code for diagnostic in result.diagnostics).items())),
                "feature_level_entries": len(client_result.get("feature_level", [])),
                "observation_level_entries": len(client_result.get("observation_level", [])),
                "limitations": [
                    "The Pinus selected account benchmark checks only account 1000, not whole-import accuracy.",
                    "The scanned page duplicates source content already present in the PDF and is expected to retain review risks.",
                    "This verifies the Python HTTP service contract, not a live SAIMo client, because SAIMo application source is not in this repository.",
                ],
            })
            report["synthetic_ambiguous_case"] = verify_synthetic_ambiguous_http_case(work / "ambiguous-case")
            _write_report(report)
            return report
        finally:
            service_module.extract_tables = original_extract_tables
            if server is not None:
                server.should_exit = True
            if thread is not None:
                thread.join(timeout=30)
            sock.close()


def _save_focused_page7_attempt(attempt: dict[str, object]) -> None:
    report: dict[str, object] = {}
    if REPORT.is_file():
        report = json.loads(REPORT.read_text(encoding="utf-8"))
    report["focused_page7_live_attempt"] = attempt
    _write_report(report)


def run_focused_page7_acceptance() -> dict[str, object]:
    """Send original Pinus page 7 alone through the packaged real HTTP path."""
    if not os.environ.get("API_KEY_SPE"):
        raise RuntimeError("API_KEY_SPE is required for the real OpenAI HTTP acceptance check")
    if not SOURCE.is_file():
        raise FileNotFoundError(SOURCE)

    source_bytes = SOURCE.read_bytes()
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    attempt: dict[str, object] = {
        "passed": False,
        "source_pdf": SOURCE.name,
        "source_sha256": source_hash,
        "source_page_number": 7,
        "uploaded_filename": "Pinus-original-page-7.pdf",
        "uploaded_page_count": 1,
        "uploaded_document_id": "doc-1",
        "expected_feature": EXPECTED_APPROXIMATE[0],
        "expected_amount": EXPECTED_APPROXIMATE[1],
        "expected_mapping_entry_ref": EXPECTED_APPROXIMATE_ENTRY_REF,
    }
    stage = "isolate_source_page"
    app = None
    service = None
    original_extract_tables = None
    sock = None
    server = None
    thread = None
    try:
        reader = PdfReader(io.BytesIO(source_bytes))
        if len(reader.pages) < 7:
            raise AssertionError("Pinus source does not contain original page 7")
        writer = PdfWriter()
        writer.add_page(reader.pages[6])
        page_buffer = io.BytesIO()
        writer.write(page_buffer)
        page_bytes = page_buffer.getvalue()
        attempt.update({
            "uploaded_pdf_sha256": hashlib.sha256(page_bytes).hexdigest(),
            "uploaded_page_provenance": {
                "source_pdf": SOURCE.name,
                "original_page_number": 7,
                "uploaded_page_number": 1,
                "pipeline_page_id": ISOLATED_PAGE7_SOURCE["page_id"],
                "pipeline_table_id": ISOLATED_PAGE7_SOURCE["table_id"],
                "pipeline_row_id": ISOLATED_PAGE7_SOURCE["row_id"],
                "label_cell_id": ISOLATED_PAGE7_SOURCE["label_cell_id"],
                "current_amount_cell_id": ISOLATED_PAGE7_SOURCE["amount_cell_id"],
            },
        })

        with tempfile.TemporaryDirectory(
            prefix="saimo-http-page7-acceptance-", dir=_ensure_workspace_temp_root()
        ) as temporary:
            work = Path(temporary)
            app = create_app(config=HttpConfig(timeout_seconds=600, work_root=work / "work"))
            service = app.state.import_http.service
            if service is None:
                raise RuntimeError(
                    "Packaged service is not ready: "
                    + "; ".join(app.state.import_http.readiness_diagnostics)
                )
            captured = []
            captured_extractions = []
            original_run = service.run
            original_extract_tables = service_module.extract_tables

            def capture_result(*args, **kwargs):
                result = original_run(*args, **kwargs)
                captured.append(result)
                return result

            def capture_extraction(*args, **kwargs):
                result = original_extract_tables(*args, **kwargs)
                captured_extractions.append(result)
                return result

            service.run = capture_result
            service_module.extract_tables = capture_extraction
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            sock.setblocking(False)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=port, lifespan="on", log_level="warning",
                access_log=False,
            ))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 30
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Packaged HTTP server did not become ready on loopback")

            stage = "http_readiness"
            with httpx.Client(timeout=660, trust_env=False) as client:
                ready = client.get(f"http://127.0.0.1:{port}/readyz")
                if ready.status_code != 200:
                    attempt["readiness_http_status"] = ready.status_code
                    raise RuntimeError(f"Packaged service readiness returned HTTP {ready.status_code}")
                stage = "http_import"
                metadata = {
                    "import_id": "task-012-pinus-original-page-7",
                    "farm_id": "reviewed-pinus-example",
                    "financial_year": 2019,
                    "document_order": [attempt["uploaded_filename"]],
                }
                response = client.post(
                    f"http://127.0.0.1:{port}/v1/imports",
                    files=[
                        ("metadata", (None, json.dumps(metadata), "application/json")),
                        ("documents", (
                            attempt["uploaded_filename"], page_bytes, "application/pdf"
                        )),
                    ],
                )

            attempt.update({
                "http_status": response.status_code,
                "request_id": response.headers.get("X-Request-ID"),
                "response_schema_valid": False,
            })
            if response.status_code != 200:
                body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
                attempt["error_code"] = body.get("code")
                raise RuntimeError(f"Packaged import returned HTTP {response.status_code} ({body.get('code', 'no error code')})")
            if not attempt["request_id"]:
                raise AssertionError("successful upload omitted X-Request-ID")

            stage = "response_schema"
            client_result = response.json()
            schema_path = ROOT / "src" / "spe_autoimport" / "schemas" / "client-result.schema.json"
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            jsonschema.Draft202012Validator(schema).validate(client_result)
            attempt["response_schema_valid"] = True
            stage = "pipeline_capture"
            if len(captured) != 1:
                raise AssertionError(f"expected one captured pipeline result, got {len(captured)}")
            if len(captured_extractions) != 1:
                raise AssertionError(f"expected one captured extraction result, got {len(captured_extractions)}")
            result, extraction = captured[0], captured_extractions[0]

            stage = "header_classification"
            classifications = extraction.column_classifications
            current = [item for item in classifications
                       if item.role is ColumnRole.CURRENT and item.year == 2019]
            previous = [item for item in classifications
                        if item.role is ColumnRole.PREVIOUS and item.year == 2018]
            other = [item for item in classifications if item.role is ColumnRole.OTHER]
            unresolved = [item for item in classifications
                          if item.raw_header.strip().casefold() == "konti"
                          and item.role is ColumnRole.UNKNOWN and item.needs_review
                          and item.method.value == "llm"]
            if not current or any(item.method.value != "deterministic" for item in current):
                raise AssertionError("Berichtsjahr was not deterministically classified as current 2019")
            if not previous or any(item.method.value != "deterministic" for item in previous):
                raise AssertionError("Vorjahr was not deterministically classified as previous 2018")
            if not other or any(item.method.value != "deterministic" for item in other):
                raise AssertionError("Differenz/other column was not deterministically kept as other")
            if len(unresolved) != 1:
                raise AssertionError("unresolved Konti header did not remain unknown and review-marked after LLM fallback")

            stage = "approximate_mapping_and_final_aggregation"
            observation, feature, public_entry = _verify_reviewed_approximate_result(
                result, client_result, expected_source=ISOLATED_PAGE7_SOURCE
            )
            attempt.update({
                "passed": True,
                "stage": "complete",
                "result_status": result.status,
                "needs_review": result.needs_review,
                "approximate_example": {
                    "feature": feature,
                    "amount": str(observation.normalized_amount),
                    "mapping_method": observation.mapping_method.value,
                    "mapping_entry_refs": list(observation.mapping_entry_refs),
                    "proposed_entry_ref": observation.proposed_entry_ref,
                    "internal_needs_review": observation.needs_review,
                    "public_needs_review": public_entry.get("needs_review") is True,
                    "source_refs": _source_coordinates(observation),
                },
                "header_evidence": {
                    "current_2019_deterministic_count": len(current),
                    "previous_2018_deterministic_count": len(previous),
                    "other_deterministic_count": len(other),
                    "konti_unknown_llm_review_count": len(unresolved),
                },
            })
            _save_focused_page7_attempt(attempt)
            return attempt
    except Exception as exc:
        attempt.update({"passed": False, "failure_stage": stage, "failure": str(exc)})
        _save_focused_page7_attempt(attempt)
        raise RuntimeError(f"Focused Pinus page-7 acceptance failed at {stage}: {exc}") from exc
    finally:
        if original_extract_tables is not None:
            service_module.extract_tables = original_extract_tables
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=30)
        if sock is not None:
            sock.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--focused-page7", action="store_true",
        help="send the original Pinus page 7 alone through the real HTTP service",
    )
    args = parser.parse_args()
    report = run_focused_page7_acceptance() if args.focused_page7 else run_acceptance()
    print(json.dumps({key: value for key, value in report.items()
                      if key not in {"account_1000_benchmark", "approximate_example"}}, indent=2))
    print(f"Redacted report: {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
