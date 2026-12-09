"""Fail-closed service facade for deterministic Week-6 DecisionRule evaluation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
    RetrievedEvidenceSnapshot,
    apply_decision_rules,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssue
from vietnamese_labor_law_assistant.decision_support.missing_facts import MissingFactReport
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.provenance import (
    CanonicalChunkLookup,
    ProvisionVersionSnapshot,
    RuleProvenanceError,
    RuleProvenanceValidationReport,
    validate_decision_rules_provenance,
)
from vietnamese_labor_law_assistant.decision_support.rule_resolver import (
    DecisionRuleResolutionResult,
    DecisionRuleResolver,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    DecisionRuleRegistry,
    default_decision_rule_registry,
)


class DecisionSupportRuleService:
    """Coordinate canonical provenance validation and deterministic zero-LLM rule application."""

    def __init__(
        self,
        *,
        rule_registry: DecisionRuleRegistry | None = None,
        issue_registry: IssueRegistry | None = None,
        canonical_registry: CanonicalChunkLookup | None = None,
        verify_provenance_on_init: bool = True,
        require_retrieved_evidence: bool = True,
    ) -> None:
        self.rule_registry = (
            default_decision_rule_registry() if rule_registry is None else rule_registry
        )
        self.issue_registry = default_issue_registry() if issue_registry is None else issue_registry
        self.rule_resolver = DecisionRuleResolver(self.rule_registry)
        self.require_retrieved_evidence = require_retrieved_evidence
        self.provenance_report: RuleProvenanceValidationReport | None = None
        if verify_provenance_on_init:
            report = validate_decision_rules_provenance(
                self.rule_registry,
                canonical_registry=canonical_registry,
                fail_on_non_active=False,
            )
            if not report.valid:
                raise RuleProvenanceError(report)
            self.provenance_report = report

    def evaluate_case(
        self,
        intake: CaseIntakeResult,
        refined_issues: Sequence[RefinedIssue],
        *,
        missing_fact_report: MissingFactReport | None = None,
        calculator_outputs: Sequence[CalculatorOutputRecord | Mapping[str, Any]] = (),
        retrieved_evidence: Sequence[str | RetrievedEvidenceSnapshot | Mapping[str, Any]] = (),
        as_of_date: date | None = None,
        provision_versions: Sequence[ProvisionVersionSnapshot] | None = None,
    ) -> CaseRuleEvaluationResult:
        """Apply REVIEWED_ACTIVE DecisionRules without LLM calls or unverified upgrades."""
        return apply_decision_rules(
            refined_issues,
            intake.facts,
            calculator_outputs=calculator_outputs,
            retrieved_evidence=retrieved_evidence,
            rules=self.rule_registry,
            missing_fact_report=missing_fact_report,
            issue_registry=self.issue_registry,
            require_retrieved_evidence=self.require_retrieved_evidence,
            as_of_date=as_of_date,
            provision_versions=provision_versions,
            provenance_verified=bool(self.provenance_report and self.provenance_report.valid),
        )

    def resolve_rules_for_issue(
        self,
        issue_code: IssueCode,
        *,
        as_of_date: date,
        active_provisions: Sequence[ProvisionVersionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> DecisionRuleResolutionResult:
        """Resolve compatible REVIEWED_ACTIVE DecisionRules for an issue at as_of_date."""
        return self.rule_resolver.resolve_for_issue(
            issue_code,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
        )
