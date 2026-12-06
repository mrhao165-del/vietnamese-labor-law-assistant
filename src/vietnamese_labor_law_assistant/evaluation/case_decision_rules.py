"""Offline Week-6 DecisionRule evaluation contracts, matrix coverage, and runner."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    apply_decision_rules,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
)
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.provenance import (
    CanonicalChunkLookup,
    ProvisionVersionSnapshot,
    validate_decision_rules_provenance,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DECISION_RULES,
    ConclusionStrength,
    DecisionRuleRegistry,
    default_decision_rule_registry,
)


class _StrictRuleEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DecisionRuleEvalCase(_StrictRuleEvalModel):
    """Single deterministic offline evaluation case for Week-6 DecisionRule verification."""

    case_id: str = Field(pattern=r"^dsdr-\d{3}$")
    dataset_version: Literal["v1_2_week6_draft", "v1_2_week6"] = "v1_2_week6_draft"
    intake: CaseIntakeResult
    refined_issues: list[RefinedIssue] = Field(default_factory=list)
    calculator_outputs: list[CalculatorOutputRecord] = Field(default_factory=list)
    retrieved_chunk_ids: list[str] = Field(default_factory=list)
    require_retrieved_evidence: bool = True
    as_of_date: date | None = None
    provision_versions: list[ProvisionVersionSnapshot] | None = None
    expected_rule_ids: list[str | None] = Field(default_factory=list)
    expected_outcome_codes: list[str] = Field(default_factory=list)
    expected_strengths: list[ConclusionStrength] = Field(default_factory=list)
    expected_skipped_issues: list[IssueCode] = Field(default_factory=list)
    expected_leakage_blocked: int = Field(default=0, ge=0)
    expected_incompatible_count: int = Field(default=0, ge=0)
    tags: list[str] = Field(default_factory=list, max_length=12)
    frozen_final: bool = False
    notes: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_case_expectations(self) -> DecisionRuleEvalCase:
        """Ensure aligned expectation lengths and valid candidate issue links."""
        candidate_codes = {item.issue_code for item in self.intake.candidate_issues}
        refined_codes = [item.issue_code for item in self.refined_issues]
        if len(refined_codes) != len(set(refined_codes)):
            raise ValueError("refined_issues must contain unique issue_code values")
        if not set(refined_codes).issubset(candidate_codes):
            raise ValueError("refined_issues must reference candidate_issues from intake")
        if not (
            len(self.expected_rule_ids)
            == len(self.expected_outcome_codes)
            == len(self.expected_strengths)
        ):
            raise ValueError(
                "expected_rule_ids, expected_outcome_codes, and expected_strengths "
                "must have equal length"
            )
        return self


class DecisionRuleCaseOutcome(_StrictRuleEvalModel):
    """Per-case offline outcome comparing predicted LegalApplications with expectations."""

    case_id: str
    actual_rule_ids: tuple[str | None, ...]
    actual_outcome_codes: tuple[str, ...]
    actual_strengths: tuple[ConclusionStrength, ...]
    actual_skipped_issues: tuple[IssueCode, ...]
    leakage_blocked_count: int
    incompatible_rule_count: int
    llm_call_count: int
    matched: bool


class DecisionRuleMetrics(_StrictRuleEvalModel):
    """Aggregate Week-6 DecisionRule metrics; zero denominators strictly yield None."""

    case_count: int
    exact_case_match_count: int
    rule_matrix_unit_pass_rate: float | None
    active_rule_count: int
    active_rules_valid_count: int
    active_rules_with_provenance_rate: float | None
    llm_calls_in_rule_application: int
    critical_fact_leakage_count: int
    distinct_active_rules_exercised: int
    rule_coverage_rate: float | None


class DecisionRuleEvalRun(_StrictRuleEvalModel):
    """Complete deterministic evaluation output across Week-6 rule cases."""

    outcomes: tuple[DecisionRuleCaseOutcome, ...]
    metrics: DecisionRuleMetrics
    mismatched_case_ids: tuple[str, ...]


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator > 0 else None


def load_decision_rule_eval_cases(path: Path) -> list[DecisionRuleEvalCase]:
    """Load and validate an offline Week-6 DecisionRule evaluation JSONL file."""
    cases = [
        DecisionRuleEvalCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    validate_decision_rule_eval_cases(cases)
    return cases


def validate_decision_rule_eval_cases(cases: Sequence[DecisionRuleEvalCase]) -> None:
    """Require unique IDs, full 16-rule matrix coverage, and safety/edge scenario tags."""
    ids = [case.case_id for case in cases]
    if not cases or len(ids) != len(set(ids)):
        raise ValueError("DecisionRule evaluation cases require unique non-empty IDs")

    covered_rules = {
        rule_id for case in cases for rule_id in case.expected_rule_ids if isinstance(rule_id, str)
    }
    expected_active_ids = {rule.rule_id for rule in DEFAULT_DECISION_RULES}
    missing_rules = sorted(expected_active_ids - covered_rules)
    if missing_rules:
        raise ValueError(f"Week-6 dataset missing coverage for active rules: {missing_rules}")

    all_tags = {tag for case in cases for tag in case.tags}
    required_tags = {
        "contract_term",
        "notice_period",
        "no_notice_exception",
        "wage_delay_force_majeure",
        "external_regulation",
        "multi_issue",
        "anti_leakage",
        "calculator_conflict",
        "missing_evidence",
        "version_compatibility",
        "resolved_out",
        "unsupported_scope",
    }
    missing_tags = sorted(required_tags - all_tags)
    if missing_tags:
        raise ValueError(f"Week-6 dataset missing required tag coverage: {missing_tags}")


def evaluate_decision_rules(
    cases: Sequence[DecisionRuleEvalCase],
    *,
    rule_registry: DecisionRuleRegistry | None = None,
    canonical_registry: CanonicalChunkLookup | None = None,
) -> DecisionRuleEvalRun:
    """Deterministically evaluate Week-6 DecisionRules without LLM calls."""
    active_registry = default_decision_rule_registry() if rule_registry is None else rule_registry
    provenance_report = validate_decision_rules_provenance(
        active_registry,
        canonical_registry=canonical_registry,
        fail_on_non_active=True,
    )

    outcomes: list[DecisionRuleCaseOutcome] = []
    mismatched_ids: list[str] = []
    exercised_rules: set[str] = set()
    max_llm_calls = 0
    unblocked_leakages = 0

    for case in cases:
        result = apply_decision_rules(
            case.refined_issues,
            case.intake.facts,
            calculator_outputs=case.calculator_outputs,
            retrieved_evidence=case.retrieved_chunk_ids,
            rules=active_registry,
            require_retrieved_evidence=case.require_retrieved_evidence,
            as_of_date=case.as_of_date,
            provision_versions=case.provision_versions,
            provenance_verified=provenance_report.valid,
        )
        max_llm_calls = max(max_llm_calls, result.llm_call_count)
        actual_rule_ids = tuple(app.rule_id for app in result.applications)
        actual_outcomes = tuple(app.outcome_code for app in result.applications)
        actual_strengths = tuple(app.conclusion_strength for app in result.applications)
        actual_skipped = tuple(skip.issue_code for skip in result.skipped_issues)

        for rid in actual_rule_ids:
            if rid is not None:
                exercised_rules.add(rid)

        if case.expected_leakage_blocked > 0 and (
            result.critical_fact_leakage_blocked_count < case.expected_leakage_blocked
            or any(rid is not None for rid in actual_rule_ids)
        ):
            unblocked_leakages += 1

        matched = (
            actual_rule_ids == tuple(case.expected_rule_ids)
            and actual_outcomes == tuple(case.expected_outcome_codes)
            and actual_strengths == tuple(case.expected_strengths)
            and actual_skipped == tuple(case.expected_skipped_issues)
            and result.critical_fact_leakage_blocked_count == case.expected_leakage_blocked
            and result.incompatible_rule_count == case.expected_incompatible_count
            and result.llm_call_count == 0
        )
        if not matched:
            mismatched_ids.append(case.case_id)

        outcomes.append(
            DecisionRuleCaseOutcome(
                case_id=case.case_id,
                actual_rule_ids=actual_rule_ids,
                actual_outcome_codes=actual_outcomes,
                actual_strengths=actual_strengths,
                actual_skipped_issues=actual_skipped,
                leakage_blocked_count=result.critical_fact_leakage_blocked_count,
                incompatible_rule_count=result.incompatible_rule_count,
                llm_call_count=result.llm_call_count,
                matched=matched,
            )
        )

    matched_count = len(cases) - len(mismatched_ids)
    metrics = DecisionRuleMetrics(
        case_count=len(cases),
        exact_case_match_count=matched_count,
        rule_matrix_unit_pass_rate=_ratio(matched_count, len(cases)),
        active_rule_count=provenance_report.active_rule_count,
        active_rules_valid_count=provenance_report.active_rules_valid_count,
        active_rules_with_provenance_rate=provenance_report.active_rules_with_provenance_rate,
        llm_calls_in_rule_application=max_llm_calls,
        critical_fact_leakage_count=unblocked_leakages,
        distinct_active_rules_exercised=len(exercised_rules),
        rule_coverage_rate=_ratio(len(exercised_rules), provenance_report.active_rule_count),
    )
    return DecisionRuleEvalRun(
        outcomes=tuple(outcomes),
        metrics=metrics,
        mismatched_case_ids=tuple(mismatched_ids),
    )
