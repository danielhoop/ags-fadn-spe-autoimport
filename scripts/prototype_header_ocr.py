"""Benchmark image-only header OCR; does not alter the conversion pipeline."""
import argparse
import time
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from rapidocr import RapidOCR

from spe_autoimport._docling_worker import _SKIP_HEADING


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--models", type=Path, default=Path("docling-models/RapidOcr"))
    args = parser.parse_args()
    root = args.models.resolve()
    start = time.perf_counter()
    ocr = RapidOCR(params={
        "Det.model_path": str(root / "PP-OCRv6_det_small.onnx"),
        "Rec.model_path": str(root / "PP-OCRv6_rec_small.onnx"),
        "Cls.model_path": str(root / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
    })
    pdf = pdfium.PdfDocument(args.pdf)
    print(f"Setup: {time.perf_counter() - start:.3f}s", flush=True)
    total = time.perf_counter()
    for index in range(len(pdf)):
        start = time.perf_counter()
        page = pdf[index]
        width, height = page.get_size()
        image = page.render(scale=2, crop=(0, height * .80, 0, 0)).to_pil().convert("RGB")
        result = ocr(np.asarray(image), use_cls=False)
        lines = list(result.txts or [])[:5]
        matched = any(_SKIP_HEADING.search(line) for line in lines)
        print(f"Page {index + 1}: {time.perf_counter() - start:.3f}s match={matched} lines={lines!r}", flush=True)
        page.close()
    print(f"Total pages: {len(pdf)}; OCR and render: {time.perf_counter() - total:.3f}s", flush=True)


if __name__ == "__main__":
    main()
