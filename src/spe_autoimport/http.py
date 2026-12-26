"""Cross-platform SAIMo ASGI transport and service entry point."""

import asyncio
import importlib.metadata
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from spe_autoimport.batch import ImportBatchConfig, ImportBatchConverter
from spe_autoimport.conversion import ConversionAdapter, ConversionConfig, ConversionError, ConversionTimedOut
from spe_autoimport.http_upload import UploadError, receive_upload
from spe_autoimport.llm import CorrectionExhausted, RequestStopped, StructuredResponseError
from spe_autoimport.mapping import MappingCatalog, MappingLoadError
from spe_autoimport.model_setup import _expected_manifest
from spe_autoimport.openai_adapter import OpenAIAdapterError, OpenAIConfigurationError, OpenAIProvider
from spe_autoimport.service import ImportConversionFailed, ImportService, NoUsableObservations
from spe_autoimport.tickets import Tickets
from spe_autoimport.year_validation import find_conflict

# Uvicorn configures this logger hierarchy for the service entry point, so
# operational INFO events reach its standard error handler in production.
_LOGGER = logging.getLogger("uvicorn.error.spe_autoimport.http")


@dataclass(frozen=True)
class HttpConfig:
    max_documents: int = 10
    max_document_bytes: int = 25 * 1024 * 1024
    max_body_bytes: int = 100 * 1024 * 1024
    timeout_seconds: float = 600
    max_concurrent: int = 1
    retry_after_seconds: int = 1
    work_root: Path | None = None
    ticket_db: Path | None = None

    def __post_init__(self):
        self.batch_config()
        if any(type(value) is not int or value < 1
               for value in (self.max_concurrent, self.retry_after_seconds)):
            raise ValueError("HTTP concurrency and Retry-After must be positive integers")

    def batch_config(self):
        return ImportBatchConfig(
            max_documents=self.max_documents, max_document_bytes=self.max_document_bytes,
            max_total_bytes=self.max_body_bytes, max_batch_duration_seconds=self.timeout_seconds,
            document_timeout_seconds=self.timeout_seconds, work_root=self.work_root,
        )


_ERRORS = {
    400: ("invalid_request", "Invalid import request."),
    413: ("payload_too_large", "Import exceeds its configured limits."),
    415: ("unsupported_media_type", "Unsupported document media type."),
    422: ("unprocessable_document", "Import contains no usable observations."),
    500: ("internal_error", "Import processing failed."),
    502: ("provider_failed", "The extraction provider failed."),
    503: ("saturated", "Import service is unavailable or at capacity."),
    504: ("processing_timeout", "Import exceeded its processing deadline."),
}


def _error(status, message=None, headers=None, *, code=None, request_id=None):
    default_code, default_message = _ERRORS[status]
    response_headers = dict(headers or {})
    if request_id is not None:
        response_headers["X-Request-ID"] = request_id
    return JSONResponse({"code": code or default_code, "message": message or default_message},
                        status_code=status, headers=response_headers)


async def _wait_for_disconnect(receive):
    while (await receive())["type"] != "http.disconnect":
        pass


async def _join_worker(worker):
    # ASGI task cancellation must never abandon a running thread. A repeated
    # cancellation still cannot delete files or release the slot before it ends.
    cancelled = False
    joined = asyncio.gather(worker, return_exceptions=True)
    while not joined.done():
        try:
            await asyncio.shield(joined)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


