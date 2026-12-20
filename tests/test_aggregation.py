"""Synthetic aggregation cases; production mapping is tested separately."""
from dataclasses import replace
from decimal import Decimal, localcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from spe_autoimport.aggregation import aggregate_observations
from spe_autoimport.extraction import _apply_observation_sign_rules
from spe_autoimport.contracts import (
    ColumnRole, ExtractionResponse, MappingMethod, Observation, RowKind,
    SoftwareEvidence, SourceReference, ReviewDiagnostic, validate_json,
)
from spe_autoimport.mapping import MappingCatalog, MappingReferenceError


class AggregationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "mapping.json"
        path.write_text(json.dumps({
            "accounts": [{"acc_nr": str(n), "feature_nr": "F"} for n in range(1000, 1004)],
            "approximate": [{"text": "Assets", "feature_nr": "A"},
                            {"text": "Assets alternative", "feature_nr": "A"},
                            {"text": "Account total", "feature_nr": "F"}],
        }), encoding="utf-8")
        self.catalog = MappingCatalog.load(path)

    def obs(self, ident="a", account="1000", amount="1.10", **kwargs):
        return Observation(
            observation_id=ident, account_nr=account, raw_label=account or "Assets",
            section_heading=None, column_header="Berichtsjahr", column_role=ColumnRole.CURRENT,
            year=2025, raw_amount=amount, normalized_amount=amount,
            source_refs=(SourceReference(ident, cell_id=ident),),
            mapping_method=MappingMethod.ACCOUNT if account else MappingMethod.APPROXIMATE,
            row_kind=RowKind.DETAIL, **kwargs)

    def approximate(self, ident="a", ref="/approximate/0", **kwargs):
        return self.obs(ident, None, mapping_entry_refs=(ref,), proposed_entry_ref=ref,
                        candidate_entry_refs=(ref,), match_reason="Source label matches Assets.", **kwargs)

    def run_aggregation(self, *observations, catalog=None, diagnostics=()):
        catalog = catalog or self.catalog
        response = ExtractionResponse(
            mapping_version=catalog.identity.version, software=SoftwareEvidence(detected_software="fixture"),
            column_classifications=(), observations=observations,
            needs_review=any(d.needs_review for d in diagnostics) or any(o.needs_review for o in observations),
            diagnostics=diagnostics)
        transformed, found = _apply_observation_sign_rules(response.observations, catalog)
        response = replace(response, observations=transformed, diagnostics=(*diagnostics, *found))
        result = aggregate_observations(response, import_id="test", catalog=catalog)
        validate_json(result.to_dict(), "final-result")
        return result

    def test_authoritative_periods(self):
        catalog = MappingCatalog.load_authoritative()
        result = self.run_aggregation(self.obs(), replace(self.obs("b"), column_role=ColumnRole.PREVIOUS, year=2024), catalog=catalog)
        self.assertEqual({f["feature"]: f["value"] for f in result.to_client_dict()["feature_level"]},
                         {"P410_1100_21000": Decimal("1.10"), "P410_1020_21000": Decimal("1.10")})
        self.assertTrue(all(f.mapping_entry_refs and f.observation_ids for f in result.features))

    def test_exact_signed_zero_and_context_independence(self):
        with localcontext() as context:
            context.prec = 3
            result = self.run_aggregation(self.obs(amount="123456789012345678901234567890.12"),
                self.obs("b", "1001", "-0.11"), self.obs("c", "1002", "0"))
        self.assertEqual(result.to_client_dict()["feature_level"][0]["value"], Decimal("123456789012345678901234567890.01"))

    def test_missing_is_not_zero_or_partial_sum(self):
        for items in [(replace(self.obs(amount=None), raw_amount=""),),
                      (self.obs(), replace(self.obs("b", "1001", None), raw_amount=""))]:
            result = self.run_aggregation(*items)
            self.assertTrue(all(f.get("needs_review") for f in result.to_client_dict()["feature_level"]))
            self.assertTrue(result.needs_review)

    def test_repeated_accounts_equal_and_conflicting_across_pages(self):
        for amount in ("1.10", "9.99"):
            result = self.run_aggregation(self.obs(), self.obs("page2", amount=amount))
            self.assertTrue(all(f.get("needs_review") for f in result.to_client_dict()["feature_level"]))
            self.assertTrue(result.needs_review)

    def test_distinct_approximate_details_and_approximate_only_feature(self):
        a = self.approximate()
        b = replace(self.approximate("b"), raw_label="Other asset")
        result = self.run_aggregation(a, b)
        self.assertEqual(result.to_client_dict()["feature_level"][0]["value"], Decimal("2.20"))
        self.assertEqual(result.observations[0].mapping_method, MappingMethod.APPROXIMATE)
        self.assertEqual(result.features[0].mapping_entry_refs, ("/approximate/0",))

    def test_approximate_mismatch_ambiguous_numbered_unknown_and_other(self):
        a = self.approximate()
        cases = [replace(a, column_role=ColumnRole.PREVIOUS),
                 replace(a, candidate_entry_refs=("/approximate/0", "/approximate/1")),
                 self.obs(account="9999"),
                 replace(self.obs(), column_role=ColumnRole.OTHER, year=None),
                 replace(a, raw_label="9999 Assets"), replace(a, match_reason=None)]
        for item in cases:
            with self.subTest(item=item):
                result = self.run_aggregation(item)
                self.assertFalse(result.features)
                self.assertTrue(result.needs_review)
                self.assertEqual(result.observations, (item,))

    def test_total_detail_and_explicit_overlap_are_unresolved(self):
        total = replace(self.approximate("t", "/approximate/2"), row_kind=RowKind.TOTAL)
        cases = [(self.obs(), total),
                 (self.obs(), replace(self.obs("b", "1001"), row_kind=RowKind.SUBTOTAL)),
                 (replace(self.obs(), suspected_overlap_ids=("other-page",)),)]
        for items in cases:
            result = self.run_aggregation(*items)
            self.assertTrue(all(f.get("needs_review") for f in result.to_client_dict()["feature_level"]))
            self.assertTrue(result.needs_review)

    def test_source_cells_cannot_be_counted_twice(self):
        a = self.obs()
        b = replace(self.obs("b", "1001"), source_refs=a.source_refs)
        self.assertTrue(all(f.get("needs_review") for f in self.run_aggregation(a, b).to_client_dict()["feature_level"]))

    def test_deterministic_and_carries_diagnostics_and_raw_evidence(self):
        diagnostic = ReviewDiagnostic(code="source_warning", message="Original diagnostic")
        a = self.run_aggregation(self.obs(), diagnostics=(diagnostic,))
        b = self.run_aggregation(self.obs(), diagnostics=(diagnostic,))
        self.assertEqual(a.to_dict(), b.to_dict())
        self.assertEqual(a.diagnostics[0], diagnostic)
        self.assertEqual(a.observations[0].raw_amount, "1.10")

    def test_mapping_version_mismatch_is_rejected(self):
        response = ExtractionResponse(mapping_version="0" * 64, software=SoftwareEvidence(),
            column_classifications=(), observations=(), needs_review=True)
        with self.assertRaises(MappingReferenceError):
            aggregate_observations(response, import_id="test", catalog=self.catalog)

    def test_sign_rules_apply_once_and_retain_source_diagnostic(self):
        path = Path(self.temp.name) / "sign.json"
        path.write_text(json.dumps({"accounts": [{"acc_nr": "1000", "feature_nr": "FROM_1"}],
            "approximate": [{"text": "Destination", "feature_nr": "TO_1"}],
            "sign_rules": [{"source_feature_segment": "FROM_", "target_feature_segment": "TO_", "when": "negative"}]}))
        catalog = MappingCatalog.load(path)
        item = replace(self.obs(amount="-5.10"), mapping_entry_refs=("/accounts/0",))
        result = self.run_aggregation(item, catalog=catalog)
        self.assertEqual(result.features[0].feature_nr, "TO_1")
        self.assertEqual(result.to_client_dict()["feature_level"][0]["value"], Decimal("5.10"))
        self.assertEqual(result.observations[0].raw_amount, "-5.10")
        again = self.run_aggregation(*result.observations, catalog=catalog, diagnostics=result.diagnostics)
        self.assertEqual(result.to_dict(), again.to_dict())
        catalog.validate_import_result(result)
        for amount in ("0", "5.10"):
            unchanged = self.run_aggregation(replace(item, raw_amount=amount, normalized_amount=amount), catalog=catalog)
            self.assertEqual(unchanged.features[0].feature_nr, "FROM_1")
            self.assertEqual(unchanged.to_client_dict()["feature_level"][0]["value"], Decimal(amount))

    def test_ambiguous_negative_approximate_is_not_transformed_or_counted(self):
        path = Path(self.temp.name) / "ambiguous-sign.json"
        path.write_text(json.dumps({"accounts": [], "approximate": [
            {"text": "Source", "feature_nr": "FROM_1"},
            {"text": "Alternative", "feature_nr": "OTHER"},
            {"text": "Destination", "feature_nr": "TO_1"}],
            "sign_rules": [{"source_feature_segment": "FROM_", "target_feature_segment": "TO_", "when": "negative"}]}), encoding="utf-8")
        catalog = MappingCatalog.load(path)
        item = replace(self.approximate(amount="-5"), candidate_entry_refs=("/approximate/0", "/approximate/1"))
        result = self.run_aggregation(item, catalog=catalog)
        self.assertFalse(result.features)
        self.assertTrue(result.needs_review)
        self.assertEqual(result.observations, (item,))
        self.assertFalse(any(d.code == "sign_rule_applied" for d in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
