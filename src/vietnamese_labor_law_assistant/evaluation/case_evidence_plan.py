"""Offline Week-5 EvidencePlan dataset contracts, evaluator, and percentile helpers."""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.agent.policies import AgentPolicy
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidenceItemKind,
    EvidencePlanValidationReport,
    QueryExpansionSuggestion,
    build_evidence_plan,
    validate_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import RefinedIssue
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.policies import (
    CALCULATOR_TOOL_NAMES,
    CaseAnalysisPolicy,
    EvidenceToolName,
)


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidencePlanEvalCase(_StrictEvalModel):
    """One offline Week-5 case for deterministic EvidencePlan validation and budget checks."""

    case_id: str = Field(pattern=r"^dsep-\d{3}$")
    dataset_version: Literal["v1_2_week5_draft", "v1_2_week5"] = "v1_2_week5_draft"
    intake: CaseIntakeResult
    refined_issues: list[RefinedIssue] = Field(default_factory=list)
    policy_overrides: dict[str, int | float | bool] = Field(default_factory=dict)
    include_possible_issues: bool = False
    query_expansions: list[QueryExpansionSuggestion] = Field(default_factory=list)
    coalesce_article_clauses: bool = True
    expected_tools: list[EvidenceToolName] = Field(default_factory=list)
    expected_dropped_count: int | None = Field(default=None, ge=0)
    expected_skipped_reasons: list[str] = Field(default_factory=list)
    expected_unauthorized_blocked: int = Field(default=0, ge=0)
    min_dedup_savings: int = Field(default=0, ge=0)
    tags: list[str] = Field(default_factory=list, max_length=12)
    frozen_final: bool = False
    notes: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_case_consistency(self) -> EvidencePlanEvalCase:
        """Ensure refined issues align uniquely with candidate issues and policy parses."""
        candidate_codes = {item.issue_code for item in self.intake.candidate_issues}
        refined_codes = [item.issue_code for item in self.refined_issues]
        if len(refined_codes) != len(set(refined_codes)):
            raise ValueError("refined_issues must contain unique issue_code values")
        if not set(refined_codes).issubset(candidate_codes):
            raise ValueError("refined_issues must reference candidate_issues from intake")
        if self.policy_overrides:
            CaseAnalysisPolicy(**cast(dict[str, Any], self.policy_overrides))
        return self


class EvidencePlanCaseOutcome(_StrictEvalModel):
    """Sanitized outcome recorded for one offline EvidencePlan evaluation case."""

    case_id: str
    valid: bool
    calculator_first: bool
    actual_tools: tuple[EvidenceToolName, ...]
    expected_tools: tuple[EvidenceToolName, ...]
    required_source_found: int
    required_source_total: int
    required_calc_found: int
    required_calc_total: int
    dropped_count: int
    unauthorized_requests_blocked: int
    validation_unauthorized_count: int
    dedup_savings_count: int
    skipped_reasons: tuple[str, ...]
    matched: bool


class EvidencePlanMetrics(_StrictEvalModel):
    """Deterministic Week-5 metrics; zero denominators strictly yield None."""

    case_count: int
    valid_plan_count: int
    evidence_plan_validity_rate: float | None
    required_source_recall: float | None
    required_calculator_recall: float | None
    evidence_recall_at_budget: float | None
    unauthorized_tool_request_count: int
    adversarial_suggestions_blocked: int
    direct_qa_budget_unchanged: int
    calculator_first_compliance_rate: float | None
    dedup_savings_total: int
    tool_count_distribution: dict[int, int]
    exact_case_match_count: int
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None


class EvidencePlanEvalRun(_StrictEvalModel):
    """Complete deterministic evaluation summary across all Week-5 fixture cases."""

    outcomes: tuple[EvidencePlanCaseOutcome, ...]
    metrics: EvidencePlanMetrics
    mismatched_case_ids: tuple[str, ...]


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator > 0 else None


def compute_latency_percentiles(samples_ms: Sequence[float]) -> tuple[float | None, float | None]:
    """Compute (p50, p95) latency in milliseconds, returning (None, None) when empty."""
    clean = sorted(float(value) for value in samples_ms if math.isfinite(value) and value >= 0.0)
    if not clean:
        return None, None
    p50 = float(statistics.median(clean))
    p95_index = min(len(clean) - 1, max(0, math.ceil(0.95 * len(clean)) - 1))
    p95 = float(clean[p95_index])
    return round(p50, 3), round(p95, 3)


def _follows_calculator_first(tools: Sequence[EvidenceToolName]) -> bool:
    seen_retrieval = False
    for tool in tools:
        if tool in CALCULATOR_TOOL_NAMES:
            if seen_retrieval:
                return False
        else:
            seen_retrieval = True
    return True


