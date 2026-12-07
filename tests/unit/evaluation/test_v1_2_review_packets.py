"""Offline unit tests for Release v1.2 review packets and release summary integration."""

from __future__ import annotations

import csv
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.evaluation.review_policy import (
    independent_human_review_errors,
    reviewer_is_independent_human,
)
from vietnamese_labor_law_assistant.evaluation.v1_2_review_packets import (
    AI_PACKET_FILENAME,
    AI_PRE_REVIEW_LABEL,
    DEFAULT_V1_2_DATASET_DIR,
    INDEPENDENT_PACKET_FILENAME,
    METADATA_FILENAME,
    generate_v1_2_review_packets,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
V1_2_DATASET_FILES = (
    "week5_evidence_plan_cases.jsonl",
    "week6_decision_rules_cases.jsonl",
    "week7_guardrail_v2_cases.jsonl",
    "week8_options_whatif_cases.jsonl",
)


def _copy_v1_2_datasets(dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name in V1_2_DATASET_FILES:
        shutil.copy2(REPO_ROOT / DEFAULT_V1_2_DATASET_DIR / name, dest_dir / name)
    return dest_dir


def test_generate_v1_2_review_packets_outputs_100_clean_rows_and_preserves_governance(
    tmp_path: Path,
) -> None:
    dataset_dir = _copy_v1_2_datasets(tmp_path / "v1_2")
    metadata = generate_v1_2_review_packets(
        dataset_dir,
        checked_at_utc="2026-12-07T06:00:00Z",
    )

    assert metadata["total_case_count"] == 100
    assert metadata["frozen_final"] is False
    assert metadata["human_validated"] is False
    assert metadata["dataset_sha256"] is None
    assert metadata["review_status"] == "AI_PRE_REVIEWED_PENDING_INDEPENDENT_HUMAN_REVIEW"
    assert metadata["live_evaluation"]["status"] == "LIVE_EVAL_NOT_RUN"

    ai_summary = metadata["ai_pre_review_summary"]
    assert ai_summary["total_cases"] == 100
    assert ai_summary["flagged_cases"] == 0
    assert ai_summary["non_adversarial_errors"] == []
    assert ai_summary["adversarial_negative_cases"] >= 4
    assert ai_summary["independent_human_validated_cases"] == 0

    ind_path = dataset_dir / INDEPENDENT_PACKET_FILENAME
    ai_path = dataset_dir / AI_PACKET_FILENAME
    meta_path = dataset_dir / METADATA_FILENAME
    for artefact in (ind_path, ai_path, meta_path):
        raw = artefact.read_bytes()
        assert b"\r\n" not in raw
        assert not raw.startswith(b"\xef\xbb\xbf")

    with ind_path.open(encoding="utf-8", newline="") as handle:
        ind_rows = list(csv.DictReader(handle))
    assert len(ind_rows) == 100
    assert ind_rows[0]["review_id"] == "V12-HR-001"
    assert ind_rows[-1]["review_id"] == "V12-HR-100"
    for row in ind_rows:
        for col in (
            "human_decision",
            "reviewer_name",
            "reviewer_role",
            "reviewed_at",
            "evidence_note",
        ):
            assert row[col] == ""
        assert independent_human_review_errors(row)

    with ai_path.open(encoding="utf-8", newline="") as handle:
        ai_rows = list(csv.DictReader(handle))
    assert len(ai_rows) == 100
    assert reviewer_is_independent_human(AI_PRE_REVIEW_LABEL) is False
    for row in ai_rows:
        assert row["ai_reviewer_label"] == AI_PRE_REVIEW_LABEL
        assert row["ai_pre_review_status"] in {
            "PASS_CANONICAL_CROSS_CHECK",
            "EXPECTED_ADVERSARIAL_NEGATIVE_REF",
        }
        assert independent_human_review_errors(
            {
                "human_decision": "PASS",
                "reviewer_name": row["ai_reviewer_label"],
                "reviewer_role": "Automated AI check",
                "reviewed_at": row["checked_at_utc"],
                "evidence_note": row["ai_cross_check_note"],
            }
        )

    # Deterministic --check passes when unedited (explicit or reused timestamps).
    checked = generate_v1_2_review_packets(
        dataset_dir,
        check_only=True,
        checked_at_utc="2026-12-07T06:00:00Z",
    )
    assert checked["draft_bundle_sha256"] == metadata["draft_bundle_sha256"]
    checked_auto = generate_v1_2_review_packets(dataset_dir, check_only=True)
    assert checked_auto["draft_bundle_sha256"] == metadata["draft_bundle_sha256"]

    meta_path.write_text('{"stale": true}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="stale v1_2 review artifact"):
        generate_v1_2_review_packets(
            dataset_dir,
            check_only=True,
            checked_at_utc="2026-12-07T06:00:00Z",
        )

    fresh_dir = _copy_v1_2_datasets(tmp_path / "v1_2_default_ts")
    generated_default_ts = generate_v1_2_review_packets(fresh_dir)
    verified_default_ts = generate_v1_2_review_packets(fresh_dir, check_only=True)
    assert verified_default_ts == generated_default_ts


def test_review_packet_builder_flags_non_adversarial_broken_chunk_and_syncs_live_block(
    tmp_path: Path,
) -> None:
    dataset_dir = _copy_v1_2_datasets(tmp_path / "v1_2")
    w6_path = dataset_dir / "week6_decision_rules_cases.jsonl"
    w6_lines = w6_path.read_text(encoding="utf-8").splitlines()
    w6_first = json.loads(w6_lines[0])
    w6_first["retrieved_chunk_ids"] = ["ll_missing_non_adversarial"]
    w6_lines[0] = json.dumps(w6_first, ensure_ascii=False)
    w6_path.write_text("\n".join(w6_lines) + "\n", encoding="utf-8", newline="\n")

    live_path = tmp_path / "live.json"
    live_path.write_text(
        json.dumps(
            {
                "mode": "LIVE_OPT_IN",
                "status": "COMPLETED",
                "model": "gemini-3.1-flash-lite",
                "recorded_at_utc": "2026-12-07T06:30:00Z",
                "sample_count": 8,
                "failed_turn_count": 0,
                "overall_case_analysis": {
                    "p50_ms": 5100.0,
                    "p95_ms": 7200.0,
                    "max_llm_calls_per_case_turn": 2,
                },
                "full_pipeline_only": {
                    "p50_ms": 5400.0,
                    "p95_ms": 7200.0,
                    "max_llm_calls_per_case_turn": 2,
                },
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    meta = generate_v1_2_review_packets(
        dataset_dir,
        live_benchmark_path=live_path,
        checked_at_utc="2026-12-07T06:30:00Z",
    )
    assert meta["ai_pre_review_summary"]["flagged_cases"] == 1
    assert any(
        "ll_missing_non_adversarial" in err
        for err in meta["ai_pre_review_summary"]["non_adversarial_errors"]
    )
    assert meta["live_evaluation"]["status"] == "COMPLETED"
    assert meta["live_evaluation"]["overall_case_analysis"]["p50_ms"] == 5100.0


def test_verify_v1_2_release_summary_evaluates_live_pass_fail_blocked_and_not_run(
    tmp_path: Path,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "verify_v1_2_release_summary",
        REPO_ROOT / "scripts" / "verify_v1_2_release_summary.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    root_copy = tmp_path / "repo"
    (root_copy / "docs" / "decision_support").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "docs/decision_support/thresholds_registry.json",
        root_copy / "docs/decision_support/thresholds_registry.json",
    )
    res_dir = root_copy / "evaluation/results/decision_support/v1_2"
    res_dir.mkdir(parents=True)
    for fname in (
        "week5_evidence_plan_verification.json",
        "week5_mcp_session_reuse_benchmark.json",
        "week6_decision_rules_verification.json",
        "week7_guardrail_v2_verification.json",
        "week8_options_whatif_verification.json",
    ):
        shutil.copy2(
            REPO_ROOT / "evaluation/results/decision_support/v1_2" / fname, res_dir / fname
        )

    summary_not_run, code = mod.build_v1_2_release_summary(root_copy, ignore_live=True)
    assert code == 0
    assert summary_not_run["offline_gates_passed_count"] == 18
    assert summary_not_run["live_eval_status"] == "LIVE_EVAL_NOT_RUN"
    assert summary_not_run["live_gates_not_run_count"] == 3

    live_path = res_dir / "v1_2_live_cpu_benchmark.json"
    live_path.write_text(
        json.dumps(
            {
                "mode": "LIVE_OPT_IN",
                "status": "COMPLETED",
                "model": "test-model",
                "recorded_at_utc": "2026-12-07T06:30:00Z",
                "sample_count": 8,
                "failed_turn_count": 0,
                "overall_case_analysis": {
                    "p50_ms": 12000.0,
                    "p95_ms": 25000.0,
                    "max_llm_calls_per_case_turn": 2,
                },
                "full_pipeline_only": {
                    "p50_ms": 14000.0,
                    "p95_ms": 25000.0,
                    "max_llm_calls_per_case_turn": 2,
                },
            }
        ),
        encoding="utf-8",
    )
    summary_pass, code = mod.build_v1_2_release_summary(root_copy)
    assert code == 0
    assert summary_pass["live_eval_status"] == "LIVE_PASS"
    assert summary_pass["live_gates_passed_count"] == 3
    assert summary_pass["live_checks_passed"] is True
    assert summary_pass["release_readiness"] == "OFFLINE_AND_LIVE_GATES_PASS_HUMAN_REVIEW_PENDING"

    live_path.write_text(
        json.dumps(
            {
                "mode": "LIVE_OPT_IN",
                "status": "COMPLETED",
                "model": "test-model",
                "recorded_at_utc": "2026-12-07T06:30:00Z",
                "sample_count": 8,
                "failed_turn_count": 0,
                "overall_case_analysis": {
                    "p50_ms": 35000.0,
                    "p95_ms": 62000.0,
                    "max_llm_calls_per_case_turn": 2,
                },
                "full_pipeline_only": {
                    "p50_ms": 35000.0,
                    "p95_ms": 62000.0,
                    "max_llm_calls_per_case_turn": 2,
                },
            }
        ),
        encoding="utf-8",
    )
    summary_fail, code = mod.build_v1_2_release_summary(root_copy)
    assert code == 0
    assert summary_fail["live_eval_status"] == "LIVE_FAIL"
    assert summary_fail["live_gates_failed_count"] == 2
    assert summary_fail["live_checks_passed"] is False

    live_path.write_text(
        json.dumps(
            {
                "mode": "LIVE_OPT_IN",
                "status": "LIVE_EVAL_BLOCKED",
                "blocked_reason": "REQUEST_MODE_PROVIDER_ERROR",
                "model": "test-model",
                "recorded_at_utc": "2026-12-07T06:30:00Z",
                "sample_count": 2,
                "failed_turn_count": 2,
                "overall_case_analysis": {"p50_ms": None, "p95_ms": None},
                "full_pipeline_only": {"p50_ms": None, "p95_ms": None},
            }
        ),
        encoding="utf-8",
    )
    summary_blocked, code = mod.build_v1_2_release_summary(root_copy)
    assert code == 0
    assert summary_blocked["live_eval_status"] == "LIVE_EVAL_BLOCKED"
    assert summary_blocked["live_checks_passed"] is None
