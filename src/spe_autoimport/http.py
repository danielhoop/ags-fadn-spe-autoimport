"""SAIMo ASGI transport and Windows service entry point."""

import asyncio
import os
import threading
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
from spe_autoimport.openai_adapter import OpenAIAdapterError, OpenAIConfigurationError, OpenAIProvider
from spe_autoimport.service import ImportConversionFailed, ImportService, NoUsableObservations


@dataclass(frozen=True)
class HttpConfig:
    max_documents: int = 10
    max_document_bytes: int = 25 * 1024 * 1024
    max_body_bytes: int = 100 * 1024 * 1024
    timeout_seconds: float = 600
    max_concurrent: int = 1
    retry_after_seconds: int = 1
    work_root: Path | None = None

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


def _error(status, message=None, headers=None, *, code=None):
    default_code, default_message = _ERRORS[status]
    return JSONResponse({"code": code or default_code, "message": message or default_message},
                        status_code=status, headers=headers)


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
    def __init__(self, config, service):
        self.config = config
        self.service = service
        self.active = {}
        self.closing = False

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
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    def unavailable(self):
        return _error(503, headers={"Retry-After": str(self.config.retry_after_seconds)})

    async def imports(self, request):
        if self.service is None or self.closing or len(self.active) >= self.config.max_concurrent:
            return self.unavailable()
        handler = asyncio.current_task()
        stop = threading.Event()
        self.active[handler] = stop
        try:
            with TemporaryDirectory(prefix="spe-http-", dir=self.config.work_root) as directory:
                upload, import_request = await receive_upload(request, Path(directory), self.config)
                return await self.process(request, upload, import_request, stop)
        except ClientDisconnect:
            # The transport is already gone.
            return Response(status_code=499)
        except asyncio.CancelledError:
            if self.closing:
                return self.unavailable()
            raise
        except UploadError as exc:
            return _error(exc.status, str(exc))
        except NoUsableObservations:
            return _error(422)
        except (ConversionTimedOut, RequestStopped):
            return _error(504)
        except (ImportConversionFailed, ConversionError):
            return _error(500, "Document conversion failed.", code="conversion_failed")
        except (OpenAIAdapterError, CorrectionExhausted, StructuredResponseError):
            return _error(502)
        except Exception:
            # Errors from conversion and extraction can contain raw evidence.
            return _error(500)
        finally:
            del self.active[handler]

    async def process(self, request, upload, import_request, stop):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.config.timeout_seconds

        def run():
            upload.validate_media(stop)
            if stop.is_set():
                raise RequestStopped("Import cancelled")
            result = self.service.run(import_request, cancellation_event=stop)
            return result.to_client_json(include_evidence=True)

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
                return Response(worker.result(), media_type="application/json")
            return _error(504)
        finally:
            stop.set()
            disconnect.cancel()
            await _join_worker(worker)
            await asyncio.gather(disconnect, return_exceptions=True)


def create_app(*, config=None, service=None):
    config = config or HttpConfig()
    if config.work_root is not None:
        config.work_root.mkdir(parents=True, exist_ok=True)
    if service is None:
        try:
            provider = OpenAIProvider()
        except OpenAIConfigurationError:
            provider = None
        if provider is not None:
            converter = ConversionAdapter(ConversionConfig(
                max_file_bytes=config.max_document_bytes, work_root=config.work_root,
                artifacts_path=os.getenv("SPE_DOCLING_ARTIFACTS_PATH"),
                quiet_worker=True,
            ))
            service = ImportService(ImportBatchConverter(converter, config.batch_config()),
                                    provider, timeout_seconds=config.timeout_seconds)
    http = ImportHttp(config, service)
    app = Starlette(routes=[
        Route("/v1/imports", http.imports, methods=["POST"]),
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
