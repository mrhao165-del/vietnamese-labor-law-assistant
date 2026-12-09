"""Offline Week-5 verifier for EvidencePlan, CaseAnalysisPolicy, and locked v1_2 gates."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    validate_registry_provenance,
)
from vietnamese_labor_law_assistant.evaluation.case_evidence_plan import (
    evaluate_evidence_plans,
    load_evidence_plan_eval_cases,
)

_WEEK5_OFFLINE_GATES: frozenset[str] = frozenset(
    {
        "unauthorized_tool_request_count",
        "direct_qa_budget_unchanged",
        "evidence_plan_validity_rate",
        "evidence_recall_at_budget",
        "max_tool_calls_per_case_turn",
    }
)
_WEEK6_TO_8_METRICS: frozenset[str] = frozenset(
    {
        "active_rules_with_provenance_rate",
        "llm_calls_in_rule_application",
        "rule_matrix_unit_pass_rate",
        "unsupported_application_claim_released",
        "provenance_integrity_rate",
        "guardrail_v2_claim_status_accuracy",
        "guardrail_v2_false_supported_rate",
        "application_support_rate",
        "unsupported_application_rate",
        "option_support_rate",
        "recommendation_support_rate",
        "overclaim_rate",
        "what_if_hidden_assumption_count",
    }
)


def _compare_threshold(actual: float | int, op: str, expected: float | int) -> bool:
    if op == "==":
        return actual == expected
    if op == ">=":
        return actual >= expected
    if op == "<=":
        return actual <= expected
    raise ValueError(f"unsupported threshold operator {op!r}")


def verify_v1_2_week5_offline(
    root: Path,
    *,
    benchmark_file: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-5 EvidencePlan and policy gate verification."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    thresholds_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_2_release = thresholds_doc["releases"]["v1_2"]
    threshold_metrics = v1_2_release["metrics"]

    provenance = validate_registry_provenance()
    cases_path = root / "data/evaluation/decision_support/v1_2/week5_evidence_plan_cases.jsonl"
    cases = load_evidence_plan_eval_cases(cases_path)

    offline_failures: list[str] = []
    benchmark_data: dict[str, Any] | None = None
    sample_latencies: list[float] = []
    if benchmark_file is not None:
        if not benchmark_file.exists():
            offline_failures.append("benchmark_file_not_found")
        else:
            benchmark_data = json.loads(benchmark_file.read_text(encoding="utf-8"))
            combined = benchmark_data.get("combined") if isinstance(benchmark_data, dict) else None
            if isinstance(combined, dict):
                raw_samples = combined.get("batched_samples_ms", [])
                if isinstance(raw_samples, list):
                    sample_latencies = [
                        float(x)
                        for x in raw_samples
                        if not isinstance(x, bool)
                        and isinstance(x, (int, float))
                        and math.isfinite(float(x))
                        and float(x) >= 0.0
                    ]

    eval_run = evaluate_evidence_plans(cases, latencies_ms=sample_latencies)
    max_observed_tool_calls = max(eval_run.metrics.tool_count_distribution, default=0)

    offline_actuals: dict[str, float | int | None] = {
        "unauthorized_tool_request_count": eval_run.metrics.unauthorized_tool_request_count,
        "direct_qa_budget_unchanged": eval_run.metrics.direct_qa_budget_unchanged,
        "evidence_plan_validity_rate": eval_run.metrics.evidence_plan_validity_rate,
        "evidence_recall_at_budget": eval_run.metrics.evidence_recall_at_budget,
        "max_tool_calls_per_case_turn": max_observed_tool_calls,
    }

    if not bool(v1_2_release["signoff"]["locked"]):
        offline_failures.append("v1_2_thresholds_not_locked")
    if not provenance.valid:
        offline_failures.append("canonical_registry_provenance")
    if eval_run.mismatched_case_ids:
        offline_failures.append("evidence_plan_case_mismatches")
    if benchmark_data is not None and not benchmark_data.get("all_calls_ok", False):
        offline_failures.append("mcp_session_reuse_benchmark_failed")

    gate_results: dict[str, dict[str, Any]] = {}
    for name, spec in threshold_metrics.items():
        if name in _WEEK5_OFFLINE_GATES:
            actual = offline_actuals.get(name)
            passed = actual is not None and _compare_threshold(actual, spec["op"], spec["value"])
            gate_results[name] = {
                "status": "PASS" if passed else "FAIL",
                "actual": actual,
                "threshold": spec,
            }
            if not passed:
                offline_failures.append(name)
        elif name in _WEEK6_TO_8_METRICS:
            gate_results[name] = {
                "status": "NOT_IMPLEMENTED_YET_W6_W8",
                "actual": None,
                "threshold": spec,
            }
        else:
            gate_results[name] = {
                "status": "LIVE_EVAL_NOT_RUN",
                "actual": None,
                "note": "End-to-end live LLM + CPU latency is measured in Week 8.",
                "threshold": spec,
            }

    payload: dict[str, Any] = {
        "release": "v1_2",
        "week": 5,
        "week5_readiness": (
            "OFFLINE_GATES_PASS_W6_W8_PENDING" if not offline_failures else "OFFLINE_GATES_FAILED"
        ),
        "thresholds_locked": bool(v1_2_release["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_2_release["signoff"]["lock_commit_sha"],
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "provenance": provenance.model_dump(mode="json"),
        "dataset_summary": {
            "dataset_path": "data/evaluation/decision_support/v1_2/week5_evidence_plan_cases.jsonl",
            "case_count": len(cases),
            "frozen_final": bool(cases) and all(c.frozen_final for c in cases),
            "mismatched_case_ids": list(eval_run.mismatched_case_ids),
        },
        "evidence_plan_metrics": eval_run.metrics.model_dump(mode="json"),
        "mcp_session_reuse_benchmark": benchmark_data,
        "threshold_gate_status": gate_results,
    }
    return payload, (1 if offline_failures else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--benchmark-file",
        type=Path,
        default=None,
        help="Optional JSON output generated by benchmark_mcp_session_reuse.py.",
    )
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional JSON path to record the offline Week-5 verification report.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    benchmark_path = (
        None
        if args.benchmark_file is None
        else (
            args.benchmark_file if args.benchmark_file.is_absolute() else root / args.benchmark_file
        )
    )
    report, exit_code = verify_v1_2_week5_offline(root, benchmark_file=benchmark_path)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_output is not None:
        target = args.write_output if args.write_output.is_absolute() else root / args.write_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
