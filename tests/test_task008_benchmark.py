"""Independent source oracles and benchmark failure detection."""
import copy
import json
import unittest

from tests.task008_benchmark import CORPUS, evaluate


class BenchmarkTests(unittest.TestCase):
    def test_selected_source_replays(self):
        corpus = json.loads(CORPUS.read_text(encoding='utf-8'))
        for case in corpus['cases']:
            with self.subTest(pdf=case['pdf']):
                evidence = evaluate(case, corpus)
                for stage in ('extraction', 'mapping', 'features'):
                    self.assertEqual(evidence['scores'][stage],
                                     {'matched': 2, 'expected': 2, 'exact': True})
                self.assertEqual(evidence['prompt_versions'], [])

    def test_source_oracle_detects_column_decimal_and_duplicate_errors(self):
        corpus = json.loads(CORPUS.read_text(encoding='utf-8'))
        case = corpus['cases'][0]
        for values in ((case['row'][2], case['row'][1]),
                       ("27'352.50", case['row'][2]),
                       ("5'470.50", case['row'][2])):
            changed = copy.deepcopy(case)
            changed['row'][1:] = values
            evidence = evaluate(changed, corpus)
            self.assertFalse(evidence['scores']['extraction']['exact'])
            self.assertFalse(evidence['scores']['features']['exact'])
            self.assertTrue(evidence['scores']['mapping']['exact'])
