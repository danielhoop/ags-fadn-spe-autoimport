from types import SimpleNamespace as NS

from spe_autoimport.source_locations import build_locations, _rectangle


def test_normalized_rectangles_and_bottom_left_origin():
    size = {'width': 200, 'height': 100}
    assert _rectangle({'l': 20, 'r': 60, 't': 10, 'b': 30, 'coord_origin': 'TOPLEFT'}, size) == ([0.1, 0.3], [0.1, 0.3])
    assert _rectangle({'l': 20, 'r': 60, 't': 90, 'b': 70, 'coord_origin': 'BOTTOMLEFT'}, size) == ([0.1, 0.3], [0.1, 0.3])
    assert _rectangle({'l': -1, 'r': 60, 't': 10, 'b': 30, 'coord_origin': 'TOPLEFT'}, size) == (None, None)
    assert _rectangle({'l': 20, 'r': 60, 't': 10, 'b': 30}, size) == (None, None)


def test_document_page_and_cell_roles_are_preserved():
    box = {'l': 20, 'r': 60, 't': 10, 'b': 30, 'coord_origin': 'TOPLEFT'}
    artifact = {'documents': [
        {'document_id': 'doc-1', 'pages': [], 'tables': []},
        {'document_id': 'doc-2', 'pages': [{'page_id': 'p2', 'page_number': 2,
             'docling_page': {'size': {'width': 200, 'height': 100}}}],
         'tables': [{'table_id': 't', 'normalized': {'cells': [
             {'cell_id': 'label', 'bbox': box}, {'cell_id': 'value', 'bbox': box}]}}]},
    ]}
    table = NS(document_id='doc-2', page_ids=('p2',),
               columns=[NS(column_id='label-col', is_label=True), NS(column_id='value-col', is_label=False)],
               rows=[NS(cells=[NS(cell_id='label', column_id='label-col', source_refs=[NS(source_id='label')]),
                               NS(cell_id='value', column_id='value-col', source_refs=[NS(source_id='value')])])])
    documents, locations = build_locations(artifact, [table])
    assert documents == {'doc-1': 1, 'doc-2': 2}
    assert locations['label'] == (True, {'doc': 2, 'p': 2, 'x': [0.1, 0.3], 'y': [0.1, 0.3]})
    assert locations['value'][0] is False
    table.page_ids = ('p2', 'p3')
    assert build_locations(artifact, [table])[1]['value'][1] == {'doc': 2, 'p': None, 'x': None, 'y': None}
