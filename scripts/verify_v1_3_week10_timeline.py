"""Offline Week-10 verifier for Legal Timeline extraction, date precision gate, and conflicts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.evaluation.case_timeline import (
    evaluate_timeline_cases,
    load_timeline_eval_cases,
)

_WEEK10_GATES: frozenset[str] = frozenset(
    {
        "timeline_event_extraction_f1",
        "timeline_date_precision_accuracy",
        "ambiguous_date_in_calculator_count",
        "silently_overwritten_temporal_conflicts",
    }
)


def _compare(actual: float | int, op: str, expected: float | int) -> bool:
    if op == "==":
        return actual == expected
    if op == ">=":
        return actual >= expected
    if op == "<=":
        return actual <= expected
    raise ValueError(f"unsupported threshold operator: {op!r}")


def verify_v1_3_week10_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-10 evaluation and check the four LOCKED Week-10 thresholds."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_3_release = registry_doc["releases"]["v1_3"]
    threshold_metrics = v1_3_release["metrics"]

    cases_path = root / "data/evaluation/decision_support/v1_3/week10_timeline_cases.jsonl"
    cases = load_timeline_eval_cases(cases_path)
    eval_report = evaluate_timeline_cases(cases)
    metrics_dump = eval_report.metrics.model_dump(mode="json")

    gate_results: dict[str, Any] = {}
    failures = list(eval_report.failures)
    for name in sorted(_WEEK10_GATES):
        spec = threshold_metrics[name]
        actual = metrics_dump.get(name)
        if actual is None:
            passed = False
            failures.append(f"week10 gate {name} returned null (zero denominator)")
        else:
            passed = _compare(actual, spec["op"], spec["value"])
            if not passed:
                failures.append(f"week10 gate {name} failed: {actual} {spec['op']} {spec['value']}")
        gate_results[name] = {
            "status": "PASS" if passed else "FAIL",
            "threshold": spec,
            "actual": actual,
        }

    report = {
        "release": "v1_3",
        "week": 10,
        "dataset_path": str(cases_path.relative_to(root).as_posix()),
        "frozen_final": any(case.frozen_final for case in cases),
        "thresholds_locked": bool(v1_3_release["signoff"].get("locked", False)),
        "threshold_lock_commit_sha": v1_3_release["signoff"].get("lock_commit_sha"),
        "dataset_sha256_frozen": v1_3_release["signoff"].get("dataset_sha256"),
        "offline_checks_passed": len(failures) == 0,
        "week10_gates_passed_count": sum(
            1 for name in _WEEK10_GATES if gate_results[name]["status"] == "PASS"
        ),
        "week10_gates_total": len(_WEEK10_GATES),
        "metrics": metrics_dump,
        "gate_results": gate_results,
        "outcomes": [item.model_dump(mode="json") for item in eval_report.outcomes],
        "failures": failures,
    }
    return report, (0 if not failures else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("evaluation/results/decision_support/v1_3/week10_timeline_verification.json"),
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, exit_code = verify_v1_3_week10_offline(root)
    output_path = args.output if args.output.is_absolute() else root / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        json.dumps(
            {
                "offline_checks_passed": report["offline_checks_passed"],
                "week10_gates_passed_count": report["week10_gates_passed_count"],
                "week10_gates_total": report["week10_gates_total"],
                "passed_cases": report["metrics"]["passed_cases"],
                "total_cases": report["metrics"]["total_cases"],
                "metrics": report["metrics"],
                "failures": report["failures"],
            },
            ensure_ascii=False,
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
