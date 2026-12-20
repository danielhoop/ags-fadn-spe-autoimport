import copy

from spe_autoimport.batch import _normalize_table
from spe_autoimport.extraction import reconstruct_compact_tables


def _fixture():
    cells = []
    def add(text, row, col, left, right, *, header=False, label=False, span=1):
        cells.append({'text': text, 'self_ref': f'#/cells/{len(cells)}', 'start_row_offset_idx': row,
                      'start_col_offset_idx': col, 'row_span': 1, 'col_span': span,
                      'column_header': header, 'row_header': label,
                      'bbox': {'l': left, 'r': right, 't': row * 20, 'b': row * 20 + 8, 'coord_origin': 'TOPLEFT'}})
    add('Bezeichnung', 0, 0, 56, 110, header=True)
    add('Berichtsjahr 31.12.2019', 0, 1, 307, 357, header=True)
    add('%', 0, 2, 382, 391, header=True)
    add('Vorjahr 31.12.2018', 0, 4, 406, 454, header=True)
    add('%', 0, 5, 478, 487, header=True)
    add('Differenz', 0, 6, 511, 550, header=True)
    for row, label, amount, previous in [(1, 'Aktiven', "809'589.70", "816'701.95"), (2, '1000 Kasse', "2'558.95", "1'996.25"), (3, '1010 Konto', "9'403.82", "5'903.47")]:
        add(label, row, 0, 85, 150, label=True, span=2)
        add(amount, row, 2, 321, 357)
        add('0.32', row, 3, 373, 391)
        add(previous, row, 4, 417, 454)
        add('0.24', row, 5, 469, 487)
        add('562.70', row, 6, 521, 550)
    return {'self_ref': '#/tables/0', 'prov': [{'page_no': 1}], 'data': {'table_cells': cells}}


def _tables(raw):
    yield reconstruct_compact_tables({'document': {'tables': [raw]}}, 2019)[0]
    normalized = _normalize_table(raw, 10000, document_id='doc-2', table_id='t1', page_ids=['doc-2:page:00001'])
    yield reconstruct_compact_tables({'documents': [{'document_id': 'doc-2', 'tables': [{'table_id': 't1', 'normalized': normalized, 'original': raw}]}]}, 2019)[0]


def test_misaligned_headers_are_corrected_for_both_inputs():
    for table in _tables(_fixture()):
        cols = {column.column_id: column for column in table.columns}
        row = next(row for row in table.rows if any(cell.raw_text == '1000 Kasse' for cell in row.cells))
        roles = {str(cell.normalized_amount): cols[cell.column_id].classification.role.value for cell in row.cells if cell.normalized_amount is not None}
        assert roles['2558.95'] == 'current'
        assert roles['1996.25'] == 'previous'
        assert roles['0.32'] == 'other'
        current = next(cell for cell in row.cells if str(cell.normalized_amount) == '2558.95')
        assert current.source_refs[0].item_ref == '#/cells/13'
        header = next(ref for ref in table.source_refs if ref.column_id == current.column_id and ref.item_ref == '#/cells/1')
        assert header.cell_id is not None
        assert table.needs_review
        assert any('corrected' in reason for reason in table.review_reasons)


def test_correct_indices_stay_unchanged():
    raw = _fixture()
    raw['data']['table_cells'][1]['start_col_offset_idx'] = 2
    raw['data']['table_cells'][2]['start_col_offset_idx'] = 3
    for table in _tables(raw):
        assert not any('corrected' in reason for reason in table.review_reasons)


def test_ambiguous_or_spanning_headers_are_not_remapped():
    for mode in ('ambiguous', 'spanning', 'missing'):
        raw = copy.deepcopy(_fixture())
        if mode == 'spanning':
            raw['data']['table_cells'][1]['col_span'] = 2
        elif mode == 'ambiguous':
            raw['data']['table_cells'][1]['bbox']['r'] = 391
        else:
            del raw['data']['table_cells'][2]['bbox']
        for table in _tables(raw):
            assert table.needs_review
            assert not any('corrected' in reason for reason in table.review_reasons)


def test_ambiguous_geometry_requires_review_even_without_a_proposed_move():
    raw = _fixture()
    raw['data']['table_cells'][1]['start_col_offset_idx'] = 2
    raw['data']['table_cells'][2]['start_col_offset_idx'] = 3
    raw['data']['table_cells'][1]['bbox']['r'] = 391
    for table in _tables(raw):
        assert table.needs_review
        assert any('Conflicting header geometry' in reason for reason in table.review_reasons)
