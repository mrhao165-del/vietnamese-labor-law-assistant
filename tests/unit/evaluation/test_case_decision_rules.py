"""Offline unit tests for Week-6 DecisionRule evaluator, 24-case dataset, and verifier."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import CandidateIssue, CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.rules import (
    ConclusionStrength,
    DecisionRuleRegistry,
    RuleReviewStatus,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.evaluation.case_decision_rules import (
    DecisionRuleEvalCase,
    evaluate_decision_rules,
    load_decision_rule_eval_cases,
    validate_decision_rule_eval_cases,
)

W6_DATASET = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "evaluation"
    / "decision_support"
    / "v1_2"
    / "week6_decision_rules_cases.jsonl"
)


def test_week6_draft_dataset_passes_all_24_cases_and_locked_targets() -> None:
    cases = load_decision_rule_eval_cases(W6_DATASET)
    assert len(cases) == 24
    assert all(case.frozen_final is False for case in cases)

    run = evaluate_decision_rules(cases)
    assert run.mismatched_case_ids == ()
    assert run.metrics.exact_case_match_count == 24
    assert run.metrics.rule_matrix_unit_pass_rate == pytest.approx(1.0)
    assert run.metrics.active_rule_count == 16
    assert run.metrics.active_rules_valid_count == 16
    assert run.metrics.active_rules_with_provenance_rate == pytest.approx(1.0)
    assert run.metrics.llm_calls_in_rule_application == 0
    assert run.metrics.critical_fact_leakage_count == 0
    assert run.metrics.distinct_active_rules_exercised == 16
    assert run.metrics.rule_coverage_rate == pytest.approx(1.0)


def test_zero_denominator_and_dataset_validation_guards() -> None:
    reg = default_decision_rule_registry()
    draft_reg = DecisionRuleRegistry(
        rules=(
            reg.get("DS_ART20_1_A_INDEFINITE").model_copy(
                update={"review_status": RuleReviewStatus.DRAFT}
            ),
        )
    )
    resolved_only = DecisionRuleEvalCase(
        case_id="dsdr-999",
        intake=CaseIntakeResult(
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)]
        ),
        refined_issues=[
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.RESOLVED_OUT,
                rationale_code="NOT_LABOR",
            )
        ],
        expected_skipped_issues=[IssueCode.CONTRACT_TERM],
        notes="Zero active rule denominator must yield None.",
    )
    run = evaluate_decision_rules([resolved_only], rule_registry=draft_reg)
    assert run.metrics.active_rules_with_provenance_rate is None
    assert run.metrics.rule_coverage_rate is None

    with pytest.raises(ValueError, match="missing coverage for active rules"):
        validate_decision_rule_eval_cases([resolved_only])

    with pytest.raises(ValueError, match="must have equal length"):
        DecisionRuleEvalCase(
            case_id="dsdr-998",
            intake=CaseIntakeResult(),
            expected_rule_ids=["DS_ART20_1_A_INDEFINITE"],
            expected_outcome_codes=[],
            expected_strengths=[ConclusionStrength.CONDITIONAL_SUPPORTED],
            notes="Length mismatch test.",
        )

    with pytest.raises(ValueError, match="unique issue_code"):
        DecisionRuleEvalCase(
            case_id="dsdr-997",
            intake=CaseIntakeResult(
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)]
            ),
            refined_issues=[
                RefinedIssue(
                    issue_code=IssueCode.CONTRACT_TERM,
                    status=RefinedIssueStatus.ACTIVE,
                    rationale_code="A",
                ),
                RefinedIssue(
                    issue_code=IssueCode.CONTRACT_TERM,
                    status=RefinedIssueStatus.POSSIBLE,
                    rationale_code="B",
                ),
            ],
            notes="Duplicate refined issue.",
        )

    with pytest.raises(ValueError, match="must reference candidate_issues"):
        DecisionRuleEvalCase(
            case_id="dsdr-996",
            intake=CaseIntakeResult(
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)]
            ),
            refined_issues=[
                RefinedIssue(
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    status=RefinedIssueStatus.UNSUPPORTED_SCOPE,
                    rationale_code="OUT",
                ),
            ],
            notes="Unlinked refined issue.",
        )

    with pytest.raises(ValueError, match="unique non-empty IDs"):
        validate_decision_rule_eval_cases([resolved_only, resolved_only])

    all_cases = load_decision_rule_eval_cases(W6_DATASET)
    no_leak_tag = [c for c in all_cases if "anti_leakage" not in c.tags]
    with pytest.raises(ValueError, match="missing required tag coverage"):
        validate_decision_rule_eval_cases(no_leak_tag)

    mismatch_case = resolved_only.model_copy(
        update={
            "refined_issues": [],
            "expected_rule_ids": ["DS_ART20_1_A_INDEFINITE"],
            "expected_outcome_codes": ["WRONG"],
            "expected_strengths": [ConclusionStrength.CONDITIONAL_SUPPORTED],
            "expected_skipped_issues": [],
            "expected_leakage_blocked": 1,
        }
    )
    mismatch_run = evaluate_decision_rules([mismatch_case])
    assert mismatch_run.mismatched_case_ids == ("dsdr-999",)
    assert mismatch_run.metrics.critical_fact_leakage_count == 1


def test_verify_v1_2_week6_script_fails_closed_when_thresholds_unlocked(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    script_path = root / "scripts" / "verify_v1_2_week6_decision_rules.py"
    spec = importlib.util.spec_from_file_location("verify_v1_2_week6_decision_rules", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    # Mirror directory layout under tmp_path with unlocked thresholds to test fail-closed exit.
    thresholds = json.loads(
        (root / "docs/decision_support/thresholds_registry.json").read_text(encoding="utf-8")
    )
    thresholds["releases"]["v1_2"]["signoff"]["locked"] = False
    (tmp_path / "docs/decision_support").mkdir(parents=True)
    (tmp_path / "docs/decision_support/thresholds_registry.json").write_text(
        json.dumps(thresholds), encoding="utf-8", newline="\n"
    )
    (tmp_path / "data/evaluation/decision_support/v1_2").mkdir(parents=True)
    (
        tmp_path / "data/evaluation/decision_support/v1_2/week6_decision_rules_cases.jsonl"
    ).write_text(W6_DATASET.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")

    report, exit_code = mod.verify_v1_2_week6_offline(tmp_path)
    assert exit_code == 1
    assert report["offline_checks_passed"] is False
    assert "v1_2_thresholds_not_locked" in report["offline_failures"]
    assert report["week6_readiness"] == "OFFLINE_GATES_FAILED"
    assert report["dataset_summary"]["frozen_final"] is False
