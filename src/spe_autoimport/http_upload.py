"""Bounded multipart staging for the SAIMo transport."""

import io
import json
from email.message import Message
from pathlib import Path

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.requests import Request

from spe_autoimport.batch import ImportMetadata, ImportRequest


class UploadError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


MEDIA = {b"application/pdf": (".pdf", None), b"image/png": (".png", "PNG"),
         b"image/jpeg": (".jpg", "JPEG")}
PART_HEADER_LIMIT = 16 * 1024
METADATA_LIMIT = 64 * 1024
IMAGE_PIXEL_LIMIT = 40_000_000


def _unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON property")
    return result


class Upload:
    def __init__(self, directory, limits, boundary):
        self.directory = directory
        self.limits = limits
        self.documents = {}
        self.metadata = None
        self.stream = None
        self.complete = False
        self.parser = MultipartParser(boundary, {
            "on_part_begin": self.begin,
            "on_header_field": self.header_field,
            "on_header_value": self.header_value,
            "on_header_end": self.header_end,
            "on_headers_finished": self.open_part,
            "on_part_data": self.write,
            "on_part_end": self.close_part,
            "on_end": self.finish,
        })

    def begin(self):
        self.headers = {}
        self.field = bytearray()
        self.value = bytearray()
        self.header_bytes = 0
        self.size = 0

    def _header(self, target, data, start, end):
        self.header_bytes += end - start
        if self.header_bytes > PART_HEADER_LIMIT:
            raise UploadError(413, "Multipart part headers are too large.")
        target.extend(memoryview(data)[start:end])

    def header_field(self, data, start, end):
        self._header(self.field, data, start, end)

    def header_value(self, data, start, end):
        self._header(self.value, data, start, end)

    def header_end(self):
        name = bytes(self.field).lower()
        if name in self.headers:
            raise UploadError(400, "Duplicate multipart header.")
        self.headers[name] = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def open_part(self):
        message = Message()
        try:
            message["Content-Disposition"] = self.headers.get(b"content-disposition", b"").decode()
            disposition = message.get_content_disposition()
            field = message.get_param("name", header="content-disposition")
            filename = message.get_param("filename", header="content-disposition")
            mime, _ = parse_options_header(self.headers.get(b"content-type"))
        except (ValueError, LookupError):
            raise UploadError(400, "Invalid multipart part headers.") from None
        if disposition != "form-data" or b"content-transfer-encoding" in self.headers:
            raise UploadError(400, "Invalid multipart part headers.")
        self.is_metadata = field == "metadata"
        if self.is_metadata:
            if self.metadata is not None or mime != b"application/json":
                raise UploadError(400, "Supply exactly one application/json metadata part.")
            self.stream = io.BytesIO()
        elif field == "documents":
            if not isinstance(filename, str) or not filename or filename in self.documents:
                raise UploadError(400, "Document filenames must be nonempty and unique.")
            if len(self.documents) >= self.limits.max_documents:
                raise UploadError(413, "Too many documents.")
            if mime not in MEDIA:
                raise UploadError(415, "Only PDF, PNG and JPEG documents are accepted.")
            suffix, image_format = MEDIA[mime]
            path = self.directory / f"upload-{len(self.documents) + 1}{suffix}"
            self.stream = path.open("xb")
            self.documents[filename] = (path, image_format)
        else:
            raise UploadError(400, "Unexpected multipart field.")

    def write(self, data, start, end):
        self.size += end - start
        limit = METADATA_LIMIT if self.is_metadata else self.limits.max_document_bytes
        if self.size > limit:
            raise UploadError(413, "A multipart part exceeds its size limit.")
        self.stream.write(memoryview(data)[start:end])

    def close_part(self):
        if self.is_metadata:
            self.metadata = self.stream.getvalue()
        self.stream.close()
        self.stream = None

    def finish(self):
        self.complete = True

    def ordered_request(self):
        try:
            value = json.loads(self.metadata.decode("utf-8"), object_pairs_hook=_unique_json_object)
            if not isinstance(value, dict) or value.keys() != {
                "import_id", "farm_id", "financial_year", "document_order",
            }:
                raise ValueError
            order = value.pop("document_order")
            if (not isinstance(order, list) or not order
                or any(not isinstance(name, str) or not name for name in order)
                or len(order) != len(self.documents) or set(order) != self.documents.keys()):
                raise ValueError
            metadata = ImportMetadata(**value)
        except (AttributeError, ValueError, RecursionError):
            raise UploadError(400, "Invalid metadata or document_order.") from None
        return ImportRequest(metadata, tuple(self.documents[name][0] for name in order),
                             ordered_document_ids=True)

    def validate_media(self, stop):
        for path, image_format in self.documents.values():
            if stop.is_set():
                return
            try:
                if image_format is None:
                    with path.open("rb") as stream:
                        if stream.read(5) != b"%PDF-":
                            raise ValueError
                        stream.seek(0)
                        pdf = PdfReader(stream, strict=True)
                        if not pdf.is_encrypted and not len(pdf.pages):
                            raise ValueError
                else:
                    with Image.open(path, formats=[image_format]) as image:
                        if image.width * image.height > IMAGE_PIXEL_LIMIT:
                            raise UploadError(413, "Image exceeds the decoded pixel limit.")
                        if getattr(image, "n_frames", 1) != 1:
                            raise ValueError
                        image.load()
            except Image.DecompressionBombError:
                raise UploadError(413, "Image exceeds the decoded pixel limit.") from None
            except (ValueError, OSError, PyPdfError, RecursionError, KeyError, TypeError,
                    IndexError, OverflowError, SyntaxError):
                raise UploadError(415, "Document content does not match its declared media type.") from None


async def receive_upload(request: Request, directory: Path, limits):
    content_type, params = parse_options_header(request.headers.get("content-type"))
    boundary = params.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary or len(boundary) > 70:
        raise UploadError(400, "Expected multipart/form-data with a valid boundary.")
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise UploadError(400, "Invalid Content-Length.")
        if len(length.lstrip("0")) > 10 or int(length.lstrip("0") or "0") > limits.max_body_bytes:
            raise UploadError(413, "Multipart body exceeds its size limit.")
    upload = Upload(directory, limits, boundary)
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > limits.max_body_bytes:
                raise UploadError(413, "Multipart body exceeds its size limit.")
            upload.parser.write(chunk)
        if not upload.complete:
            raise UploadError(400, "Incomplete multipart body.")
        return upload, upload.ordered_request()
    except MultipartParseError:
        raise UploadError(400, "Malformed multipart body.") from None
    finally:
        if upload.stream is not None:
            upload.stream.close()
