"""Offline tests for Week 3 case_missing_facts evaluator and hand-calculable metrics."""

from __future__ import annotations

import pytest

from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    ClarificationQuestion,
    ClarificationReasonCode,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import FactCriticality
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    IssueFactStatus,
    MissingFactItem,
    MissingFactReason,
    MissingFactReport,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.evaluation.case_missing_facts import (
    MissingFactEvaluationCase,
    MissingFactPrediction,
    MissingFactTarget,
    case_missing_facts_metrics,
    run_missing_facts_evaluation,
)


def _fact(fact_id: str, fact_key: str, val: NormalizedValue, fact_type: str = "TEXT") -> CaseFact:
    raw = str(val)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw,
        normalized_value=val,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:0",
        source_span=SourceSpan(start_offset=0, end_offset=max(1, len(raw)), text=raw),
    )


def test_zero_denominators_return_none_on_empty_inputs() -> None:
    metrics = case_missing_facts_metrics([], [])
    assert metrics.case_count == 0
    assert metrics.missing_fact_precision is None
    assert metrics.missing_fact_recall is None
    assert metrics.critical_missing_fact_recall is None
    assert metrics.clarification_need_accuracy is None
    assert metrics.duplicate_question_rate is None
    assert metrics.max_questions_per_round_compliance is None
    assert metrics.critical_fact_leakage == 0
    assert metrics.premature_conclusion_rate is None
    assert metrics.exact_missing_set_match_rate is None


