"""Read-only loader and typed lookup for the authoritative account mapping."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Iterable, Mapping

from spe_autoimport.amounts import normalize_swiss_amount
from spe_autoimport.contracts import (
    ColumnRole,
    DiagnosticSeverity,
    ExtractionResponse,
    ImportResult,
    MappingIdentity,
    MappingMethod,
    ReviewDiagnostic,
)

_ENTRY_TYPES = {"current", "previous"}


class MappingLoadError(ValueError):
    """The authoritative mapping could not be decoded or has an invalid root."""


class MappingReferenceError(ValueError):
    """A result refers to a feature or mapping entry outside this version."""


@dataclass(frozen=True)
class AccountMappingEntry:
    entry_ref: str
    acc_nr: str
    feature_nr: str
    mapping_type: str
    type_was_explicit: bool
    feature_name_de: str | None = None
    acc_name_de: str | None = None
    acc_name_fr: str | None = None
    active: bool = True

    def __post_init__(self) -> None:
        for name in ("entry_ref", "acc_nr", "feature_nr"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.active, bool):
            raise ValueError("active must be a boolean")
        if self.mapping_type not in _ENTRY_TYPES:
            raise ValueError("mapping_type must be current or previous")
        for name in ("feature_name_de", "acc_name_de", "acc_name_fr"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be a non-empty string when provided")

    @property
    def type(self) -> str:
        """Effective period type; a missing source type is current."""
        return self.mapping_type

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "entry_ref": self.entry_ref,
            "acc_nr": self.acc_nr,
            "feature_nr": self.feature_nr,
            "active": self.active,
        }
        if self.feature_name_de is not None:
            result["feature_name_de"] = self.feature_name_de
        if self.acc_name_de is not None:
            result["acc_name_de"] = self.acc_name_de
        if self.acc_name_fr is not None:
            result["acc_name_fr"] = self.acc_name_fr
        if self.type_was_explicit:
            result["type"] = self.mapping_type
        else:
            result["type"] = self.mapping_type
            result["type_was_explicit"] = False
        return result


@dataclass(frozen=True)
class ApproximateMappingEntry:
    entry_ref: str
    text: str
    feature_nr: str
    mapping_type: str = "current"
    type_was_explicit: bool = False
    aliases: tuple[str, ...] = ()
    active: bool = True

    def __post_init__(self) -> None:
        for name in ("entry_ref", "text", "feature_nr"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.aliases, tuple) or any(not isinstance(alias, str) or not alias.strip() for alias in self.aliases):
            raise ValueError("aliases must contain non-empty strings")
        if len(set(self.aliases)) != len(self.aliases):
            raise ValueError("aliases must be unique")
        if not isinstance(self.active, bool):
            raise ValueError("active must be a boolean")
        if self.mapping_type not in _ENTRY_TYPES:
            raise ValueError("mapping_type must be current or previous")

    @property
    def type(self) -> str:
        return self.mapping_type

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "entry_ref": self.entry_ref,
            "text": self.text,
            "aliases": list(self.aliases),
            "feature_nr": self.feature_nr,
            "active": self.active,
            "type": self.mapping_type,
        }
        if not self.type_was_explicit:
            result["type_was_explicit"] = False
        return result


@dataclass(frozen=True)
class AccountLookup:
    acc_nr: str
    mapping_type: str | None
    entries: tuple[AccountMappingEntry, ...]
    ambiguous: bool
    diagnostics: tuple[ReviewDiagnostic, ...] = ()

    @property
    def feature_nrs(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(entry.feature_nr for entry in self.entries))


@dataclass(frozen=True)
class ApproximateEligibility:
    eligible: bool
    entry: ApproximateMappingEntry | None
    reason: str | None = None


@dataclass(frozen=True)
class SignRule:
    entry_ref: str
    source_feature_segment: str
    target_feature_segment: str
    when: str
    active: bool = True


@dataclass(frozen=True)
class MappingCatalog:
    identity: MappingIdentity
    accounts: tuple[AccountMappingEntry, ...]
    approximate: tuple[ApproximateMappingEntry, ...]
    sign_rules: tuple[SignRule, ...]
    diagnostics: tuple[ReviewDiagnostic, ...]
    _account_index: Mapping[tuple[str, str], tuple[AccountMappingEntry, ...]]
    _approximate_index: Mapping[str, ApproximateMappingEntry]
    _approximate_feature_index: Mapping[str, tuple[ApproximateMappingEntry, ...]]
    feature_universe: frozenset[str]

    @classmethod
    def load(cls, path: str | Path) -> "MappingCatalog":
        """Load both top-level arrays and compute a content-addressed identity.

        The file is only read. Invalid entries are skipped with indexed JSON
        pointer diagnostics; valid entries retain their original array index.
        """
        source_path = Path(path).expanduser()
        try:
            raw_bytes = source_path.read_bytes()
        except OSError as exc:
            raise MappingLoadError(f"Could not read mapping file {source_path}: {exc}") from exc
        version = hashlib.sha256(raw_bytes).hexdigest()
        try:
            document = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MappingLoadError(f"Mapping file {source_path} is not valid UTF-8 JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise MappingLoadError("Mapping root must be an object with accounts and approximate arrays")
        if not isinstance(document.get("accounts"), list):
            raise MappingLoadError("Mapping root field 'accounts' must be an array")
        if not isinstance(document.get("approximate"), list):
            raise MappingLoadError("Mapping root field 'approximate' must be an array")
        raw_sign_rules = document.get("sign_rules", [])
        if not isinstance(raw_sign_rules, list):
            raise MappingLoadError("Mapping root field 'sign_rules' must be an array")
        sign_rules = []
        for index, value in enumerate(raw_sign_rules):
            entry_ref = f"/sign_rules/{index}"
            try:
                if not isinstance(value, dict):
                    raise ValueError(f"{entry_ref} must be an object")
                source = _required_string(value, "source_feature_segment", entry_ref)
                target = _required_string(value, "target_feature_segment", entry_ref)
                when = _required_string(value, "when", entry_ref)
                if when != "negative" or source == target:
                    raise ValueError(f"{entry_ref} must specify a negative rule with distinct segments")
                sign_rules.append(SignRule(entry_ref, source, target, when, _active_flag(value, entry_ref)))
            except ValueError as exc:
                raise MappingLoadError(f"Invalid sign rule: {exc}") from exc

        diagnostics: list[ReviewDiagnostic] = []
        accounts: list[AccountMappingEntry] = []
        approximate: list[ApproximateMappingEntry] = []
        for index, value in enumerate(document["accounts"]):
            entry_ref = f"/accounts/{index}"
            try:
                accounts.append(_account_entry(entry_ref, value))
            except ValueError as exc:
                diagnostics.append(
                    ReviewDiagnostic(
                        code="invalid_account_mapping_entry",
                        message=str(exc),
                        severity=DiagnosticSeverity.ERROR,
                        details={"entry_ref": entry_ref},
                    )
                )
        for index, value in enumerate(document["approximate"]):
            entry_ref = f"/approximate/{index}"
            try:
                approximate.append(_approximate_entry(entry_ref, value))
            except ValueError as exc:
                diagnostics.append(
                    ReviewDiagnostic(
                        code="invalid_approximate_mapping_entry",
                        message=str(exc),
                        severity=DiagnosticSeverity.ERROR,
                        details={"entry_ref": entry_ref},
                    )
                )

        account_index: dict[tuple[str, str], list[AccountMappingEntry]] = defaultdict(list)
        for entry in accounts:
            if entry.active:
                account_index[(entry.acc_nr, entry.mapping_type)].append(entry)
        approximate_index = {entry.entry_ref: entry for entry in approximate if entry.active}
        approximate_feature_index: dict[str, list[ApproximateMappingEntry]] = defaultdict(list)
        for entry in approximate:
            if entry.active:
                approximate_feature_index[entry.feature_nr].append(entry)

        seen_relationships: dict[tuple[str, str, str], list[str]] = defaultdict(list)
        for entry in accounts:
            if entry.active:
                seen_relationships[(entry.acc_nr, entry.mapping_type, entry.feature_nr)].append(entry.entry_ref)
        for (acc_nr, period, feature_nr), entry_refs in seen_relationships.items():
            if len(entry_refs) > 1:
                diagnostics.append(
                    ReviewDiagnostic(
                        code="duplicate_account_mapping_relationship",
                        message="The mapping repeats an account/type/feature relationship",
                        severity=DiagnosticSeverity.WARNING,
                        details={
                            "acc_nr": acc_nr,
                            "type": period,
                            "feature_nr": feature_nr,
                            "entry_refs": entry_refs,
                        },
                    )
                )
        for (acc_nr, period), entries in account_index.items():
            feature_nrs = tuple(dict.fromkeys(entry.feature_nr for entry in entries))
            if len(feature_nrs) > 1:
                diagnostics.append(
                    ReviewDiagnostic(
                        code="ambiguous_account_mapping",
                        message="An account/type lookup maps to multiple features; preserve every relationship",
                        severity=DiagnosticSeverity.WARNING,
                        details={
                            "acc_nr": acc_nr,
                            "type": period,
                            "feature_nrs": list(feature_nrs),
                            "entry_refs": [entry.entry_ref for entry in entries],
                        },
                    )
                )

        if source_path.is_absolute() and source_path.resolve() == default_mapping_path().resolve():
            source_label = "data/account_mapping.json"
        else:
            source_label = source_path.as_posix() if not source_path.is_absolute() else source_path.name
        identity = MappingIdentity(
            version=version,
            source=source_label,
            accounts_count=len(document["accounts"]),
            approximate_count=len(document["approximate"]),
        )
        feature_universe = frozenset(
            [entry.feature_nr for entry in accounts if entry.active]
            + [entry.feature_nr for entry in approximate if entry.active]
        )
        return cls(
            identity=identity,
            accounts=tuple(accounts),
            approximate=tuple(approximate),
            sign_rules=tuple(sign_rules),
            diagnostics=tuple(diagnostics),
            _account_index=MappingProxyType({key: tuple(value) for key, value in account_index.items()}),
            _approximate_index=MappingProxyType(approximate_index),
            _approximate_feature_index=MappingProxyType(
                {key: tuple(value) for key, value in approximate_feature_index.items()}
            ),
            feature_universe=feature_universe,
        )

    @classmethod
    def load_authoritative(cls) -> "MappingCatalog":
        """Load the checked-in production mapping, never the test copy."""
        project_root = Path(__file__).resolve().parents[2]
        return cls.load(project_root / "data" / "account_mapping.json")

    def apply_sign_rule(self, feature_nr: str, amount: Decimal | None) -> tuple[str, SignRule | None]:
        """Return the configured negative-value destination without changing the amount."""
        if amount is None or amount >= 0:
            return feature_nr, None
        matching = [rule for rule in self.sign_rules if rule.active and rule.when == "negative"
                    and rule.source_feature_segment in feature_nr]
        if len(matching) > 1:
            raise MappingReferenceError(f"Multiple sign rules apply to feature {feature_nr}")
        if not matching:
            return feature_nr, None
        rule = matching[0]
        if feature_nr.count(rule.source_feature_segment) != 1:
            raise MappingReferenceError(f"Sign rule source is repeated in feature {feature_nr}")
        return feature_nr.replace(rule.source_feature_segment, rule.target_feature_segment, 1), rule

    def lookup_account(self, acc_nr: str, mapping_type: str = "current") -> AccountLookup:
        if not isinstance(acc_nr, str) or not acc_nr.strip():
            raise ValueError("acc_nr must be a non-empty string")
        if mapping_type not in _ENTRY_TYPES:
            raise ValueError("mapping_type must be current or previous")
        entries = self._account_index.get((acc_nr, mapping_type), ())
        feature_nrs = tuple(dict.fromkeys(entry.feature_nr for entry in entries))
        ambiguous = len(feature_nrs) > 1
        diagnostics: tuple[ReviewDiagnostic, ...] = ()
        if ambiguous:
            diagnostics = (
                ReviewDiagnostic(
                    code="ambiguous_account_mapping",
                    message="An account/type lookup maps to multiple features; preserve every relationship",
                    severity=DiagnosticSeverity.WARNING,
                    details={
                        "acc_nr": acc_nr,
                        "type": mapping_type,
                        "feature_nrs": list(feature_nrs),
                        "entry_refs": [entry.entry_ref for entry in entries],
                    },
                ),
            )
        return AccountLookup(acc_nr, mapping_type, entries, ambiguous, diagnostics)

    def lookup_account_periods(self, acc_nr: str) -> AccountLookup:
        """Return every period relationship for an account without collapsing types."""
        if not isinstance(acc_nr, str) or not acc_nr.strip():
            raise ValueError("acc_nr must be a non-empty string")
        entries = tuple(
            entry for entry in self.accounts if entry.active and entry.acc_nr == acc_nr
        )
        pairs = tuple(dict.fromkeys((entry.mapping_type, entry.feature_nr) for entry in entries))
        ambiguous = len({feature_nr for _, feature_nr in pairs}) > 1
        return AccountLookup(acc_nr, None, entries, ambiguous)

    def approximate_entry(self, entry_ref: str) -> ApproximateMappingEntry | None:
        """Resolve a candidate only when it belongs to this mapping version."""
        return self._approximate_index.get(entry_ref)

    def approximate_entries_for_feature(self, feature_nr: str) -> tuple[ApproximateMappingEntry, ...]:
        return self._approximate_feature_index.get(feature_nr, ())

    @property
    def approximate_only_features(self) -> frozenset[str]:
        account_features = {entry.feature_nr for entry in self.accounts if entry.active}
        return frozenset(entry.feature_nr for entry in self.approximate if entry.active and entry.feature_nr not in account_features)

    def validate_approximate_candidate(
        self,
        entry_ref: str,
        *,
        role: ColumnRole | str,
        account_nr: str | None = None,
        mapping_version: str | None = None,
    ) -> ApproximateEligibility:
        """Check candidate membership, unnumbered route, and period eligibility.

        Semantic support from source labels/headings is deliberately outside
        this mapping lookup and is validated by the extraction component.
        """
        if mapping_version is not None and mapping_version != self.identity.version:
            return ApproximateEligibility(False, None, "mapping_version_mismatch")
        if account_nr is not None:
            return ApproximateEligibility(False, None, "numbered_account_cannot_use_approximate")
        entry = self.approximate_entry(entry_ref)
        if entry is None:
            return ApproximateEligibility(False, None, "unknown_approximate_entry_ref")
        try:
            resolved_role = role if isinstance(role, ColumnRole) else ColumnRole(role)
        except ValueError:
            return ApproximateEligibility(False, entry, "invalid_column_role")
        if resolved_role not in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}:
            return ApproximateEligibility(False, entry, "unresolved_period_role")
        if entry.mapping_type != resolved_role.value:
            return ApproximateEligibility(False, entry, "period_mismatch")
        return ApproximateEligibility(True, entry)

    def validate_feature_universe(self, feature_nrs: Iterable[str]) -> None:
        """Reject final features absent from both authoritative mapping arrays."""
        unknown = sorted(set(feature_nrs) - self.feature_universe)
        if unknown:
            raise MappingReferenceError(
                "Final result contains feature(s) outside the accounts and approximate "
                f"mapping union: {', '.join(unknown)}"
            )

    def validate_extraction_response(self, response: ExtractionResponse) -> None:
        """Validate mapping version and approximate entry membership in a response."""
        if response.mapping_version != self.identity.version:
            raise MappingReferenceError("Extraction response mapping version does not match the loaded mapping")
        account_refs = {entry.entry_ref: entry for entry in self.accounts if entry.active}
        for observation in response.observations:
            if observation.mapping_method.value == "account":
                if (
                    observation.account_nr is not None
                    and observation.column_role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}
                ):
                    lookup = self.lookup_account(
                        observation.account_nr,
                        observation.column_role.value,
                    )
                    if lookup.ambiguous:
                        expected_refs = {entry.entry_ref for entry in lookup.entries}
                        actual_refs = set(observation.mapping_entry_refs)
                        if actual_refs != expected_refs:
                            raise MappingReferenceError(
                                f"Ambiguous account {observation.account_nr}/{observation.column_role.value} "
                                "must preserve every mapping entry reference"
                            )
                        if not observation.needs_review:
                            raise MappingReferenceError(
                                f"Ambiguous account {observation.account_nr}/{observation.column_role.value} "
                                "must set needs_review"
                            )
                for reference in observation.mapping_entry_refs:
                    entry = account_refs.get(reference)
                    if entry is None:
                        target = self.approximate_entry(reference)
                        source_entries = self.lookup_account(
                            observation.account_nr, observation.column_role.value
                        ).entries if observation.account_nr and observation.column_role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS} else ()
                        source_amount = normalize_swiss_amount(observation.raw_amount) if observation.raw_amount else None
                        allowed_target = (
                            target is not None and target.mapping_type == observation.column_role.value
                            and source_amount is not None and source_amount < 0
                            and observation.normalized_amount == -source_amount
                            and any(
                                (result := self.apply_sign_rule(source.feature_nr, source_amount))[1] is not None
                                and result[0] == target.feature_nr
                                for source in source_entries
                            )
                        )
                        if allowed_target:
                            continue
                    if entry is None or entry.acc_nr != observation.account_nr:
                        raise MappingReferenceError(
                            f"Observation {observation.observation_id} has an exact mapping ref "
                            f"that does not match account {observation.account_nr!r}: {reference}"
                        )
                    if (
                        observation.column_role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}
                        and entry.mapping_type != observation.column_role.value
                    ):
                        raise MappingReferenceError(
                            f"Observation {observation.observation_id} period conflicts with mapping ref {reference}"
                        )
                continue
            if observation.mapping_method.value != "approximate":
                continue
            for reference in observation.candidate_entry_refs:
                if self.approximate_entry(reference) is None:
                    raise MappingReferenceError(
                        f"Observation {observation.observation_id} has unknown approximate "
                        f"candidate reference {reference}"
                    )
            if observation.proposed_entry_ref is not None:
                eligibility = self.validate_approximate_candidate(
                    observation.proposed_entry_ref,
                    role=observation.column_role,
                    account_nr=observation.account_nr,
                    mapping_version=response.mapping_version,
                )
                if not eligibility.eligible:
                    raise MappingReferenceError(
                        f"Observation {observation.observation_id} has an ineligible "
                        f"approximate candidate: {eligibility.reason}"
                    )

    def validate_import_result(self, result: ImportResult) -> None:
        """Validate mapping identity, feature universe, and approximate references."""
        if result.mapping.version != self.identity.version:
            raise MappingReferenceError("Import result mapping version does not match the loaded mapping")
        self.validate_feature_universe(feature.feature_nr for feature in result.features)
        account_refs = {entry.entry_ref: entry for entry in self.accounts if entry.active}
        approximate_refs = {entry.entry_ref: entry for entry in self.approximate if entry.active}
        observations = {item.observation_id: item for item in result.observations}
        for feature in result.features:
            for reference in feature.mapping_entry_refs:
                account_entry = account_refs.get(reference)
                approximate_entry = approximate_refs.get(reference)
                entry = account_entry or approximate_entry
                if entry is None:
                    raise MappingReferenceError(f"Feature {feature.feature_nr} has unknown mapping ref {reference}")
                if entry.feature_nr != feature.feature_nr or entry.mapping_type != feature.type.value:
                    raise MappingReferenceError(
                        f"Feature {feature.feature_nr}/{feature.type.value} conflicts with mapping ref {reference}"
                    )
            for ident in feature.observation_ids:
                observation = observations[ident]
                refs = observation.mapping_entry_refs
                if not refs and observation.mapping_method is MappingMethod.ACCOUNT:
                    refs = tuple(entry.entry_ref for entry in self.lookup_account(
                        observation.account_nr, observation.column_role.value).entries)
                elif not refs and observation.mapping_method is MappingMethod.APPROXIMATE and observation.proposed_entry_ref:
                    refs = (observation.proposed_entry_ref,)
                if observation.column_role != feature.type or not set(refs).intersection(feature.mapping_entry_refs):
                    raise MappingReferenceError(f"Feature {feature.feature_nr} conflicts with observation {ident}")
        self.validate_extraction_response(
            ExtractionResponse(
                mapping_version=result.mapping.version,
                software=result.software,
                column_classifications=(),
                observations=result.observations,
                needs_review=result.needs_review,
                diagnostics=result.diagnostics,
                review_reasons=result.review_reasons,
            )
        )


def default_mapping_path() -> Path:
    """Absolute path to the authoritative production mapping file."""
    return Path(__file__).resolve().parents[2] / "data" / "account_mapping.json"


def _mapping_type(value: Mapping[str, Any], entry_ref: str) -> tuple[str, bool]:
    if "type" not in value:
        return "current", False
    mapping_type = value["type"]
    if not isinstance(mapping_type, str) or mapping_type not in _ENTRY_TYPES:
        raise ValueError(f"{entry_ref} has invalid type; expected current or previous")
    return mapping_type, True


def _required_string(value: Mapping[str, Any], key: str, entry_ref: str) -> str:
    candidate = value.get(key)
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError(f"{entry_ref} requires non-empty string field {key!r}")
    return candidate


def _optional_string(value: Mapping[str, Any], key: str, entry_ref: str) -> str | None:
    if key not in value:
        return None
    candidate = value[key]
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError(f"{entry_ref} optional field {key!r} must be a non-empty string")
    return candidate


def _active_flag(value: Mapping[str, Any], entry_ref: str) -> bool:
    active = value.get("active", True)
    if not isinstance(active, bool):
        raise ValueError(f"{entry_ref} active must be a boolean")
    return active


def _account_entry(entry_ref: str, value: object) -> AccountMappingEntry:
    if not isinstance(value, dict):
        raise ValueError(f"{entry_ref} must be an object")
    mapping_type, explicit = _mapping_type(value, entry_ref)
    return AccountMappingEntry(
        entry_ref=entry_ref,
        active=_active_flag(value, entry_ref),
        acc_nr=_required_string(value, "acc_nr", entry_ref),
        feature_nr=_required_string(value, "feature_nr", entry_ref),
        mapping_type=mapping_type,
        type_was_explicit=explicit,
        feature_name_de=_optional_string(value, "feature_name_de", entry_ref),
        acc_name_de=_optional_string(value, "acc_name_de", entry_ref),
        acc_name_fr=_optional_string(value, "acc_name_fr", entry_ref),
    )


def _approximate_entry(entry_ref: str, value: object) -> ApproximateMappingEntry:
    if not isinstance(value, dict):
        raise ValueError(f"{entry_ref} must be an object")
    mapping_type, explicit = _mapping_type(value, entry_ref)
    aliases = value.get("aliases", [])
    if not isinstance(aliases, list):
        raise ValueError(f"{entry_ref} aliases must be an array of non-empty strings")
    return ApproximateMappingEntry(
        entry_ref=entry_ref,
        active=_active_flag(value, entry_ref),
        aliases=tuple(aliases),
        text=_required_string(value, "text", entry_ref),
        feature_nr=_required_string(value, "feature_nr", entry_ref),
        mapping_type=mapping_type,
        type_was_explicit=explicit,
    )

