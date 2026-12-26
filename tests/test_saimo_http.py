"""Windows SAIMo HTTP contract and lifecycle checks without live provider calls."""

import asyncio
import io
import json
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import jsonschema
import pytest
from PIL import Image
from pypdf import PdfWriter
from starlette.testclient import TestClient

from spe_autoimport.batch import ImportBatchConverter
from spe_autoimport.conversion import ConversionAdapter, ConversionConfig
from spe_autoimport.http import HttpConfig, create_app
from spe_autoimport.mapping import MappingCatalog
from spe_autoimport.openai_adapter import OpenAIProvider
from spe_autoimport.service import ImportService
from tests.test_extraction import _raw_table


def pdf():
    result = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(result)
    return result.getvalue()


def image(format):
    result = io.BytesIO()
    Image.new("RGB", (10, 10), "white").save(result, format=format)
    return result.getvalue()


def parts(*documents, order=None, import_id="i"):
    metadata = {"import_id": import_id, "farm_id": import_id, "financial_year": 2018,
                "document_order": order if order is not None else [d[0] for d in documents]}
    return [("metadata", (None, json.dumps(metadata), "application/json")),
            *(("documents", d) for d in documents)]


class TableConverter:
    def convert(self, path, target, **kwargs):
        if path.suffix == ".jpg":
            raise ValueError("SECRET DOCUMENT DATA")
        table = _raw_table(("", "Berichtsjahr 2018"),
                           ("1000 Cash" if path.suffix == ".pdf" else "1001 Savings",
                            "12.30" if path.suffix == ".pdf" else "4.56"))
        target.write_text(json.dumps({
            "conversion": {"status": "success"},
            "document": {"tables": [table]},
        }), encoding="utf-8")


def app_for(tmp_path, converter=None, provider=None, **limits):
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps({"accounts": [
        {"acc_nr": "1000", "feature_nr": "F"}, {"acc_nr": "1001", "feature_nr": "G"},
    ], "approximate": [{"text": "Investment", "feature_nr": "F"}]}), encoding="utf-8")
    config = HttpConfig(work_root=tmp_path / "work", **limits)
    service = ImportService(ImportBatchConverter(
        converter or TableConverter(), config.batch_config()), provider,
        catalog=MappingCatalog.load(mapping), timeout_seconds=config.timeout_seconds,
        work_root=config.work_root)
    return create_app(config=config, service=service)


def assert_contract(response):
    spec = json.loads(Path("doc/saimo-openapi.json").read_text(encoding="utf-8"))
    response_schema = spec["paths"]["/v1/imports"]["post"]["responses"][str(response.status_code)]
    jsonschema.Draft202012Validator({
        **spec, **response_schema["content"]["application/json"]["schema"],
    }).validate(response.json())


def test_readiness_diagnostics_show_setup_commands_for_both_platforms(monkeypatch):
    import importlib.metadata

    version = importlib.metadata.version

    def missing_docling(distribution):
        if distribution == "docling":
            raise importlib.metadata.PackageNotFoundError(distribution)
        return version(distribution)

    monkeypatch.setattr("spe_autoimport.http.importlib.metadata.version", missing_docling)
    monkeypatch.delenv("API_KEY_SPE", raising=False)
    app = create_app()
    diagnostics = app.state.import_http.readiness_diagnostics
    assert any("scripts/setup-linux.sh" in item for item in diagnostics)
    assert any("scripts/setup-windows.cmd" in item for item in diagnostics)


