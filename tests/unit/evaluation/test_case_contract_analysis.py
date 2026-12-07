from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.case_contract_analysis import (
    evaluate_contract_calculator_cases,
    load_contract_calculator_eval_cases,
)


def test_week12_draft_benchmark_passes_all_cases_offline() -> None:
    root = Path(__file__).resolve().parents[3]
    dataset_path = (
        root / "data/evaluation/decision_support/v1_3/week12_contract_calculator_cases.jsonl"
    )
    cases = load_contract_calculator_eval_cases(dataset_path)
    assert len(cases) == 32
    assert all(not case.frozen_final for case in cases)

    report = evaluate_contract_calculator_cases(cases)
    assert report.failures == ()
    assert report.metrics.total_cases == 32
    assert report.metrics.passed_cases == 32
    assert report.metrics.contract_vs_law_provenance_conflation_count == 0
    assert report.metrics.new_calculator_provenance_and_contract_pass == 1.0
