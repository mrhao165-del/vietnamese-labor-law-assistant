"""Offline tests for Week-4 refined-issue evaluator and draft v1_1 dataset contracts."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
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
from vietnamese_labor_law_assistant.evaluation.case_refined_issues import (
    RefinedIssueEvaluationCase,
    RefinedIssuePrediction,
    RefinedIssueTarget,
    case_refined_issues_metrics,
    load_case_workflow_eval_cases,
    run_refined_issues_evaluation,
)
from vietnamese_labor_law_assistant.evaluation.review_policy import (
    HUMAN_DECISIONS,
    reviewer_is_independent_human,
    reviewer_role_is_independent,
)

V1_1_DATA_DIR = (
    Path(__file__).resolve().parents[3] / "data" / "evaluation" / "decision_support" / "v1_1"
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
        source_ref="user_message:eval",
        source_span=SourceSpan(start_offset=0, end_offset=max(1, len(raw)), text=raw),
    )


def test_zero_denominators_return_none_on_empty_refined_eval() -> None:
    metrics = case_refined_issues_metrics([], [])
    assert metrics.case_count == 0
    assert metrics.issue_count == 0
    assert all(val is None for val in metrics.per_status_f1.values())
    assert metrics.refined_issue_macro_f1 is None
    assert metrics.refined_issue_critical_recall is None
    assert metrics.exact_case_match_rate is None


def test_hand_calculable_per_status_f1_macro_f1_and_critical_recall() -> None:
    c1 = RefinedIssueEvaluationCase(
        case_id="c1",
        intake=CaseIntakeResult(),
        expected_issues=(
            RefinedIssueTarget(
                issue_code=IssueCode.CONTRACT_TERM,
                expected_status=RefinedIssueStatus.ACTIVE,
                is_critical=True,
            ),
        ),
    )
    c2 = RefinedIssueEvaluationCase(
        case_id="c2",
        intake=CaseIntakeResult(),
        expected_issues=(
            RefinedIssueTarget(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                expected_status=RefinedIssueStatus.ACTIVE,
                is_critical=True,
            ),
        ),
    )
    c3 = RefinedIssueEvaluationCase(
        case_id="c3",
        intake=CaseIntakeResult(),
        expected_issues=(
            RefinedIssueTarget(
                issue_code=IssueCode.CONTRACT_TERM,
                expected_status=RefinedIssueStatus.RESOLVED_OUT,
                is_critical=False,
            ),
        ),
    )

    p1 = RefinedIssuePrediction(
        case_id="c1",
        refined_issues=(
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                rationale_code="OK",
            ),
        ),
    )
    # Missed critical ACTIVE -> predicted POSSIBLE instead of ACTIVE.
    p2 = RefinedIssuePrediction(
        case_id="c2",
        refined_issues=(
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.POSSIBLE,
                rationale_code="GAP",
            ),
        ),
    )
    p3 = RefinedIssuePrediction(
        case_id="c3",
        refined_issues=(
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.RESOLVED_OUT,
                rationale_code="OUT",
            ),
        ),
    )

    metrics = case_refined_issues_metrics([c1, c2, c3], [p1, p2, p3])
    assert metrics.case_count == 3
    assert metrics.issue_count == 3
    # ACTIVE: tp=1, fp=0, fn=1 -> F1 = 2/3
    assert metrics.per_status_f1["ACTIVE"] == pytest.approx(2 / 3)
    # POSSIBLE: tp=0, fp=1, fn=0 -> F1 = 0.0
    assert metrics.per_status_f1["POSSIBLE"] == pytest.approx(0.0)
    # RESOLVED_OUT: tp=1, fp=0, fn=0 -> F1 = 1.0
    assert metrics.per_status_f1["RESOLVED_OUT"] == pytest.approx(1.0)
    # UNSUPPORTED_SCOPE: denominator=0 -> None
    assert metrics.per_status_f1["UNSUPPORTED_SCOPE"] is None
    assert metrics.refined_issue_macro_f1 == pytest.approx(((2 / 3) + 0.0 + 1.0) / 3)
    assert metrics.refined_issue_critical_recall == pytest.approx(0.5)
    assert metrics.exact_case_match_rate == pytest.approx(2 / 3)


def test_alignment_validation_errors() -> None:
    c = RefinedIssueEvaluationCase(case_id="c1", intake=CaseIntakeResult())
    p = RefinedIssuePrediction(case_id="c2")
    with pytest.raises(ValueError, match="same length"):
        case_refined_issues_metrics([c], [])
    with pytest.raises(ValueError, match="do not match"):
        case_refined_issues_metrics([c], [p])
    with pytest.raises(ValueError, match="duplicate"):
        case_refined_issues_metrics([c, c], [p, p])


def test_run_refined_issues_evaluation_all_four_statuses() -> None:
    cases = [
        RefinedIssueEvaluationCase(
            case_id="r-active",
            intake=CaseIntakeResult(
                facts=[
                    _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
                    _fact("CF-2", "CONTRACT_START_DATE", "2024-01-01", fact_type="DATE"),
                ],
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
            ),
            expected_issues=(
                RefinedIssueTarget(
                    issue_code=IssueCode.CONTRACT_TERM,
                    expected_status=RefinedIssueStatus.ACTIVE,
                    is_critical=True,
                ),
            ),
        ),
        RefinedIssueEvaluationCase(
            case_id="r-possible",
            intake=CaseIntakeResult(
                facts=[],
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
            ),
            expected_issues=(
                RefinedIssueTarget(
                    issue_code=IssueCode.CONTRACT_TERM,
                    expected_status=RefinedIssueStatus.POSSIBLE,
                ),
            ),
        ),
        RefinedIssueEvaluationCase(
            case_id="r-resolved",
            intake=CaseIntakeResult(
                facts=[_fact("CF-1", "TERMINATION_INITIATOR", "EMPLOYER")],
                candidate_issues=[
                    CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
                ],
            ),
            expected_issues=(
                RefinedIssueTarget(
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    expected_status=RefinedIssueStatus.RESOLVED_OUT,
                ),
            ),
        ),
        RefinedIssueEvaluationCase(
            case_id="r-unsupported",
            intake=CaseIntakeResult(
                facts=[_fact("CF-1", "EMPLOYEE_ROLE", "SPECIAL_OCCUPATION")],
                candidate_issues=[
                    CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
                ],
            ),
            expected_issues=(
                RefinedIssueTarget(
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    expected_status=RefinedIssueStatus.UNSUPPORTED_SCOPE,
                ),
            ),
        ),
    ]
    run = run_refined_issues_evaluation(cases)
    assert run.mismatched_case_ids == ()
    assert run.metrics.refined_issue_macro_f1 == pytest.approx(1.0)
    assert run.metrics.refined_issue_critical_recall == pytest.approx(1.0)
    assert run.metrics.exact_case_match_rate == pytest.approx(1.0)


def test_v1_1_draft_datasets_and_review_packet_contracts() -> None:
    holdout_path = V1_1_DATA_DIR / "case_intake_holdout_draft.jsonl"
    workflow_path = V1_1_DATA_DIR / "case_workflow_eval_v1_1.jsonl"
    packet_path = V1_1_DATA_DIR / "case_intake_holdout_review_packet.csv"

    holdout_cases = load_case_intake_evaluation_cases(holdout_path)
    assert len(holdout_cases) == 12
    assert all(case.human_validated is False for case in holdout_cases)
    assert all(case.review_status == "PENDING" for case in holdout_cases)

    wf_cases = load_case_workflow_eval_cases(workflow_path)
    assert len(wf_cases) == 12
    wf_run = run_refined_issues_evaluation([item.to_refined_issue_case() for item in wf_cases])
    assert wf_run.mismatched_case_ids == ()
    assert wf_run.metrics.refined_issue_macro_f1 == pytest.approx(1.0)

    draft_meta = json.loads((V1_1_DATA_DIR / "holdout_draft_metadata.json").read_text("utf-8"))
    assert draft_meta["frozen_final"] is False
    assert draft_meta["human_validated"] is False
    assert (
        hashlib.sha256(holdout_path.read_bytes()).hexdigest() == draft_meta["holdout_draft_sha256"]
    )
    assert (
        hashlib.sha256(workflow_path.read_bytes()).hexdigest() == draft_meta["workflow_eval_sha256"]
    )
    assert (
        hashlib.sha256(packet_path.read_bytes()).hexdigest() == draft_meta["review_packet_sha256"]
    )

    with packet_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 12

    review_cols = (
        "human_decision",
        "reviewer_name",
        "reviewer_role",
        "reviewed_at",
        "evidence_note",
    )
    filled_rows: list[dict[str, str]] = []
    for row, case in zip(rows, holdout_cases, strict=True):
        assert row["case_id"] == case.case_id
        assert row["source_text"] == case.source_text
        assert int(row["expected_fact_count"]) == len(case.expected_result.facts)
        assert row["expected_issue_codes"] == ";".join(
            item.issue_code.value for item in case.expected_result.candidate_issues
        )
        assert row["tags"] == ";".join(case.tags)

        values = [row[col].strip() for col in review_cols]
        assert all(values) or not any(values)
        if all(values):
            filled_rows.append(row)
            assert row["human_decision"].strip().upper() in HUMAN_DECISIONS
            assert reviewer_is_independent_human(row["reviewer_name"]) is True
            datetime.fromisoformat(row["reviewed_at"].strip().replace("Z", "+00:00"))

    if draft_meta["review_status"] == "PROJECT_AUTHOR_PRE_REVIEWED_PENDING_INDEPENDENT_REVIEW":
        assert len(filled_rows) == 12
        assert all(not reviewer_role_is_independent(row["reviewer_role"]) for row in filled_rows)
