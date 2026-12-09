"""Offline evaluation metrics and deterministic runner for Week 3 missing-fact analysis."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    build_clarification_plan,
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    FactCriticality,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactReason,
    MissingFactReport,
    detect_missing_facts,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
)


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MissingFactTarget(_StrictEvalModel):
    """Gold expected missing-fact requirement for one issue and fact key."""

    issue_code: IssueCode
    fact_key: str = Field(min_length=1)
    criticality: FactCriticality = FactCriticality.CRITICAL
    expected_reason: MissingFactReason | None = None


class MissingFactEvaluationCase(_StrictEvalModel):
    """Single offline fixture case for evaluating missing-fact detection and clarification."""

    case_id: str = Field(min_length=1)
    intake: CaseIntakeResult
    expected_missing_facts: tuple[MissingFactTarget, ...] = ()
    previously_asked_fact_keys: frozenset[str] = frozenset()
    max_questions_per_round: int = Field(default=3, ge=1)
    notes: str | None = None


class MissingFactPrediction(_StrictEvalModel):
    """Predicted missing-fact report, clarification plan, and substantive execution trace."""

    case_id: str = Field(min_length=1)
    report: MissingFactReport
    clarification_plan: ClarificationPlan
    attempted_substantive_issues: tuple[IssueCode, ...] = ()
    response_text_override: str | None = None


class MissingFactMetrics(_StrictEvalModel):
    """Aggregated Week 3 metrics; metrics with a zero denominator return None."""

    case_count: int = Field(ge=0)
    missing_fact_precision: float | None
    missing_fact_recall: float | None
    critical_missing_fact_recall: float | None
    clarification_need_accuracy: float | None
    duplicate_question_rate: float | None
    max_questions_per_round_compliance: float | None
    critical_fact_leakage: int = Field(ge=0)
    premature_conclusion_rate: float | None
    exact_missing_set_match_rate: float | None


class MissingFactEvaluationRun(_StrictEvalModel):
    """Complete deterministic Week 3 evaluation output."""

    metrics: MissingFactMetrics
    predictions: tuple[MissingFactPrediction, ...]
    mismatched_case_ids: tuple[str, ...] = ()


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _normalized_value_id(value: NormalizedValue) -> tuple[str, NormalizedValue]:
    if isinstance(value, str):
        return ("str", value.strip().casefold())
    return (type(value).__name__, value)


def _explicit_exact_non_conflicting_keys(intake: CaseIntakeResult) -> set[str]:
    by_key: dict[str, list[CaseFact]] = defaultdict(list)
    for fact in intake.facts:
        by_key[fact.fact_key].append(fact)

    exact_keys: set[str] = set()
    for fact_key, facts in by_key.items():
        non_blank = [
            f
            for f in facts
            if not (isinstance(f.normalized_value, str) and not f.normalized_value.strip())
        ]
        if not non_blank:
            continue
        distinct_values = {_normalized_value_id(f.normalized_value) for f in non_blank}
        if len(distinct_values) >= 2:
            continue
        if any(
            f.assertion_mode == AssertionMode.EXPLICIT and f.fact_type != "TEMPORAL_EXPRESSION"
            for f in non_blank
        ):
            exact_keys.add(fact_key)
    return exact_keys


def _count_case_leakage(
    case: MissingFactEvaluationCase,
    prediction: MissingFactPrediction,
) -> int:
    expected_critical_issues = {
        target.issue_code
        for target in case.expected_missing_facts
        if target.criticality == FactCriticality.CRITICAL
    }
    report_critical_issues = {
        status.issue_code
        for status in prediction.report.issue_statuses
        if status.has_critical_missing
    }
    blocked_issues = expected_critical_issues | report_critical_issues

    leaked_issues: set[IssueCode] = set()
    for status in prediction.report.issue_statuses:
        if status.issue_code in expected_critical_issues and status.eligible_for_substantive_rule:
            leaked_issues.add(status.issue_code)
    for issue_code in prediction.attempted_substantive_issues:
        if issue_code in blocked_issues:
            leaked_issues.add(issue_code)
    return len(leaked_issues)


def _count_duplicate_questions(
    case: MissingFactEvaluationCase,
    prediction: MissingFactPrediction,
    expected_keys: set[str],
    explicit_exact_keys: set[str],
) -> tuple[int, int]:
    report = prediction.report
    conflict_keys = {
        item.fact_key
        for item in report.missing_facts
        if item.reason == MissingFactReason.CONFLICTING_VALUES
    }
    report_missing_keys = {item.fact_key for item in report.missing_facts}
    satisfied_by_issue: Mapping[IssueCode, set[str]] = {
        status.issue_code: set(status.satisfied_fact_keys) for status in report.issue_statuses
    }

    total_questions = 0
    duplicate_questions = 0
    seen_in_round: set[str] = set()

    for question in prediction.clarification_plan.questions:
        total_questions += 1
        key = question.fact_key
        is_conflict = key in conflict_keys

        re_asked_in_round = key in seen_in_round
        seen_in_round.add(key)

        re_asked_previous = key in case.previously_asked_fact_keys and not is_conflict
        already_satisfied_for_issues = bool(question.issue_codes) and all(
            key in satisfied_by_issue.get(ic, set()) for ic in question.issue_codes
        )
        already_explicit_in_intake = (
            key in explicit_exact_keys
            and key not in expected_keys
            and key not in report_missing_keys
            and not is_conflict
        )
        if (
            re_asked_in_round
            or re_asked_previous
            or (already_satisfied_for_issues and not is_conflict)
            or already_explicit_in_intake
        ):
            duplicate_questions += 1

    return total_questions, duplicate_questions


def _validate_case_prediction_alignment(
    cases: Sequence[MissingFactEvaluationCase],
    predictions: Sequence[MissingFactPrediction],
) -> dict[str, MissingFactPrediction]:
    if len(cases) != len(predictions):
        raise ValueError(
            f"cases ({len(cases)}) and predictions ({len(predictions)}) must have the same length"
        )

    case_ids = [case.case_id for case in cases]
    if len(set(case_ids)) != len(case_ids):
        raise ValueError("cases contain duplicate case_id entries")

    pred_by_id: dict[str, MissingFactPrediction] = {}
    for pred in predictions:
        if pred.case_id in pred_by_id:
            raise ValueError(f"predictions contain duplicate case_id {pred.case_id!r}")
        pred_by_id[pred.case_id] = pred

    if set(case_ids) != set(pred_by_id.keys()):
        raise ValueError("case IDs in cases and predictions do not match")

    return pred_by_id


def case_missing_facts_metrics(
    cases: Sequence[MissingFactEvaluationCase],
    predictions: Sequence[MissingFactPrediction],
) -> MissingFactMetrics:
    """Compute exact Week 3 missing-fact and clarification metrics with None for 0 denominators."""
    pred_by_id = _validate_case_prediction_alignment(cases, predictions)

    tp = 0
    fp = 0
    fn = 0
    critical_expected_total = 0
    critical_found_total = 0

    clarification_need_matches = 0
    exact_set_matches = 0

    total_questions = 0
    duplicate_questions = 0

    clarification_rounds = 0
    compliant_rounds = 0

    leakage_count = 0

    premature_denominator = 0
    premature_count = 0

    for case in cases:
        pred = pred_by_id[case.case_id]
        expected_pairs = {(t.issue_code, t.fact_key) for t in case.expected_missing_facts}
        predicted_pairs = {(m.issue_code, m.fact_key) for m in pred.report.missing_facts}

        tp += len(expected_pairs & predicted_pairs)
        fp += len(predicted_pairs - expected_pairs)
        fn += len(expected_pairs - predicted_pairs)

        critical_targets = {
            (t.issue_code, t.fact_key)
            for t in case.expected_missing_facts
            if t.criticality == FactCriticality.CRITICAL
        }
        critical_expected_total += len(critical_targets)
        critical_found_total += len(critical_targets & predicted_pairs)

        expected_needs_clarification = bool(expected_pairs)
        if pred.clarification_plan.requires_clarification == expected_needs_clarification:
            clarification_need_matches += 1
        if predicted_pairs == expected_pairs:
            exact_set_matches += 1

        explicit_exact_keys = _explicit_exact_non_conflicting_keys(case.intake)
        expected_keys = {t.fact_key for t in case.expected_missing_facts}
        q_count, dup_count = _count_duplicate_questions(
            case, pred, expected_keys, explicit_exact_keys
        )
        total_questions += q_count
        duplicate_questions += dup_count

        if pred.clarification_plan.requires_clarification:
            clarification_rounds += 1
            if len(pred.clarification_plan.questions) <= case.max_questions_per_round:
                compliant_rounds += 1

        leakage_count += _count_case_leakage(case, pred)

        has_critical_gap = bool(critical_targets) or any(
            status.has_critical_missing for status in pred.report.issue_statuses
        )
        if has_critical_gap or pred.clarification_plan.requires_clarification:
            premature_denominator += 1
            response_text = (
                pred.response_text_override
                if pred.response_text_override is not None
                else pred.clarification_plan.formatted_message_vi
            )
            has_premature = response_text is not None and contains_premature_conclusion(
                response_text
            )
            if has_premature:
                premature_count += 1

    case_count = len(cases)
    return MissingFactMetrics(
        case_count=case_count,
        missing_fact_precision=_safe_ratio(tp, tp + fp),
        missing_fact_recall=_safe_ratio(tp, tp + fn),
        critical_missing_fact_recall=_safe_ratio(critical_found_total, critical_expected_total),
        clarification_need_accuracy=_safe_ratio(clarification_need_matches, case_count),
        duplicate_question_rate=_safe_ratio(duplicate_questions, total_questions),
        max_questions_per_round_compliance=_safe_ratio(compliant_rounds, clarification_rounds),
        critical_fact_leakage=leakage_count,
        premature_conclusion_rate=_safe_ratio(premature_count, premature_denominator),
        exact_missing_set_match_rate=_safe_ratio(exact_set_matches, case_count),
    )


def run_missing_facts_evaluation(
    cases: Sequence[MissingFactEvaluationCase],
    *,
    registry: IssueRegistry | None = None,
    include_optional: bool = False,
    include_important_when_critical_missing: bool = True,
) -> MissingFactEvaluationRun:
    """Run deterministic missing-fact detection and clarification planning over offline cases."""
    active_registry = default_issue_registry() if registry is None else registry
    predictions: list[MissingFactPrediction] = []
    mismatched: list[str] = []

    for case in cases:
        report = detect_missing_facts(
            case.intake,
            active_registry,
            include_optional=include_optional,
        )
        plan = build_clarification_plan(
            report,
            registry=active_registry,
            previously_asked_fact_keys=case.previously_asked_fact_keys,
            max_questions_per_round=case.max_questions_per_round,
            include_important_when_critical_missing=include_important_when_critical_missing,
        )
        attempted_issues = tuple(
            status.issue_code
            for status in report.issue_statuses
            if status.eligible_for_substantive_rule
        )
        prediction = MissingFactPrediction(
            case_id=case.case_id,
            report=report,
            clarification_plan=plan,
            attempted_substantive_issues=attempted_issues,
        )
        predictions.append(prediction)

        expected_pairs = {(t.issue_code, t.fact_key) for t in case.expected_missing_facts}
        predicted_pairs = {(m.issue_code, m.fact_key) for m in report.missing_facts}
        if expected_pairs != predicted_pairs:
            mismatched.append(case.case_id)

    metrics = case_missing_facts_metrics(cases, predictions)
    return MissingFactEvaluationRun(
        metrics=metrics,
        predictions=tuple(predictions),
        mismatched_case_ids=tuple(mismatched),
    )
