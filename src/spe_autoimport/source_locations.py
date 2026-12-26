"""Build client-facing page locations from locally retained Docling evidence."""
import math
from collections.abc import Mapping


def _rectangle(box, size):
    if not isinstance(box, Mapping) or not isinstance(size, Mapping):
        return None, None
    try:
        width, height = float(size['width']), float(size['height'])
        left, top, right, bottom = (float(box[key]) for key in ('l', 't', 'r', 'b'))
        if not all(math.isfinite(v) for v in (width, height, left, top, right, bottom)) or width <= 0 or height <= 0:
            return None, None
        origin = str(box.get('coord_origin', '')).upper()
        if origin == 'BOTTOMLEFT':
            top, bottom = height - top, height - bottom
        elif origin != 'TOPLEFT':
            return None, None
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            return None, None
        return [round(left / width, 6), round(right / width, 6)], [round(top / height, 6), round(bottom / height, 6)]
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, None


def build_locations(artifact, tables):
    """Index unambiguous source cells; document numbers follow import order."""
    documents = artifact.get('documents', [])
    if not isinstance(documents, list):
        return {}, {}
    doc_ids, pages, boxes = {}, {}, {}
    for index, document in enumerate(documents, 1):
        if not isinstance(document, Mapping):
            continue
        document_id = document.get('document_id')
        doc_ids[document_id] = index
        for page in document.get('pages', []):
            if isinstance(page, Mapping):
                raw = page.get('docling_page') or {}
                pages[page.get('page_id')] = (page.get('page_number'), raw.get('size'))
        for table in document.get('tables', []):
            if not isinstance(table, Mapping):
                continue
            normalized = table.get('normalized') or {}
            if normalized and not normalized.get('truncated'):
                cells = normalized.get('cells', [])
                for cell in cells:
                    if isinstance(cell, Mapping):
                        boxes[cell.get('cell_id')] = cell.get('bbox')
            else:
                original = table.get('original') or {}
                raw_cells = (original.get('data') or {}).get('table_cells', [])
                for n, cell in enumerate(raw_cells, 1):
                    if isinstance(cell, Mapping):
                        boxes[f"{table.get('table_id')}:cell:{n:05d}"] = cell.get('bbox')
    locations = {}
    for table in tables:
        columns = {column.column_id: column.is_label for column in table.columns}
        # A table with multiple pages does not identify a particular cell's page.
        page_id = table.page_ids[0] if len(table.page_ids) == 1 else None
        page, size = pages.get(page_id, (None, None))
        for row in table.rows:
            for cell in row.cells:
                x, y = _rectangle(boxes.get(cell.cell_id), size) if isinstance(page, int) and page > 0 else (None, None)
                for ref in cell.source_refs:
                    locations[ref.source_id] = (columns.get(cell.column_id, False), {
                        'doc': doc_ids.get(table.document_id), 'p': page, 'x': x, 'y': y,
                    })
    return doc_ids, locations