class ImportHttp:
    def __init__(self, config, service, readiness_diagnostics=()):
        self.config = config
        self.service = service
        self.readiness_diagnostics = tuple(readiness_diagnostics)
        self.active = {}
        self.closing = False
        self.tickets = Tickets(config.ticket_db or (Path(".tmp") / "import-tickets.sqlite3"), config.timeout_seconds)

    def begin_shutdown(self):
        self.closing = True
        for task, stop in self.active.items():
            stop.set()
            task.cancel()

    @asynccontextmanager
    async def lifespan(self, app):
        yield
        self.begin_shutdown()
        await asyncio.gather(*self.active, return_exceptions=True)

    async def health(self, request):
        return JSONResponse({"status": "ok"})

    async def readiness(self, request):
        if self.service is None or self.closing:
            details = list(self.readiness_diagnostics)
            if self.closing:
                details = ["The service is shutting down."]
            return JSONResponse({"status": "unavailable", "diagnostics": details}, status_code=503)
        return JSONResponse({"status": "ready"})

    def unavailable(self):
        return _error(503, headers={"Retry-After": str(self.config.retry_after_seconds)})

    async def imports(self, request):
        request_id = str(uuid.uuid4())
        request_started = time.perf_counter()
        status = 500
        handler = asyncio.current_task()
        if self.service is None or self.closing or len(self.active) >= self.config.max_concurrent:
            if self.service is None:
                message = "Service is not ready. Check GET /readyz for configuration diagnostics."
                reply = _error(503, message, code="not_ready", request_id=request_id)
            else:
                reply = self.unavailable()
                reply.headers["X-Request-ID"] = request_id
            status = reply.status_code
            _LOGGER.info("import_complete request_id=%s status=%s duration_ms=%.1f",
                         request_id, status, (time.perf_counter() - request_started) * 1000)
            return reply
        stop = threading.Event()
        self.active[handler] = stop
        try:
            temp = TemporaryDirectory(prefix="spe-http-", dir=self.config.work_root)
            transferred = False
            try:
                directory = temp.name
                upload_started = time.perf_counter()
                upload, import_request = await receive_upload(request, Path(directory), self.config)
                _LOGGER.info("import_stage request_id=%s stage=upload status=ok duration_ms=%.1f",
                             request_id, (time.perf_counter() - upload_started) * 1000)
                def inspect_upload():
                    upload.validate_media(stop)
                    return find_conflict(upload, import_request.metadata.financial_year)
                inspection = asyncio.create_task(asyncio.to_thread(inspect_upload))
                try:
                    evidence = await asyncio.shield(inspection)
                finally:
                    await _join_worker(inspection)
                if evidence:
                    ticket = await asyncio.to_thread(self.tickets.create)
                    task = asyncio.create_task(self.background_import(
                        upload, import_request, stop, request_id, ticket, temp,
                        reporting_year=evidence[0]["year"]))
                    self.active[task] = stop
                    transferred = True
                    reply = JSONResponse({"code": "financial_year_conflict", "message": "The document may belong to a different financial year.",
                                          "financial_year": import_request.metadata.financial_year,
                                          "evidence": evidence, "ticket": ticket}, status_code=409,
                                         headers={"X-Request-ID": request_id})
                else:
                    reply = await self.process(request, upload, import_request, stop, request_id)
                status = reply.status_code
                return reply
            finally:
                if not transferred:
                    temp.cleanup()
        except ClientDisconnect:
            # The transport is already gone.
            status = 499
            return Response(status_code=499)
        except asyncio.CancelledError:
            if self.closing:
                reply = self.unavailable()
                reply.headers["X-Request-ID"] = request_id
                status = reply.status_code
                return reply
            raise
        except UploadError as exc:
            status = exc.status
            return _error(exc.status, str(exc), request_id=request_id)
        except NoUsableObservations:
            status = 422
            return _error(422, "No usable accounting observations were found. Check document quality and table content.", request_id=request_id)
        except (ConversionTimedOut, RequestStopped):
            status = 504
            return _error(504, request_id=request_id)
        except (ImportConversionFailed, ConversionError):
            status = 500
            return _error(500, "Document conversion failed. Check that Docling and its local model assets are installed; run scripts/setup-linux.sh on Linux/WSL or scripts/setup-windows.cmd on Windows if needed.", code="conversion_failed", request_id=request_id)
        except (OpenAIAdapterError, CorrectionExhausted, StructuredResponseError):
            status = 502
            return _error(502, "OpenAI extraction failed. Verify API_KEY_SPE, outbound connectivity, project access and gpt-6-luna availability.", request_id=request_id)
        except Exception:
            # Errors from conversion and extraction can contain raw evidence.
            status = 500
            return _error(500, "Import processing failed. Check the redacted server log using X-Request-ID.", request_id=request_id)
        finally:
            del self.active[handler]
            _LOGGER.info("import_complete request_id=%s status=%s duration_ms=%.1f",
                         request_id, status, (time.perf_counter() - request_started) * 1000)

    async def background_import(self, upload, import_request, stop, request_id, ticket, temp, *, reporting_year):
        class BackgroundRequest:
            async def receive(self):
                await asyncio.Future()
        try:
            try:
                response = await self.process(BackgroundRequest(), upload, import_request, stop, request_id,
                                              reporting_year=reporting_year)
            except asyncio.CancelledError:
                response = _error(503, request_id=request_id)
            except NoUsableObservations:
                response = _error(422, request_id=request_id)
            except (ConversionTimedOut, RequestStopped):
                response = _error(504, request_id=request_id)
            except (OpenAIAdapterError, CorrectionExhausted, StructuredResponseError):
                response = _error(502, request_id=request_id)
            except Exception:
                response = _error(500, request_id=request_id)
            await asyncio.to_thread(self.tickets.finish, ticket, (response.status_code, response.body))
        finally:
            self.active.pop(asyncio.current_task(), None)
            temp.cleanup()

    async def ticket_result(self, request):
        ticket = request.path_params["ticket"]
        await asyncio.to_thread(self.tickets.cleanup)
        disconnected = asyncio.create_task(_wait_for_disconnect(request.receive))
        try:
            while True:
                result = await asyncio.to_thread(self.tickets.take, ticket)
                if result is None:
                    return JSONResponse({"code": "ticket_not_found", "message": "Ticket not found."}, status_code=404)
                if result[0] == "ready":
                    return Response(result[2], status_code=result[1], media_type="application/json")
                done, _ = await asyncio.wait({disconnected}, timeout=2)
                if done:
                    return Response(status_code=499)
        finally:
            disconnected.cancel()
            await asyncio.gather(disconnected, return_exceptions=True)

    async def process(self, request, upload, import_request, stop, request_id, *, reporting_year=None):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.config.timeout_seconds

        def run():
            validation_started = time.perf_counter()
            validation_status = "ok"
            try:
                upload.validate_media(stop)
            except Exception:
                validation_status = "failed"
                raise
            finally:
                _LOGGER.info("import_stage request_id=%s stage=media_validation status=%s duration_ms=%.1f",
                             request_id, validation_status,
                             (time.perf_counter() - validation_started) * 1000)
            if stop.is_set():
                raise RequestStopped("Import cancelled")
            def report_timing(stage, duration_ms, stage_status):
                _LOGGER.info("import_stage request_id=%s stage=%s status=%s duration_ms=%.1f",
                             request_id, stage, stage_status, duration_ms)

            options = {"cancellation_event": stop, "timing_callback": report_timing}
            if reporting_year is not None:
                options["reporting_year"] = reporting_year
            result = self.service.run(import_request, **options)
            names_by_path = {path: name for name, (path, _) in upload.documents.items()}
            documents = [{"id": index, "name": names_by_path[path]}
                         for index, path in enumerate(import_request.documents, 1)]
            return result.to_client_json(include_evidence=True, documents=documents)

        worker = asyncio.create_task(asyncio.to_thread(run))
        disconnect = asyncio.create_task(_wait_for_disconnect(request.receive))
        try:
            done, _ = await asyncio.wait(
                {worker, disconnect}, timeout=max(0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if disconnect in done:
                disconnect.result()
                return Response(status_code=499)
            if worker in done and loop.time() < deadline:
                return Response(worker.result(), media_type="application/json",
                                headers={"X-Request-ID": request_id})
            return _error(504, request_id=request_id)
        finally:
            stop.set()
            disconnect.cancel()
            await _join_worker(worker)
            await asyncio.gather(disconnect, return_exceptions=True)


def create_app(*, config=None, service=None):
    config = config or HttpConfig()
    if config.work_root is not None:
        config.work_root.mkdir(parents=True, exist_ok=True)
    readiness_diagnostics = []
    if service is None:
        project_root = Path(__file__).resolve().parents[2]
        artifacts_path = Path(os.getenv("SPE_DOCLING_ARTIFACTS_PATH", project_root / "docling-models"))
        mapping_path = Path(os.getenv("SPE_MAPPING_PATH", project_root / "data" / "account_mapping.json"))
        try:
            importlib.metadata.version("docling")
            importlib.import_module("docling")
        except Exception:
            readiness_diagnostics.append("Docling is not installed. Run scripts/setup-linux.sh on Linux/WSL or scripts/setup-windows.cmd on Windows from the repository root.")
        try:
            importlib.import_module("onnxruntime")
        except Exception:
            readiness_diagnostics.append("ONNX Runtime is not installed. Run scripts/setup-linux.sh on Linux/WSL or scripts/setup-windows.cmd on Windows from the repository root.")
        try:
            catalog = MappingCatalog.load(mapping_path)
        except MappingLoadError as exc:
            readiness_diagnostics.append(f"Account mapping is unavailable: {exc}. Set SPE_MAPPING_PATH to a valid mapping file.")
            catalog = None
        try:
            assets_ready = _expected_manifest(artifacts_path) is not None
        except (OSError, importlib.metadata.PackageNotFoundError):
            assets_ready = False
        if not assets_ready:
            readiness_diagnostics.append(
                f"Docling model assets are missing or incomplete at {artifacts_path}. Run scripts/setup-linux.sh on Linux/WSL or scripts/setup-windows.cmd on Windows."
            )
        try:
            provider = OpenAIProvider()
        except OpenAIConfigurationError as exc:
            readiness_diagnostics.append(str(exc))
            provider = None
        if provider is not None and catalog is not None and not readiness_diagnostics:
            converter = ConversionAdapter(ConversionConfig(
                max_file_bytes=config.max_document_bytes, work_root=config.work_root,
                artifacts_path=artifacts_path,
                ocr_language=os.getenv("SPE_DOCLING_OCR_LANGUAGE", "iso:de"),
                quiet_worker=True,
            ))
            service = ImportService(ImportBatchConverter(converter, config.batch_config()),
                                    provider, catalog=catalog, timeout_seconds=config.timeout_seconds,
                                    work_root=config.work_root)
    http = ImportHttp(config, service, readiness_diagnostics)
    app = Starlette(routes=[
        Route("/v1/imports", http.imports, methods=["POST"]),
        Route("/v1/imports/tickets/{ticket}", http.ticket_result, methods=["GET"]),
        Route("/healthz", http.health),
        Route("/readyz", http.readiness),
    ], lifespan=http.lifespan)
    app.state.import_http = http
    return app


def main():
    import uvicorn

    config = HttpConfig(
        max_documents=int(os.getenv("SPE_HTTP_MAX_DOCUMENTS", "10")),
        max_document_bytes=int(os.getenv("SPE_HTTP_MAX_DOCUMENT_BYTES", str(25 * 1024 * 1024))),
        max_body_bytes=int(os.getenv("SPE_HTTP_MAX_BODY_BYTES", str(100 * 1024 * 1024))),
        timeout_seconds=float(os.getenv("SPE_HTTP_TIMEOUT_SECONDS", "600")),
        max_concurrent=int(os.getenv("SPE_HTTP_MAX_CONCURRENT", "1")),
        retry_after_seconds=int(os.getenv("SPE_HTTP_RETRY_AFTER_SECONDS", "1")),
        work_root=Path(os.environ["SPE_HTTP_WORK_ROOT"]) if os.getenv("SPE_HTTP_WORK_ROOT") else None,
        ticket_db=Path(os.environ["SPE_HTTP_TICKET_DB"]) if os.getenv("SPE_HTTP_TICKET_DB") else None,
    )
    app = create_app(config=config)

    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None):
            # Uvicorn normally drains handlers before ASGI lifespan shutdown.
            app.state.import_http.begin_shutdown()
            await super().shutdown(sockets)

    Server(uvicorn.Config(app, host=os.getenv("SPE_HTTP_HOST", "127.0.0.1"),
                          port=int(os.getenv("SPE_HTTP_PORT", "8000")),
                          access_log=False)).run()


if __name__ == "__main__":
    main()
