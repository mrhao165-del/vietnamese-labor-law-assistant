"""Offline evaluation metrics and deterministic runner for Week-4 refined issues."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.decision_support.issue_refinement import refine_issues
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.evaluation.case_missing_facts import (
    MissingFactEvaluationCase,
    MissingFactTarget,
)


class _StrictRefinedEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RefinedIssueTarget(_StrictRefinedEvalModel):
    """Gold refined issue status target for one (case, issue_code) pair."""

    issue_code: IssueCode
    expected_status: RefinedIssueStatus
    is_critical: bool = False


class RefinedIssueEvaluationCase(_StrictRefinedEvalModel):
    """Single offline fixture for evaluating Week-4 issue refinement."""

    case_id: str = Field(min_length=1)
    intake: CaseIntakeResult
    expected_issues: tuple[RefinedIssueTarget, ...] = ()
    notes: str | None = None


class RefinedIssuePrediction(_StrictRefinedEvalModel):
    """Predicted refined issues for one evaluation case."""

    case_id: str = Field(min_length=1)
    refined_issues: tuple[RefinedIssue, ...] = ()


class RefinedIssueMetrics(_StrictRefinedEvalModel):
    """Aggregated Week-4 refined-issue metrics; zero-denominator metrics return None."""

    case_count: int = Field(ge=0)
    issue_count: int = Field(ge=0)
    per_status_f1: dict[str, float | None]
    refined_issue_macro_f1: float | None
    refined_issue_critical_recall: float | None
    exact_case_match_rate: float | None


class RefinedIssueEvaluationRun(_StrictRefinedEvalModel):
    """Complete deterministic Week-4 refined-issue evaluation output."""

    metrics: RefinedIssueMetrics
    predictions: tuple[RefinedIssuePrediction, ...]
    mismatched_case_ids: tuple[str, ...] = ()


class CaseWorkflowEvalRecord(_StrictRefinedEvalModel):
    """Unified Week-4 workflow case validating missing facts, refined issues, and graph state."""

    case_id: str = Field(pattern=r"^dsw-\d{3}$")
    intake: CaseIntakeResult
    expected_missing_facts: tuple[MissingFactTarget, ...] = ()
    previously_asked_fact_keys: frozenset[str] = frozenset()
    max_questions_per_round: int = Field(default=3, ge=1)
    expected_issues: tuple[RefinedIssueTarget, ...] = ()
    expected_terminal_status: Literal[
        "CLARIFICATION_REQUIRED",
        "EVIDENCE_SKELETON_READY",
        "NO_SUPPORTED_ISSUES",
    ]
    tags: tuple[str, ...] = ()
    notes: str | None = None

    def to_missing_fact_case(self) -> MissingFactEvaluationCase:
        """Convert to a Week-3 MissingFactEvaluationCase fixture."""
        return MissingFactEvaluationCase(
            case_id=self.case_id,
            intake=self.intake,
            expected_missing_facts=self.expected_missing_facts,
            previously_asked_fact_keys=self.previously_asked_fact_keys,
            max_questions_per_round=self.max_questions_per_round,
            notes=self.notes,
        )

    def to_refined_issue_case(self) -> RefinedIssueEvaluationCase:
        """Convert to a Week-4 RefinedIssueEvaluationCase fixture."""
        return RefinedIssueEvaluationCase(
            case_id=self.case_id,
            intake=self.intake,
            expected_issues=self.expected_issues,
            notes=self.notes,
        )


def load_case_workflow_eval_cases(path: Path) -> list[CaseWorkflowEvalRecord]:
    """Load and validate offline Week-4 workflow evaluation records from JSONL."""
    records = [
        CaseWorkflowEvalRecord.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [record.case_id for record in records]
    if not records or len(ids) != len(set(ids)):
        raise ValueError("workflow evaluation cases require unique non-empty case_id values")
    return records


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _validate_alignment(
    cases: Sequence[RefinedIssueEvaluationCase],
    predictions: Sequence[RefinedIssuePrediction],
) -> dict[str, RefinedIssuePrediction]:
    if len(cases) != len(predictions):
        raise ValueError(
            f"cases ({len(cases)}) and predictions ({len(predictions)}) must have the same length"
        )
    case_ids = [case.case_id for case in cases]
    if len(set(case_ids)) != len(case_ids):
        raise ValueError("cases contain duplicate case_id entries")

    pred_by_id: dict[str, RefinedIssuePrediction] = {}
    for pred in predictions:
        if pred.case_id in pred_by_id:
            raise ValueError(f"predictions contain duplicate case_id {pred.case_id!r}")
        pred_by_id[pred.case_id] = pred

    if set(case_ids) != set(pred_by_id.keys()):
        raise ValueError("case IDs in cases and predictions do not match")
    return pred_by_id


def case_refined_issues_metrics(
    cases: Sequence[RefinedIssueEvaluationCase],
    predictions: Sequence[RefinedIssuePrediction],
) -> RefinedIssueMetrics:
    """Compute macro-F1 across 4 RefinedIssueStatus labels and critical ACTIVE recall."""
    pred_by_id = _validate_alignment(cases, predictions)

    expected_pairs_by_status: dict[str, set[tuple[str, IssueCode]]] = {
        status.value: set() for status in RefinedIssueStatus
    }
    predicted_pairs_by_status: dict[str, set[tuple[str, IssueCode]]] = {
        status.value: set() for status in RefinedIssueStatus
    }
    critical_active_targets: set[tuple[str, IssueCode]] = set()
    predicted_active: set[tuple[str, IssueCode]] = set()
    exact_case_matches = 0
    total_expected_issues = 0

    for case in cases:
        pred = pred_by_id[case.case_id]
        total_expected_issues += len(case.expected_issues)

        expected_case_set = {
            (target.issue_code, target.expected_status) for target in case.expected_issues
        }
        predicted_case_set = {(item.issue_code, item.status) for item in pred.refined_issues}
        if expected_case_set == predicted_case_set:
            exact_case_matches += 1

        for target in case.expected_issues:
            pair = (case.case_id, target.issue_code)
            expected_pairs_by_status[target.expected_status.value].add(pair)
            if target.is_critical and target.expected_status is RefinedIssueStatus.ACTIVE:
                critical_active_targets.add(pair)

        for item in pred.refined_issues:
            pair = (case.case_id, item.issue_code)
            predicted_pairs_by_status[item.status.value].add(pair)
            if item.status is RefinedIssueStatus.ACTIVE:
                predicted_active.add(pair)

    per_status_f1: dict[str, float | None] = {}
    f1_values: list[float] = []
    for status in RefinedIssueStatus:
        key = status.value
        expected_set = expected_pairs_by_status[key]
        predicted_set = predicted_pairs_by_status[key]
        tp = len(expected_set & predicted_set)
        fp = len(predicted_set - expected_set)
        fn = len(expected_set - predicted_set)
        denom = 2 * tp + fp + fn
        f1 = (2 * tp / denom) if denom > 0 else None
        per_status_f1[key] = f1
        if f1 is not None:
            f1_values.append(f1)

    macro_f1 = (sum(f1_values) / len(f1_values)) if f1_values else None
    critical_found = len(critical_active_targets & predicted_active)
    critical_recall = _safe_ratio(critical_found, len(critical_active_targets))

    return RefinedIssueMetrics(
        case_count=len(cases),
        issue_count=total_expected_issues,
        per_status_f1=per_status_f1,
        refined_issue_macro_f1=macro_f1,
        refined_issue_critical_recall=critical_recall,
        exact_case_match_rate=_safe_ratio(exact_case_matches, len(cases)),
    )


def run_refined_issues_evaluation(
    cases: Sequence[RefinedIssueEvaluationCase],
    *,
    registry: IssueRegistry | None = None,
) -> RefinedIssueEvaluationRun:
    """Run deterministic missing-fact detection and issue refinement over offline fixtures."""
    active_registry = default_issue_registry() if registry is None else registry
    predictions: list[RefinedIssuePrediction] = []
    mismatched: list[str] = []

    for case in cases:
        report = detect_missing_facts(case.intake, active_registry)
        refined = refine_issues(case.intake, report, active_registry)
        predictions.append(RefinedIssuePrediction(case_id=case.case_id, refined_issues=refined))

        expected_set = {
            (target.issue_code, target.expected_status) for target in case.expected_issues
        }
        predicted_set = {(item.issue_code, item.status) for item in refined}
        if expected_set != predicted_set:
            mismatched.append(case.case_id)

    metrics = case_refined_issues_metrics(cases, predictions)
    return RefinedIssueEvaluationRun(
        metrics=metrics,
        predictions=tuple(predictions),
        mismatched_case_ids=tuple(mismatched),
    )
