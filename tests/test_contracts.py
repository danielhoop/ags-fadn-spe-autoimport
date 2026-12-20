"""Typed extraction/result contracts, schemas, provenance, and exact decimals."""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO

from spe_autoimport.contracts import (
    ClassificationMethod,
    ColumnClassification,
    ColumnRole,
    CompactCell,
    CompactColumn,
    CompactRow,
    CompactTable,
    ContractValidationError,
    ExtractionResponse,
    FeatureResult,
    ImportResult,
    MappingIdentity,
    MappingMethod,
    Observation,
    ReviewDiagnostic,
    RowKind,
    SoftwareEvidence,
    SourceReference,
    decimal_sum,
    decimal_to_json,
    load_schema,
    parse_decimal,
    schema_names,
    validate_json,
)
from spe_autoimport.cli import main


def source(source_id: str, **locations: str) -> SourceReference:
    return SourceReference(source_id=source_id, **locations)


class DecimalContractTests(unittest.TestCase):
    def test_decimal_addition_and_json_string_representation_are_exact(self) -> None:
        total = decimal_sum([parse_decimal("0.10"), parse_decimal("0.20")])
        self.assertEqual(total, Decimal("0.30"))
        self.assertEqual(decimal_to_json(total), "0.30")
        self.assertEqual(json.loads(json.dumps({"amount": decimal_to_json(total)}))["amount"], "0.30")

    def test_large_negative_and_fractional_values_round_trip_without_precision_loss(self) -> None:
        values = [
            "1234567890123456789012345678901234567890.12345678901234567890",
            "-987654321098765432109876543210.00000000000000000007",
            "0.0000000000000000000000000000000000000001",
        ]
        serialized = [decimal_to_json(parse_decimal(value)) for value in values]
        restored = [parse_decimal(value) for value in json.loads(json.dumps(serialized))]
        self.assertEqual(serialized, values)
        self.assertEqual([decimal_to_json(value) for value in restored], values)

    def test_json_numeric_values_and_exponent_strings_are_rejected(self) -> None:
        for value in (0.1, 1, True, "1e3", ".5", "01.5", "NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaises(ContractValidationError):
                parse_decimal(value)

    def test_feature_mapping_does_not_duplicate_observation_amounts(self):
        feature = FeatureResult("FEATURE-X", "current", ("obs-zero",), ("/accounts/0",))
        self.assertNotIn("amount", feature.to_dict())


class DomainContractTests(unittest.TestCase):
    def test_unknown_software_sets_review_but_remains_optional_context(self) -> None:
        software = SoftwareEvidence()
        self.assertIsNone(software.detected_software)
        self.assertTrue(software.needs_review)
        self.assertTrue(software.review_reasons)

    def test_clean_extraction_response_serializes_to_shared_schema(self) -> None:
        observation = Observation(
            observation_id="obs-1000-current",
            account_nr="1000",
            raw_label="1000 Kasse",
            section_heading="Current assets",
            column_header="Berichtsjahr 2018",
            column_role=ColumnRole.CURRENT,
            year=2018,
            raw_amount="0.10",
            normalized_amount=Decimal("0.10"),
            source_refs=(
                source(
                    "cell-amount",
                    document_id="doc-1",
                    page_id="doc-1:page:00001",
                    table_id="table-1",
                    row_id="row-4",
                    column_id="col-current",
                    cell_id="cell-amount",
                ),
            ),
            mapping_method=MappingMethod.ACCOUNT,
            match_reason="Leading account number retained for deterministic lookup.",
            row_kind=RowKind.DETAIL,
        )
        response = ExtractionResponse(
            mapping_version="a" * 64,
            software=SoftwareEvidence("Agro-Office", ("Agro-Office",), ("software-evidence",)),
            column_classifications=(
                ColumnClassification(
                    column_id="col-current",
                    raw_header="Berichtsjahr 2018",
                    role=ColumnRole.CURRENT,
                    year=2018,
                    evidence_source_ids=("header-current",),
                    method=ClassificationMethod.DETERMINISTIC,
                ),
            ),
            observations=(observation,),
            needs_review=False,
        )

        payload = response.to_dict()
        validate_json(payload, "extraction-response")
        self.assertEqual(payload["observations"][0]["normalized_amount"], "0.10")
        self.assertEqual(payload["mapping_version"], "a" * 64)
        restored = ExtractionResponse.from_dict(json.loads(json.dumps(payload)))
        self.assertEqual(restored.observations[0].normalized_amount, Decimal("0.10"))
        self.assertEqual(restored.to_dict(), payload)

    def test_ambiguous_observation_keeps_candidate_refs_and_review_reasons(self) -> None:
        observation = Observation(
            observation_id="obs-investment-ambiguous",
            account_nr=None,
            raw_label="Sachanlagen",
            section_heading="Investitionen",
            column_header="Berichtsjahr",
            column_role=ColumnRole.CURRENT,
            year=2018,
            raw_amount="1'200.00",
            normalized_amount="1200.00",
            source_refs=(source("cell-1", cell_id="cell-1"),),
            mapping_method=MappingMethod.APPROXIMATE,
            proposed_entry_ref=None,
            candidate_entry_refs=("/approximate/1", "/approximate/2"),
            needs_review=True,
            review_reasons=("Mobile versus immobile asset type is unclear.",),
        )
        response = ExtractionResponse(
            mapping_version="b" * 64,
            software=SoftwareEvidence("Agro-Office", ("Agro-Office",), ("software-evidence",)),
            column_classifications=(),
            observations=(observation,),
            needs_review=True,
            review_reasons=("An approximate candidate remains ambiguous.",),
        )
        validate_json(response.to_dict(), "extraction-response")

        with self.assertRaisesRegex(ContractValidationError, "only allowed without an account number"):
            Observation(
                observation_id="bad-numbered-approx",
                account_nr="999999",
                raw_label="Investitionen: Mobile Sachanlagen",
                section_heading="Investitionen",
                column_header="Berichtsjahr",
                column_role=ColumnRole.CURRENT,
                year=2018,
                raw_amount="10.00",
                normalized_amount="10.00",
                source_refs=(source("cell-numbered", cell_id="cell-numbered"),),
                mapping_method=MappingMethod.APPROXIMATE,
            )

    def test_review_flags_require_reasons_and_unknown_periods_do_not_claim_years(self) -> None:
        with self.assertRaisesRegex(ContractValidationError, "review reason"):
            ColumnClassification("col-unknown", "Value", ColumnRole.UNKNOWN)
        with self.assertRaisesRegex(ContractValidationError, "must not claim"):
            ColumnClassification(
                "col-other",
                "Difference",
                ColumnRole.OTHER,
                year=2018,
                method=ClassificationMethod.DETERMINISTIC,
            )
        with self.assertRaisesRegex(ContractValidationError, "unknown period role needs review"):
            Observation(
                observation_id="obs-unknown-role",
                account_nr=None,
                raw_label="Unlabeled value",
                section_heading=None,
                column_header="Value",
                column_role=ColumnRole.UNKNOWN,
                year=None,
                raw_amount=None,
                normalized_amount=None,
                source_refs=(source("cell-unknown-role", cell_id="cell-unknown-role"),),
                mapping_method=MappingMethod.UNMATCHED,
            )

    def test_schema_rejects_unknown_period_without_review_at_boundary(self) -> None:
        payload = json.loads(json.dumps(load_schema("extraction-response")["examples"][1]))
        observation = payload["observations"][0]
        observation["column_role"] = "unknown"
        observation["year"] = None
        observation["needs_review"] = False
        observation["review_reasons"] = []

        with self.assertRaisesRegex(ContractValidationError, "True was expected"):
            validate_json(payload, "extraction-response")

    def test_compact_table_keeps_raw_text_decimal_strings_roles_and_provenance(self) -> None:
        table = CompactTable(
            table_id="table-1",
            document_id="doc-1",
            page_ids=("doc-1:page:00002",),
            section_context=("Balance sheet", "Current assets"),
            columns=(
                CompactColumn("col-label", "Account", is_label=True),
                CompactColumn(
                    "col-previous",
                    "Vorjahr 2017",
                    ColumnClassification(
                        "col-previous", "Vorjahr 2017", ColumnRole.PREVIOUS, 2017,
                        ("header-prev",), ClassificationMethod.DETERMINISTIC,
                    ),
                ),
                CompactColumn(
                    "col-current",
                    "Berichtsjahr 2018",
                    ColumnClassification(
                        "col-current", "Berichtsjahr 2018", ColumnRole.CURRENT, 2018,
                        ("header-current",), ClassificationMethod.DETERMINISTIC,
                    ),
                ),
                CompactColumn(
                    "col-difference",
                    "Differenz",
                    ColumnClassification(
                        "col-difference", "Differenz", ColumnRole.OTHER, None,
                        ("header-diff",), ClassificationMethod.DETERMINISTIC,
                    ),
                ),
                CompactColumn(
                    "col-unknown",
                    "Wert",
                    ColumnClassification(
                        "col-unknown", "Wert", ColumnRole.UNKNOWN, None,
                        ("header-unknown",), ClassificationMethod.UNKNOWN, True,
                        ("The period cannot be resolved from its header.",),
                    ),
                ),
            ),
            rows=(
                CompactRow(
                    "row-4",
                    (
                        CompactCell("cell-name", "row-4", "col-label", "1000 Kasse", source_refs=(source("cell-name", cell_id="cell-name"),)),
                        CompactCell("cell-prev", "row-4", "col-previous", "2'006.85", "2006.85", source_refs=(source("cell-prev", cell_id="cell-prev"),)),
                        CompactCell("cell-current", "row-4", "col-current", "2'735.25", "2735.25", source_refs=(source("cell-current", cell_id="cell-current"),)),
                        CompactCell("cell-diff", "row-4", "col-difference", "728.40", "728.40", source_refs=(source("cell-diff", cell_id="cell-diff"),)),
                        CompactCell("cell-unknown", "row-4", "col-unknown", "n/a", source_refs=(source("cell-unknown", cell_id="cell-unknown"),)),
                    ),
                    section_heading="Current assets",
                ),
            ),
            source_refs=(source("table-ref", table_id="table-1", item_ref="#/tables/0"),),
            needs_review=True,
            review_reasons=("A column role is unresolved.",),
        )

        view = table.compact_row_view("row-4")
        self.assertEqual(view["number_name"], "1000 Kasse")
        self.assertEqual(view["previous"], "2'006.85")
        self.assertEqual(view["current"], "2'735.25")
        self.assertEqual(view["other_values"][0]["raw_text"], "728.40")
        self.assertEqual(view["unknown_values"][0]["raw_text"], "n/a")
        self.assertTrue(view["needs_review"])
        self.assertIn("The period cannot be resolved from its header.", view["review_reasons"])
        payload = table.to_dict()
        validate_json(payload, "compact-table")
        current_cell = payload["rows"][0]["cells"][2]
        self.assertEqual(current_cell["raw_text"], "2'735.25")
        self.assertEqual(current_cell["normalized_amount"], "2735.25")

    def test_compact_row_view_preserves_classification_and_table_review(self) -> None:
        classification = ColumnClassification(
            "current", "2018", ColumnRole.CURRENT, 2018,
            ("header",), ClassificationMethod.LLM, True,
            ("The year is inferred from incomplete evidence.",),
        )
        table = CompactTable(
            table_id="table", document_id="doc", page_ids=("page",),
            columns=(CompactColumn("current", "2018", classification),),
            rows=(CompactRow("row", (CompactCell("cell", "row", "current", "10.00"),)),),
            needs_review=True,
            review_reasons=("The table header is unclear.",),
        )

        view = table.compact_row_view("row")
        self.assertEqual(view["current"], "10.00")
        self.assertTrue(view["needs_review"])
        self.assertEqual(view["review_reasons"], [
            "The table header is unclear.",
            "The year is inferred from incomplete evidence.",
        ])

    def test_clean_partial_and_ambiguous_schema_examples_all_validate(self) -> None:
        for schema_name in schema_names():
            with self.subTest(schema=schema_name):
                schema = load_schema(schema_name)
                self.assertTrue(schema.get("examples"))
                for example in schema["examples"]:
                    validate_json(example, schema_name)
        extraction_examples = load_schema("extraction-response")["examples"]
        self.assertGreaterEqual(len(extraction_examples), 3)
        self.assertTrue(any(not item["needs_review"] for item in extraction_examples))
        self.assertTrue(any(item["needs_review"] for item in extraction_examples))
        self.assertTrue(any(item.get("proposed_entry_ref") is None for item in extraction_examples[2]["observations"]))

    def test_schemas_reject_json_numeric_amounts(self) -> None:
        example = load_schema("extraction-response")["examples"][0]
        example["observations"][0]["normalized_amount"] = 0.1
        with self.assertRaises(ContractValidationError):
            validate_json(example, "extraction-response")

    def test_final_result_schema_and_decimal_feature_value_validate(self) -> None:
        mapping = MappingIdentity("c" * 64, "data/account_mapping.json", 1, 0)
        observation = Observation(
            observation_id="obs-1",
            account_nr="1000",
            raw_label="1000 Kasse",
            section_heading="Current assets",
            column_header="Berichtsjahr 2018",
            column_role=ColumnRole.CURRENT,
            year=2018,
            raw_amount="0.30",
            normalized_amount="0.30",
            source_refs=(source("cell-result", cell_id="cell-result"),),
            mapping_method=MappingMethod.ACCOUNT,
        )
        result = ImportResult(
            import_id="synthetic-result",
            mapping=mapping,
            status="succeeded",
            software=SoftwareEvidence("Agro-Office", ("Agro-Office",), ("software-evidence",)),
            features=(FeatureResult("P410_1100_21000", "current", ("obs-1",), ("/accounts/1",)),),
            observations=(observation,),
            diagnostics=(),
            needs_review=False,
        )
        payload = result.to_dict()
        validate_json(payload, "final-result")
        self.assertNotIn("amount", payload["features"][0])

    def test_shared_schema_names_are_stable_for_cli_and_adapters(self) -> None:
        self.assertEqual(
            schema_names(),
            ("compact-table", "extraction-response", "final-result"),
        )
        output = StringIO()
        with redirect_stdout(output):
            status = main(["schema", "extraction-response"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["$id"], load_schema("extraction-response")["$id"])


if __name__ == "__main__":
    unittest.main()
