"""v2.0 fail-closed DecisionRuleResolver synchronizing rules with active provisions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.provenance import (
    CompatibilityFailureCode,
    ProvisionVersionSnapshot,
    RuleSourceCompatibilityResult,
    check_rule_source_compatibility,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    DecisionRule,
    DecisionRuleRegistry,
    default_decision_rule_registry,
)


class _StrictDecisionResolverModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _date_in_half_open(target: date, valid_from: date | None, valid_to: date | None) -> bool:
    if valid_from is not None and target < valid_from:
        return False
    if valid_to is not None and target >= valid_to:
        return False
    return True


class DecisionRuleResolutionResult(_StrictDecisionResolverModel):
    """Deterministic compatibility verdict across all candidate rules for an IssueCode."""

    resolved: bool
    issue_code: IssueCode
    as_of_date: date
    compatible_rules: tuple[DecisionRule, ...] = ()
    rejected_results: tuple[RuleSourceCompatibilityResult, ...] = ()
    error_code: Literal["RULE_VERSION_UNAVAILABLE"] | None = None
    failure_codes: tuple[CompatibilityFailureCode, ...] = ()
    active_provision_version_ids: tuple[str, ...] = ()


class DecisionRuleResolver:
    """Resolve REVIEWED_ACTIVE DecisionRules verified against active ProvisionVersionSnapshots."""

    def __init__(self, rule_registry: DecisionRuleRegistry | None = None) -> None:
        self.rule_registry = (
            default_decision_rule_registry() if rule_registry is None else rule_registry
        )

    def resolve_for_issue(
        self,
        issue_code: IssueCode,
        *,
        as_of_date: date,
        active_provisions: Sequence[ProvisionVersionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> DecisionRuleResolutionResult:
        """Select all rules for issue_code compatible with active provisions at as_of_date."""
        valid_provisions = tuple(
            snap
            for snap in active_provisions
            if snap.status != "DRAFT"
            and _date_in_half_open(as_of_date, snap.valid_from, snap.valid_to)
        )
        candidate_rules = tuple(
            rule for rule in self.rule_registry.rules if rule.issue_code is issue_code
        )
        compatible: list[DecisionRule] = []
        rejected: list[RuleSourceCompatibilityResult] = []
        rejected_codes: list[CompatibilityFailureCode] = []

        for rule in candidate_rules:
            verdict = check_rule_source_compatibility(
                rule,
                valid_provisions if valid_provisions else active_provisions,
                as_of_date=as_of_date,
                require_explicit_provision_version_id=require_explicit_provision_version_id,
            )
            if verdict.compatible and valid_provisions:
                compatible.append(rule)
            else:
                rejected.append(verdict)
                rejected_codes.extend(verdict.failure_codes)

        if not valid_provisions and not rejected_codes:
            rejected_codes.append(CompatibilityFailureCode.MISSING_PROVISION_SNAPSHOT)

        return DecisionRuleResolutionResult(
            resolved=bool(compatible),
            issue_code=issue_code,
            as_of_date=as_of_date,
            compatible_rules=tuple(compatible),
            rejected_results=tuple(rejected),
            error_code=None if compatible else "RULE_VERSION_UNAVAILABLE",
            failure_codes=() if compatible else tuple(dict.fromkeys(rejected_codes)),
            active_provision_version_ids=tuple(
                snap.provision_version_id for snap in valid_provisions
            ),
        )

    def resolve_single_rule(
        self,
        rule_id: str,
        *,
        as_of_date: date,
        active_provisions: Sequence[ProvisionVersionSnapshot],
        require_explicit_provision_version_id: bool = False,
        rule_version: str | None = None,
    ) -> tuple[DecisionRule | None, RuleSourceCompatibilityResult]:
        """Resolve one explicit rule_id if compatible with active provisions at as_of_date."""
        candidates = [
            rule
            for rule in self.rule_registry.rules
            if rule.rule_id == rule_id
            and (rule_version is None or rule.rule_version == rule_version)
        ]
        if not candidates:
            verdict = RuleSourceCompatibilityResult(
                compatible=False,
                rule_id=rule_id,
                rule_version=rule_version or "0.0.0",
                as_of_date=as_of_date,
                error_code="RULE_VERSION_UNAVAILABLE",
                failure_codes=(CompatibilityFailureCode.MISSING_PROVISION_SNAPSHOT,),
                details=(f"Rule {rule_id!r} was not found in rule_registry",),
            )
            return None, verdict

        last_verdict: RuleSourceCompatibilityResult | None = None
        for rule in candidates:
            verdict = check_rule_source_compatibility(
                rule,
                active_provisions,
                as_of_date=as_of_date,
                require_explicit_provision_version_id=require_explicit_provision_version_id,
            )
            if verdict.compatible:
                return rule, verdict
            last_verdict = verdict
        assert last_verdict is not None
        return None, last_verdict
