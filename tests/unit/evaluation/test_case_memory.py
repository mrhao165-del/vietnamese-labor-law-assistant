"""Offline unit tests for Week-9 Case Memory evaluation dataset and verifier."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.evaluation.case_memory import (
    Week9CaseMemoryCategory,
    Week9CaseMemoryEvalCase,
    evaluate_case_memory_cases,
    load_case_memory_eval_cases,
)

ROOT = Path(__file__).resolve().parents[3]


def test_week9_draft_dataset_loads_and_evaluates_all_gates() -> None:
    dataset_path = ROOT / "data/evaluation/decision_support/v1_3/week9_case_memory_cases.jsonl"
    cases = load_case_memory_eval_cases(dataset_path)
    assert len(cases) == 16
    assert all(not case.frozen_final for case in cases)

    report = evaluate_case_memory_cases(cases)
    assert report.failures == []
    assert report.metrics.passed_cases == 16
    assert report.metrics.existing_sqlite_v1_upgrade_pass == 1.0
    assert report.metrics.fresh_db_migration_pass == 1.0
    assert report.metrics.restart_resume_pass == 1.0
    assert report.metrics.fact_revision_append_only_integrity == 1.0
    assert report.metrics.delete_cascade_orphan_count == 0


def test_zero_denominator_returns_null_and_duplicate_or_unknown_handled(tmp_path: Path) -> None:
    empty_report = evaluate_case_memory_cases(())
    assert empty_report.metrics.existing_sqlite_v1_upgrade_pass is None
    assert empty_report.metrics.delete_cascade_orphan_count is None

    bad = Week9CaseMemoryEvalCase(
        case_id="x-1",
        category=Week9CaseMemoryCategory.FRESH_DB_MIGRATION,
        scenario_id="unknown_scenario",
        description_vi="unknown",
    )
    bad_report = evaluate_case_memory_cases([bad])
    assert bad_report.metrics.fresh_db_migration_pass == 0.0
    assert bad_report.failures

    dup_file = tmp_path / "dup.jsonl"
    line = json.dumps(bad.model_dump(mode="json"))
    dup_file.write_text(f"{line}\n{line}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate case_id"):
        load_case_memory_eval_cases(dup_file)
