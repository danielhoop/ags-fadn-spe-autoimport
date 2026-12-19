import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from spe_autoimport._docling_worker import _prepare_pages, _restore_pages


class EarlyPageSkipTests(unittest.TestCase):
    def test_ocr_only_for_textless_document_and_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "scan.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.add_blank_page(width=100, height=100)
            with source.open("wb") as stream:
                writer.write(stream)
            with patch("spe_autoimport._docling_worker._ocr_headers", return_value=[["Anhang"], ["Bilanz"]]) as ocr:
                _, kept, skipped = _prepare_pages(source, Path(directory) / "filtered.pdf", 10, screen_ocr=True)
                self.assertEqual((kept, skipped), ([2], [1]))
                ocr.assert_called_once()
                ocr.reset_mock()
                _prepare_pages(source, Path(directory) / "filtered.pdf", 10, screen_ocr=False)
                ocr.assert_not_called()
                text_pdf = Path(__file__).parent / "data/abschluesse/Agro-Office.pdf"
                _prepare_pages(text_pdf, Path(directory) / "filtered.pdf", 1000, screen_ocr=True)
                ocr.assert_not_called()

    def test_ocr_failure_keeps_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "scan.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            with source.open("wb") as stream:
                writer.write(stream)
            with patch("spe_autoimport._docling_worker._ocr_headers", side_effect=RuntimeError("failure")):
                _, kept, skipped = _prepare_pages(source, Path(directory) / "out.pdf", 10, screen_ocr=True)
            self.assertEqual((kept, skipped), ([1], []))

    def test_real_pdf_skips_page_15_before_conversion(self):
        source = Path(__file__).parent / "data/abschluesse/Agro-Office.pdf"
        with tempfile.TemporaryDirectory() as directory:
            filtered, kept, skipped = _prepare_pages(source, Path(directory) / "filtered.pdf", 1000)
            self.assertIn(15, skipped)
            self.assertNotIn(15, kept)
            self.assertEqual(len(PdfReader(filtered).pages), len(kept))

    def test_textless_page_is_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "scan.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            with source.open("wb") as stream:
                writer.write(stream)
            filtered, kept, skipped = _prepare_pages(source, Path(directory) / "filtered.pdf", 10)
            self.assertEqual((filtered, kept, skipped), (source, [1], []))

    def test_provenance_keeps_original_page_numbers(self):
        document = {"pages": {"1": {"page_no": 1}, "2": {"page_no": 2}},
                    "texts": [{"prov": [{"page_no": 2}]}]}
        _restore_pages(document, [1, 3])
        self.assertEqual(document["texts"][0]["prov"][0]["page_no"], 3)
        self.assertEqual(document["pages"]["3"]["page_no"], 3)
