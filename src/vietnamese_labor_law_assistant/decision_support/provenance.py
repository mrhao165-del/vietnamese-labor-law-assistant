"""DecisionRule SHA-256 provenance gate and v2.0 temporal/version compatibility contract."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.rules import (
    DecisionRule,
    DecisionRuleRegistry,
    RuleReviewStatus,
    VersionedLegalBasis,
    default_decision_rule_registry,
)


class CanonicalChunkLookup(Protocol):
    """Port compatible with CanonicalSourceRegistry without importing guardrails."""

    def get(self, chunk_id: str) -> object | None: ...


class _StrictProvenanceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleProvenanceIssue(_StrictProvenanceModel):
    """Single provenance or review-status mismatch on a DecisionRule."""

    rule_id: str
    rule_version: str
    source_chunk_id: str
    reason_code: str
    detail: str


class RuleProvenanceValidationReport(_StrictProvenanceModel):
    """Summary of validating all DecisionRules against canonical law content checksums."""

    valid: bool
    total_rule_count: int = Field(ge=0)
    active_rule_count: int = Field(ge=0)
    active_rules_valid_count: int = Field(ge=0)
    active_rules_with_provenance_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    non_active_rule_ids: tuple[str, ...] = ()
    checked_chunk_ids: tuple[str, ...] = ()
    issues: tuple[RuleProvenanceIssue, ...] = ()


class RuleProvenanceError(ValueError):
    """Raised when fail-closed DecisionRule provenance initialization fails."""

    def __init__(self, report: RuleProvenanceValidationReport) -> None:
        self.report = report
        summary = ", ".join(f"{item.rule_id}:{item.reason_code}" for item in report.issues[:5])
        super().__init__(f"DecisionRule provenance verification failed: {summary}")


class ProvisionVersionSnapshot(_StrictProvenanceModel):
    """Read-only provision snapshot contract mirrored for Week-14 v2.0 RuleResolver."""

    provision_version_id: str = Field(min_length=1, max_length=160)
    document_id: str = Field(min_length=1, max_length=80)
    document_version_id: str = Field(min_length=1, max_length=120)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_labels: tuple[str, ...] = ()
    source_chunk_id: str = Field(min_length=1, max_length=120)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    valid_from: date | None = None
    valid_to: date | None = None
    status: Literal["EFFECTIVE", "SUPERSEDED", "DRAFT", "PARTIALLY_AMENDED"] = "EFFECTIVE"

    @model_validator(mode="after")
    def validate_temporal_window(self) -> ProvisionVersionSnapshot:
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be strictly after valid_from")
        return self


class CompatibilityFailureCode(StrEnum):
    """Structured failure reasons causing FAIL-CLOSED RULE_VERSION_UNAVAILABLE."""

    RULE_NOT_REVIEWED_ACTIVE = "RULE_NOT_REVIEWED_ACTIVE"
    RULE_NOT_EFFECTIVE_AT_DATE = "RULE_NOT_EFFECTIVE_AT_DATE"
    PROVISION_NOT_EFFECTIVE_AT_DATE = "PROVISION_NOT_EFFECTIVE_AT_DATE"
    PROVISION_DRAFT_STATUS = "PROVISION_DRAFT_STATUS"
    PROVISION_SUPERSEDED_WITHOUT_AS_OF_DATE = "PROVISION_SUPERSEDED_WITHOUT_AS_OF_DATE"
    DOCUMENT_MISMATCH = "DOCUMENT_MISMATCH"
    DOCUMENT_VERSION_MISMATCH = "DOCUMENT_VERSION_MISMATCH"
    PROVISION_VERSION_MISMATCH = "PROVISION_VERSION_MISMATCH"
    COORDINATE_MISMATCH = "COORDINATE_MISMATCH"
    POINT_LABEL_MISSING = "POINT_LABEL_MISSING"
    CONTENT_SHA256_MISMATCH = "CONTENT_SHA256_MISMATCH"
    MISSING_PROVISION_SNAPSHOT = "MISSING_PROVISION_SNAPSHOT"


class RuleSourceCompatibilityResult(_StrictProvenanceModel):
    """Deterministic compatibility verdict ready for v2.0 RuleResolver wiring."""

    compatible: bool
    rule_id: str
    rule_version: str
    as_of_date: date | None = None
    error_code: Literal["RULE_VERSION_UNAVAILABLE"] | None = None
    failure_codes: tuple[CompatibilityFailureCode, ...] = ()
    details: tuple[str, ...] = ()


class _CanonicalFileLookup:
    """Internal fixed-path lookup used when no CanonicalSourceRegistry is injected."""

    def __init__(self, records_by_id: Mapping[str, Mapping[str, object]]) -> None:
        self._records_by_id = records_by_id

    def get(self, chunk_id: str) -> object | None:
        return self._records_by_id.get(chunk_id)


def _load_fixed_canonical_lookup() -> tuple[_CanonicalFileLookup | None, str | None]:
    if not CANONICAL_CLAUSES_PATH.is_file():
        return None, f"canonical corpus file not found: {CANONICAL_CLAUSES_PATH}"
    loaded: dict[str, Mapping[str, object]] = {}
    for line_number, line in enumerate(
        CANONICAL_CLAUSES_PATH.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return None, f"malformed JSON in canonical corpus at line {line_number}"
        if not isinstance(obj, dict):
            return None, f"expected JSON object in canonical corpus at line {line_number}"
        cid = obj.get("chunk_id")
        if isinstance(cid, str) and cid:
            if cid in loaded:
                return None, f"duplicate chunk_id in canonical corpus: {cid}"
            loaded[cid] = obj
    return _CanonicalFileLookup(loaded), None


def _get_field(record: object, field_name: str, default: object = None) -> object:
    if isinstance(record, Mapping):
        return record.get(field_name, default)
    return getattr(record, field_name, default)


def _coerce_date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _date_in_half_open(target: date, valid_from: date | None, valid_to: date | None) -> bool:
    if valid_from is not None and target < valid_from:
        return False
    if valid_to is not None and target >= valid_to:
        return False
    return True


def _validate_single_basis(
    rule: DecisionRule,
    basis: VersionedLegalBasis,
    lookup: CanonicalChunkLookup,
) -> list[RuleProvenanceIssue]:
    issues: list[RuleProvenanceIssue] = []
    chunk = lookup.get(basis.source_chunk_id)
    if chunk is None:
        return [
            RuleProvenanceIssue(
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                source_chunk_id=basis.source_chunk_id,
                reason_code="MISSING_CANONICAL_CHUNK",
                detail=f"Chunk {basis.source_chunk_id!r} absent from canonical snapshot",
            )
        ]

    actual_doc = _get_field(chunk, "document_id")
    if actual_doc != basis.document_id:
        issues.append(
            RuleProvenanceIssue(
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                source_chunk_id=basis.source_chunk_id,
                reason_code="DOCUMENT_ID_MISMATCH",
                detail=f"expected document_id={basis.document_id!r}, got {actual_doc!r}",
            )
        )

    actual_article = _get_field(chunk, "article_number")
    actual_clause = _get_field(chunk, "clause_number")
    if actual_article != basis.article or (
        basis.clause is not None and actual_clause != basis.clause
    ):
        issues.append(
            RuleProvenanceIssue(
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                source_chunk_id=basis.source_chunk_id,
                reason_code="COORDINATE_MISMATCH",
                detail=(
                    f"expected Art {basis.article} Clause {basis.clause}, "
                    f"got Art {actual_article!r} Clause {actual_clause!r}"
                ),
            )
        )

    if basis.point is not None:
        raw_labels = _get_field(chunk, "point_labels", ())
        labels = set(raw_labels) if isinstance(raw_labels, (list, tuple, set)) else set()
        single_point = _get_field(chunk, "point_label")
        if basis.point not in labels and basis.point != single_point:
            issues.append(
                RuleProvenanceIssue(
                    rule_id=rule.rule_id,
                    rule_version=rule.rule_version,
                    source_chunk_id=basis.source_chunk_id,
                    reason_code="POINT_LABEL_MISMATCH",
                    detail=f"point {basis.point!r} absent in chunk point_labels {sorted(labels)}",
                )
            )

    actual_sha = _get_field(chunk, "content_sha256")
    normalized_sha = actual_sha.lower() if isinstance(actual_sha, str) else actual_sha
    if normalized_sha != basis.content_sha256:
        issues.append(
            RuleProvenanceIssue(
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                source_chunk_id=basis.source_chunk_id,
                reason_code="CONTENT_SHA256_MISMATCH",
                detail=(f"expected content_sha256={basis.content_sha256}, got {normalized_sha!r}"),
            )
        )

    chunk_snapshot_raw = _get_field(chunk, "data_snapshot_date")
    if chunk_snapshot_raw is not None:
        chunk_snapshot = _coerce_date(chunk_snapshot_raw)
        if chunk_snapshot != basis.source_snapshot_date:
            issues.append(
                RuleProvenanceIssue(
                    rule_id=rule.rule_id,
                    rule_version=rule.rule_version,
                    source_chunk_id=basis.source_chunk_id,
                    reason_code="SNAPSHOT_DATE_MISMATCH",
                    detail=(
                        f"expected snapshot_date={basis.source_snapshot_date.isoformat()}, "
                        f"got {chunk_snapshot_raw!r}"
                    ),
                )
            )
    return issues


def validate_decision_rules_provenance(
    rules: Sequence[DecisionRule] | DecisionRuleRegistry | None = None,
    canonical_registry: CanonicalChunkLookup | None = None,
    *,
    fail_on_non_active: bool = False,
) -> RuleProvenanceValidationReport:
    """Validate 100% REVIEWED_ACTIVE DecisionRules against fixed canonical JSONL SHA-256."""
    if rules is None:
        rule_list: Sequence[DecisionRule] = default_decision_rule_registry().rules
    elif isinstance(rules, DecisionRuleRegistry):
        rule_list = rules.rules
    else:
        rule_list = tuple(rules)

    active_rules = [r for r in rule_list if r.review_status is RuleReviewStatus.REVIEWED_ACTIVE]
    non_active_ids = tuple(
        f"{r.rule_id}@{r.rule_version}:{r.review_status.value}"
        for r in rule_list
        if r.review_status is not RuleReviewStatus.REVIEWED_ACTIVE
    )

    lookup: CanonicalChunkLookup | None = canonical_registry
    if lookup is None:
        lookup, load_error = _load_fixed_canonical_lookup()
        if lookup is None:
            return RuleProvenanceValidationReport(
                valid=False,
                total_rule_count=len(rule_list),
                active_rule_count=len(active_rules),
                active_rules_valid_count=0,
                active_rules_with_provenance_rate=(0.0 if active_rules else None),
                non_active_rule_ids=non_active_ids,
                checked_chunk_ids=(),
                issues=(
                    RuleProvenanceIssue(
                        rule_id="*",
                        rule_version="*",
                        source_chunk_id="*",
                        reason_code="CANONICAL_CORPUS_UNAVAILABLE",
                        detail=load_error or "canonical corpus unavailable",
                    ),
                ),
            )

    all_issues: list[RuleProvenanceIssue] = []
    checked_chunks: list[str] = []
    valid_active_count = 0

    for rule in active_rules:
        rule_issues: list[RuleProvenanceIssue] = []
        for basis in rule.legal_basis:
            checked_chunks.append(basis.source_chunk_id)
            rule_issues.extend(_validate_single_basis(rule, basis, lookup))
        if not rule_issues:
            valid_active_count += 1
        all_issues.extend(rule_issues)

    if fail_on_non_active:
        for rule in rule_list:
            if rule.review_status is not RuleReviewStatus.REVIEWED_ACTIVE:
                all_issues.append(
                    RuleProvenanceIssue(
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        source_chunk_id=rule.legal_basis[0].source_chunk_id,
                        reason_code="NON_ACTIVE_RULE_STATUS",
                        detail=f"rule has review_status={rule.review_status.value}",
                    )
                )

    rate: float | None = (valid_active_count / len(active_rules)) if active_rules else None
    is_valid = not all_issues and len(active_rules) == valid_active_count
    return RuleProvenanceValidationReport(
        valid=is_valid,
        total_rule_count=len(rule_list),
        active_rule_count=len(active_rules),
        active_rules_valid_count=valid_active_count,
        active_rules_with_provenance_rate=rate,
        non_active_rule_ids=non_active_ids,
        checked_chunk_ids=tuple(dict.fromkeys(checked_chunks)),
        issues=tuple(all_issues),
    )


def _match_snapshot(
    basis: VersionedLegalBasis,
    snapshots: Sequence[ProvisionVersionSnapshot],
    as_of_date: date | None = None,
) -> ProvisionVersionSnapshot | None:
    def _prefer(candidates: Sequence[ProvisionVersionSnapshot]) -> ProvisionVersionSnapshot | None:
        if not candidates:
            return None
        if as_of_date is not None:
            for item in candidates:
                if item.status != "DRAFT" and _date_in_half_open(
                    as_of_date, item.valid_from, item.valid_to
                ):
                    return item
        return candidates[0]

    by_chunk = [s for s in snapshots if s.source_chunk_id == basis.source_chunk_id]
    if by_chunk:
        return _prefer(by_chunk)
    if basis.provision_version_id is not None:
        by_pv = [s for s in snapshots if s.provision_version_id == basis.provision_version_id]
        if by_pv:
            return _prefer(by_pv)
    by_coord = [
        s
        for s in snapshots
        if s.document_id == basis.document_id
        and s.article_number == basis.article
        and s.clause_number == basis.clause
    ]
    return _prefer(by_coord)


def check_rule_source_compatibility(
    rule: DecisionRule,
    provision_version: ProvisionVersionSnapshot | Sequence[ProvisionVersionSnapshot],
    as_of_date: date | None = None,
    *,
    require_explicit_provision_version_id: bool = False,
) -> RuleSourceCompatibilityResult:
    """Verify rule review status, effective date window, and provision SHA-256 alignment."""
    snapshots: tuple[ProvisionVersionSnapshot, ...] = (
        (provision_version,)
        if isinstance(provision_version, ProvisionVersionSnapshot)
        else tuple(provision_version)
    )
    failure_codes: list[CompatibilityFailureCode] = []
    details: list[str] = []

    if rule.review_status is not RuleReviewStatus.REVIEWED_ACTIVE:
        failure_codes.append(CompatibilityFailureCode.RULE_NOT_REVIEWED_ACTIVE)
        details.append(f"Rule {rule.rule_id} has review_status={rule.review_status.value}")

    if as_of_date is not None and not _date_in_half_open(
        as_of_date, rule.valid_from, rule.valid_to
    ):
        failure_codes.append(CompatibilityFailureCode.RULE_NOT_EFFECTIVE_AT_DATE)
        details.append(
            f"Rule {rule.rule_id} is not effective at {as_of_date.isoformat()} "
            f"(window [{rule.valid_from}, {rule.valid_to}))"
        )

    for basis in rule.legal_basis:
        snap = _match_snapshot(basis, snapshots, as_of_date=as_of_date)
        if snap is None:
            failure_codes.append(CompatibilityFailureCode.MISSING_PROVISION_SNAPSHOT)
            details.append(f"No snapshot provided for {basis.source_chunk_id}")
            continue

        if snap.status == "DRAFT":
            failure_codes.append(CompatibilityFailureCode.PROVISION_DRAFT_STATUS)
            details.append(f"Provision {snap.provision_version_id} is DRAFT")

        if snap.status == "SUPERSEDED" and as_of_date is None:
            failure_codes.append(CompatibilityFailureCode.PROVISION_SUPERSEDED_WITHOUT_AS_OF_DATE)
            details.append(
                f"Provision {snap.provision_version_id} is SUPERSEDED with no as_of_date context"
            )

        if as_of_date is not None and not _date_in_half_open(
            as_of_date, snap.valid_from, snap.valid_to
        ):
            failure_codes.append(CompatibilityFailureCode.PROVISION_NOT_EFFECTIVE_AT_DATE)
            details.append(
                f"Provision {snap.provision_version_id} is outside window at "
                f"{as_of_date.isoformat()}"
            )

        if snap.document_id != basis.document_id:
            failure_codes.append(CompatibilityFailureCode.DOCUMENT_MISMATCH)
            details.append(
                f"document_id mismatch: rule={basis.document_id}, provision={snap.document_id}"
            )

        if snap.document_version_id != basis.document_version_id:
            failure_codes.append(CompatibilityFailureCode.DOCUMENT_VERSION_MISMATCH)
            details.append(
                f"document_version_id mismatch: rule={basis.document_version_id}, "
                f"provision={snap.document_version_id}"
            )

        if require_explicit_provision_version_id and basis.provision_version_id is None:
            failure_codes.append(CompatibilityFailureCode.PROVISION_VERSION_MISMATCH)
            details.append(f"Rule {rule.rule_id} missing explicit provision_version_id")
        elif (
            basis.provision_version_id is not None
            and snap.provision_version_id != basis.provision_version_id
        ):
            failure_codes.append(CompatibilityFailureCode.PROVISION_VERSION_MISMATCH)
            details.append(
                f"provision_version_id mismatch: rule={basis.provision_version_id}, "
                f"provision={snap.provision_version_id}"
            )

        if snap.article_number != basis.article or (
            basis.clause is not None and snap.clause_number != basis.clause
        ):
            failure_codes.append(CompatibilityFailureCode.COORDINATE_MISMATCH)
            details.append(
                f"coordinate mismatch: rule=({basis.article},{basis.clause}), "
                f"provision=({snap.article_number},{snap.clause_number})"
            )

        if basis.point is not None and basis.point not in snap.point_labels:
            failure_codes.append(CompatibilityFailureCode.POINT_LABEL_MISSING)
            details.append(f"point {basis.point!r} missing from {snap.point_labels!r}")

        if snap.content_sha256 != basis.content_sha256:
            failure_codes.append(CompatibilityFailureCode.CONTENT_SHA256_MISMATCH)
            details.append(
                f"content_sha256 mismatch on {basis.source_chunk_id}: "
                f"rule={basis.content_sha256}, provision={snap.content_sha256}"
            )

    deduped_codes = tuple(dict.fromkeys(failure_codes))
    return RuleSourceCompatibilityResult(
        compatible=not deduped_codes,
        rule_id=rule.rule_id,
        rule_version=rule.rule_version,
        as_of_date=as_of_date,
        error_code="RULE_VERSION_UNAVAILABLE" if deduped_codes else None,
        failure_codes=deduped_codes,
        details=tuple(details),
    )