def test_ordered_pdf_and_image_success_and_review(tmp_path, caplog):
    caplog.set_level("INFO")
    with TestClient(app_for(tmp_path)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200
        docs = [("../first.pdf", pdf(), "application/pdf"), ("second.png", image("PNG"), "image/png")]
        response = client.post("/v1/imports", files=parts(*docs, order=["second.png", "../first.pdf"]))
        assert response.status_code == 200, response.text
        request_id = response.headers["X-Request-ID"]
        assert len(request_id) == 36
        assert f"request_id={request_id}" in caplog.text
        for stage in ("upload", "media_validation", "docling_conversion", "compact_table_reconstruction",
                      "extraction_and_header_classification", "validation_and_aggregation"):
            assert f"stage={stage}" in caplog.text
        assert_contract(response)
        assert "12.30" in response.text
        feature, savings = response.json()["feature_level"]
        assert response.json()["documents"] == [
            {"id": 1, "name": "second.png"}, {"id": 2, "name": "../first.pdf"}]
        assert feature["source"][0]["source_refs"]["amount"][0]["doc"] == 2
        assert savings["source"][0]["source_refs"]["amount"][0]["doc"] == 1
        jpeg = ("broken.jpg", image("JPEG"), "image/jpeg")
        partial = client.post("/v1/imports", files=parts(docs[0], jpeg))
        assert partial.status_code == 200, partial.text
        assert_contract(partial)
        assert partial.json()["needs_review"] is True
        assert "SECRET" not in partial.text
        failed = client.post("/v1/imports", files=parts(jpeg))
        assert failed.status_code == 500
        assert failed.headers["X-Request-ID"]
        assert_contract(failed)
        assert "SECRET" not in failed.text
    assert not list((tmp_path / "work").iterdir())


def test_input_errors(tmp_path):
    doc = ("first.pdf", pdf(), "application/pdf")
    upload = parts(doc)
    with TestClient(app_for(tmp_path, max_documents=1, max_document_bytes=1024,
                            max_body_bytes=4096)) as client:
        for status, files in [
            (400, upload[1:]), (400, upload + upload[:1]), (400, parts(doc, order=["other.pdf"])),
            (415, parts(("x.pdf", image("PNG"), "application/pdf"))),
            (415, parts(("x.jpg", b"\xff\xd8truncated", "image/jpeg"))),
            (415, parts(("x.txt", b"unsupported", "text/plain"))),
            (413, parts(doc, ("other.pdf", doc[1], doc[2]))),
            (413, parts(("x.pdf", b"x" * 1100, "application/pdf"))),
        ]:
            reply = client.post("/v1/imports", files=files)
            assert reply.status_code == status, reply.text
            assert_contract(reply)
        reply = client.post("/v1/imports", content=b"x" * 5000,
                            headers={"Content-Type": "multipart/form-data; boundary=abc"})
        assert reply.status_code == 413
        reply = client.post("/v1/imports", content=b"--abc\r\n",
                            headers={"Content-Type": "multipart/form-data; boundary=abc"})
        assert reply.status_code == 400
        body = httpx.Request("POST", "http://test/v1/imports", files=upload)
        chunks = body.read()
        reply = client.post("/v1/imports", content=iter([chunks, b"x" * 4096]),
                            headers={"Content-Type": body.headers["content-type"]})
        assert reply.status_code == 413
    assert not list((tmp_path / "work").iterdir())


def test_no_observations_and_unconfigured_readiness(tmp_path, monkeypatch):
    class EmptyConverter:
        def convert(self, path, target, **kwargs):
            target.write_text(json.dumps({"conversion": {"status": "success"},
                                          "document": {"tables": []}}), encoding="utf-8")

    with TestClient(app_for(tmp_path, EmptyConverter())) as client:
        result = client.post("/v1/imports", files=parts(("first.pdf", pdf(), "application/pdf")))
        assert result.status_code == 422
        assert_contract(result)
    assert not list((tmp_path / "work").iterdir())

    monkeypatch.delenv("API_KEY_SPE", raising=False)
    with TestClient(create_app()) as client:
        assert client.get("/healthz").status_code == 200
        readiness = client.get("/readyz")
        assert readiness.status_code == 503
        assert any("API_KEY_SPE" in item for item in readiness.json()["diagnostics"])
        response = client.post("/v1/imports")
        assert response.status_code == 503
        assert response.json()["code"] == "not_ready"
        assert response.headers["X-Request-ID"]
        assert_contract(response)


@pytest.mark.parametrize(
    ("setting", "value", "expected"),
    [
        ("SPE_DOCLING_ARTIFACTS_PATH", "missing-model-cache", "Docling model assets"),
        ("SPE_MAPPING_PATH", "missing-mapping.json", "Account mapping is unavailable"),
    ],
)
def test_readiness_diagnoses_missing_local_configuration(tmp_path, monkeypatch, setting, value, expected):
    monkeypatch.setenv("API_KEY_SPE", "readiness-check-placeholder")
    configured_path = tmp_path / value
    monkeypatch.setenv(setting, str(configured_path))

    with TestClient(create_app()) as client:
        response = client.get("/readyz")
        assert response.status_code == 503
        assert any(expected in item for item in response.json()["diagnostics"])


def test_timeout_retains_slot_and_upload_during_cleanup(tmp_path):
    started = threading.Event()
    cancelled = threading.Event()
    release = threading.Event()

    class Converter:
        def convert(self, path, target, *, cancellation_event, **kwargs):
            started.set()
            assert cancellation_event.wait(5)
            cancelled.set()
            assert release.wait(5)
            assert path.read_bytes().startswith(b"%PDF")

    with TestClient(app_for(tmp_path, Converter(), timeout_seconds=0.5)) as client:
        files = parts(("first.pdf", pdf(), "application/pdf"))
        with ThreadPoolExecutor() as pool:
            response = pool.submit(client.post, "/v1/imports", files=files)
            try:
                assert started.wait(3)
                assert cancelled.wait(3)
                saturated = client.post("/v1/imports", files=files)
                assert saturated.status_code == 503
                assert saturated.headers["Retry-After"] == "1"
                assert not response.done()
            finally:
                release.set()
            reply = response.result(timeout=5)
            assert reply.status_code == 504
            assert_contract(reply)
    assert not list((tmp_path / "work").iterdir())


def test_concurrent_requests_keep_documents_and_results_isolated(tmp_path):
    barrier = threading.Barrier(2)
    paths = []

    class Converter:
        def convert(self, path, target, **kwargs):
            paths.append(path)
            barrier.wait(timeout=5)
            with Image.open(path) as uploaded:
                red, _, _ = uploaded.getpixel((0, 0))
            table = _raw_table(("", "Berichtsjahr 2018"), ("1000 Cash", str(red)))
            target.write_text(json.dumps({"conversion": {"status": "success"},
                                          "document": {"tables": [table]}}), encoding="utf-8")

    def upload(red):
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), (red, 0, 0)).save(buffer, format="PNG")
        return parts(("same.png", buffer.getvalue(), "image/png"), import_id=f"import-{red}")

    with TestClient(app_for(tmp_path, Converter(), max_concurrent=2)) as client:
        with ThreadPoolExecutor() as pool:
            replies = list(pool.map(lambda red: client.post("/v1/imports", files=upload(red)), [17, 41]))
    assert [reply.status_code for reply in replies] == [200, 200]
    assert [reply.json()["feature_level"][0]["value"] for reply in replies] == [17, 41]
    assert len({path.parent for path in paths}) == 2
    assert not list((tmp_path / "work").iterdir())


