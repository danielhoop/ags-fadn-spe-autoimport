"""Offline checks for the Task 012 acceptance runner's review assertions."""

from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest

from spe_autoimport.contracts import ColumnRole, MappingMethod
from tests.saimo_http_acceptance import (
    _ensure_workspace_temp_root,
    _verify_reviewed_approximate_result,
    verify_synthetic_ambiguous_http_case,
)


class SaimoHttpAcceptanceHarnessTests(unittest.TestCase):
    def test_creates_missing_workspace_temp_root(self) -> None:
        with TemporaryDirectory(prefix="saimo-acceptance-root-") as temporary:
            root = Path(temporary) / "fresh-checkout"
            self.assertFalse((root / ".tmp").exists())
            temp_root = _ensure_workspace_temp_root(root)
            self.assertEqual(temp_root, root / ".tmp")
            self.assertTrue(temp_root.is_dir())

    def test_synthetic_ambiguous_approximate_upload_stays_unmapped_for_review(self) -> None:
        with TemporaryDirectory(prefix="saimo-ambiguous-http-") as temporary:
            result = verify_synthetic_ambiguous_http_case(Path(temporary) / "case")
        self.assertEqual(result["input_kind"], "explicitly synthetic compact-table HTTP contract case")
        self.assertEqual(result["http_status"], 200)
        self.assertIsNone(result["feature"])
        self.assertEqual(len(result["candidate_features"]), 2)
        self.assertIsNone(result["proposed_entry_ref"])
        self.assertEqual(result["mapping_entry_refs"], [])
        self.assertTrue(result["needs_review"])
        self.assertTrue(result["returned_in_observation_level"])
        self.assertFalse(result["fabricated_feature_entry"])

    def test_reviewed_approximate_check_requires_public_flag_and_provenance(self) -> None:
        expected_source = {
            "document_id": "doc-1",
            "page_id": "doc-1:page:00001",
            "table_id": "doc-1:table:0001",
            "row_id": "doc-1:table:0001:row:0007",
            "label_cell_id": "doc-1:table:0001:cell:00028",
            "amount_cell_id": "doc-1:table:0001:cell:00031",
        }

        def ref(cell_id):
            return SimpleNamespace(
                document_id=expected_source["document_id"],
                page_id=expected_source["page_id"],
                table_id=expected_source["table_id"],
                row_id=expected_source["row_id"],
                cell_id=cell_id,
            )

        observation = SimpleNamespace(
            observation_id="approx-1", account_nr=None, mapping_method=MappingMethod.APPROXIMATE,
            normalized_amount=Decimal("25200.00"), raw_label="Lohneinkommen",
            column_role=ColumnRole.CURRENT,
            year=2019, source_refs=(ref(expected_source["label_cell_id"]), ref(expected_source["amount_cell_id"])),
            needs_review=True, proposed_entry_ref="/approximate/13",
            mapping_entry_refs=("/approximate/13",),
        )
        result = SimpleNamespace(
            observations=(observation,),
            features=(SimpleNamespace(feature_nr="P530_1120_13013", observation_ids=("approx-1",)),),
        )
        entry = {
            "feature": "P530_1120_13013", "value": 25200.0, "needs_review": True,
            "source": [{
                "row": "Lohneinkommen", "amount": "25200.00",
                "source_refs": [{
                    "document_id": expected_source["document_id"],
                    "page_id": expected_source["page_id"],
                    "table_id": expected_source["table_id"],
                    "row_id": expected_source["row_id"],
                    "cell_id": expected_source["amount_cell_id"],
                }],
            }],
        }
        checked = _verify_reviewed_approximate_result(
            result, {"feature_level": [entry]}, expected_source=expected_source
        )
        self.assertEqual(checked[1], "P530_1120_13013")
        self.assertIs(checked[2], entry)

        entry["needs_review"] = False
        with self.assertRaisesRegex(AssertionError, "needs_review flag"):
            _verify_reviewed_approximate_result(
                result, {"feature_level": [entry]}, expected_source=expected_source
            )

        entry["needs_review"] = True
        entry["source"][0]["source_refs"][0]["page_id"] = "doc-1:page:00002"
        with self.assertRaisesRegex(AssertionError, "source provenance"):
            _verify_reviewed_approximate_result(
                result, {"feature_level": [entry]}, expected_source=expected_source
            )


if __name__ == "__main__":
    unittest.main()
