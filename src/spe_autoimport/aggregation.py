"""Deterministic, conservative aggregation of classified cell observations.

Compact rows are deliberately not an input: they are another view of these
observations. A null feature amount means its complete value is unresolved,
never a partial sum. Original observations retain all contribution evidence.
"""

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal, localcontext
import re

from spe_autoimport.contracts import (
    ColumnRole, ExtractionResponse, FeatureResult, ImportResult, MappingMethod,
    ReviewDiagnostic, RowKind,
)
from spe_autoimport.extraction import _apply_observation_sign_rules
from spe_autoimport.mapping import MappingCatalog, MappingReferenceError


def _exact_sum(values: list[Decimal]) -> Decimal:
    # Decimal's default context can round even string-constructed inputs.
    exponent = min(value.as_tuple().exponent for value in values)
    digits = max(len(value.as_tuple().digits) + value.as_tuple().exponent - exponent
                 for value in values)
    with localcontext() as context:
        context.prec = max(28, digits + len(str(len(values))) + 1)
        return sum(values, Decimal(0))


def aggregate_observations(
    response: ExtractionResponse, *, import_id: str, catalog: MappingCatalog,
) -> ImportResult:
    """Select authoritative relationships, returning reviewable feature values.

    Repeated accounts across documents/pages are alternate observations, not
    additional accounts. Without evidence selecting an authoritative occurrence
    even equal repeats require review. Unknown relationships remain in observations.
    """
    if response.mapping_version != catalog.identity.version:
        raise MappingReferenceError("Extraction mapping version does not match the loaded mapping")
    selected = tuple(
        replace(item, mapping_entry_refs=tuple(entry.entry_ref for entry in
                catalog.lookup_account(item.account_nr, item.column_role.value).entries))
        if item.mapping_method is MappingMethod.ACCOUNT and not item.mapping_entry_refs
        and item.column_role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS} else item
        for item in response.observations)
    observations_list = []
    sign_diagnostics_list = []
    for item in selected:
        eligible = [ref for ref in item.candidate_entry_refs
                    if catalog.validate_approximate_candidate(
                        ref, role=item.column_role, account_nr=item.account_nr,
                        mapping_version=response.mapping_version).eligible]
        # Do not transform an ambiguous proposal into an apparently confident
        # destination. Retain the original evidence for review.
        if item.mapping_method is MappingMethod.APPROXIMATE and len(eligible) > 1:
            observations_list.append(item)
            continue
        transformed, found = _apply_observation_sign_rules((item,), catalog)
        observations_list.extend(transformed)
        sign_diagnostics_list.extend(found)
    observations, sign_diagnostics = tuple(observations_list), tuple(sign_diagnostics_list)
    entries = {entry.entry_ref: entry for entry in (*catalog.accounts, *catalog.approximate)
               if entry.active}
    groups = defaultdict(list)
    diagnostics = list(response.diagnostics) + list(sign_diagnostics)
    reasons = list(response.review_reasons)

    def issue(code, message, items):
        diagnostics.append(ReviewDiagnostic(
            code=code, message=message,
            source_ids=tuple(dict.fromkeys(source for item in items for source in item.source_ids)),
            details={"observation_ids": [item.observation_id for item in items]},
        ))
        reasons.append(message)

    for item in observations:
        refs = ()
        sign_records = [d for d in (*response.diagnostics, *sign_diagnostics)
                     if d.code == "sign_rule_applied" and
                     d.details.get("observation_id") == item.observation_id
                     and d.details.get("target_mapping_ref") in item.mapping_entry_refs
                     and d.details.get("target_amount") == str(item.normalized_amount)]
        signed = bool(sign_records)
        if item.column_role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}:
            if item.mapping_method is MappingMethod.ACCOUNT:
                lookup = catalog.lookup_account(item.account_nr, item.column_role.value)
                # Extraction may already have reassigned a negative source to a
                # documented sign-rule destination. Keep that validated reference.
                refs = item.mapping_entry_refs if signed else tuple(e.entry_ref for e in lookup.entries)
            elif item.mapping_method is MappingMethod.APPROXIMATE:
                candidate = item.proposed_entry_ref
                eligible = [ref for ref in item.candidate_entry_refs
                            if catalog.validate_approximate_candidate(
                                ref, role=item.column_role, account_nr=item.account_nr,
                                mapping_version=response.mapping_version).eligible]
                original = [ref for ref in eligible if not signed or
                            ref != sign_records[0].details.get("target_mapping_ref")]
                unique = (eligible == [candidate] if not signed else
                          original == [sign_records[0].details.get("source_mapping_ref")]
                          and candidate in eligible)
                if (candidate and unique and item.match_reason
                        and item.raw_label.strip() and item.source_refs
                        and not re.match(r"^\s*\d", item.raw_label)):
                    refs = (candidate,)
        valid = tuple(ref for ref in refs if ref in entries
                      and entries[ref].mapping_type == item.column_role.value)
        if not valid:
            issue("unmatched_observation", "Observation has no supported mapping and period.", [item])
            continue
        for feature in sorted({entries[ref].feature_nr for ref in valid}):
            groups[(feature, item.column_role)].append(
                (item, tuple(ref for ref in valid if entries[ref].feature_nr == feature)))

    features = []
    for (feature, role), contributions in sorted(groups.items(), key=lambda pair: (pair[0][0], pair[0][1].value)):
        items = [item for item, _ in contributions]
        problems = []
        if any(item.mapping_method is MappingMethod.ACCOUNT and
               catalog.lookup_account(item.account_nr, role.value).ambiguous for item in items):
            problems.append("Account mapping has multiple authoritative feature relationships.")
        if any(item.needs_review or item.suspected_overlap_ids for item in items):
            problems.append("Contributing observations require review.")
        if any(item.normalized_amount is None for item in items):
            problems.append("A contributing amount is missing.")
        if len({item.year for item in items}) > 1:
            problems.append("Contributing observations disagree on the reporting year.")
        keys = [("account", item.account_nr) if item.account_nr else
                ("label", item.raw_label.strip().casefold(), item.section_heading)
                for item in items]
        if len(set(keys)) != len(keys) or len({item.observation_id for item in items}) != len(items):
            problems.append("Repeated or conflicting observations cannot be combined.")
        # Cell references identify alternate views even when labels/accounts differ.
        cells = [ref.cell_id for item in items for ref in item.source_refs if ref.cell_id]
        if len(set(cells)) != len(cells):
            problems.append("Contributions share source cells.")
        if len(items) > 1 and any(item.row_kind in {RowKind.TOTAL, RowKind.SUBTOTAL} for item in items):
            problems.append("A total or subtotal may overlap other contributions.")
        if len(items) > 1 and (any(item.account_nr for item in items)
                               and any(item.account_nr is None for item in items)):
            problems.append("Numbered and unnumbered contributions may overlap.")
        if len(items) > 1 and any(item.row_kind is RowKind.UNKNOWN for item in items):
            problems.append("Unknown row kinds cannot establish non-overlapping contributions.")
        if problems:
            issue("aggregation_requires_review", " ".join(problems), items)
        features.append(FeatureResult(
            feature_nr=feature, type=role,
            amount=None if problems else _exact_sum([item.normalized_amount for item in items]),
            observation_ids=tuple(dict.fromkeys(item.observation_id for item in items)),
            mapping_entry_refs=tuple(dict.fromkeys(ref for _, refs in contributions for ref in refs)),
            needs_review=bool(problems), review_reasons=tuple(problems),
        ))
    review = (response.needs_review or bool(reasons) or response.software.needs_review
              or any(item.needs_review for item in observations)
              or any(item.needs_review for item in diagnostics))
    return ImportResult(
        import_id=import_id, mapping=catalog.identity,
        status="partial" if review else "succeeded", software=response.software,
        features=tuple(features), observations=observations,
        diagnostics=tuple(diagnostics), needs_review=review,
        review_reasons=tuple(dict.fromkeys(reasons)),
    )