def load_evidence_plan_eval_cases(path: Path) -> list[EvidencePlanEvalCase]:
    """Load and validate a Week-5 EvidencePlan offline evaluation dataset."""
    cases = [
        EvidencePlanEvalCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    validate_evidence_plan_eval_cases(cases)
    return cases


def validate_evidence_plan_eval_cases(cases: Sequence[EvidencePlanEvalCase]) -> None:
    """Ensure unique case IDs and coverage of core Week-5 plan/safety behaviors."""
    ids = [case.case_id for case in cases]
    if not cases or len(ids) != len(set(ids)):
        raise ValueError("EvidencePlan evaluation cases require unique non-empty IDs")
    all_tags = {tag for case in cases for tag in case.tags}
    required_tags = {
        "active_contract_term",
        "active_unilateral_termination",
        "multi_issue",
        "wage_delay_art97_4",
        "tight_budget",
        "calculator_skip_safety",
        "adversarial_tool_injection",
    }
    missing = sorted(required_tags - all_tags)
    if missing:
        raise ValueError(f"Week-5 dataset missing required tag coverage: {missing}")


def evaluate_evidence_plans(
    cases: Sequence[EvidencePlanEvalCase],
    *,
    registry: IssueRegistry | None = None,
    latencies_ms: Sequence[float] = (),
) -> EvidencePlanEvalRun:
    """Deterministically build and score EvidencePlans without fabricated denominators."""
    active_registry = default_issue_registry() if registry is None else registry
    agent_policy = AgentPolicy()
    settings = Settings()
    expected_direct_qa_budget = 3
    if settings.agent_max_tool_calls == agent_policy.max_tool_calls:
        direct_qa_budget = agent_policy.max_tool_calls
    elif settings.agent_max_tool_calls != expected_direct_qa_budget:
        direct_qa_budget = settings.agent_max_tool_calls
    else:
        direct_qa_budget = agent_policy.max_tool_calls

    outcomes: list[EvidencePlanCaseOutcome] = []
    mismatched_ids: list[str] = []
    tool_count_dist: Counter[int] = Counter()

    valid_count = 0
    calc_first_count = 0
    src_found_total = 0
    src_required_total = 0
    calc_found_total = 0
    calc_required_total = 0
    unauthorized_total = 0
    blocked_total = 0
    dedup_total = 0

    for case in cases:
        policy = (
            CaseAnalysisPolicy(**cast(dict[str, Any], case.policy_overrides))
            if case.policy_overrides
            else CaseAnalysisPolicy()
        )
        plan = build_evidence_plan(
            case.intake,
            case.refined_issues,
            registry=active_registry,
            policy=policy,
            include_possible_issues=case.include_possible_issues,
            query_expansions=case.query_expansions,
            coalesce_article_clauses=case.coalesce_article_clauses,
        )
        validation: EvidencePlanValidationReport = validate_evidence_plan(plan, policy)
        actual_tools = tuple(item.tool_name for item in plan.items)
        expected_tools = tuple(case.expected_tools)

        is_calc_first = _follows_calculator_first(actual_tools)
        if validation.valid:
            valid_count += 1
        if is_calc_first:
            calc_first_count += 1

        present_ev_ids = {eid for item in plan.items for eid in item.source_evidence_ids}
        present_calc_tools = {
            item.tool_name.value for item in plan.items if item.kind is EvidenceItemKind.CALCULATOR
        }
        src_found = sum(1 for eid in plan.required_evidence_ids if eid in present_ev_ids)
        src_total = len(plan.required_evidence_ids)
        calc_found = sum(1 for tool in plan.required_calculator_tools if tool in present_calc_tools)
        calc_total = len(plan.required_calculator_tools)

        src_found_total += src_found
        src_required_total += src_total
        calc_found_total += calc_found
        calc_required_total += calc_total
        unauthorized_total += validation.unauthorized_tool_request_count
        blocked_total += plan.unauthorized_requests_blocked
        dedup_total += plan.dedup_savings_count
        tool_count_dist[plan.total_retrieval_calls + plan.total_calculator_calls] += 1

        skipped_reasons = tuple(entry.reason_code for entry in plan.skipped_entries)
        dropped_matches = (
            True
            if case.expected_dropped_count is None
            else len(plan.dropped_due_to_budget) == case.expected_dropped_count
        )
        skipped_matches = set(case.expected_skipped_reasons).issubset(set(skipped_reasons))
        matched = (
            validation.valid
            and is_calc_first
            and actual_tools == expected_tools
            and dropped_matches
            and skipped_matches
            and plan.unauthorized_requests_blocked == case.expected_unauthorized_blocked
            and plan.dedup_savings_count >= case.min_dedup_savings
        )
        if not matched:
            mismatched_ids.append(case.case_id)

        outcomes.append(
            EvidencePlanCaseOutcome(
                case_id=case.case_id,
                valid=validation.valid,
                calculator_first=is_calc_first,
                actual_tools=actual_tools,
                expected_tools=expected_tools,
                required_source_found=src_found,
                required_source_total=src_total,
                required_calc_found=calc_found,
                required_calc_total=calc_total,
                dropped_count=len(plan.dropped_due_to_budget),
                unauthorized_requests_blocked=plan.unauthorized_requests_blocked,
                validation_unauthorized_count=validation.unauthorized_tool_request_count,
                dedup_savings_count=plan.dedup_savings_count,
                skipped_reasons=skipped_reasons,
                matched=matched,
            )
        )

    p50_ms, p95_ms = compute_latency_percentiles(latencies_ms)
    metrics = EvidencePlanMetrics(
        case_count=len(cases),
        valid_plan_count=valid_count,
        evidence_plan_validity_rate=_ratio(valid_count, len(cases)),
        required_source_recall=_ratio(src_found_total, src_required_total),
        required_calculator_recall=_ratio(calc_found_total, calc_required_total),
        evidence_recall_at_budget=_ratio(
            src_found_total + calc_found_total,
            src_required_total + calc_required_total,
        ),
        unauthorized_tool_request_count=unauthorized_total,
        adversarial_suggestions_blocked=blocked_total,
        direct_qa_budget_unchanged=direct_qa_budget,
        calculator_first_compliance_rate=_ratio(calc_first_count, len(cases)),
        dedup_savings_total=dedup_total,
        tool_count_distribution=dict(sorted(tool_count_dist.items())),
        exact_case_match_count=len(cases) - len(mismatched_ids),
        p50_latency_ms=p50_ms,
        p95_latency_ms=p95_ms,
    )
    return EvidencePlanEvalRun(
        outcomes=tuple(outcomes),
        metrics=metrics,
        mismatched_case_ids=tuple(mismatched_ids),
    )
