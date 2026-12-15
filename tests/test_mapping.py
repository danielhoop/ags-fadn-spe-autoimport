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
                    "1.00",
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
