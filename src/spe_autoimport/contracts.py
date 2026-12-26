"""Validated domain contracts shared by extraction, CLI, and HTTP adapters.

Amounts cross JSON boundaries as fixed-point decimal strings. In Python they are
held as :class:`decimal.Decimal`; floats are deliberately rejected.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum
from importlib.resources import files
from typing import Any, Mapping, Sequence

import jsonschema

_DECIMAL_STRING = re.compile(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$")
_MAPPING_VERSION = re.compile(r"^[0-9a-f]{64}$")
_VALID_SCHEMA_NAMES = {
    "compact-table",
    "extraction-response",
    "final-result",
}


class ContractValidationError(ValueError):
    """A domain model or JSON contract value is invalid."""


class ColumnRole(StrEnum):
    CURRENT = "current"
    PREVIOUS = "previous"
    OTHER = "other"
    UNKNOWN = "unknown"


class ClassificationMethod(StrEnum):
    DETERMINISTIC = "deterministic"
    LLM = "llm"
    UNKNOWN = "unknown"


class MappingMethod(StrEnum):
    ACCOUNT = "account"
    APPROXIMATE = "approximate"
    UNMATCHED = "unmatched"


class RowKind(StrEnum):
    DETAIL = "detail"
    SUBTOTAL = "subtotal"
    TOTAL = "total"
    UNKNOWN = "unknown"


class DiagnosticSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


def parse_decimal(value: str | Decimal, *, field_name: str = "amount") -> Decimal:
    """Parse an exact decimal without passing through binary floating point."""
    if isinstance(value, bool) or isinstance(value, float) or isinstance(value, int):
        raise ContractValidationError(
            f"{field_name} must be supplied as a decimal string or Decimal, not "
            f"{type(value).__name__}"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, str) and _DECIMAL_STRING.fullmatch(value):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ContractValidationError(f"{field_name} is not a valid decimal") from exc
    else:
        raise ContractValidationError(
            f"{field_name} must be a fixed-point decimal string without exponent notation"
        )
    if not result.is_finite():
        raise ContractValidationError(f"{field_name} must be finite")
    return result


def decimal_to_json(value: Decimal) -> str:
    """Return the one JSON representation for amounts: fixed-point string.

    The Decimal scale is retained (so ``Decimal('0.30')`` serializes as
    ``"0.30"``); exponent notation and JSON numbers are never emitted.
    """
    amount = parse_decimal(value)
    return format(amount, "f")


def decimal_sum(values: Sequence[Decimal | str]) -> Decimal:
    """Add exact amounts with enough precision for all supplied coefficients."""
    amounts = [parse_decimal(value) for value in values]
    if not amounts:
        return Decimal("0")
    fractional_places = max(max(0, -amount.as_tuple().exponent) for amount in amounts)
    integer_places = max(
        (max(0, amount.adjusted() + 1) for amount in amounts if amount != 0),
        default=1,
    )
    # A sum of N equally sized values can carry by at most ceil(log10(N)) digits.
    carry_places = len(str(len(amounts)))
    with localcontext() as context:
        context.prec = max(1, integer_places + fractional_places + carry_places + 1)
        return sum(amounts, Decimal("0"))


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{name} must be a non-empty string")
    return value


def _optional_text(value: object, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ContractValidationError(f"{name} must be a string or null")
    return value


def _ids(values: Sequence[str], name: str) -> tuple[str, ...]:
    result = tuple(_nonempty(value, name) for value in values)
    if len(set(result)) != len(result):
        raise ContractValidationError(f"{name} must not contain duplicate IDs")
    return result


def _review_reasons(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_nonempty(value, "review reason") for value in values)


def _year(value: int | None, name: str = "year") -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1900 <= value <= 2200:
        raise ContractValidationError(f"{name} must be a year from 1900 through 2200 or null")
    return value


def _boolean(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ContractValidationError(f"{name} must be a boolean")
    return value


@dataclass(frozen=True)
class SourceReference:
    """Stable source identity plus any available document/table coordinates."""

    source_id: str
    document_id: str | None = None
    page_id: str | None = None
    table_id: str | None = None
    row_id: str | None = None
    column_id: str | None = None
    cell_id: str | None = None
    item_ref: str | None = None

    def __post_init__(self) -> None:
        _nonempty(self.source_id, "source_id")
        for name in (
            "document_id", "page_id", "table_id", "row_id", "column_id", "cell_id", "item_ref"
        ):
            _optional_text(getattr(self, name), name)
        if not any(
            getattr(self, name) is not None
            for name in ("document_id", "page_id", "table_id", "row_id", "column_id", "cell_id", "item_ref")
        ):
            raise ContractValidationError("source reference must include at least one provenance location")

    def to_dict(self) -> dict[str, str | None]:
        return {
            "source_id": self.source_id,
            "document_id": self.document_id,
            "page_id": self.page_id,
            "table_id": self.table_id,
            "row_id": self.row_id,
            "column_id": self.column_id,
            "cell_id": self.cell_id,
            "item_ref": self.item_ref,
        }


@dataclass(frozen=True)
class ReviewDiagnostic:
    code: str
    message: str
    severity: DiagnosticSeverity = DiagnosticSeverity.WARNING
    source_ids: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _nonempty(self.code, "diagnostic code")
        _nonempty(self.message, "diagnostic message")
        object.__setattr__(self, "source_ids", _ids(self.source_ids, "source_ids"))
        if not isinstance(self.severity, DiagnosticSeverity):
            try:
                object.__setattr__(self, "severity", DiagnosticSeverity(self.severity))
            except ValueError as exc:
                raise ContractValidationError("severity must be info, warning, or error") from exc
        if not isinstance(self.details, Mapping):
            raise ContractValidationError("diagnostic details must be an object")

    @property
    def needs_review(self) -> bool:
        return self.severity in {DiagnosticSeverity.WARNING, DiagnosticSeverity.ERROR}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity.value,
            "source_ids": list(self.source_ids),
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class MappingIdentity:
    version: str
    source: str
    accounts_count: int
    approximate_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not _MAPPING_VERSION.fullmatch(self.version):
            raise ContractValidationError("mapping version must be a lowercase SHA-256 hex digest")
        _nonempty(self.source, "mapping source")
        for name in ("accounts_count", "approximate_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractValidationError(f"{name} must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "source": self.source,
            "accounts_count": self.accounts_count,
            "approximate_count": self.approximate_count,
        }


@dataclass(frozen=True)
class ColumnClassification:
    column_id: str
    raw_header: str
    role: ColumnRole
    year: int | None = None
    evidence_source_ids: tuple[str, ...] = ()
    method: ClassificationMethod = ClassificationMethod.UNKNOWN
    needs_review: bool = False
    review_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty(self.column_id, "column_id")
        if not isinstance(self.raw_header, str):
            raise ContractValidationError("raw_header must be a string")
        if not isinstance(self.role, ColumnRole):
            try:
                object.__setattr__(self, "role", ColumnRole(self.role))
            except ValueError as exc:
                raise ContractValidationError("column role must be current, previous, other, or unknown") from exc
        object.__setattr__(self, "year", _year(self.year))
        object.__setattr__(self, "evidence_source_ids", _ids(self.evidence_source_ids, "evidence_source_ids"))
        if not isinstance(self.method, ClassificationMethod):
            try:
                object.__setattr__(self, "method", ClassificationMethod(self.method))
            except ValueError as exc:
                raise ContractValidationError("classification method must be deterministic, llm, or unknown") from exc
        _boolean(self.needs_review, "needs_review")
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        if self.role is ColumnRole.UNKNOWN and not self.needs_review:
            object.__setattr__(self, "needs_review", True)
        if self.method is ClassificationMethod.UNKNOWN and self.role is not ColumnRole.UNKNOWN:
            raise ContractValidationError("unknown classification method must retain an unknown role")
        if self.needs_review and not reasons:
            raise ContractValidationError("a column needing review must include a review reason")
        if self.role in {ColumnRole.OTHER, ColumnRole.UNKNOWN} and self.year is not None:
            raise ContractValidationError("other and unknown columns must not claim a current/previous year")

    def to_dict(self) -> dict[str, Any]:
        return {
            "column_id": self.column_id,
            "raw_header": self.raw_header,
            "role": self.role.value,
            "year": self.year,
            "evidence_source_ids": list(self.evidence_source_ids),
            "method": self.method.value,
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class SoftwareEvidence:
    detected_software: str | None = None
    candidates: tuple[str, ...] = ()
    evidence_source_ids: tuple[str, ...] = ()
    needs_review: bool = False
    review_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _optional_text(self.detected_software, "detected_software")
        if self.detected_software is not None and not self.detected_software.strip():
            raise ContractValidationError("detected_software must be null or a non-empty string")
        candidates = tuple(_nonempty(item, "software candidate") for item in self.candidates)
        if len(set(candidates)) != len(candidates):
            raise ContractValidationError("software candidates must be unique")
        object.__setattr__(self, "candidates", candidates)
        object.__setattr__(self, "evidence_source_ids", _ids(self.evidence_source_ids, "evidence_source_ids"))
        reasons = _review_reasons(self.review_reasons)
        _boolean(self.needs_review, "needs_review")
        if self.detected_software is None:
            if not reasons:
                reasons = (
                    "Software identification is unavailable; shared mappings remain usable.",
                )
            object.__setattr__(self, "needs_review", True)
        object.__setattr__(self, "review_reasons", reasons)
        if self.needs_review and not reasons:
            raise ContractValidationError("software evidence needing review must include a reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected_software": self.detected_software,
            "candidates": list(self.candidates),
            "evidence_source_ids": list(self.evidence_source_ids),
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class Observation:
    observation_id: str
    account_nr: str | None
    raw_label: str
    section_heading: str | None
    column_header: str | None
    column_role: ColumnRole
    year: int | None
    raw_amount: str | None
    normalized_amount: Decimal | str | None
    source_refs: tuple[SourceReference, ...]
    mapping_method: MappingMethod
    mapping_entry_refs: tuple[str, ...] = ()
    proposed_entry_ref: str | None = None
    candidate_entry_refs: tuple[str, ...] = ()
    match_reason: str | None = None
    row_kind: RowKind = RowKind.UNKNOWN
    needs_review: bool = False
    review_reasons: tuple[str, ...] = ()
    suspected_overlap_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty(self.observation_id, "observation_id")
        _optional_text(self.account_nr, "account_nr")
        if self.account_nr is not None and not self.account_nr.strip():
            raise ContractValidationError("account_nr must be null or a non-empty string")
        if not isinstance(self.raw_label, str):
            raise ContractValidationError("raw_label must be a string, including when the source label is blank")
        _optional_text(self.section_heading, "section_heading")
        _optional_text(self.column_header, "column_header")
        if not isinstance(self.column_role, ColumnRole):
            try:
                object.__setattr__(self, "column_role", ColumnRole(self.column_role))
            except ValueError as exc:
                raise ContractValidationError("invalid observation column role") from exc
        object.__setattr__(self, "year", _year(self.year))
        if self.raw_amount is not None and not isinstance(self.raw_amount, str):
            raise ContractValidationError("raw_amount must be a string or null")
        if self.normalized_amount is not None:
            object.__setattr__(self, "normalized_amount", parse_decimal(self.normalized_amount))
            if self.raw_amount is None:
                raise ContractValidationError("a normalized amount must retain its raw source string")
        if self.normalized_amount is None and self.raw_amount not in (None, "") and not self.needs_review:
            raise ContractValidationError("an unparsed non-empty amount must be marked for review")
        refs = tuple(self.source_refs)
        if not refs or not all(isinstance(ref, SourceReference) for ref in refs):
            raise ContractValidationError("an observation must retain one or more typed source references")
        if len({ref.source_id for ref in refs}) != len(refs):
            raise ContractValidationError("observation source references must have unique source IDs")
        object.__setattr__(self, "source_refs", refs)
        if not isinstance(self.mapping_method, MappingMethod):
            try:
                object.__setattr__(self, "mapping_method", MappingMethod(self.mapping_method))
            except ValueError as exc:
                raise ContractValidationError("mapping method must be account, approximate, or unmatched") from exc
        object.__setattr__(self, "mapping_entry_refs", _ids(self.mapping_entry_refs, "mapping_entry_refs"))
        object.__setattr__(self, "candidate_entry_refs", _ids(self.candidate_entry_refs, "candidate_entry_refs"))
        _optional_text(self.proposed_entry_ref, "proposed_entry_ref")
        _optional_text(self.match_reason, "match_reason")
        if not isinstance(self.row_kind, RowKind):
            try:
                object.__setattr__(self, "row_kind", RowKind(self.row_kind))
            except ValueError as exc:
                raise ContractValidationError("row_kind must be detail, subtotal, total, or unknown") from exc
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        object.__setattr__(self, "suspected_overlap_ids", _ids(self.suspected_overlap_ids, "suspected_overlap_ids"))
        if self.mapping_method is MappingMethod.ACCOUNT and self.account_nr is None:
            raise ContractValidationError("account mapping requires a leading account number")
        if self.mapping_method is MappingMethod.APPROXIMATE and self.account_nr is not None:
            raise ContractValidationError("approximate mapping is only allowed without an account number")
        if self.proposed_entry_ref is not None and self.proposed_entry_ref not in self.candidate_entry_refs:
            raise ContractValidationError("proposed approximate entry must be in candidate_entry_refs")
        if self.proposed_entry_ref is not None and self.mapping_method is not MappingMethod.APPROXIMATE:
            raise ContractValidationError("only an approximate observation may propose an entry")
        if self.mapping_method is not MappingMethod.APPROXIMATE and self.candidate_entry_refs:
            raise ContractValidationError("approximate candidate refs require the approximate mapping route")
        if self.column_role in {ColumnRole.OTHER, ColumnRole.UNKNOWN} and self.year is not None:
            raise ContractValidationError("other and unknown observations must not claim a current/previous year")
        if not self.raw_label.strip() and self.normalized_amount is not None and not self.needs_review:
            raise ContractValidationError("an amount without a source label must be marked for review")
        if self.column_role is ColumnRole.UNKNOWN and not self.needs_review:
            raise ContractValidationError("an observation with an unknown period role needs review")
        if (
            self.mapping_method is MappingMethod.UNMATCHED
            or (self.mapping_method is MappingMethod.APPROXIMATE and self.proposed_entry_ref is None)
        ) and self.normalized_amount is not None and not self.needs_review:
            raise ContractValidationError("an unresolved mapping with an amount needs review")
        _boolean(self.needs_review, "needs_review")
        if self.needs_review and not reasons:
            raise ContractValidationError("an observation needing review must include a review reason")

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(ref.source_id for ref in self.source_refs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "account_nr": self.account_nr,
            "raw_label": self.raw_label,
            "section_heading": self.section_heading,
            "column_header": self.column_header,
            "column_role": self.column_role.value,
            "year": self.year,
            "raw_amount": self.raw_amount,
            "normalized_amount": (
                decimal_to_json(self.normalized_amount)
                if self.normalized_amount is not None
                else None
            ),
            "source_refs": [ref.to_dict() for ref in self.source_refs],
            "mapping_method": self.mapping_method.value,
            "mapping_entry_refs": list(self.mapping_entry_refs),
            "proposed_entry_ref": self.proposed_entry_ref,
            "candidate_entry_refs": list(self.candidate_entry_refs),
            "match_reason": self.match_reason,
            "row_kind": self.row_kind.value,
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
            "suspected_overlap_ids": list(self.suspected_overlap_ids),
        }


@dataclass(frozen=True)
class CompactCell:
    cell_id: str
    row_id: str
    column_id: str
    raw_text: str
    normalized_amount: Decimal | str | None = None
    row_span: int = 1
    column_span: int = 1
    is_header: bool = False
    source_refs: tuple[SourceReference, ...] = ()

    def __post_init__(self) -> None:
        for name in ("cell_id", "row_id", "column_id"):
            _nonempty(getattr(self, name), name)
        if not isinstance(self.raw_text, str):
            raise ContractValidationError("cell raw_text must be a string")
        _boolean(self.is_header, "is_header")
        if self.normalized_amount is not None:
            object.__setattr__(self, "normalized_amount", parse_decimal(self.normalized_amount))
        for name in ("row_span", "column_span"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ContractValidationError(f"{name} must be a positive integer")
        refs = tuple(self.source_refs)
        if not all(isinstance(ref, SourceReference) for ref in refs):
            raise ContractValidationError("cell source_refs must contain SourceReference values")
        object.__setattr__(self, "source_refs", refs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_id": self.cell_id,
            "row_id": self.row_id,
            "column_id": self.column_id,
            "raw_text": self.raw_text,
            "normalized_amount": (
                decimal_to_json(self.normalized_amount)
                if self.normalized_amount is not None
                else None
            ),
            "row_span": self.row_span,
            "column_span": self.column_span,
            "is_header": self.is_header,
            "source_refs": [ref.to_dict() for ref in self.source_refs],
        }


@dataclass(frozen=True)
class CompactColumn:
    column_id: str
    raw_header: str
    classification: ColumnClassification | None = None
    is_label: bool = False

    def __post_init__(self) -> None:
        _nonempty(self.column_id, "column_id")
        if not isinstance(self.raw_header, str):
            raise ContractValidationError("column raw_header must be a string")
        if self.classification is not None and self.classification.column_id != self.column_id:
            raise ContractValidationError("column classification ID must match its column ID")
        _boolean(self.is_label, "is_label")

    def to_dict(self) -> dict[str, Any]:
        return {
            "column_id": self.column_id,
            "raw_header": self.raw_header,
            "classification": self.classification.to_dict() if self.classification else None,
            "is_label": self.is_label,
        }


@dataclass(frozen=True)
class CompactRow:
    row_id: str
    cells: tuple[CompactCell, ...]
    section_heading: str | None = None

    def __post_init__(self) -> None:
        _nonempty(self.row_id, "row_id")
        _optional_text(self.section_heading, "section_heading")
        cells = tuple(self.cells)
        if not all(isinstance(cell, CompactCell) and cell.row_id == self.row_id for cell in cells):
            raise ContractValidationError("row cells must be CompactCell values for this row ID")
        if len({cell.cell_id for cell in cells}) != len(cells):
            raise ContractValidationError("cell IDs must be unique within a row")
        object.__setattr__(self, "cells", cells)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "section_heading": self.section_heading,
            "cells": [cell.to_dict() for cell in self.cells],
        }


@dataclass(frozen=True)
class CompactTable:
    table_id: str
    document_id: str
    page_ids: tuple[str, ...]
    columns: tuple[CompactColumn, ...]
    rows: tuple[CompactRow, ...]
    section_context: tuple[str, ...] = ()
    source_refs: tuple[SourceReference, ...] = ()
    needs_review: bool = False
    review_reasons: tuple[str, ...] = ()
    page_headers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty(self.table_id, "table_id")
        _nonempty(self.document_id, "document_id")
        object.__setattr__(self, "page_ids", _ids(self.page_ids, "page_ids"))
        columns = tuple(self.columns)
        rows = tuple(self.rows)
        if len({column.column_id for column in columns}) != len(columns):
            raise ContractValidationError("column IDs must be unique within a table")
        if len({row.row_id for row in rows}) != len(rows):
            raise ContractValidationError("row IDs must be unique within a table")
        cell_ids = [cell.cell_id for row in rows for cell in row.cells]
        if len(set(cell_ids)) != len(cell_ids):
            raise ContractValidationError("cell IDs must be unique within a table")
        column_ids = {column.column_id for column in columns}
        if any(cell.column_id not in column_ids for row in rows for cell in row.cells):
            raise ContractValidationError("each table cell must reference a declared column")
        object.__setattr__(self, "columns", columns)
        object.__setattr__(self, "rows", rows)
        object.__setattr__(self, "section_context", tuple(_nonempty(item, "section context") for item in self.section_context))
        refs = tuple(self.source_refs)
        if not all(isinstance(ref, SourceReference) for ref in refs):
            raise ContractValidationError("table source_refs must contain SourceReference values")
        object.__setattr__(self, "source_refs", refs)
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        _boolean(self.needs_review, "needs_review")
        period_roles = [
            column.classification.role
            for column in columns
            if not column.is_label
            and column.classification is not None
            and column.classification.role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}
        ]
        duplicate_period_role = len(period_roles) != len(set(period_roles))
        unresolved_column = any(
            not column.is_label
            and (
                column.classification is None
                or column.classification.role is ColumnRole.UNKNOWN
                or column.classification.needs_review
            )
            for column in columns
        )
        if (duplicate_period_role or unresolved_column) and not self.needs_review:
            details = []
            for column in columns:
                if column.is_label:
                    continue
                classification = column.classification
                role = classification.role if classification else None
                if (classification is None or role is ColumnRole.UNKNOWN
                        or classification.needs_review or (role in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}
                                                            and period_roles.count(role) > 1)):
                    details.append(f"{column.column_id} (role={role.value if role else 'unclassified'}"
                                   f", needs_review={classification.needs_review if classification else True})")
            raise ContractValidationError(
                f"unresolved or duplicate table column roles need review: table={self.table_id}; "
                + ", ".join(details)
            )
        if self.needs_review and not reasons:
            raise ContractValidationError("a table needing review must include a review reason")

    def compact_row_view(self, row_id: str) -> dict[str, Any]:
        """Return a review-friendly row view without creating new observations."""
        row = next((item for item in self.rows if item.row_id == row_id), None)
        if row is None:
            raise KeyError(row_id)
        columns = {column.column_id: column for column in self.columns}
        label_parts: list[str] = []
        current: list[dict[str, Any]] = []
        previous: list[dict[str, Any]] = []
        other: list[dict[str, Any]] = []
        unknown: list[dict[str, Any]] = []
        source_ids: list[str] = []
        review_reasons = list(self.review_reasons) if self.needs_review else []
        for cell in row.cells:
            column = columns[cell.column_id]
            classification = column.classification
            value = {
                "column_id": cell.column_id,
                "header": column.raw_header,
                "raw_text": cell.raw_text,
                "source_ids": [ref.source_id for ref in cell.source_refs],
            }
            source_ids.extend(value["source_ids"])
            if column.is_label:
                if cell.raw_text.strip():
                    label_parts.append(cell.raw_text.strip())
                continue
            if classification is not None and classification.needs_review:
                review_reasons.extend(classification.review_reasons)
            if classification is None or classification.role is ColumnRole.UNKNOWN:
                unknown.append(value)
            elif classification.role is ColumnRole.CURRENT:
                current.append(value)
            elif classification.role is ColumnRole.PREVIOUS:
                previous.append(value)
            else:
                other.append(value)
        if len(current) > 1 or len(previous) > 1:
            review_reasons.append("Multiple columns have the same period role.")
        if unknown and not any(
            columns[value["column_id"]].classification is not None
            and columns[value["column_id"]].classification.needs_review
            for value in unknown
        ):
            review_reasons.append("A column role is unresolved.")

        def single_raw(items: list[dict[str, Any]]) -> str | None:
            return items[0]["raw_text"] if len(items) == 1 else None

        return {
            "row_id": row.row_id,
            "number_name": " ".join(label_parts) or None,
            "previous": single_raw(previous),
            "current": single_raw(current),
            "previous_values": previous,
            "current_values": current,
            "other_values": other,
            "unknown_values": unknown,
            "source_ids": list(dict.fromkeys(source_ids)),
            "needs_review": self.needs_review or bool(review_reasons),
            "review_reasons": list(dict.fromkeys(review_reasons)),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "document_id": self.document_id,
            "page_ids": list(self.page_ids),
            "section_context": list(self.section_context),
            "source_refs": [ref.to_dict() for ref in self.source_refs],
            "columns": [column.to_dict() for column in self.columns],
            "rows": [row.to_dict() for row in self.rows],
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class FeatureResult:
    feature_nr: str
    type: ColumnRole
    observation_ids: tuple[str, ...]
    mapping_entry_refs: tuple[str, ...]
    needs_review: bool = False
    review_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty(self.feature_nr, "feature_nr")
        if not isinstance(self.type, ColumnRole):
            try:
                object.__setattr__(self, "type", ColumnRole(self.type))
            except ValueError as exc:
                raise ContractValidationError("feature result type must be current or previous") from exc
        if self.type not in {ColumnRole.CURRENT, ColumnRole.PREVIOUS}:
            raise ContractValidationError("feature result type must be current or previous")
        object.__setattr__(self, "observation_ids", _ids(self.observation_ids, "observation_ids"))
        object.__setattr__(self, "mapping_entry_refs", _ids(self.mapping_entry_refs, "mapping_entry_refs"))
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        _boolean(self.needs_review, "needs_review")
        if self.needs_review and not reasons:
            raise ContractValidationError("a feature result needing review must include a review reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature_nr": self.feature_nr,
            "type": self.type.value,
            "observation_ids": list(self.observation_ids),
            "mapping_entry_refs": list(self.mapping_entry_refs),
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class ExtractionResponse:
    mapping_version: str
    software: SoftwareEvidence
    column_classifications: tuple[ColumnClassification, ...]
    observations: tuple[Observation, ...]
    needs_review: bool
    diagnostics: tuple[ReviewDiagnostic, ...] = ()
    review_reasons: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ExtractionResponse":
        """Validate a provider response and convert it into exact domain types."""
        validate_json(value, "extraction-response")

        def source_ref(item: Mapping[str, Any]) -> SourceReference:
            return SourceReference(**item)

        software_value = value["software"]
        software = SoftwareEvidence(
            detected_software=software_value["detected_software"],
            candidates=tuple(software_value["candidates"]),
            evidence_source_ids=tuple(software_value["evidence_source_ids"]),
            needs_review=software_value["needs_review"],
            review_reasons=tuple(software_value["review_reasons"]),
        )
        columns = tuple(
            ColumnClassification(
                column_id=item["column_id"],
                raw_header=item["raw_header"],
                role=ColumnRole(item["role"]),
                year=item["year"],
                evidence_source_ids=tuple(item["evidence_source_ids"]),
                method=ClassificationMethod(item["method"]),
                needs_review=item["needs_review"],
                review_reasons=tuple(item["review_reasons"]),
            )
            for item in value["column_classifications"]
        )
        observations = tuple(
            Observation(
                observation_id=item["observation_id"],
                account_nr=item["account_nr"],
                raw_label=item["raw_label"],
                section_heading=item["section_heading"],
                column_header=item["column_header"],
                column_role=ColumnRole(item["column_role"]),
                year=item["year"],
                raw_amount=item["raw_amount"],
                normalized_amount=item["normalized_amount"],
                source_refs=tuple(source_ref(ref) for ref in item["source_refs"]),
                mapping_method=MappingMethod(item["mapping_method"]),
                mapping_entry_refs=tuple(item["mapping_entry_refs"]),
                proposed_entry_ref=item["proposed_entry_ref"],
                candidate_entry_refs=tuple(item["candidate_entry_refs"]),
                match_reason=item["match_reason"],
                row_kind=RowKind(item["row_kind"]),
                needs_review=item["needs_review"],
                review_reasons=tuple(item["review_reasons"]),
                suspected_overlap_ids=tuple(item["suspected_overlap_ids"]),
            )
            for item in value["observations"]
        )
        diagnostics = tuple(
            ReviewDiagnostic(
                code=item["code"],
                message=item["message"],
                severity=DiagnosticSeverity(item["severity"]),
                source_ids=tuple(item["source_ids"]),
                details=item["details"],
            )
            for item in value["diagnostics"]
        )
        return cls(
            mapping_version=value["mapping_version"],
            software=software,
            column_classifications=columns,
            observations=observations,
            needs_review=value["needs_review"],
            diagnostics=diagnostics,
            review_reasons=tuple(value["review_reasons"]),
        )

    def __post_init__(self) -> None:
        if not _MAPPING_VERSION.fullmatch(self.mapping_version):
            raise ContractValidationError("mapping_version must be a lowercase SHA-256 hex digest")
        if not isinstance(self.software, SoftwareEvidence):
            raise ContractValidationError("software must be SoftwareEvidence")
        _boolean(self.needs_review, "needs_review")
        columns = tuple(self.column_classifications)
        observations = tuple(self.observations)
        diagnostics = tuple(self.diagnostics)
        if not all(isinstance(item, ColumnClassification) for item in columns):
            raise ContractValidationError("column_classifications contain an invalid model")
        if not all(isinstance(item, Observation) for item in observations):
            raise ContractValidationError("observations contain an invalid model")
        if not all(isinstance(item, ReviewDiagnostic) for item in diagnostics):
            raise ContractValidationError("diagnostics contain an invalid model")
        if len({item.column_id for item in columns}) != len(columns):
            raise ContractValidationError("column classification IDs must be unique")
        if len({item.observation_id for item in observations}) != len(observations):
            raise ContractValidationError("observation IDs must be unique")
        object.__setattr__(self, "column_classifications", columns)
        object.__setattr__(self, "observations", observations)
        object.__setattr__(self, "diagnostics", diagnostics)
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        derived_review = self.software.needs_review or any(
            item.needs_review for item in (*columns, *observations)
        ) or any(item.needs_review for item in diagnostics)
        if derived_review and not self.needs_review:
            raise ContractValidationError("import needs_review must include component review states")
        if self.needs_review and not reasons and not derived_review:
            raise ContractValidationError("an import needing review must include a review reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mapping_version": self.mapping_version,
            "software": self.software.to_dict(),
            "column_classifications": [item.to_dict() for item in self.column_classifications],
            "observations": [item.to_dict() for item in self.observations],
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class ImportResult:
    import_id: str
    mapping: MappingIdentity
    status: str
    software: SoftwareEvidence
    features: tuple[FeatureResult, ...]
    observations: tuple[Observation, ...]
    diagnostics: tuple[ReviewDiagnostic, ...]
    needs_review: bool
    review_reasons: tuple[str, ...] = ()
    source_locations: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def to_client_dict(self, *, include_evidence=False, documents=None) -> dict[str, Any]:
        from spe_autoimport.client_result import client_result
        return client_result(self, include_evidence=include_evidence, documents=documents)

    def to_client_json(self, *, include_evidence=False, documents=None) -> str:
        from spe_autoimport.client_result import dumps_client_result
        return dumps_client_result(self.to_client_dict(include_evidence=include_evidence, documents=documents))

    def __post_init__(self) -> None:
        _nonempty(self.import_id, "import_id")
        if not isinstance(self.mapping, MappingIdentity):
            raise ContractValidationError("mapping must be a MappingIdentity")
        if self.status not in {"succeeded", "partial", "failed"}:
            raise ContractValidationError("status must be succeeded, partial, or failed")
        if not isinstance(self.software, SoftwareEvidence):
            raise ContractValidationError("software must be SoftwareEvidence")
        _boolean(self.needs_review, "needs_review")
        features, observations, diagnostics = tuple(self.features), tuple(self.observations), tuple(self.diagnostics)
        if not all(isinstance(item, FeatureResult) for item in features):
            raise ContractValidationError("features contain an invalid model")
        if not all(isinstance(item, Observation) for item in observations):
            raise ContractValidationError("observations contain an invalid model")
        if not all(isinstance(item, ReviewDiagnostic) for item in diagnostics):
            raise ContractValidationError("diagnostics contain an invalid model")
        feature_keys = [(item.feature_nr, item.type) for item in features]
        if len(set(feature_keys)) != len(feature_keys):
            raise ContractValidationError("a result may contain only one feature result per feature/type")
        observation_ids = {item.observation_id for item in observations}
        if len(observation_ids) != len(observations):
            raise ContractValidationError("observation IDs must be unique")
        if any(
            source_id not in observation_ids
            for item in features
            for source_id in item.observation_ids
        ):
            raise ContractValidationError("feature result references an unknown observation ID")
        object.__setattr__(self, "features", features)
        object.__setattr__(self, "observations", observations)
        object.__setattr__(self, "diagnostics", diagnostics)
        reasons = _review_reasons(self.review_reasons)
        object.__setattr__(self, "review_reasons", reasons)
        derived_review = (
            self.software.needs_review
            or any(item.needs_review for item in features)
            or any(item.needs_review for item in observations)
            or any(item.needs_review for item in diagnostics)
        )
        if derived_review and not self.needs_review:
            raise ContractValidationError("result needs_review must include component review states")
        if self.needs_review and not reasons and not derived_review:
            raise ContractValidationError("a result needing review must include a review reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "import_id": self.import_id,
            "mapping": self.mapping.to_dict(),
            "status": self.status,
            "software": self.software.to_dict(),
            "features": [item.to_dict() for item in self.features],
            "observations": [item.to_dict() for item in self.observations],
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "needs_review": self.needs_review,
            "review_reasons": list(self.review_reasons),
        }


def schema_names() -> tuple[str, ...]:
    """Return the supported reusable JSON Schema contract names."""
    return tuple(sorted(_VALID_SCHEMA_NAMES))


def load_schema(name: str) -> dict[str, Any]:
    """Load a packaged JSON Schema for a CLI, LLM adapter, or HTTP boundary."""
    if name not in _VALID_SCHEMA_NAMES:
        raise KeyError(f"unknown schema {name!r}; choose from {', '.join(schema_names())}")
    path = files("spe_autoimport").joinpath("schemas", f"{name}.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


def validate_json(value: Any, schema_name: str) -> None:
    """Raise ContractValidationError when a serialized value violates a schema."""
    schema = load_schema(schema_name)
    errors = sorted(
        jsonschema.Draft202012Validator(schema).iter_errors(value),
        key=lambda error: (list(map(str, error.absolute_path)), error.message),
    )
    if errors:
        error = errors[0]
        location = ".".join(str(part) for part in error.absolute_path) or "$"
        raise ContractValidationError(f"{schema_name} schema violation at {location}: {error.message}")

