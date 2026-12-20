"""Source-transcribed amounts; provider responses and negative cases are synthetic."""
import json
from pathlib import Path
import unittest

from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables
from spe_autoimport.mapping import MappingCatalog
from tests.test_extraction import _raw_table, FakeProvider


class ReviewedSourceTests(unittest.TestCase):
    def test_pinus_investment_context_and_disposal_confusion(self):
        fixture = json.loads(Path('tests/fixtures/task007-investment-reviewed.json').read_text(encoding='utf-8'))
        rows = fixture['rows']
        artifact = {'document': {'tables': [_raw_table(
            tuple(fixture['headers']), tuple(rows[0]),
            extra_rows=tuple(tuple(row) for row in rows[1:]))]}}
        catalog = MappingCatalog.load_authoritative()
        tables = reconstruct_compact_tables(artifact, fixture['reporting_year'])

        def run(feature):
            def respond(request):
                lines = request.input_data['lines']
                self.assertIn("3 Mobile Sachanlagen -53'000.00", lines)
                self.assertLess(lines.index('Investitionen'), lines.index('3 Mobile'))
                self.assertGreater(lines.index('Desinvestitionen'), lines.index('3 Mobile'))
                self.assertNotIn("-68'000.00", lines)
                return {'matches': [{'row': fixture['value_row'], 'feature': feature,
                    'candidates': [feature], 'kind': 'detail',
                    'reason': 'Synthetic provider response for reviewed source.'}]}
            response = extract_tables(tables, import_id='i', farm_id='f',
                reporting_year=fixture['reporting_year'], catalog=catalog, provider=FakeProvider(respond))
            catalog.validate_extraction_response(response)
            result = aggregate_observations(response, import_id='i', catalog=catalog)
            catalog.validate_import_result(result)
            return response, {item["feature"]: str(item["value"]) for item in result.to_client_dict()["feature_level"]}

        response, actual = run(fixture['semantic_feature'])
        self.assertEqual(actual, fixture['expected_after_configured_sign_rule'])
        rule = next(d for d in response.diagnostics if d.code == 'sign_rule_applied')
        self.assertEqual(rule.details['source_feature'], fixture['semantic_feature'])
        self.assertEqual(rule.details['source_amount'], '-53000.00')
        self.assertEqual(rule.details['target_amount'], '53000.00')
        # A real, active ID passes structural validation but fails the reviewed
        # semantic oracle: direct disposal selection skips investment sign routing.
        confused, wrong = run(fixture['confused_feature'])
        self.assertFalse(any(d.code == 'sign_rule_applied' for d in confused.diagnostics))
        self.assertEqual(wrong, {fixture['confused_feature']: '-53000.00'})
        self.assertNotEqual(wrong, fixture['expected_after_configured_sign_rule'])

    def test_pinus_account_periods(self):
        fixture = json.loads(Path('tests/fixtures/task007-reviewed.json').read_text(encoding='utf-8'))
        artifact = {'status': 'succeeded', 'document': {'tables': [
            _raw_table(tuple(fixture['headers']), tuple(fixture['row']))]}}
        catalog = MappingCatalog.load_authoritative()
        response = extract_tables(reconstruct_compact_tables(artifact, 2019), import_id='i',
                                  farm_id='f', reporting_year=2019, catalog=catalog,
                                  provider=FakeProvider())
        result = aggregate_observations(response, import_id='i', catalog=catalog)
        self.assertEqual({item["feature"]: str(item["value"]) for item in result.to_client_dict()["feature_level"]}, fixture['expected'])


