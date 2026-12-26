"""Compare full Docling conversion of rasterized Agro-Office page ranges."""
import json
import time
from pathlib import Path

import pypdfium2 as pdfium
from spe_autoimport.conversion import ConversionAdapter, ConversionConfig


def main():
    root = Path('.tmp/docling-range-benchmark').resolve()
    root.mkdir(parents=True, exist_ok=True)
    source = pdfium.PdfDocument('tests/data/abschluesse/Agro-Office.pdf')
    adapter = ConversionAdapter(ConversionConfig(artifacts_path=Path('docling-models').resolve(),
                                                  work_root=root, timeout_seconds=3600))
    for first, last in ((1, 13), (14, 18)):
        images = []
        for index in range(first - 1, last):
            page = source[index]
            images.append(page.render(scale=2).to_pil().convert('RGB'))
            page.close()
        path = root / f'pages-{first}-{last}.pdf'
        images[0].save(path, save_all=True, append_images=images[1:], resolution=144)
        for image in images:
            image.close()
        output = root / f'pages-{first}-{last}.json'
        start = time.perf_counter()
        adapter.convert(path, output)
        elapsed = time.perf_counter() - start
        artifact = json.loads(output.read_text(encoding='utf-8'))
        print(f'Pages {first}-{last}: {elapsed:.2f}s status={artifact["conversion"]["status"]} '
              f'skipped={artifact["conversion"].get("skipped_pages")} '
              f'output_pages={len(artifact["document"].get("pages", {}))}', flush=True)


if __name__ == '__main__':
    main()
