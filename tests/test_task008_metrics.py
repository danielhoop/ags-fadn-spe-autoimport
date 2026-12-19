import json
import unittest

from tests.task008_metrics import negative_metrics, scenario_metrics, scanned_metrics
from tests.task008_coverage import FIXTURE, approximate_case


class MetricsTests(unittest.TestCase):
    def test_synthetic_scenarios(self):
        for name, score in scenario_metrics().items():
            with self.subTest(stage=name):
                self.assertGreater(score['expected'], 0)
                self.assertEqual(score['matched'], score['expected'])

    def test_negative_and_period_cases(self):
        score = negative_metrics()
        self.assertEqual(score['matched'], score['expected'])

    def test_all_approximate_oracle_contracts(self):
        cases = json.loads(FIXTURE.read_text(encoding='utf-8'))['cases']
        for case in cases:
            with self.subTest(case=case['id']):
                result = approximate_case(case)
                for key in ('extraction_exact', 'approximate_route_exact', 'selected_features_exact'):
                    self.assertTrue(result[key])

