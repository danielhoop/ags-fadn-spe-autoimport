import re
from datetime import date
from pypdf import PdfReader

# Require a named report period and a complete date range. Do not infer from
# isolated dates or comparative table columns.
_LABEL = r'(?:geschäftsjahr|geschaeftsjahr|jahresrechnung|exercice\s+comptable|exercice\s+annuel|anno\s+contabile|esercizio\s+contabile)'
_DATE = r'(\d{1,2})\s*[.]\s*(\d{1,2})\s*[.]\s*(\d{4})'
_PATTERN = re.compile(r'(?<!\w)' + _LABEL + r'\s*[:\-–—]?\s*' + _DATE + r'\s*[-‐‑‒–—−]\s*' + _DATE, re.IGNORECASE)


def find_conflict(upload, financial_year):
    evidence = []
    for filename, (path, image_format) in upload.documents.items():
        if image_format is not None:
            continue
        try:
            with path.open('rb') as stream:
                pdf = PdfReader(stream, strict=True)
                if pdf.is_encrypted:
                    continue
                for page_number, page in enumerate(pdf.pages, 1):
                    text = page.extract_text() or ''
                    for match in _PATTERN.finditer(text):
                        line_start = text.rfind('\n', 0, match.start()) + 1
                        prefix = text[max(line_start, match.start() - 60):match.start()]
                        if re.search(r'(?:vorjahr|vorperiode|précédent|precedent|précédente|precedente|anno\s+precedente)\s*[:\-–—]?\s*$', prefix, re.I):
                            continue
                        try:
                            start = date(int(match[3]), int(match[2]), int(match[1]))
                            end = date(int(match[6]), int(match[5]), int(match[4]))
                        except ValueError:
                            continue
                        if end < start or (end - start).days > 550:
                            continue
                        evidence.append({'document': filename, 'page': page_number,
                                         'text': match.group(0), 'year': end.year})
        except Exception:
            # Extraction is best effort; the normal conversion handles the file.
            continue
    years = {item['year'] for item in evidence}
    if len(years) != 1 or financial_year in years:
        return None
    return evidence
