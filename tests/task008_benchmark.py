"""Selected-source benchmark: python -m tests.task008_benchmark [--live].

Live explicitly incurs Docling/OpenAI work; no fake provider is used in that mode.
Reports are private under artifacts/. Each failed stage remains a failure.
"""
import argparse
import json
from dataclasses import replace
from pathlib import Path

from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog
from tests.test_extraction import FakeProvider, _raw_table

CORPUS = Path(__file__).parent / 'fixtures/task008-corpus.json'


def score(response, result, case, corpus, catalog):
    checks = {'extraction': [], 'mapping': [], 'features': []}
    for period, feature in corpus['features'].items():
        observations = [o for o in response.observations
                        if o.account_nr == corpus['account'] and o.column_role.value == period]
        checks['extraction'].append(len(observations) == 1 and
                                    str(observations[0].normalized_amount) == case[period] and
                                    bool(observations[0].source_refs))
        entries = {e.entry_ref: e for e in catalog.accounts}
        checks['mapping'].append(len(observations) == 1 and bool(observations[0].mapping_entry_refs) and
            all(entries[r].feature_nr == feature for r in observations[0].mapping_entry_refs))
        values = [str(f["value"]) for f in result.to_client_dict()["feature_level"] if f["feature"] == feature]
        checks['features'].append(values == [case[period]])
    return {stage: {'matched': sum(values), 'expected': len(values), 'exact': all(values)}
            for stage, values in checks.items()}


def evaluate(case, corpus, live=False, cached=False):
    catalog = MappingCatalog.load_authoritative()
    versions = []
    if live or cached:
        from tests.integration_cache import docling_artifact, CachedOpenAIProvider, pdf_artifact_dir, _matches_pdf_artifact
        import hashlib
        source = Path('tests/data/abschluesse') / case['pdf']
        directory = pdf_artifact_dir(source)
        if cached:
            path = directory / f'{source.stem}.docling.json'
            if not _matches_pdf_artifact(path, hashlib.sha256(source.read_bytes()).hexdigest()):
                raise ValueError('Matching cached conversion required; use --live explicitly')
        else:
            path = docling_artifact(source, refresh=True)
        artifact = json.loads(path.read_text(encoding='utf-8'))

        def offline_provider():
            raise ValueError('Matching cached API response required; use --live explicitly')

        kwargs = {'provider_factory': offline_provider} if cached else {}
        underlying = CachedOpenAIProvider(directory / 'api', refresh=live, **kwargs)
    else:
        artifact = {'document': {'tables': [_raw_table(tuple(case['headers']), tuple(case['row']))]}}
        underlying = FakeProvider()

    class Recorder:
        def complete(self, request, **kwargs):
            versions.append(request.prompt_version)
            return underlying.complete(request, **kwargs)

    response = extract_tables(reconstruct_compact_tables(artifact, case['year']),
        import_id='task008', farm_id='benchmark', reporting_year=case['year'],
        catalog=catalog, provider=Recorder())
    catalog.validate_extraction_response(response)
    # The oracle covers account 1000 only. Whole-import features also contain
    # other cash accounts, so comparing those totals to Kasse would be invalid.
    selected = replace(response, observations=tuple(o for o in response.observations
                                                   if o.account_nr == corpus['account']))
    selected_result = aggregate_observations(selected, import_id='task008', catalog=catalog)
    result = aggregate_observations(response, import_id='task008', catalog=catalog)
    catalog.validate_import_result(result)
    return {'scores': score(response, selected_result, case, corpus, catalog),
            'feature_scope': 'account-1000 contributions only; whole-import totals unscored',
            'needs_review': result.needs_review, 'prompt_versions': sorted(set(versions)),
            'extraction': response.to_dict(), 'result': result.to_dict()}


def main():
    parser = argparse.ArgumentParser(__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--live', action='store_true')
    modes.add_argument('--cached', action='store_true', help='re-evaluate existing artifacts without conversion or API calls')
    parser.add_argument('--pdf', help='restrict to a corpus PDF filename')
    args = parser.parse_args()
    corpus = json.loads(CORPUS.read_text(encoding='utf-8'))
    cases = [c for c in corpus['cases'] if args.pdf is None or c['pdf'] == args.pdf]
    if not cases:
        parser.error('No corpus case selected')
    mode = 'live' if args.live else 'cached' if args.cached else 'synthetic-cell-replay'
    report = {'mode': mode, 'cases': []}
    for case in cases:
        try:
            evidence = evaluate(case, corpus, args.live, args.cached)
        except Exception as exc:
            # Do not persist provider exception text, which could contain private data.
            evidence = {'error_type': type(exc).__name__, 'status': 'blocked'}
        report['cases'].append({'source': case, **evidence})
    suffix = '-' + Path(args.pdf).stem if args.pdf else ''
    output = Path('artifacts/task008') / (mode + suffix + '.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print(output)
    return int(any('error_type' in c or not all(s['exact'] for s in c['scores'].values())
                   for c in report['cases']))


if __name__ == '__main__':
    raise SystemExit(main())
