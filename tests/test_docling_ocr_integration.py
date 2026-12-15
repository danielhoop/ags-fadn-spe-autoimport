"""Real Docling OCR check using the derived, raster-only Agro-Office fixture."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdfium2 import PdfDocument

from spe_autoimport.conversion import ConversionAdapter, ConversionConfig

DEFAULT_SCANNED_PDF = Path(__file__).parent / "fixtures" / "scanned-agro-office-page-2.pdf"
SCANNED_PDF = DEFAULT_SCANNED_PDF.resolve()
MODEL_DIRECTORY = Path(__file__).parents[1] / "docling-models"


class DoclingOcrIntegrationTests(unittest.TestCase):
    def test_scanned_pdf_has_page_referenced_text_or_table_evidence(self) -> None:
        source = SCANNED_PDF
        self.assertTrue(source.is_file(), f"Scanned PDF fixture is missing: {source}")
        with PdfDocument(str(source)) as scanned_pdf:
            self.assertEqual(len(scanned_pdf), 1)
            text_page = scanned_pdf[0].get_textpage()
            try:
                self.assertEqual(text_page.get_text_range(), "")
            finally:
                text_page.close()
        with TemporaryDirectory(prefix="spe OCR evidence ") as temporary:
            workspace = Path(temporary)
            output = workspace / "ocr-result.json"
            adapter = ConversionAdapter(
                ConversionConfig(
                    work_root=workspace / "worker files",
                    artifacts_path=MODEL_DIRECTORY,
                    max_pages=100,
                )
            )

            adapter.convert(source, output)

            artifact = json.loads(output.read_text(encoding="utf-8"))
            document = artifact["document"]
            text_items = [
                item
                for item in document.get("texts", [])
                if isinstance(item.get("text"), str)
                and item["text"].strip()
                and item.get("prov")
            ]
            tables = [
                table
                for table in document.get("tables", [])
                if table.get("prov")
                and isinstance(table.get("data"), dict)
                and table["data"].get("table_cells")
            ]
            table_text = " ".join(
                cell.get("text", "")
                for table in tables
                for cell in table["data"].get("table_cells", [])
                if isinstance(cell, dict) and isinstance(cell.get("text"), str)
            )
            useful_text_length = sum(
                len(item["text"].strip()) for item in text_items
            ) + len(table_text.strip())

            self.assertEqual(artifact["conversion"]["ocr"]["engine"], "rapidocr")
            self.assertTrue(
                text_items or tables,
                "Docling returned no page-referenced OCR text or table cell evidence",
            )
            self.assertGreaterEqual(useful_text_length, 32)

            recognizable_items = [
                item
                for item in text_items
                if "jahresrechnung" in item["text"].casefold()
                and "31.12.2018" in item["text"]
            ]
            self.assertTrue(
                recognizable_items,
                "OCR did not recognize the statement header from source page 2",
            )
            self.assertTrue(
                any(
                    provenance.get("page_no") == 1
                    for item in recognizable_items
                    for provenance in item.get("prov", [])
                    if isinstance(provenance, dict)
                ),
                "Recognized statement header has no provenance to fixture page 1",
            )
            self.assertTrue(
                any(
                    provenance.get("page_no") == 1
                    for table in tables
                    for provenance in table.get("prov", [])
                    if isinstance(provenance, dict)
                ),
                "OCR table evidence has no provenance to fixture page 1",
            )


if __name__ == "__main__":
    unittest.main()