@pytest.mark.parametrize("shutdown", [False, True])
def test_disconnect_and_shutdown_stop_managed_conversion(tmp_path, shutdown):
    adapter = ConversionAdapter(ConversionConfig(work_root=tmp_path / "work"),
                                worker_target=slow_worker)
    app = app_for(tmp_path, adapter)
    encoded = httpx.Request("POST", "http://test/v1/imports",
                            files=parts(("first.pdf", pdf(), "application/pdf")))
    data = encoded.read()

    async def scenario():
        events = asyncio.Queue()
        await events.put({"type": "http.request", "body": data, "more_body": False})
        messages = []

        async def send(message):
            messages.append(message)

        scope = {"type": "http", "path": "/v1/imports", "method": "POST",
                 "headers": [(name.lower(), value) for name, value in encoded.headers.raw],
                 "query_string": b""}
        task = asyncio.create_task(app(scope, events.get, send))
        for _ in range(300):
            if list((tmp_path / "work").glob("spe-autoimport-docling-*/started")):
                break
            if task.done():
                task.result()
                pytest.fail(f"Request ended before conversion: {messages}")
            await asyncio.sleep(.01)
        else:
            pytest.fail("Conversion workspace did not appear")
        if shutdown:
            app.state.import_http.begin_shutdown()
        else:
            await events.put({"type": "http.disconnect"})
        await asyncio.wait_for(task, 5)
        assert messages[0]["status"] == (503 if shutdown else 499)
        assert not app.state.import_http.active

    asyncio.run(scenario())
    assert not any(child.name == "spe-autoimport-docling-worker"
                   for child in multiprocessing.active_children())
    assert not list((tmp_path / "work").iterdir())


def slow_worker(*args):
    import time
    Path("started").touch()
    time.sleep(60)


def test_provider_failure_and_timeout_cancel_transport(tmp_path):
    started = threading.Event()
    stopped = threading.Event()

    class Converter:
        def convert(self, path, target, **kwargs):
            table = _raw_table(("", "Berichtsjahr 2018"), ("Equipment purchased", "12.30"))
            target.write_text(json.dumps({"conversion": {"status": "success"},
                                          "document": {"tables": [table]}}), encoding="utf-8")

    class Responses:
        async def create(self, **payload):
            if fail:
                raise RuntimeError("SECRET API RESPONSE")
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    class Client:
        responses = Responses()

    for fail, status in [(True, 502), (False, 504)]:
        provider = OpenAIProvider(client=Client())
        with TestClient(app_for(tmp_path, Converter(), provider, timeout_seconds=1.5)) as client:
            reply = client.post("/v1/imports", files=parts(("first.pdf", pdf(), "application/pdf")))
            assert reply.status_code == status, reply.text
            assert "SECRET" not in reply.text
            assert_contract(reply)
        assert not list((tmp_path / "work").iterdir())
    assert started.is_set() and stopped.is_set()


@pytest.mark.skipif(os.getenv("SPE_RUN_HTTP_IMAGE_OCR") != "1", reason="requires local Docling models")
@pytest.mark.parametrize("format,suffix", [("PNG", ".png"), ("JPEG", ".jpg")])
def test_native_docling_image_ocr(tmp_path, format, suffix):
    from pypdfium2 import PdfDocument

    source = tmp_path / ("scan" + suffix)
    with PdfDocument("tests/fixtures/scanned-agro-office-page-2.pdf") as pdf_doc:
        page = pdf_doc[0]
        bitmap = page.render(scale=2)
        bitmap.to_pil().convert("RGB").save(source, format=format)
        bitmap.close()
        page.close()
    target = tmp_path / "converted.json"
    work_root = tmp_path / "work"
    adapter = ConversionAdapter(ConversionConfig(
        artifacts_path=Path(os.getenv("SPE_DOCLING_ARTIFACTS_PATH", "docling-models")),
        work_root=work_root,
    ))
    adapter.convert(source, target)
    document = json.loads(target.read_text(encoding="utf-8"))["document"]
    assert any("jahresrechnung" in item["text"].casefold()
               and any(ref["page_no"] == 1 for ref in item["prov"])
               for item in document["texts"])
    assert not list(work_root.iterdir())
