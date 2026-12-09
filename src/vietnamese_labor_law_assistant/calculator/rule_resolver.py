"""v2.0 fail-closed RuleResolver synchronizing Calculator rules with active legal versions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .enums import ContractDurationType, EmployeeRole, NoticeSpecialCase
from .errors import InvalidInputCombinationError, RuleVersionUnavailableError
from .models import LegalBasis, NoticePeriodInput, ProbationTermsInput
from .rules import (
    DURATION_RULES,
    NOTICE_RULES,
    PROBATION_DURATION_RULES,
    PROBATION_WAGE_RULE,
    ContractDurationRule,
    NoticeRule,
    ProbationDurationRule,
    ProbationWageRule,
)


class _StrictCalculatorResolverModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CalculatorProvisionSnapshot(_StrictCalculatorResolverModel):
    """Read-only provision snapshot contract avoiding retrieval/ingestion imports."""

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
    def validate_temporal_window(self) -> CalculatorProvisionSnapshot:
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be strictly after valid_from")
        return self


class CalculatorRuleCompatibilityResult(_StrictCalculatorResolverModel):
    """Compatibility outcome for one CalculatorRule against active provision snapshots."""

    compatible: bool
    rule_id: str
    rule_version: str
    as_of_date: date
    error_code: Literal["RULE_VERSION_UNAVAILABLE"] | None = None
    failure_codes: tuple[str, ...] = ()
    details: tuple[str, ...] = ()


class _VersionedCalculatorRule(Protocol):
    @property
    def rule_id(self) -> str: ...

    @property
    def rule_version(self) -> str: ...

    @property
    def valid_from(self) -> date: ...

    @property
    def valid_to(self) -> date | None: ...

    @property
    def review_status(self) -> Literal["DRAFT", "REVIEWED_ACTIVE", "DEPRECATED"]: ...

    @property
    def legal_basis(self) -> tuple[LegalBasis, ...]: ...


_RuleT = TypeVar("_RuleT", bound=_VersionedCalculatorRule)


def _in_half_open(target: date, valid_from: date | None, valid_to: date | None) -> bool:
    if valid_from is not None and target < valid_from:
        return False
    if valid_to is not None and target >= valid_to:
        return False
    return True


def _match_snapshot(
    basis: LegalBasis,
    snapshots: Sequence[CalculatorProvisionSnapshot],
    as_of_date: date,
) -> CalculatorProvisionSnapshot | None:
    def _prefer(
        candidates: Sequence[CalculatorProvisionSnapshot],
    ) -> CalculatorProvisionSnapshot | None:
        if not candidates:
            return None
        for item in candidates:
            if item.status != "DRAFT" and _in_half_open(as_of_date, item.valid_from, item.valid_to):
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


class CalculatorRuleResolver:
    """Resolve time- and checksum-compatible calculator rules fail-closed."""

    def __init__(
        self,
        *,
        notice_rules: Sequence[NoticeRule] = NOTICE_RULES,
        duration_rules: Sequence[ContractDurationRule] = DURATION_RULES,
        probation_duration_rules: Sequence[ProbationDurationRule] = PROBATION_DURATION_RULES,
        probation_wage_rules: Sequence[ProbationWageRule] = (PROBATION_WAGE_RULE,),
    ) -> None:
        self.notice_rules = tuple(notice_rules)
        self.duration_rules = tuple(duration_rules)
        self.probation_duration_rules = tuple(probation_duration_rules)
        self.probation_wage_rules = tuple(probation_wage_rules)

    def check_rule_compatibility(
        self,
        rule: _VersionedCalculatorRule,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        as_of_date: date,
        *,
        require_explicit_provision_version_id: bool = False,
    ) -> CalculatorRuleCompatibilityResult:
        """Verify review_status, date window, provision identity, and SHA-256 checksum."""
        failure_codes: list[str] = []
        details: list[str] = []

        if rule.review_status != "REVIEWED_ACTIVE":
            failure_codes.append("RULE_NOT_REVIEWED_ACTIVE")
            details.append(f"Rule {rule.rule_id} has review_status={rule.review_status}")

        if not _in_half_open(as_of_date, rule.valid_from, rule.valid_to):
            failure_codes.append("RULE_NOT_EFFECTIVE_AT_DATE")
            details.append(
                f"Rule {rule.rule_id} outside window [{rule.valid_from}, {rule.valid_to}) "
                f"at {as_of_date.isoformat()}"
            )

        for basis in rule.legal_basis:
            snap = _match_snapshot(basis, active_provisions, as_of_date)
            if snap is None:
                failure_codes.append("MISSING_PROVISION_SNAPSHOT")
                details.append(f"No provision snapshot matches {basis.source_chunk_id}")
                continue
            if snap.status == "DRAFT":
                failure_codes.append("PROVISION_DRAFT_STATUS")
                details.append(f"Provision {snap.provision_version_id} has DRAFT status")
            if not _in_half_open(as_of_date, snap.valid_from, snap.valid_to):
                failure_codes.append("PROVISION_NOT_EFFECTIVE_AT_DATE")
                details.append(
                    f"Provision {snap.provision_version_id} outside window at "
                    f"{as_of_date.isoformat()}"
                )
            if snap.document_id != basis.document_id:
                failure_codes.append("DOCUMENT_MISMATCH")
                details.append(
                    f"document_id mismatch: rule={basis.document_id}, provision={snap.document_id}"
                )
            if (
                basis.document_version_id is not None
                and snap.document_version_id != basis.document_version_id
            ):
                failure_codes.append("DOCUMENT_VERSION_MISMATCH")
                details.append(
                    f"document_version_id mismatch: rule={basis.document_version_id}, "
                    f"provision={snap.document_version_id}"
                )
            if require_explicit_provision_version_id and basis.provision_version_id is None:
                failure_codes.append("PROVISION_VERSION_MISMATCH")
                details.append(f"Rule {rule.rule_id} missing explicit provision_version_id")
            elif (
                basis.provision_version_id is not None
                and snap.provision_version_id != basis.provision_version_id
            ):
                failure_codes.append("PROVISION_VERSION_MISMATCH")
                details.append(
                    f"provision_version_id mismatch: rule={basis.provision_version_id}, "
                    f"provision={snap.provision_version_id}"
                )
            if snap.article_number != basis.article or (
                basis.clause is not None and snap.clause_number != basis.clause
            ):
                failure_codes.append("COORDINATE_MISMATCH")
                details.append(
                    f"coordinate mismatch: rule=({basis.article},{basis.clause}), "
                    f"provision=({snap.article_number},{snap.clause_number})"
                )
            if basis.point is not None and basis.point not in snap.point_labels:
                failure_codes.append("POINT_LABEL_MISSING")
                details.append(f"point {basis.point!r} absent from {snap.point_labels!r}")
            if basis.content_sha256 is None or snap.content_sha256 != basis.content_sha256:
                failure_codes.append("CONTENT_SHA256_MISMATCH")
                details.append(
                    f"content_sha256 mismatch on {basis.source_chunk_id}: "
                    f"rule={basis.content_sha256}, provision={snap.content_sha256}"
                )

        deduped = tuple(dict.fromkeys(failure_codes))
        return CalculatorRuleCompatibilityResult(
            compatible=not deduped,
            rule_id=rule.rule_id,
            rule_version=rule.rule_version,
            as_of_date=as_of_date,
            error_code="RULE_VERSION_UNAVAILABLE" if deduped else None,
            failure_codes=deduped,
            details=tuple(details),
        )

    def _select_unique(
        self,
        candidates: Sequence[_RuleT],
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool,
        scope_label: str,
    ) -> _RuleT:
        compatible: list[_RuleT] = []
        rejected_codes: list[str] = []
        rejected_details: list[str] = []
        for rule in candidates:
            verdict = self.check_rule_compatibility(
                rule,
                active_provisions,
                as_of_date,
                require_explicit_provision_version_id=require_explicit_provision_version_id,
            )
            if verdict.compatible:
                compatible.append(rule)
            else:
                rejected_codes.extend(verdict.failure_codes)
                rejected_details.extend(verdict.details)

        if len(compatible) == 1:
            return compatible[0]
        if len(compatible) > 1:
            raise RuleVersionUnavailableError(
                f"Ambiguous {scope_label} rules for as_of_date={as_of_date.isoformat()}",
                failure_codes=("AMBIGUOUS_RULE_VERSION",),
                details=tuple(f"{r.rule_id}@{r.rule_version}" for r in compatible),
            )
        raise RuleVersionUnavailableError(
            f"No compatible {scope_label} rule available for as_of_date={as_of_date.isoformat()}",
            failure_codes=tuple(dict.fromkeys(rejected_codes)) or ("NO_MATCHING_RULE_VERSION",),
            details=tuple(rejected_details),
        )

    def resolve_notice_rule(
        self,
        payload: NoticePeriodInput,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> NoticeRule:
        """Select a version-verified Article 35 NoticeRule or raise RULE_VERSION_UNAVAILABLE."""
        if (
            payload.special_case == NoticeSpecialCase.SPECIAL_OCCUPATION_EXTERNAL_REGULATION
            and payload.employee_role != EmployeeRole.SPECIAL_OCCUPATION
        ):
            raise InvalidInputCombinationError(
                "special occupation requires SPECIAL_OCCUPATION role"
            )
        if (
            payload.special_case != NoticeSpecialCase.SPECIAL_OCCUPATION_EXTERNAL_REGULATION
            and payload.employee_role != EmployeeRole.STANDARD
        ):
            raise InvalidInputCombinationError("standard scope requires STANDARD role")

        matching = [
            rule
            for rule in self.notice_rules
            if rule.special_case == payload.special_case
            and rule.employee_role == payload.employee_role
            and (
                rule.contract_type is None
                or (
                    payload.contract_type is not None
                    and rule.contract_type == payload.contract_type
                )
            )
        ]
        return self._select_unique(
            matching,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
            scope_label="notice_period",
        )

    def resolve_contract_duration_rule(
        self,
        contract_type: ContractDurationType,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> ContractDurationRule:
        """Select a version-verified Article 20 ContractDurationRule or fail closed."""
        matching = [rule for rule in self.duration_rules if rule.contract_type == contract_type]
        return self._select_unique(
            matching,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
            scope_label="contract_duration",
        )

    def resolve_probation_rules(
        self,
        payload: ProbationTermsInput,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> tuple[ProbationDurationRule, ProbationWageRule | None]:
        """Select version-verified Articles 25 & 26 probation rules or fail closed."""
        dur_candidates = [
            rule for rule in self.probation_duration_rules if rule.job_level == payload.job_level
        ]
        dur_rule = self._select_unique(
            dur_candidates,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
            scope_label="probation_duration",
        )

        wage_rule: ProbationWageRule | None = None
        if payload.probation_wage_vnd is not None or payload.probation_wage_percent is not None:
            wage_rule = self._select_unique(
                self.probation_wage_rules,
                as_of_date=as_of_date,
                active_provisions=active_provisions,
                require_explicit_provision_version_id=require_explicit_provision_version_id,
                scope_label="probation_wage",
            )
        return dur_rule, wage_rule
