"""Synthetic benchmark coverage; --live-api measures real model semantics.

Without that flag results measure injected-response pipeline contracts only.
No synthetic case is represented as observed in a source PDF.
"""
import argparse
import json
from pathlib import Path

from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog
from tests.test_extraction import FakeProvider, _raw_table

FIXTURE = Path(__file__).parent / 'fixtures/task008-approximate.json'


def reviewed_pinus_case(provider):
    fixture = json.loads(Path('tests/fixtures/task007-investment-reviewed.json').read_text(encoding='utf-8'))
    rows = fixture['rows']
    raw = _raw_table(tuple(fixture['headers']), tuple(rows[0]), extra_rows=tuple(map(tuple, rows[1:])))
    catalog = MappingCatalog.load_authoritative()
    response = extract_tables(reconstruct_compact_tables({'document': {'tables': [raw]}}, fixture['reporting_year']),
        import_id='reviewed-pinus', farm_id='fixture', reporting_year=fixture['reporting_year'],
        catalog=catalog, provider=provider)
    result = aggregate_observations(response, import_id='reviewed-pinus', catalog=catalog)
    rules = [d for d in response.diagnostics if d.code == 'sign_rule_applied']
    return {'source': 'Pinus.pdf page 8, investment Mobile Sachanlagen; synthetic reconstruction',
            'extraction_exact': any(d.details.get('source_amount') == '-53000.00' for d in rules),
            'approximate_route_exact': any(d.details.get('source_feature') == fixture['semantic_feature'] for d in rules),
            'selected_features_exact': {f["feature"]: str(f["value"]) for f in result.to_client_dict()["feature_level"]} == fixture['expected_after_configured_sign_rule'],
            'needs_review': result.needs_review, 'prompt_version': 'approximate-matching/v2'}


def approximate_case(case, provider=None):
    catalog = MappingCatalog.load_authoritative()
    if case['entry_ref']:
        entry = catalog.approximate_entry(case['entry_ref'])
        assert entry.feature_nr == case['feature'], 'Oracle must name production entry'
    raw = _raw_table(('', 'Berichtsjahr 2018', 'Vorjahr 2017'),
                     (case['label'], case['amount'], '999.00'))
    versions = []
    underlying = provider or FakeProvider(lambda request: {'matches': [{
        'row': 1, 'feature': case['feature'], 'candidates': case['candidates'],
        'kind': 'detail', 'reason': 'Injected synthetic oracle response.'}]})

    class Recorder:
        def complete(self, request, **kwargs):
            versions.append(request.prompt_version)
            assert request.prompt_version == 'approximate-matching/v2'
            assert case['label'] in request.input_data['lines']
            assert '999.00' not in request.input_data['lines']
            assert '/approximate/' not in str(request.input_data)
            assert 'sign_rules' not in request.instructions
            return underlying.complete(request, **kwargs)

    response = extract_tables(reconstruct_compact_tables({'document': {'tables': [raw]}}, 2018),
        import_id='synthetic-008', farm_id='synthetic', reporting_year=2018,
        catalog=catalog, provider=Recorder())
    catalog.validate_extraction_response(response)
    result = aggregate_observations(response, import_id='synthetic-008', catalog=catalog)
    observations = response.observations
    extracted = len(observations) == 1 and str(observations[0].normalized_amount) == case['amount']
    if case['feature']:
        mapped = len(observations) == 1 and observations[0].mapping_entry_refs == (case['entry_ref'],)
        final = [(f["feature"], str(f["value"])) for f in result.to_client_dict()["feature_level"]] == [(case['feature'], case['amount'])]
    else:
        mapped = bool(observations) and all(not o.mapping_entry_refs and o.needs_review for o in observations)
        final = not result.features and result.needs_review
    return {'id': case['id'], 'evidence': case['evidence'], 'extraction_exact': extracted,
            'approximate_route_exact': mapped, 'selected_features_exact': final,
            'needs_review': result.needs_review, 'prompt_versions': versions}


def main():
    parser = argparse.ArgumentParser(__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--live-api', action='store_true')
    modes.add_argument('--cached-api', action='store_true')
    parser.add_argument('--reviewed-pinus', action='store_true', help='evaluate the source-transcribed Pinus investment case')
    args = parser.parse_args()
    provider = None
    if args.live_api or args.cached_api:
        from tests.integration_cache import CachedOpenAIProvider
        def offline():
            raise ValueError('Missing cached response; --live-api required')
        kwargs = {'provider_factory': offline} if args.cached_api else {}
        cache_dir = 'pinus-reviewed-api' if args.reviewed_pinus else 'synthetic-api'
        provider = CachedOpenAIProvider(Path('artifacts/task008') / cache_dir, refresh=args.live_api, **kwargs)
    if args.reviewed_pinus:
        if provider is None:
            parser.error('--reviewed-pinus requires --live-api or --cached-api')
        result = reviewed_pinus_case(provider)
        path = Path('artifacts/task008/pinus-reviewed-evaluation.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2), encoding='utf-8')
        print(path)
        return int(not all(result[k] for k in ('extraction_exact', 'approximate_route_exact', 'selected_features_exact')))
    cases = json.loads(FIXTURE.read_text(encoding='utf-8'))['cases']
    report = {'mode': 'cached-model-synthetic-input' if args.cached_api else 'live-model-synthetic-input' if args.live_api else 'injected-response-contracts',
              'cases': [approximate_case(c, provider) for c in cases]}
    path = Path('artifacts/task008') / ('approximate-cached.json' if args.cached_api else 'approximate-live.json' if args.live_api else 'approximate-contracts.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(path)
    return int(any(not all(c[k] for k in ('extraction_exact', 'approximate_route_exact', 'selected_features_exact'))
                   for c in report['cases']))


if __name__ == '__main__':
    raise SystemExit(main())
