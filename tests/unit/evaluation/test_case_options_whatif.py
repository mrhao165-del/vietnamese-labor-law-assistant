"""Offline unit tests for Week-8 Options + What-If evaluator and zero-denominator rule."""

from __future__ import annotations

from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.evaluation.case_options_whatif import (
    OptionsWhatIfEvalCase,
    evaluate_options_whatif,
    load_options_whatif_eval_cases,
    validate_options_whatif_eval_cases,
)

DATASET_PATH = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "evaluation"
    / "decision_support"
    / "v1_2"
    / "week8_options_whatif_cases.jsonl"
)


def test_week8_dataset_loads_and_evaluates_all_gates_cleanly() -> None:
    cases = load_options_whatif_eval_cases(DATASET_PATH)
    assert len(cases) == 28
    run = evaluate_options_whatif(cases)
    assert run.mismatched_case_ids == ()
    assert run.metrics.case_exact_match_rate == 1.0
    assert run.metrics.application_support_rate == 1.0
    assert run.metrics.unsupported_application_rate == 0.0
    assert run.metrics.option_support_rate == 1.0
    assert run.metrics.recommendation_support_rate == 1.0
    assert run.metrics.overclaim_rate == 0.0
    assert run.metrics.what_if_hidden_assumption_count == 0
    assert run.metrics.active_rule_coverage_rate == 1.0
    assert run.metrics.adversarial_overclaim_detection_rate == 1.0


def test_week8_evaluator_zero_denominator_returns_none_and_rejects_bad_datasets() -> None:
    incomplete = OptionsWhatIfEvalCase(
        case_id="zero-den-1",
        category="fail_closed_incomplete",
        intake=CaseIntakeResult(
            facts=[
                CaseFact(
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    raw_value="PROBATION",
                    normalized_value="PROBATION",
                    assertion_mode=AssertionMode.EXPLICIT,
                    verification_status=FactVerificationStatus.UNVERIFIED,
                    source_type=SourceType.USER_MESSAGE,
                    source_ref="user_message:z",
                    source_span=SourceSpan(start_offset=0, end_offset=9, text="PROBATION"),
                )
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        ),
        retrieved_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
        expected_exact_option_count=0,
        notes="Zero-denominator check",
    )
    run = evaluate_options_whatif([incomplete])
    assert run.metrics.application_support_rate is None
    assert run.metrics.option_support_rate is None
    assert run.metrics.recommendation_support_rate is None
    assert run.metrics.overclaim_rate is None
    assert run.metrics.adversarial_overclaim_detection_rate is None

    with pytest.raises(ValueError, match="expected >= 20"):
        validate_options_whatif_eval_cases([incomplete])

    with pytest.raises(ValueError, match="what_if_overrides"):
        OptionsWhatIfEvalCase(
            case_id="bad-wi",
            category="what_if",
            intake=CaseIntakeResult(),
            notes="Missing overrides",
        )
    with pytest.raises(ValueError, match="adversarial_claim"):
        OptionsWhatIfEvalCase(
            case_id="bad-adv",
            category="adversarial_overclaim",
            intake=CaseIntakeResult(),
            notes="Missing claim",
        )
