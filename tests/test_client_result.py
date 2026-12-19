from dataclasses import replace
from decimal import Decimal
import json
from unittest.mock import patch

from tests.test_aggregation import AggregationTests


class ClientResultTests(AggregationTests):
    def test_pipeline_applies_sign_rule_at_one_stage(self):
        from pathlib import Path
        from spe_autoimport.extraction import extract_tables, reconstruct_compact_tables, _apply_observation_sign_rules
        from spe_autoimport.aggregation import aggregate_observations
        from spe_autoimport.mapping import MappingCatalog
        from tests.test_extraction import _raw_table, FakeProvider
        path = Path(self.temp.name) / 'single-sign.json'
        path.write_text(json.dumps({'accounts': [{'acc_nr': '1000', 'feature_nr': 'FROM_1'}],
            'approximate': [{'text': 'Destination', 'feature_nr': 'TO_1'}],
            'sign_rules': [{'source_feature_segment': 'FROM_', 'target_feature_segment': 'TO_', 'when': 'negative'}]}))
        catalog = MappingCatalog.load(path)
        tables = reconstruct_compact_tables({'document': {'tables': [
            _raw_table(('', 'Berichtsjahr 2018'), ('1000 Cash', '-5.10'))]}}, 2018)
        with patch('spe_autoimport.extraction._apply_observation_sign_rules', wraps=_apply_observation_sign_rules) as apply:
            response = extract_tables(tables, import_id='i', farm_id='f', reporting_year=2018,
                                      catalog=catalog, provider=FakeProvider())
            result = aggregate_observations(response, import_id='i', catalog=catalog)
            catalog.validate_import_result(result)
            payload = result.to_client_dict()
            self.assertEqual(apply.call_count, 1)
        self.assertEqual(payload['feature_level'][0]['feature'], 'TO_1')
        self.assertEqual(payload['feature_level'][0]['value'], Decimal('5.10'))
        self.assertEqual(payload['feature_level'][0]['source'][0]['amount'], '5.10')
        self.assertEqual(result.observations[0].raw_amount, '-5.10')

    def test_clean_and_review_groups_and_sources(self):
        a = replace(self.obs(amount="23"), raw_label="123 Maschinen", column_header="31.12.2023")
        b = replace(self.obs("b", "1001", "-12"), raw_label="124 Apparate", column_header="31.12.2023")
        result = self.run_aggregation(a, b)
        output = result.to_client_dict()
        self.assertEqual(output['feature_level'][0]['value'], Decimal('11'))
        self.assertEqual([s['amount'] for s in output['feature_level'][0]['source']], ['23', '-12'])
        self.assertNotIn('amount', result.to_dict()['features'][0])
        flagged = replace(a, needs_review=True, review_reasons=('OCR uncertain',))
        output = self.run_aggregation(flagged, b).to_client_dict()['feature_level']
        self.assertEqual([f['value'] for f in output], [Decimal('23'), Decimal('-12')])
        self.assertTrue(output[0]['needs_review'])
        self.assertNotIn('needs_review', output[1])

    def test_final_reduction_ignores_period_after_mapping(self):
        from pathlib import Path
        from spe_autoimport.contracts import ColumnRole
        from spe_autoimport.mapping import MappingCatalog
        path = Path(self.temp.name) / 'periods.json'
        path.write_text(json.dumps({'accounts': [{'acc_nr': '1000', 'feature_nr': 'F'},
            {'acc_nr': '1001', 'feature_nr': 'F', 'type': 'previous'}], 'approximate': []}))
        catalog = MappingCatalog.load(path)
        result = self.run_aggregation(self.obs(amount='23'), replace(self.obs('b', '1001', '-12'),
            column_role=ColumnRole.PREVIOUS, year=2024, column_header='Vorjahr'), catalog=catalog)
        catalog.validate_import_result(result)
        self.assertEqual(result.to_client_dict()['feature_level'][0]['value'], Decimal('11'))

    def test_cross_period_total_is_not_reduced(self):
        from pathlib import Path
        from spe_autoimport.contracts import ColumnRole, RowKind
        from spe_autoimport.mapping import MappingCatalog
        path = Path(self.temp.name) / 'overlap.json'
        path.write_text(json.dumps({'accounts': [{'acc_nr': '1000', 'feature_nr': 'F'},
            {'acc_nr': '1001', 'feature_nr': 'F', 'type': 'previous'}], 'approximate': []}))
        catalog = MappingCatalog.load(path)
        total = replace(self.obs('b', '1001'), column_role=ColumnRole.PREVIOUS, row_kind=RowKind.TOTAL)
        entries = self.run_aggregation(self.obs(), total, catalog=catalog).to_client_dict()['feature_level']
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(entry.get('needs_review') for entry in entries))

    def test_unmapped_and_missing_values_and_decimal_json(self):
        result = self.run_aggregation(self.obs(amount='0.10'), self.obs('b', '1001', '0.20'),
                                      replace(self.obs('unknown', '9999', None), raw_amount='?', needs_review=True,
                                              review_reasons=('Unreadable amount',)))
        payload = json.loads(result.to_client_json(), parse_float=Decimal)
        self.assertEqual(payload['feature_level'][0]['value'], Decimal('0.30'))
        self.assertIsNone(payload['observation_level'][0]['value'])
        self.assertTrue(payload['observation_level'][0]['needs_review'])
        self.assertIn('raw_amount', payload['observation_level'][0]['source'][0])

    def test_missing_original_amount_cannot_be_serialized_as_unreadable_text(self):
        result = self.run_aggregation(self.obs('unknown', '9999', None))
        with self.assertRaisesRegex(ValueError, 'no original text'):
            result.to_client_dict()

    def test_reduction_never_applies_sign_rules(self):
        with patch('spe_autoimport.extraction._apply_observation_sign_rules', side_effect=AssertionError('second application')):
            from spe_autoimport.aggregation import aggregate_observations
            from spe_autoimport.contracts import ExtractionResponse, SoftwareEvidence
            response = ExtractionResponse(self.catalog.identity.version, SoftwareEvidence(detected_software='test'), (), (self.obs(),), False)
            aggregate_observations(response, import_id='i', catalog=self.catalog).to_client_dict()
