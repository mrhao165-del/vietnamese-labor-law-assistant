"""Offline unit tests for Week-10 Legal Timeline evaluation metrics and verifier."""

from __future__ import annotations

from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseEventType,
    DatePrecision,
)
from vietnamese_labor_law_assistant.evaluation.case_timeline import (
    ExpectedTimelineEvent,
    Week10TimelineCategory,
    Week10TimelineEvalCase,
    evaluate_timeline_cases,
    load_timeline_eval_cases,
)

ROOT = Path(__file__).resolve().parents[3]


def test_week10_draft_timeline_dataset_passes_all_24_cases() -> None:
    dataset_path = ROOT / "data/evaluation/decision_support/v1_3/week10_timeline_cases.jsonl"
    cases = load_timeline_eval_cases(dataset_path)
    assert len(cases) == 24
    assert all(case.frozen_final is False for case in cases)

    report = evaluate_timeline_cases(cases)
    assert report.failures == []
    assert report.metrics.total_cases == 24
    assert report.metrics.passed_cases == 24
    assert (report.metrics.timeline_event_extraction_f1 or 0.0) >= 0.85
    assert (report.metrics.timeline_date_precision_accuracy or 0.0) >= 0.95
    assert report.metrics.ambiguous_date_in_calculator_count == 0
    assert report.metrics.silently_overwritten_temporal_conflicts == 0


def test_week10_evaluator_obeys_zero_denominator_null_policy_and_rejects_dups(
    tmp_path: Path,
) -> None:
    empty_report = evaluate_timeline_cases([])
    assert empty_report.metrics.total_cases == 0
    assert empty_report.metrics.timeline_event_extraction_f1 is None
    assert empty_report.metrics.timeline_date_precision_accuracy is None

    dup_file = tmp_path / "dup.jsonl"
    row = (
        '{"case_id":"dstl-dup","category":"DURATION_NON_TRIGGER",'
        '"source_text":"Hợp đồng 24 tháng","description_vi":"dup"}\n'
    )
    dup_file.write_text(row + row, encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="duplicate case_id"):
        load_timeline_eval_cases(dup_file)


def test_week10_evaluator_flags_precision_mismatch_and_missing_expected() -> None:
    bad_case = Week10TimelineEvalCase(
        case_id="dstl-bad",
        category=Week10TimelineCategory.EXACT_EVENT_EXTRACTION,
        source_text="Hợp đồng bắt đầu từ tháng 03/2026.",
        source_ref="user_message:bad",
        expected_events=(
            ExpectedTimelineEvent(
                event_type=CaseEventType.CONTRACT_START,
                date_value="tháng 03/2026",
                date_precision=DatePrecision.EXACT,
                calculator_eligible=False,
            ),
        ),
        description_vi="Negative control checking precision mismatch detection.",
    )
    report = evaluate_timeline_cases([bad_case])
    assert report.metrics.passed_cases == 0
    assert len(report.failures) == 1
    assert "precision mismatch" in report.failures[0]

    extra_and_missing = Week10TimelineEvalCase(
        case_id="dstl-miss-extra",
        category=Week10TimelineCategory.EXACT_EVENT_EXTRACTION,
        source_text="Hợp đồng bắt đầu từ 2025-01-01.",
        source_ref="user_message:miss",
        expected_events=(
            ExpectedTimelineEvent(
                event_type=CaseEventType.CONTRACT_END,
                date_value="2026-01-01",
                date_precision=DatePrecision.EXACT,
                calculator_eligible=True,
            ),
        ),
        description_vi="Negative control for missing and extra events.",
    )
    rep2 = evaluate_timeline_cases([extra_and_missing])
    assert rep2.metrics.passed_cases == 0
    assert "missing expected event" in rep2.failures[0]
    assert "unexpected extra events" in rep2.failures[0]


def test_verify_v1_3_week10_script_logic_reports_all_4_locked_gates_pass() -> None:
    import importlib.util

    script_path = ROOT / "scripts" / "verify_v1_3_week10_timeline.py"
    spec = importlib.util.spec_from_file_location("verify_v1_3_week10_timeline", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    report, exit_code = mod.verify_v1_3_week10_offline(ROOT)
    assert exit_code == 0
    assert report["offline_checks_passed"] is True
    assert report["thresholds_locked"] is True
    assert report["frozen_final"] is False
    assert report["week10_gates_passed_count"] == 4
    assert report["week10_gates_total"] == 4
