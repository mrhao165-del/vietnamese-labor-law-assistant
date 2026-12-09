"""Aggregate Release v1.2 threshold verification across Weeks 5, 6, 7, and 8."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_LIVE_ONLY_METRICS: tuple[str, ...] = (
    "case_analysis_cpu_p50_latency_ms",
    "case_analysis_cpu_p95_latency_ms",
    "max_llm_calls_per_case_turn",
)


def _eval_lte_threshold(actual: float, spec: Mapping[str, Any]) -> bool:
    op = str(spec.get("op", ""))
    target = float(spec["value"])
    if op == "<=":
        return actual <= target
    if op == "<":
        return actual < target
    if op == "==":
        return actual == target
    raise ValueError(f"Unsupported live gate operator: {op}")


def _evaluate_live_gates(
    *,
    live_benchmark_path: Path | None,
    metrics_spec: Mapping[str, dict[str, Any]],
    w5_bench: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    default_note = (
        "Requires live LLM + CPU end-to-end run; Week 5 real stdio MCP layer benchmark "
        f"measured combined p50={w5_bench['combined']['batched_p50_ms']}ms, "
        f"p95={w5_bench['combined']['batched_p95_ms']}ms."
    )
    if live_benchmark_path is None or not live_benchmark_path.is_file():
        gates = {
            metric_name: {
                "status": "LIVE_EVAL_NOT_RUN",
                "actual": None,
                "threshold": metrics_spec[metric_name],
                "note": default_note,
            }
            for metric_name in _LIVE_ONLY_METRICS
        }
        return gates, {
            "live_eval_status": "LIVE_EVAL_NOT_RUN",
            "live_gates_passed_count": 0,
            "live_gates_failed_count": 0,
            "live_gates_not_run_count": len(_LIVE_ONLY_METRICS),
            "live_gates_total": len(_LIVE_ONLY_METRICS),
            "live_checks_passed": None,
            "live_failures": [],
            "live_benchmark_report": None,
        }

    live_doc = json.loads(live_benchmark_path.read_text(encoding="utf-8"))
    live_status = str(live_doc.get("status", "UNKNOWN"))
    live_mode = str(live_doc.get("mode", ""))
    overall = live_doc.get("overall_case_analysis") or {}
    full_only = live_doc.get("full_pipeline_only") or {}
    failed_turns = int(live_doc.get("failed_turn_count") or 0)
    sample_count = int(live_doc.get("sample_count") or 0)
    model_name = live_doc.get("model")
    recorded_at = live_doc.get("recorded_at_utc")
    blocked_reason = live_doc.get("blocked_reason")

    metric_extractors = {
        "case_analysis_cpu_p50_latency_ms": (overall.get("p50_ms"), full_only.get("p50_ms")),
        "case_analysis_cpu_p95_latency_ms": (overall.get("p95_ms"), full_only.get("p95_ms")),
        "max_llm_calls_per_case_turn": (
            overall.get("max_llm_calls_per_case_turn"),
            full_only.get("max_llm_calls_per_case_turn"),
        ),
    }

    gates: dict[str, dict[str, Any]] = {}
    live_failures: list[str] = []
    if failed_turns > 0:
        live_failures.append(f"live_failed_turns:{failed_turns}")

    passed_count = 0
    failed_count = 0
    not_run_count = 0

    for metric_name in _LIVE_ONLY_METRICS:
        spec = metrics_spec[metric_name]
        actual_val, full_val = metric_extractors[metric_name]
        if (
            live_mode != "LIVE_OPT_IN"
            or live_status == "LIVE_EVAL_BLOCKED"
            or actual_val is None
            or isinstance(actual_val, bool)
        ):
            not_run_count += 1
            reason = blocked_reason or live_status
            if f"live_blocked:{reason}" not in live_failures and live_status == "LIVE_EVAL_BLOCKED":
                live_failures.append(f"live_blocked:{reason}")
            gates[metric_name] = {
                "status": "LIVE_EVAL_BLOCKED",
                "actual": actual_val,
                "full_pipeline_actual": full_val,
                "threshold": spec,
                "model": model_name,
                "recorded_at_utc": recorded_at,
                "sample_count": sample_count,
                "failed_turn_count": failed_turns,
                "note": f"Live evaluation blocked or incomplete ({reason}). {default_note}",
            }
            continue

        numeric_actual = float(actual_val)
        passed = _eval_lte_threshold(numeric_actual, spec)
        if passed:
            passed_count += 1
            status_str = "PASS"
        else:
            failed_count += 1
            status_str = "FAIL"
            live_failures.append(f"live_gate_failed:{metric_name}")
        gates[metric_name] = {
            "status": status_str,
            "actual": actual_val,
            "full_pipeline_actual": full_val,
            "threshold": spec,
            "model": model_name,
            "recorded_at_utc": recorded_at,
            "sample_count": sample_count,
            "failed_turn_count": failed_turns,
            "note": (
                f"Measured overall={actual_val}, full_pipeline_only={full_val} "
                f"on model={model_name} (samples={sample_count}, failed_turns={failed_turns})."
            ),
        }

    if live_status == "LIVE_EVAL_BLOCKED" or not_run_count == len(_LIVE_ONLY_METRICS):
        overall_live_status = "LIVE_EVAL_BLOCKED"
        live_checks_passed: bool | None = None
    elif failed_count > 0 or failed_turns > 0 or passed_count < len(_LIVE_ONLY_METRICS):
        overall_live_status = "LIVE_FAIL"
        live_checks_passed = False
    else:
        overall_live_status = "LIVE_PASS"
        live_checks_passed = True

    return gates, {
        "live_eval_status": overall_live_status,
        "live_gates_passed_count": passed_count,
        "live_gates_failed_count": failed_count,
        "live_gates_not_run_count": not_run_count,
        "live_gates_total": len(_LIVE_ONLY_METRICS),
        "live_checks_passed": live_checks_passed,
        "live_failures": live_failures,
        "live_benchmark_report": (
            "evaluation/results/decision_support/v1_2/v1_2_live_cpu_benchmark.json"
        ),
    }


def build_v1_2_release_summary(
    root: Path,
    *,
    live_benchmark_path: Path | None = None,
    ignore_live: bool = False,
) -> tuple[dict[str, Any], int]:
    """Load Week 5-8 offline (and optional live) reports for all 21 releases.v1_2 gates."""
    registry = json.loads(
        (root / "docs/decision_support/thresholds_registry.json").read_text(encoding="utf-8")
    )
    v1_2 = registry["releases"]["v1_2"]
    metrics_spec: dict[str, dict[str, Any]] = v1_2["metrics"]

    res_dir = root / "evaluation/results/decision_support/v1_2"
    w5 = json.loads((res_dir / "week5_evidence_plan_verification.json").read_text(encoding="utf-8"))
    w5_bench = json.loads(
        (res_dir / "week5_mcp_session_reuse_benchmark.json").read_text(encoding="utf-8")
    )
    w6 = json.loads(
        (res_dir / "week6_decision_rules_verification.json").read_text(encoding="utf-8")
    )
    w7 = json.loads((res_dir / "week7_guardrail_v2_verification.json").read_text(encoding="utf-8"))
    w8 = json.loads(
        (res_dir / "week8_options_whatif_verification.json").read_text(encoding="utf-8")
    )

    resolved_live_path: Path | None
    if ignore_live:
        resolved_live_path = None
    elif live_benchmark_path is not None:
        resolved_live_path = live_benchmark_path
    else:
        candidate = res_dir / "v1_2_live_cpu_benchmark.json"
        resolved_live_path = candidate if candidate.is_file() else None

    live_gates, live_meta = _evaluate_live_gates(
        live_benchmark_path=resolved_live_path,
        metrics_spec=metrics_spec,
        w5_bench=w5_bench,
    )

    week_reports = {5: w5, 6: w6, 7: w7, 8: w8}
    combined_gates: dict[str, dict[str, Any]] = {}
    offline_failures: list[str] = []

    for week_num, doc in week_reports.items():
        if not bool(doc.get("offline_checks_passed")):
            offline_failures.append(f"week{week_num}_offline_failed")

    for metric_name, spec in metrics_spec.items():
        if metric_name in _LIVE_ONLY_METRICS:
            combined_gates[metric_name] = live_gates[metric_name]
            continue

        matched_entry: dict[str, Any] | None = None
        source_week: int | None = None
        for week_num in (5, 6, 7, 8):
            gate = week_reports[week_num].get("threshold_gate_status", {}).get(metric_name)
            if isinstance(gate, dict) and gate.get("status") in {"PASS", "FAIL"}:
                matched_entry = gate
                source_week = week_num
                break

        if matched_entry is None:
            offline_failures.append(f"missing_gate_result:{metric_name}")
            combined_gates[metric_name] = {
                "status": "MISSING",
                "actual": None,
                "threshold": spec,
            }
        else:
            if matched_entry["status"] != "PASS":
                offline_failures.append(f"gate_failed:{metric_name}")
            combined_gates[metric_name] = {
                "status": matched_entry["status"],
                "actual": matched_entry.get("actual"),
                "threshold": spec,
                "verified_in_week": source_week,
            }

    offline_total = sum(1 for k in metrics_spec if k not in _LIVE_ONLY_METRICS)
    offline_passed_count = sum(
        1
        for k, entry in combined_gates.items()
        if k not in _LIVE_ONLY_METRICS and entry["status"] == "PASS"
    )

    v1_2_meta_path = root / "data/evaluation/decision_support/v1_2/metadata.json"
    v1_2_meta: dict[str, Any] = (
        json.loads(v1_2_meta_path.read_text(encoding="utf-8")) if v1_2_meta_path.is_file() else {}
    )
    dataset_frozen = (
        v1_2["signoff"].get("dataset_sha256") is not None
        and bool(v1_2_meta.get("frozen_final"))
        and bool(v1_2_meta.get("human_validated"))
    )

    live_status_tag = live_meta["live_eval_status"]
    if offline_failures:
        release_readiness = "OFFLINE_GATES_FAILED"
    elif live_status_tag == "LIVE_PASS" and dataset_frozen:
        release_readiness = "RELEASE_READY_FROZEN"
    elif live_status_tag == "LIVE_PASS":
        release_readiness = "OFFLINE_AND_LIVE_GATES_PASS_HUMAN_REVIEW_PENDING"
    elif live_status_tag == "LIVE_FAIL":
        release_readiness = "OFFLINE_GATES_PASS_LIVE_GATES_FAILED_HUMAN_REVIEW_PENDING"
    elif live_status_tag == "LIVE_EVAL_BLOCKED":
        release_readiness = "OFFLINE_GATES_PASS_LIVE_BLOCKED_AND_HUMAN_REVIEW_PENDING"
    else:
        release_readiness = "OFFLINE_GATES_PASS_LIVE_AND_HUMAN_REVIEW_PENDING"

    source_reports: dict[str, str] = {
        "week5": ("evaluation/results/decision_support/v1_2/week5_evidence_plan_verification.json"),
        "week5_benchmark": (
            "evaluation/results/decision_support/v1_2/week5_mcp_session_reuse_benchmark.json"
        ),
        "week6": (
            "evaluation/results/decision_support/v1_2/week6_decision_rules_verification.json"
        ),
        "week7": ("evaluation/results/decision_support/v1_2/week7_guardrail_v2_verification.json"),
        "week8": (
            "evaluation/results/decision_support/v1_2/week8_options_whatif_verification.json"
        ),
    }
    if live_meta["live_benchmark_report"] is not None:
        source_reports["week8_live_benchmark"] = live_meta["live_benchmark_report"]

    summary = {
        "release": "v1_2",
        "release_readiness": release_readiness,
        "thresholds_locked": bool(v1_2["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_2["signoff"]["lock_commit_sha"],
        "frozen_final": dataset_frozen,
        "dataset_sha256_frozen": v1_2["signoff"]["dataset_sha256"],
        "offline_gates_passed_count": offline_passed_count,
        "offline_gates_total": offline_total,
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "live_eval_status": live_meta["live_eval_status"],
        "live_gates_passed_count": live_meta["live_gates_passed_count"],
        "live_gates_failed_count": live_meta["live_gates_failed_count"],
        "live_gates_not_run_count": live_meta["live_gates_not_run_count"],
        "live_gates_total": live_meta["live_gates_total"],
        "live_checks_passed": live_meta["live_checks_passed"],
        "live_failures": live_meta["live_failures"],
        "source_reports": source_reports,
        "threshold_gate_status": combined_gates,
    }
    return summary, (0 if not offline_failures else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize all Release v1.2 verification gates.")
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional path to write JSON release summary.",
    )
    parser.add_argument(
        "--live-benchmark-file",
        type=Path,
        default=None,
        help="Optional live CPU LLM benchmark JSON path.",
    )
    parser.add_argument(
        "--ignore-live",
        action="store_true",
        help="Ignore live benchmark report and keep live gates as LIVE_EVAL_NOT_RUN.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    summary, code = build_v1_2_release_summary(
        root,
        live_benchmark_path=args.live_benchmark_file,
        ignore_live=args.ignore_live,
    )
    rendered = json.dumps(summary, indent=2, ensure_ascii=False)
    if args.write_output is not None:
        args.write_output.parent.mkdir(parents=True, exist_ok=True)
        args.write_output.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
