from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.temporal_retrieval_v2 import (
    DEFAULT_THRESHOLDS_REGISTRY_PATH,
    DEFAULT_WEEK14_DATASET_PATH,
    evaluate_week14_cases,
    load_week14_cases,
)


def test_week14_temporal_retrieval_40_cases_pass_all_5_locked_gates() -> None:
    root = Path(__file__).resolve().parents[3]
    cases = load_week14_cases(root / DEFAULT_WEEK14_DATASET_PATH)
    assert len(cases) == 40
    assert all(not c.frozen_final for c in cases)

    report, exit_code = evaluate_week14_cases(
        cases,
        root=root,
        thresholds_path=root / DEFAULT_THRESHOLDS_REGISTRY_PATH,
        dataset_path=DEFAULT_WEEK14_DATASET_PATH,
    )
    assert exit_code == 0
    assert report["offline_checks_passed"] is True
    assert report["week14_gates_passed_count"] == 5
    assert report["week14_gates_total"] == 5
    assert report["metrics"]["passed_cases"] == 40
    assert report["metrics"]["dense_sparse_temporal_filter_parity"] == 1.0
    assert report["metrics"]["superseded_effective_mixing_count"] == 0
    assert report["metrics"]["rule_source_version_mismatch_released"] == 0
    assert report["failures"] == []
