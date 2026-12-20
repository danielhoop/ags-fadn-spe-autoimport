"""Authoritative mapping loader, period rules, and lookup tests."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from spe_autoimport.contracts import ColumnRole
from spe_autoimport.contracts import (
    ExtractionResponse,
    FeatureResult,
    ImportResult,
    MappingIdentity,
    MappingMethod,
    Observation,
    SoftwareEvidence,
    SourceReference,
)
from spe_autoimport.mapping import (
    MappingCatalog,
    MappingLoadError,
    MappingReferenceError,
    default_mapping_path,
)


class AuthoritativeMappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = MappingCatalog.load_authoritative()

    def test_loads_both_real_production_arrays_and_records_file_identity(self) -> None:
        path = default_mapping_path()
        raw = path.read_bytes()
        source = json.loads(raw.decode("utf-8"))

        self.assertEqual(path.name, "account_mapping.json")
        self.assertEqual(path.parent.name, "data")
        self.assertEqual(self.catalog.identity.version, hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.catalog.identity.accounts_count, len(source["accounts"]))
        self.assertEqual(self.catalog.identity.approximate_count, len(source["approximate"]))
        self.assertEqual(len(self.catalog.accounts), len(source["accounts"]))
        self.assertEqual(len(self.catalog.approximate), len(source["approximate"]))
        self.assertGreater(len(self.catalog.accounts), 1000)
        self.assertTrue(self.catalog.approximate)
        self.assertEqual(self.catalog.accounts[0].entry_ref, "/accounts/0")
        self.assertEqual(self.catalog.approximate[0].entry_ref, "/approximate/0")
        self.assertFalse(any(item.severity.value == "error" for item in self.catalog.diagnostics))

    def test_current_and_previous_1000_are_distinct_mapping_relationships(self) -> None:
        current = self.catalog.lookup_account("1000")
        previous = self.catalog.lookup_account("1000", "previous")

        self.assertEqual(current.mapping_type, "current")
        self.assertEqual([entry.feature_nr for entry in current.entries], ["P410_1100_21000"])
        self.assertEqual([entry.feature_nr for entry in previous.entries], ["P410_1020_21000"])
        self.assertEqual(current.entries[0].mapping_type, "current")
        self.assertEqual(previous.entries[0].mapping_type, "previous")
        self.assertNotEqual(current.entries[0].entry_ref, previous.entries[0].entry_ref)

    def test_ambiguous_account_lookup_keeps_all_features_and_reports_refs(self) -> None:
        self.assertTrue(any(item.code == "ambiguous_account_mapping" for item in self.catalog.diagnostics))
        groups: dict[tuple[str, str], set[str]] = {}
        for entry in self.catalog.accounts:
            groups.setdefault((entry.acc_nr, entry.mapping_type), set()).add(entry.feature_nr)
        acc_nr, mapping_type = next(key for key, features in groups.items() if len(features) > 1)
        result = self.catalog.lookup_account(acc_nr, mapping_type)

        self.assertTrue(result.ambiguous)
        self.assertEqual(set(result.feature_nrs), groups[(acc_nr, mapping_type)])
        self.assertGreater(len(result.entries), 1)
        self.assertEqual(result.diagnostics[0].code, "ambiguous_account_mapping")
        self.assertEqual(
            result.diagnostics[0].details["entry_refs"],
            [entry.entry_ref for entry in result.entries],
        )

    def test_ambiguous_exact_observation_must_preserve_all_refs_and_request_review(self) -> None:
        lookup = self.catalog.lookup_account("2800", "previous")
        self.assertTrue(lookup.ambiguous)
        self.assertEqual(
            set(lookup.feature_nrs),
            {"P410_1020_81500", "P410_1020_81520"},
        )

        def response(refs: tuple[str, ...], needs_review: bool, reasons: tuple[str, ...]) -> ExtractionResponse:
            observation = Observation(
                observation_id="obs-2800-previous",
                account_nr="2800",
                raw_label="2800 account row",
                section_heading="Equity",
                column_header="Vorjahr",
                column_role=ColumnRole.PREVIOUS,
                year=2017,
                raw_amount="100.00",
                normalized_amount="100.00",
                source_refs=(SourceReference("cell-2800", cell_id="cell-2800"),),
                mapping_method=MappingMethod.ACCOUNT,
                mapping_entry_refs=refs,
                needs_review=needs_review,
                review_reasons=reasons,
            )
            return ExtractionResponse(
                mapping_version=self.catalog.identity.version,
                software=SoftwareEvidence("Synthetic system"),
                column_classifications=(),
                observations=(observation,),
                needs_review=needs_review,
                review_reasons=reasons,
            )

        selected_one = response((lookup.entries[0].entry_ref,), False, ())
        with self.assertRaisesRegex(MappingReferenceError, "preserve every mapping entry"):
            self.catalog.validate_extraction_response(selected_one)

        all_refs_without_review = response(
            tuple(entry.entry_ref for entry in lookup.entries),
            False,
            (),
        )
        with self.assertRaisesRegex(MappingReferenceError, "must set needs_review"):
            self.catalog.validate_extraction_response(all_refs_without_review)

        fully_reviewed = response(
            tuple(entry.entry_ref for entry in lookup.entries),
            True,
            ("Konto ist zwei Merkmalen zugeordnet.",),
        )
        self.catalog.validate_extraction_response(fully_reviewed)

    def test_configured_investment_sign_rule_covers_all_asset_categories(self) -> None:
        from decimal import Decimal
        for suffix in ("31000", "33000", "36000", "38000"):
            source = "P410_1041_" + suffix
            with self.subTest(feature=source):
                target, rule = self.catalog.apply_sign_rule(source, Decimal("-1.00"))
                self.assertEqual(target, "P410_1081_" + suffix)
                self.assertEqual(rule.entry_ref, "/sign_rules/0")
                self.assertEqual(self.catalog.apply_sign_rule(source, Decimal("0")), (source, None))
                self.assertEqual(self.catalog.apply_sign_rule(source, Decimal("1")), (source, None))
        self.assertEqual(self.catalog.apply_sign_rule("P410_1042_65100", Decimal("-1")),
                         ("P410_1042_65100", None))

    def test_sign_rules_validate_configuration_and_can_be_disabled(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "mapping.json"
            base = {"accounts": [], "approximate": [], "sign_rules": [
                {"source_feature_segment": "A", "target_feature_segment": "B", "when": "negative", "active": False}]}
            path.write_text(json.dumps(base), encoding="utf-8")
            catalog = MappingCatalog.load(path)
            from decimal import Decimal
            self.assertEqual(catalog.apply_sign_rule("A123", Decimal("-1")), ("A123", None))
            base["sign_rules"][0]["when"] = "unknown"
            path.write_text(json.dumps(base), encoding="utf-8")
            with self.assertRaises(MappingLoadError):
                MappingCatalog.load(path)

    def test_disabled_partner_income_rules_are_retained_but_not_usable(self) -> None:
        for account in ("2821", "2822", "2823"):
            with self.subTest(account=account):
                entries = [item for item in self.catalog.accounts if item.acc_nr == account]
                self.assertEqual(len(entries), 2)
                self.assertTrue(all(not item.active for item in entries))
                self.assertFalse(self.catalog.lookup_account(account, "current").entries)
                self.assertFalse(self.catalog.lookup_account(account, "previous").entries)
                self.assertFalse(self.catalog.lookup_account_periods(account).entries)

    def test_activation_defaults_true_and_invalid_values_are_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "mapping.json"
            path.write_text(json.dumps({"accounts": [
                {"acc_nr": "100", "feature_nr": "ACTIVE"},
                {"acc_nr": "101", "feature_nr": "INACTIVE", "active": False},
                {"acc_nr": "102", "feature_nr": "BAD", "active": "false"}],
                "approximate": [
                {"text": "active", "feature_nr": "F1"},
                {"text": "inactive", "feature_nr": "F2", "active": False},
                {"text": "invalid", "feature_nr": "F3", "active": "false"}]}), encoding="utf-8")
            catalog = MappingCatalog.load(path)
        self.assertTrue(catalog.lookup_account("100").entries[0].active)
        self.assertFalse(catalog.lookup_account("101").entries)
        self.assertFalse(catalog.lookup_account("102").entries)
        self.assertIsNone(catalog.approximate_entry("/approximate/1"))
        self.assertFalse(catalog.approximate_entries_for_feature("F2"))
        self.assertEqual(catalog.feature_universe, frozenset({"ACTIVE", "F1"}))
        self.assertEqual({d.details["entry_ref"] for d in catalog.diagnostics if d.severity.value == "error"},
                         {"/accounts/2", "/approximate/2"})

    def test_private_expense_accounts_use_supported_p530_features(self) -> None:
        features = {"2850": "25000", "2851": "21000", "2852": "22000", "2853": "23000",
                    "2854": "25000", "2855": "25000", "2856": "25000"}
        for account, suffix in features.items():
            with self.subTest(account=account):
                entries = self.catalog.lookup_account(account, "current").entries
                self.assertEqual([entry.feature_nr for entry in entries], ["P530_1120_" + suffix])
                self.assertFalse(self.catalog.lookup_account(account, "previous").entries)

    def test_private_income_accounts_use_configured_features(self) -> None:
        cases = (("2820", "current", "P530_1120_13013"),
                 ("2824", "current", "P530_1120_18300"))
        for account, period, feature in cases:
            with self.subTest(account=account, period=period):
                entries = self.catalog.lookup_account(account, period).entries
                self.assertEqual([entry.feature_nr for entry in entries], [feature])
        self.assertFalse(self.catalog.lookup_account("2820", "previous").entries)
        self.assertFalse(self.catalog.lookup_account("2824", "previous").entries)
        self.assertFalse(any(entry.mapping_type == "previous" and entry.feature_nr.startswith("P530_V1120")
                             for entry in (*self.catalog.accounts, *self.catalog.approximate)))

    def test_private_flows_use_features_from_the_feature_extract(self) -> None:
        entries = {item.text: item.feature_nr for item in self.catalog.approximate}
        expected = {
            "Einlagen aus dem Privatverm\u00f6gen": "P410_1100_82110",
            "Auszahlungen ins Privatverm\u00f6gen": "P410_1100_82510",
            "Privatverbrauch": "P100_1100_62000",
            "Privates Nebeneinkommen": "P530_1120_13013",
        }
        feature_extract = (Path(__file__).parent / "data" / "Merkmale_Extrakt.txt").read_text(encoding="utf-8")
        for text, feature in expected.items():
            with self.subTest(text=text):
                self.assertEqual(entries[text], feature)
                self.assertIn(feature + "\t", feature_extract)

    def test_requested_aliases_share_the_original_candidate_reference(self) -> None:
        expected = {
            "Investitionen in Finanzanlagen": "P410_1041_31000",
            "Investitionen in mobilen Sachanlagen": "P410_1041_33000",
            "Investitionen in immobilen Sachanlagen": "P410_1041_36000",
            "Aufnahme von anderen langfristigen Verbindlichkeiten": "P410_1042_65100",
            "R\u00fcckzahlungen von anderen langfristigen Verbindlichkeiten": "P410_1082_65100",
            "Einzahlungen aus dem Privatverm\u00f6gen": "P410_1100_82110",
            "Lohneinkommen": "P530_1120_13013",
        }
        for alias, feature in expected.items():
            with self.subTest(alias=alias):
                entries = [entry for entry in self.catalog.approximate if alias in entry.aliases]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0].feature_nr, feature)
                self.assertIn(alias, entries[0].to_dict()["aliases"])

    def test_invalid_alias_lists_are_reported(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "mapping.json"
            path.write_text(json.dumps({"accounts": [], "approximate": [
                {"text": "Bad type", "feature_nr": "F1", "aliases": "one"},
                {"text": "Blank", "feature_nr": "F2", "aliases": [""]},
                {"text": "Duplicate", "feature_nr": "F3", "aliases": ["same", "same"]},
                {"text": "Legacy", "feature_nr": "F4"},
            ]}), encoding="utf-8")
            catalog = MappingCatalog.load(path)
        self.assertEqual([entry.feature_nr for entry in catalog.approximate], ["F4"])
        self.assertEqual(catalog.approximate[0].aliases, ())
        self.assertEqual(sum(d.code == "invalid_approximate_mapping_entry" for d in catalog.diagnostics), 3)

    def test_approximate_candidates_are_catalogued_and_can_supply_new_features(self) -> None:
        self.assertTrue(self.catalog.approximate_only_features)
        feature_nr = next(iter(self.catalog.approximate_only_features))
        entries = self.catalog.approximate_entries_for_feature(feature_nr)
        self.assertTrue(entries)
        self.assertTrue(all(entry.feature_nr == feature_nr for entry in entries))
        self.assertIn(feature_nr, self.catalog.feature_universe)
        self.assertNotIn(feature_nr, {entry.feature_nr for entry in self.catalog.accounts})
        self.catalog.validate_feature_universe([feature_nr])
        with self.assertRaises(MappingReferenceError):
            self.catalog.validate_feature_universe(["not-in-either-mapping-array"])

        entry = entries[0]
        period = ColumnRole(entry.mapping_type)
        observation = Observation(
            observation_id="obs-approx-only",
            account_nr=None,
            raw_label=entry.text,
            section_heading=None,
            column_header="Berichtsjahr",
            column_role=period,
            year=2018 if period is ColumnRole.CURRENT else 2017,
            raw_amount="1.00",
            normalized_amount="1.00",
            source_refs=(SourceReference("cell-approx-only", cell_id="cell-approx-only"),),
            mapping_method=MappingMethod.APPROXIMATE,
            proposed_entry_ref=entry.entry_ref,
            candidate_entry_refs=(entry.entry_ref,),
            match_reason="The synthetic source label matches the candidate exactly.",
        )
        result = ImportResult(
            import_id="approx-only-feature",
            mapping=self.catalog.identity,
            status="succeeded",
            software=SoftwareEvidence(),
            features=(
                FeatureResult(
                    feature_nr,
                    period,
                    (observation.observation_id,),
                    (entry.entry_ref,),
                ),
            ),
            observations=(observation,),
            diagnostics=(),
            needs_review=True,
            review_reasons=("Software identification is unavailable; shared mappings remain usable.",),
        )
        self.catalog.validate_import_result(result)

    def test_missing_type_defaults_current_and_invalid_types_get_entry_diagnostics(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "mapping.json"
            path.write_text(
                json.dumps(
                    {
                        "accounts": [
                            {"acc_nr": "A-01", "feature_nr": "FEATURE-CURRENT"},
                            {"acc_nr": "A-01", "feature_nr": "FEATURE-PREVIOUS", "type": "previous"},
                            {"acc_nr": "BAD", "feature_nr": "FEATURE-BAD", "type": "prior"},
                            {"feature_nr": "FEATURE-MISSING-ACCOUNT"},
                        ],
                        "approximate": [
                            {"text": "Capital purchase", "feature_nr": "APPROX-ONLY"},
                            {"text": "Prior capital purchase", "feature_nr": "APPROX-PREVIOUS", "type": "previous"},
                            {"text": "Bad period", "feature_nr": "APPROX-BAD", "type": "prior"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            catalog = MappingCatalog.load(path)

        self.assertEqual(catalog.lookup_account("A-01").entries[0].mapping_type, "current")
        self.assertFalse(catalog.lookup_account("A-01").entries[0].type_was_explicit)
        self.assertEqual(catalog.lookup_account("A-01", "previous").entries[0].mapping_type, "previous")
        self.assertFalse(catalog.approximate[0].type_was_explicit)
        self.assertEqual(catalog.approximate[0].mapping_type, "current")
        self.assertTrue(catalog.approximate[1].type_was_explicit)
        self.assertEqual(catalog.approximate[1].mapping_type, "previous")
        self.assertTrue(
            catalog.validate_approximate_candidate(
                catalog.approximate[1].entry_ref,
                role=ColumnRole.PREVIOUS,
            ).eligible
        )
        self.assertEqual(
            catalog.validate_approximate_candidate(
                catalog.approximate[1].entry_ref,
                role=ColumnRole.CURRENT,
            ).reason,
            "period_mismatch",
        )
        errors = [diagnostic for diagnostic in catalog.diagnostics if diagnostic.severity.value == "error"]
        self.assertEqual(
            {item.code for item in errors},
            {"invalid_account_mapping_entry", "invalid_approximate_mapping_entry"},
        )
        self.assertTrue(any(item.details["entry_ref"] == "/accounts/2" for item in errors))
        self.assertTrue(any(item.details["entry_ref"] == "/approximate/2" for item in errors))

    def test_approximate_entry_membership_and_period_eligibility(self) -> None:
        entry = self.catalog.approximate[0]
        current = self.catalog.validate_approximate_candidate(
            entry.entry_ref,
            role=ColumnRole.CURRENT,
            mapping_version=self.catalog.identity.version,
        )
        wrong_period = self.catalog.validate_approximate_candidate(
            entry.entry_ref,
            role=ColumnRole.PREVIOUS,
        )
        numbered = self.catalog.validate_approximate_candidate(
            entry.entry_ref,
            role=ColumnRole.CURRENT,
            account_nr="999999",
        )
        unknown = self.catalog.validate_approximate_candidate(
            "/approximate/999999",
            role=ColumnRole.CURRENT,
        )
        stale_version = self.catalog.validate_approximate_candidate(
            entry.entry_ref,
            role=ColumnRole.CURRENT,
            mapping_version="0" * 64,
        )

        self.assertTrue(current.eligible)
        self.assertIs(current.entry, entry)
        self.assertEqual(wrong_period.reason, "period_mismatch")
        self.assertEqual(numbered.reason, "numbered_account_cannot_use_approximate")
        self.assertEqual(unknown.reason, "unknown_approximate_entry_ref")
        self.assertEqual(stale_version.reason, "mapping_version_mismatch")

    def test_invalid_mapping_root_is_rejected_with_diagnostic_message(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "mapping.json"
            path.write_text('{"accounts": []}', encoding="utf-8")
            with self.assertRaisesRegex(MappingLoadError, "approximate.*array"):
                MappingCatalog.load(path)


if __name__ == "__main__":
    unittest.main()
