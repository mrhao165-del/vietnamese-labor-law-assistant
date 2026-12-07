"""Offline tests for deterministic Week 3 MissingFactDetector and leakage guards."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    ARTICLE_35_2_NO_NOTICE_CASES,
    FactCriticality,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    IssueFactStatus,
    MissingFactReason,
    assert_no_critical_fact_leakage,
    detect_missing_facts,
    has_critical_gaps,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.evaluation.case_intake import (
    load_case_intake_evaluation_cases,
)

DEV_DATASET_PATH = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "evaluation"
    / "decision_support"
    / "v1_1"
    / "case_intake_dev.jsonl"
)


def _fact(
    fact_id: str,
    fact_key: str,
    normalized_value: NormalizedValue,
    *,
    fact_type: str = "TEXT",
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
    raw_value: str | None = None,
) -> CaseFact:
    raw = raw_value if raw_value is not None else str(normalized_value)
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


def _intake(
    issues: tuple[IssueCode, ...],
    facts: tuple[CaseFact, ...] = (),
) -> CaseIntakeResult:
    return CaseIntakeResult(
        facts=list(facts),
        candidate_issues=[CandidateIssue(issue_code=code) for code in issues],
    )


def test_empty_candidate_issues_produces_empty_report() -> None:
    intake = _intake((), (_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),))
    report = detect_missing_facts(intake)
    assert report.issue_statuses == ()
    assert report.missing_facts == ()
    assert report.requires_clarification is False
    assert report.has_any_eligible_issue is False
    assert has_critical_gaps(report) is False


def test_detects_absent_critical_and_blocks_substantive_rule() -> None:
    report = detect_missing_facts(_intake((IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,), ()))
    assert report.requires_clarification is True
    assert report.has_any_eligible_issue is False
    assert has_critical_gaps(report) is True
    assert report.is_issue_eligible(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION) is False

    missing_map = {item.fact_key: item for item in report.missing_facts}
    assert missing_map["CONTRACT_TYPE"].reason == MissingFactReason.ABSENT
    assert missing_map["CONTRACT_TYPE"].criticality == FactCriticality.CRITICAL

    with pytest.raises(ValueError, match="critical fact leakage blocked"):
        assert_no_critical_fact_leakage(report, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)


def test_inferred_fact_is_rejected_when_explicit_only_both_direct_and_alternate() -> None:
    inferred_direct = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE", assertion_mode=AssertionMode.INFERRED),),
        )
    )
    reasons = {item.fact_key: item for item in inferred_direct.missing_facts}
    assert reasons["CONTRACT_TYPE"].reason == MissingFactReason.INFERRED_NOT_ALLOWED
    assert reasons["CONTRACT_TYPE"].related_fact_ids == ("CF-1",)

    inferred_alt = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (
                _fact(
                    "CF-2",
                    "CONTRACT_DURATION",
                    "24 tháng",
                    fact_type="DURATION",
                    assertion_mode=AssertionMode.INFERRED,
                ),
            ),
        )
    )
    reasons_alt = {item.fact_key: item for item in inferred_alt.missing_facts}
    assert reasons_alt["CONTRACT_TYPE"].reason == MissingFactReason.INFERRED_NOT_ALLOWED
    assert reasons_alt["CONTRACT_TYPE"].related_fact_ids == ("CF-2",)


def test_non_exact_temporal_expression_invalid_iso_and_expiry_statement() -> None:
    vague_start = detect_missing_facts(
        _intake(
            (IssueCode.CONTRACT_TERM,),
            (
                _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
                _fact(
                    "CF-2",
                    "CONTRACT_START_DATE",
                    "đầu năm ngoái",
                    fact_type="TEMPORAL_EXPRESSION",
                ),
                _fact("CF-3", "CONTRACT_END_DATE", "2026-02-30", fact_type="DATE"),
            ),
        )
    )
    by_key = {item.fact_key: item for item in vague_start.missing_facts}
    assert by_key["CONTRACT_START_DATE"].reason == MissingFactReason.NON_EXACT_VALUE
    assert by_key["CONTRACT_END_DATE"].reason == MissingFactReason.NON_EXACT_VALUE

    expiry_statement = detect_missing_facts(
        _intake(
            (IssueCode.CONTRACT_TERM,),
            (
                _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
                _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
                _fact(
                    "CF-3",
                    "CONTRACT_EXPIRY_STATEMENT",
                    "sắp hết hạn",
                    fact_type="TEMPORAL_EXPRESSION",
                ),
            ),
        )
    )
    by_key_stmt = {item.fact_key: item for item in expiry_statement.missing_facts}
    assert by_key_stmt["CONTRACT_END_DATE"].reason == MissingFactReason.NON_EXACT_VALUE
    assert by_key_stmt["CONTRACT_END_DATE"].related_fact_ids == ("CF-3",)


def test_contract_signed_date_does_not_satisfy_contract_start_date() -> None:
    report = detect_missing_facts(
        _intake(
            (IssueCode.CONTRACT_TERM,),
            (
                _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
                _fact("CF-2", "CONTRACT_SIGNED_DATE", "2025-01-01", fact_type="DATE"),
                _fact("CF-3", "CONTRACT_END_DATE", "2026-01-01", fact_type="DATE"),
            ),
        )
    )
    by_key = {item.fact_key: item for item in report.missing_facts}
    assert by_key["CONTRACT_START_DATE"].reason == MissingFactReason.ABSENT
    assert report.is_issue_eligible(IssueCode.CONTRACT_TERM) is False


def test_conflicting_values_including_bool_vs_int_and_unpaid_wage_duration() -> None:
    bool_int_conflict = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (
                _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES"),
                _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", True, fact_type="BOOLEAN"),
                _fact("CF-3", "FORCE_MAJEURE_WAGE_DELAY", 1, fact_type="NUMBER"),
            ),
        )
    )
    by_key = {item.fact_key: item for item in bool_int_conflict.missing_facts}
    assert by_key["FORCE_MAJEURE_WAGE_DELAY"].reason == MissingFactReason.CONFLICTING_VALUES
    assert by_key["FORCE_MAJEURE_WAGE_DELAY"].related_fact_ids == ("CF-2", "CF-3")

    duration_conflict = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (
                _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM_12_TO_36_MONTHS"),
                _fact("CF-2", "UNPAID_WAGES_DURATION", "2 tháng", fact_type="DURATION"),
                _fact("CF-3", "UNPAID_WAGES_DURATION", "3 tháng", fact_type="DURATION"),
            ),
        )
    )
    by_key_dur = {item.fact_key: item for item in duration_conflict.missing_facts}
    assert by_key_dur["UNPAID_WAGES_DURATION"].reason == MissingFactReason.CONFLICTING_VALUES
    assert by_key_dur["UNPAID_WAGES_DURATION"].related_fact_ids == ("CF-2", "CF-3")
    assert by_key_dur["FORCE_MAJEURE_WAGE_DELAY"].reason == MissingFactReason.CONDITIONAL_TRIGGERED


def test_article_35_2_bypass_and_article_97_4_conditional_trigger() -> None:
    unpaid_only = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (_fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES"),),
        )
    )
    by_key = {item.fact_key: item for item in unpaid_only.missing_facts}
    assert "CONTRACT_TYPE" not in by_key
    assert by_key["FORCE_MAJEURE_WAGE_DELAY"].reason == MissingFactReason.CONDITIONAL_TRIGGERED
    assert unpaid_only.is_issue_eligible(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION) is False

    resolved = detect_missing_facts(
        _intake(
            (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
            (
                _fact("CF-1", "TERMINATION_SPECIAL_CASE", ARTICLE_35_2_NO_NOTICE_CASES[1]),
                _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", False, fact_type="BOOLEAN"),
            ),
        )
    )
    assert resolved.is_issue_eligible(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION) is True
    assert has_critical_gaps(resolved) is False
    assert_no_critical_fact_leakage(resolved, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)


def test_contract_duration_satisfies_contract_type_and_indefinite_bypasses_end_date() -> None:
    satisfied_via_duration = detect_missing_facts(
        _intake(
            (IssueCode.CONTRACT_TERM,),
            (
                _fact("CF-1", "CONTRACT_DURATION", "24 tháng", fact_type="DURATION"),
                _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
                _fact("CF-3", "CONTRACT_END_DATE", "2027-01-01", fact_type="DATE"),
            ),
        )
    )
    assert satisfied_via_duration.is_issue_eligible(IssueCode.CONTRACT_TERM) is True
    assert satisfied_via_duration.missing_facts == ()

    indefinite_report = detect_missing_facts(
        _intake(
            (IssueCode.CONTRACT_TERM,),
            (
                _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
                _fact("CF-2", "CONTRACT_START_DATE", "2024-03-01", fact_type="DATE"),
            ),
        )
    )
    assert indefinite_report.is_issue_eligible(IssueCode.CONTRACT_TERM) is True
    assert all(item.fact_key != "CONTRACT_END_DATE" for item in indefinite_report.missing_facts)


def test_issue_fact_status_invariant_prevents_leakage() -> None:
    with pytest.raises(ValidationError):
        IssueFactStatus(
            issue_code=IssueCode.CONTRACT_TERM,
            has_critical_missing=True,
            eligible_for_substantive_rule=True,
        )


def test_smoke_pass_over_all_dev_intake_cases() -> None:
    cases = load_case_intake_evaluation_cases(DEV_DATASET_PATH)
    assert len(cases) == 10

    cases_by_id = {case.case_id: case for case in cases}
    reports_by_id = {case.case_id: detect_missing_facts(case.expected_result) for case in cases}

    dev_002_contract_missing = {
        item.fact_key
        for item in reports_by_id["dsi-dev-002"].missing_facts
        if item.issue_code == IssueCode.CONTRACT_TERM
    }
    assert "CONTRACT_END_DATE" not in dev_002_contract_missing
    assert "CONTRACT_DURATION" not in dev_002_contract_missing
    assert "CONTRACT_START_DATE" in dev_002_contract_missing

    dev_003_reasons = {
        item.fact_key: item.reason for item in reports_by_id["dsi-dev-003"].missing_facts
    }
    assert dev_003_reasons["FORCE_MAJEURE_WAGE_DELAY"] == MissingFactReason.CONDITIONAL_TRIGGERED

    dev_004_reasons = {
        item.fact_key: item.reason for item in reports_by_id["dsi-dev-004"].missing_facts
    }
    assert dev_004_reasons["CONTRACT_START_DATE"] == MissingFactReason.ABSENT

    dev_006_reasons = {
        item.fact_key: item.reason for item in reports_by_id["dsi-dev-006"].missing_facts
    }
    assert dev_006_reasons["CONTRACT_END_DATE"] == MissingFactReason.NON_EXACT_VALUE

    assert reports_by_id["dsi-dev-008"].missing_facts == ()
    assert reports_by_id["dsi-dev-009"].missing_facts == ()
    assert reports_by_id["dsi-dev-010"].missing_facts == ()

    scoped_010 = CaseIntakeResult(
        facts=cases_by_id["dsi-dev-010"].expected_result.facts,
        candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
    )
    scoped_010_reasons = {
        item.fact_key: item.reason for item in detect_missing_facts(scoped_010).missing_facts
    }
    assert scoped_010_reasons["UNPAID_WAGES_DURATION"] == MissingFactReason.CONFLICTING_VALUES
    assert scoped_010_reasons["FORCE_MAJEURE_WAGE_DELAY"] == MissingFactReason.CONDITIONAL_TRIGGERED


def test_detect_missing_facts_propagates_timeline_sequence_conflicts() -> None:
    inverted = CaseIntakeResult(
        facts=[
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM", fact_type="ENUM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2026-06-01", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2025-05-01", fact_type="DATE"),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    report = detect_missing_facts(inverted)
    assert report.requires_clarification is True
    assert not report.is_issue_eligible(IssueCode.CONTRACT_TERM)
    end_item = next(item for item in report.missing_facts if item.fact_key == "CONTRACT_END_DATE")
    assert end_item.reason is MissingFactReason.CONFLICTING_VALUES
    assert end_item.criticality is FactCriticality.CRITICAL
    assert set(end_item.related_fact_ids) == {"CF-2", "CF-3"}

    termination_inverted = CaseIntakeResult(
        facts=[
            _fact("CF-10", "CONTRACT_TYPE", "INDEFINITE", fact_type="ENUM"),
            _fact("CF-11", "NOTICE_GIVEN_DATE", "2026-05-15", fact_type="DATE"),
            _fact("CF-12", "TERMINATION_EFFECTIVE_DATE", "2026-04-01", fact_type="DATE"),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
    )
    term_report = detect_missing_facts(termination_inverted)
    assert term_report.requires_clarification is True
    assert not term_report.is_issue_eligible(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
    term_item = next(
        item for item in term_report.missing_facts if item.fact_key == "TERMINATION_EFFECTIVE_DATE"
    )
    assert term_item.reason is MissingFactReason.CONFLICTING_VALUES
    assert set(term_item.related_fact_ids) == {"CF-11", "CF-12"}
