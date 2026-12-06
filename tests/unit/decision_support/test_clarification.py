"""Offline tests for Week 3 bounded, deduplicated Vietnamese clarification planner."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    ClarificationQuestion,
    ClarificationReasonCode,
    build_clarification_plan,
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactReport,
    detect_missing_facts,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)


def _fact(
    fact_id: str,
    fact_key: str,
    normalized_value: NormalizedValue,
    *,
    fact_type: str = "TEXT",
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
) -> CaseFact:
    raw = str(normalized_value)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw,
        normalized_value=normalized_value,
        assertion_mode=assertion_mode,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:0",
        source_span=SourceSpan(start_offset=0, end_offset=max(1, len(raw)), text=raw),
    )


def test_no_clarification_plan_when_report_has_no_gaps() -> None:
    empty_report = MissingFactReport(
        issue_statuses=(),
        missing_facts=(),
        requires_clarification=False,
        has_any_eligible_issue=False,
    )
    plan = build_clarification_plan(empty_report)
    assert plan.requires_clarification is False
    assert plan.reason_code is None
    assert plan.fields_needed == ()
    assert plan.questions == ()
    assert plan.formatted_message_vi is None


def test_merges_shared_fact_key_across_issues_and_respects_round_cap() -> None:
    intake = CaseIntakeResult(
        facts=[],
        candidate_issues=[
            CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
            CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        ],
    )
    report = detect_missing_facts(intake)
    plan = build_clarification_plan(report, max_questions_per_round=3)

    assert plan.requires_clarification is True
    assert len(plan.questions) == 3
    assert plan.questions[0].fact_key == "CONTRACT_TYPE"
    assert plan.questions[0].issue_codes == (
        IssueCode.CONTRACT_TERM,
        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
    )
    assert plan.fields_needed == ("CONTRACT_TYPE", "CONTRACT_END_DATE", "CONTRACT_START_DATE")
    assert plan.formatted_message_vi is not None
    assert contains_premature_conclusion(plan.formatted_message_vi) is False

    capped = build_clarification_plan(report, max_questions_per_round=1)
    assert len(capped.questions) == 1
    assert capped.fields_needed == ("CONTRACT_TYPE",)


def test_anti_duplicate_skips_prior_keys_unless_conflicting() -> None:
    report = detect_missing_facts(
        CaseIntakeResult(
            facts=[
                _fact("CF-1", "UNPAID_WAGES_DURATION", "2 tháng", fact_type="DURATION"),
                _fact("CF-2", "UNPAID_WAGES_DURATION", "3 tháng", fact_type="DURATION"),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )
    )
    plan = build_clarification_plan(
        report,
        previously_asked_fact_keys=frozenset({"CONTRACT_TYPE", "UNPAID_WAGES_DURATION"}),
        max_questions_per_round=3,
    )
    asked_keys = {question.fact_key for question in plan.questions}
    assert "CONTRACT_TYPE" not in asked_keys
    assert "UNPAID_WAGES_DURATION" in asked_keys
    assert any(
        q.fact_key == "UNPAID_WAGES_DURATION"
        and q.reason_code == ClarificationReasonCode.CONFLICTING_FACTS
        for q in plan.questions
    )


def test_all_previously_asked_emits_neutral_reminder_with_zero_duplicate_questions() -> None:
    report = detect_missing_facts(
        CaseIntakeResult(
            facts=[],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )
    )
    all_keys = frozenset(item.fact_key for item in report.missing_facts)
    plan = build_clarification_plan(report, previously_asked_fact_keys=all_keys)

    assert plan.requires_clarification is True
    assert plan.questions == ()
    assert set(plan.fields_needed) == set(all_keys)
    assert plan.formatted_message_vi is not None
    assert contains_premature_conclusion(plan.formatted_message_vi) is False


def test_filters_important_when_critical_missing_flag_is_false() -> None:
    report = detect_missing_facts(
        CaseIntakeResult(
            facts=[],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )
    )
    plan = build_clarification_plan(
        report,
        include_important_when_critical_missing=False,
        max_questions_per_round=5,
    )
    assert [q.fact_key for q in plan.questions] == ["CONTRACT_TYPE"]


def test_premature_conclusion_detection_blocks_invalid_questions_and_plans() -> None:
    assert contains_premature_conclusion("Bạn được nghỉ ngay không cần báo trước.") is True
    assert contains_premature_conclusion("Bạn phải báo trước 30 ngày.") is True
    assert contains_premature_conclusion("Vui lòng xác nhận ngày bắt đầu hợp đồng.") is False

    with pytest.raises(ValidationError):
        ClarificationQuestion(
            fact_key="CONTRACT_TYPE",
            issue_codes=(IssueCode.CONTRACT_TERM,),
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            priority=1,
            question_vi="Bạn phải báo trước 30 ngày, vậy hợp đồng là loại nào?",
        )

    with pytest.raises(ValidationError):
        ClarificationPlan(
            requires_clarification=True,
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            fields_needed=("CONTRACT_TYPE",),
            formatted_message_vi="Kết luận: bạn được nghỉ ngay.",
        )

    with pytest.raises(ValueError, match="max_questions_per_round"):
        build_clarification_plan(
            MissingFactReport(
                issue_statuses=(),
                missing_facts=(),
                requires_clarification=False,
                has_any_eligible_issue=False,
            ),
            max_questions_per_round=0,
        )
