"""Run local scenario metrics and score existing scanned OCR amounts; no live calls."""
import hashlib
import io
import json
from pathlib import Path
import unittest

from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog
from tests.integration_cache import pdf_artifact_dir, _matches_pdf_artifact
from tests.test_extraction import FakeProvider, _raw_table

# Denominators are named regression scenarios, not cells or document samples.
SCENARIOS = {
    'reconstruction': [
        'test_docling_reconstructs_kasse_row_and_keeps_source_coordinates',
        'test_multiline_closing_headers_and_absent_previous_column',
        'test_unplaced_docling_cells_are_kept_separate_and_marked_for_review',
        'test_continuation_headers_require_explicit_link_and_matching_column_shape'],
    'deterministic_classification': [
        'test_deterministic_roles_cover_extra_columns_without_calling_header_llm'],
    'fallback': [
        'test_ambiguous_header_invokes_focused_fallback_and_retains_unknown',
        'test_duplicate_fallback_role_is_not_accepted_and_known_role_is_preserved',
        'test_fallback_cannot_turn_an_unsupported_amount_header_into_current'],
    'overlap_negatives': [
        'test_active_path_flags_total_detail_overlap_across_tables',
        'test_active_numbered_totals_are_flagged_without_model_calls'],
}


def scenario_metrics():
    metrics = {}
    for stage, names in SCENARIOS.items():
        outcomes = []
        for name in names:
            suite = unittest.defaultTestLoader.loadTestsFromName(
                'tests.test_extraction.CompactExtractionTests.' + name)
            result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
            outcomes.append({'scenario': name, 'exact': result.wasSuccessful(),
                             'tests_run': result.testsRun,
                             'errors': len(result.errors), 'failures': len(result.failures)})
        metrics[stage] = {'matched': sum(o['exact'] for o in outcomes),
                          'expected': len(outcomes), 'unit': 'synthetic regression scenario',
                          'outcomes': outcomes}
    return metrics


def negative_metrics():
    catalog = MappingCatalog.load_authoritative()
    outcomes = []
    for name, headers, row in [
        ('unknown-numbered-account', ('', 'Berichtsjahr 2018'), ('999999999 Unknown', '125.50')),
        ('missing-current-amount', ('', 'Berichtsjahr 2018', 'Vorjahr 2017'), ('1000 Kasse', '', '2006.85')),
        ('reversed-periods', ('', 'Vorjahr 2017', 'Berichtsjahr 2018'), ('1000 Kasse', '2006.85', '2735.25')),
        ('opening-closing-change', ('', 'Eröffnung 01.01.2018', 'Abschluss 31.12.2018', 'Veränderung'),
         ('1000 Kasse', '2006.85', '2735.25', '728.40')),
    ]:
        provider = FakeProvider()
        response = extract_tables(reconstruct_compact_tables({'document': {'tables': [_raw_table(headers, row)]}}, 2018),
            import_id='metrics', farm_id='fixture', reporting_year=2018, catalog=catalog, provider=provider)
        result = aggregate_observations(response, import_id='metrics', catalog=catalog)
        amounts = {o.column_role.value: str(o.normalized_amount) for o in response.observations}
        if name == 'unknown-numbered-account':
            exact = not result.features and response.needs_review and all(not o.mapping_entry_refs for o in response.observations)
        elif name == 'missing-current-amount':
            exact = 'current' not in amounts and amounts.get('previous') == '2006.85'
        else:
            exact = amounts.get('current') == '2735.25' and amounts.get('previous') == '2006.85'
            exact = exact and len(result.features) == 2
        outcomes.append({'scenario': name, 'exact': exact and not provider.requests})
    return {'matched': sum(o['exact'] for o in outcomes), 'expected': len(outcomes), 'outcomes': outcomes}


def scanned_metrics():
    source = Path('tests/fixtures/scanned-agro-office-page-2.pdf')
    path = pdf_artifact_dir(source) / (source.stem + '.docling.json')
    if not _matches_pdf_artifact(path, hashlib.sha256(source.read_bytes()).hexdigest()):
        raise ValueError('Matching scanned conversion missing; run existing OCR integration explicitly')
    artifact = json.loads(path.read_text(encoding='utf-8'))
    catalog = MappingCatalog.load_authoritative()
    tables = reconstruct_compact_tables(artifact, 2018)
    # Only evaluate numbered Kasse row; other rows are outside this source oracle.
    from dataclasses import replace
    tables = tuple(replace(t, rows=tuple(r for r in t.rows if (t.compact_row_view(r.row_id)['number_name'] or '').startswith('1000 '))) for t in tables)
    tables = tuple(t for t in tables if t.rows)
    response = extract_tables(tables, import_id='scanned', farm_id='fixture', reporting_year=2018,
                              catalog=catalog, provider=FakeProvider())
    result = aggregate_observations(response, import_id='scanned', catalog=catalog)
    from tests.task008_benchmark import CORPUS, score
    corpus = json.loads(CORPUS.read_text(encoding='utf-8'))
    return {'source': str(source), 'source_page': 1, 'original_page': 2,
            'conversion': 'cached real raster-only Docling OCR',
            'scores': score(response, result, corpus['cases'][0], corpus, catalog)}


def main():
    report = {'scenario_metrics': scenario_metrics(), 'negative_metrics': negative_metrics()}
    try:
        report['scanned'] = scanned_metrics()
    except Exception as exc:
        report['scanned'] = {'blocked': type(exc).__name__}
    path = Path('artifacts/task008/metrics.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(path)
    return int(any(m['matched'] != m['expected'] for m in report['scenario_metrics'].values())
               or report['negative_metrics']['matched'] != report['negative_metrics']['expected']
               or 'blocked' in report['scanned']
               or not all(s['exact'] for s in report['scanned'].get('scores', {}).values()))


if __name__ == '__main__':
    raise SystemExit(main())
