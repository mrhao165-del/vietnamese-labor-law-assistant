"""Offline unit tests for Week-5 EvidencePlan evaluator and draft dataset contract."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import CandidateIssue, CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.policies import EvidenceToolName
from vietnamese_labor_law_assistant.evaluation.case_evidence_plan import (
    EvidencePlanEvalCase,
    compute_latency_percentiles,
    evaluate_evidence_plans,
    load_evidence_plan_eval_cases,
)

W5_DATASET = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "evaluation"
    / "decision_support"
    / "v1_2"
    / "week5_evidence_plan_cases.jsonl"
)


def test_compute_latency_percentiles_handles_empty_and_samples() -> None:
    assert compute_latency_percentiles([]) == (None, None)
    assert compute_latency_percentiles([100.0, 200.0, 300.0]) == (200.0, 300.0)


def test_zero_denominator_returns_none_not_perfect() -> None:
    zero_case = EvidencePlanEvalCase(
        case_id="dsep-999",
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
        expected_tools=[],
        tags=["zero_tool_scope"],
        notes="Zero-tool case returns None for recall denominators.",
    )
    run = evaluate_evidence_plans([zero_case])
    assert run.mismatched_case_ids == ()
    assert run.metrics.evidence_plan_validity_rate == pytest.approx(1.0)
    assert run.metrics.required_source_recall is None
    assert run.metrics.required_calculator_recall is None
    assert run.metrics.evidence_recall_at_budget is None
    assert run.metrics.p50_latency_ms is None
    assert run.metrics.p95_latency_ms is None


def test_week5_draft_dataset_passes_all_cases_and_locked_targets() -> None:
    cases = load_evidence_plan_eval_cases(W5_DATASET)
    assert len(cases) == 12
    assert all(case.frozen_final is False for case in cases)

    run = evaluate_evidence_plans(cases, latencies_ms=[120.0, 180.0, 240.0])
    assert run.mismatched_case_ids == ()
    assert run.metrics.exact_case_match_count == 12
    assert run.metrics.evidence_plan_validity_rate == pytest.approx(1.0)
    assert run.metrics.evidence_recall_at_budget == pytest.approx(1.0)
    assert run.metrics.unauthorized_tool_request_count == 0
    assert run.metrics.adversarial_suggestions_blocked == 1
    assert run.metrics.direct_qa_budget_unchanged == 3
    assert run.metrics.calculator_first_compliance_rate == pytest.approx(1.0)
    assert run.metrics.dedup_savings_total >= 5
    assert max(run.metrics.tool_count_distribution) <= 6
    assert run.metrics.p50_latency_ms == pytest.approx(180.0)
    assert run.metrics.p95_latency_ms == pytest.approx(240.0)


def test_eval_case_rejects_unmatched_refined_issue_or_bad_override() -> None:
    with pytest.raises(ValueError, match="candidate_issues"):
        EvidencePlanEvalCase(
            case_id="dsep-998",
            intake=CaseIntakeResult(),
            refined_issues=[
                RefinedIssue(
                    issue_code=IssueCode.CONTRACT_TERM,
                    status=RefinedIssueStatus.ACTIVE,
                    rationale_code="INVALID",
                )
            ],
            expected_tools=[EvidenceToolName.GET_CLAUSE],
            notes="Invalid candidate issue linkage.",
        )


def test_direct_qa_budget_drift_is_detected_even_on_upward_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = EvidencePlanEvalCase(
        case_id="dsep-997",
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
        expected_tools=[],
        notes="Check direct QA drift detection.",
    )
    monkeypatch.setattr(
        "vietnamese_labor_law_assistant.evaluation.case_evidence_plan.Settings",
        lambda: SimpleNamespace(agent_max_tool_calls=5),
    )
    monkeypatch.setattr(
        "vietnamese_labor_law_assistant.evaluation.case_evidence_plan.AgentPolicy",
        lambda: SimpleNamespace(max_tool_calls=3),
    )
    assert evaluate_evidence_plans([case]).metrics.direct_qa_budget_unchanged == 5

    monkeypatch.setattr(
        "vietnamese_labor_law_assistant.evaluation.case_evidence_plan.Settings",
        lambda: SimpleNamespace(agent_max_tool_calls=3),
    )
    monkeypatch.setattr(
        "vietnamese_labor_law_assistant.evaluation.case_evidence_plan.AgentPolicy",
        lambda: SimpleNamespace(max_tool_calls=2),
    )
    assert evaluate_evidence_plans([case]).metrics.direct_qa_budget_unchanged == 2


def test_verify_v1_2_script_fails_closed_when_benchmark_missing(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    script_path = root / "scripts" / "verify_v1_2_week5_evidence_plan.py"
    spec = importlib.util.spec_from_file_location("verify_v1_2_week5_evidence_plan", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    report, exit_code = mod.verify_v1_2_week5_offline(
        root, benchmark_file=tmp_path / "does_not_exist.json"
    )
    assert exit_code == 1
    assert report["offline_checks_passed"] is False
    assert "benchmark_file_not_found" in report["offline_failures"]
    assert report["week5_readiness"] == "OFFLINE_GATES_FAILED"
    assert report["dataset_summary"]["frozen_final"] is False
