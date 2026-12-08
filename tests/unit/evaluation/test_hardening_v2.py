from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.hardening_v2 import (
    DEFAULT_THRESHOLDS_REGISTRY_PATH,
    DEFAULT_WEEK15_DATASET_PATH,
    evaluate_week15_cases,
    load_week15_cases,
    run_cpu_load_test,
)


def test_week15_hardening_30_cases_pass_all_3_locked_gates() -> None:
    root = Path(__file__).resolve().parents[3]
    cases = load_week15_cases(root / DEFAULT_WEEK15_DATASET_PATH)
    assert len(cases) == 30
    assert all(not c.frozen_final for c in cases)

    report, exit_code = evaluate_week15_cases(
        cases,
        root=root,
        thresholds_path=root / DEFAULT_THRESHOLDS_REGISTRY_PATH,
        dataset_path=DEFAULT_WEEK15_DATASET_PATH,
    )
    assert exit_code == 0
    assert report["offline_checks_passed"] is True
    assert report["week15_gates_passed_count"] == 3
    assert report["week15_gates_total"] == 3
    assert report["metrics"]["passed_cases"] == 30
    assert report["metrics"]["backup_restore_drill_pass"] == 1.0
    assert report["metrics"]["public_profile_ownership_isolation_pass"] == 1.0
    assert report["metrics"]["cpu_load_test_safety_policy_violations"] == 0
    assert report["failures"] == []


def test_cpu_load_test_reports_zero_safety_policy_violations() -> None:
    report = run_cpu_load_test(requests_per_workload=4, concurrency=2)
    assert report.passed is True
    assert report.safety_policy_violations == 0
    assert report.total_unhandled_server_errors == 0
    assert len(report.workloads) == 4
