"""Opt-in real OCR check for a source PDF confirmed to be image-only."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from spe_autoimport.conversion import ConversionAdapter, ConversionConfig

SCANNED_PDF = os.environ.get("SPE_AUTOIMPORT_SCANNED_PDF")


@unittest.skipUnless(
    SCANNED_PDF,
    "Set SPE_AUTOIMPORT_SCANNED_PDF to a reviewed image-only PDF fixture",
)
class DoclingOcrIntegrationTests(unittest.TestCase):
    def test_scanned_pdf_has_page_referenced_text_or_table_evidence(self) -> None:
        assert SCANNED_PDF is not None
        source = Path(SCANNED_PDF).expanduser().resolve()
        with TemporaryDirectory(prefix="spe OCR evidence ") as temporary:
            workspace = Path(temporary)
            output = workspace / "ocr-result.json"
            adapter = ConversionAdapter(
                ConversionConfig(
                    work_root=workspace / "worker files",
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


if __name__ == "__main__":
    unittest.main()