def test_hand_calculable_metrics_leakage_duplicates_cap_and_premature_rate() -> None:
    case1 = MissingFactEvaluationCase(
        case_id="c1",
        intake=CaseIntakeResult(
            facts=[_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE")],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        ),
        expected_missing_facts=(
            MissingFactTarget(
                issue_code=IssueCode.CONTRACT_TERM,
                fact_key="CONTRACT_START_DATE",
                criticality=FactCriticality.CRITICAL,
            ),
        ),
        previously_asked_fact_keys=frozenset({"CONTRACT_START_DATE"}),
        max_questions_per_round=1,
    )
    case2 = MissingFactEvaluationCase(
        case_id="c2",
        intake=CaseIntakeResult(
            facts=[],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        ),
        expected_missing_facts=(
            MissingFactTarget(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                fact_key="CONTRACT_TYPE",
                criticality=FactCriticality.CRITICAL,
            ),
            MissingFactTarget(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                fact_key="TERMINATION_SPECIAL_CASE",
                criticality=FactCriticality.IMPORTANT,
            ),
        ),
        max_questions_per_round=2,
    )

    pred1_missing = MissingFactItem(
        issue_code=IssueCode.CONTRACT_TERM,
        fact_key="CONTRACT_START_DATE",
        criticality=FactCriticality.CRITICAL,
        reason=MissingFactReason.ABSENT,
        information_value=90,
    )
    pred1_fp = MissingFactItem(
        issue_code=IssueCode.CONTRACT_TERM,
        fact_key="CONTRACT_RENEWAL_COUNT",
        criticality=FactCriticality.OPTIONAL,
        reason=MissingFactReason.ABSENT,
        information_value=40,
    )
    pred1 = MissingFactPrediction(
        case_id="c1",
        report=MissingFactReport(
            issue_statuses=(
                IssueFactStatus(
                    issue_code=IssueCode.CONTRACT_TERM,
                    satisfied_fact_keys=("CONTRACT_TYPE",),
                    missing_facts=(pred1_missing, pred1_fp),
                    has_critical_missing=True,
                    eligible_for_substantive_rule=False,
                ),
            ),
            missing_facts=(pred1_missing, pred1_fp),
            requires_clarification=True,
            has_any_eligible_issue=False,
        ),
        clarification_plan=ClarificationPlan(
            requires_clarification=True,
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            fields_needed=("CONTRACT_START_DATE", "CONTRACT_TYPE"),
            questions=(
                ClarificationQuestion(
                    fact_key="CONTRACT_START_DATE",
                    issue_codes=(IssueCode.CONTRACT_TERM,),
                    reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
                    priority=1,
                    question_vi="Ngày bắt đầu hợp đồng là ngày nào?",
                ),
                ClarificationQuestion(
                    fact_key="CONTRACT_TYPE",
                    issue_codes=(IssueCode.CONTRACT_TERM,),
                    reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
                    priority=2,
                    question_vi="Hợp đồng thuộc loại nào?",
                ),
            ),
            formatted_message_vi="Vui lòng cung cấp ngày bắt đầu và loại hợp đồng.",
        ),
        attempted_substantive_issues=(IssueCode.CONTRACT_TERM,),
        response_text_override="Bạn phải báo trước 30 ngày.",
    )

    pred2_contract_type = MissingFactItem(
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        fact_key="CONTRACT_TYPE",
        criticality=FactCriticality.CRITICAL,
        reason=MissingFactReason.ABSENT,
        information_value=95,
    )
    pred2 = MissingFactPrediction(
        case_id="c2",
        report=MissingFactReport(
            issue_statuses=(
                IssueFactStatus(
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    missing_facts=(pred2_contract_type,),
                    has_critical_missing=True,
                    eligible_for_substantive_rule=False,
                ),
            ),
            missing_facts=(pred2_contract_type,),
            requires_clarification=True,
            has_any_eligible_issue=False,
        ),
        clarification_plan=ClarificationPlan(
            requires_clarification=True,
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            fields_needed=("CONTRACT_TYPE",),
            questions=(
                ClarificationQuestion(
                    fact_key="CONTRACT_TYPE",
                    issue_codes=(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
                    reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
                    priority=1,
                    question_vi="Hợp đồng hiện tại của bạn là loại nào?",
                ),
            ),
            formatted_message_vi="Vui lòng cho biết loại hợp đồng.",
        ),
    )

    metrics = case_missing_facts_metrics([case1, case2], [pred1, pred2])
    assert metrics.case_count == 2
    assert metrics.missing_fact_precision == pytest.approx(2 / 3)
    assert metrics.missing_fact_recall == pytest.approx(2 / 3)
    assert metrics.critical_missing_fact_recall == pytest.approx(1.0)
    assert metrics.clarification_need_accuracy == pytest.approx(1.0)
    assert metrics.duplicate_question_rate == pytest.approx(2 / 3)
    assert metrics.max_questions_per_round_compliance == pytest.approx(0.5)
    assert metrics.critical_fact_leakage == 1
    assert metrics.premature_conclusion_rate == pytest.approx(0.5)
    assert metrics.exact_missing_set_match_rate == pytest.approx(0.0)


def test_alignment_validation_errors() -> None:
    case = MissingFactEvaluationCase(
        case_id="c1",
        intake=CaseIntakeResult(facts=[], candidate_issues=[]),
    )
    pred_wrong_id = MissingFactPrediction(
        case_id="c2",
        report=MissingFactReport(
            issue_statuses=(),
            missing_facts=(),
            requires_clarification=False,
            has_any_eligible_issue=False,
        ),
        clarification_plan=ClarificationPlan(requires_clarification=False),
    )

    with pytest.raises(ValueError, match="same length"):
        case_missing_facts_metrics([case], [])

    with pytest.raises(ValueError, match="do not match"):
        case_missing_facts_metrics([case], [pred_wrong_id])


def test_run_missing_facts_evaluation_end_to_end_clean() -> None:
    cases = [
        MissingFactEvaluationCase(
            case_id="ok-empty",
            intake=CaseIntakeResult(facts=[], candidate_issues=[]),
            expected_missing_facts=(),
        ),
        MissingFactEvaluationCase(
            case_id="ok-missing-contract",
            intake=CaseIntakeResult(
                facts=[_fact("CF-1", "CONTRACT_DURATION", "24 tháng", fact_type="DURATION")],
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
            ),
            expected_missing_facts=(
                MissingFactTarget(
                    issue_code=IssueCode.CONTRACT_TERM,
                    fact_key="CONTRACT_START_DATE",
                    criticality=FactCriticality.CRITICAL,
                ),
                MissingFactTarget(
                    issue_code=IssueCode.CONTRACT_TERM,
                    fact_key="CONTRACT_END_DATE",
                    criticality=FactCriticality.CRITICAL,
                ),
            ),
        ),
    ]

    run = run_missing_facts_evaluation(cases)
    assert run.mismatched_case_ids == ()
    assert run.metrics.missing_fact_precision == pytest.approx(1.0)
    assert run.metrics.missing_fact_recall == pytest.approx(1.0)
    assert run.metrics.critical_missing_fact_recall == pytest.approx(1.0)
    assert run.metrics.duplicate_question_rate == pytest.approx(0.0)
    assert run.metrics.max_questions_per_round_compliance == pytest.approx(1.0)
    assert run.metrics.critical_fact_leakage == 0
    assert run.metrics.premature_conclusion_rate == pytest.approx(0.0)
    assert run.metrics.exact_missing_set_match_rate == pytest.approx(1.0)
