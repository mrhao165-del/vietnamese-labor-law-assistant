"""Offline Week-9 verifier for SQLAlchemy 2.0 Core + Alembic and Structured Case Memory."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.evaluation.case_memory import (
    evaluate_case_memory_cases,
    load_case_memory_eval_cases,
)

_WEEK9_GATES: frozenset[str] = frozenset(
    {
        "existing_sqlite_v1_upgrade_pass",
        "fresh_db_migration_pass",
        "restart_resume_pass",
        "fact_revision_append_only_integrity",
        "delete_cascade_orphan_count",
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


def verify_v1_3_week9_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-9 verification and evaluate the five LOCKED Week-9 gates."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_3_release = registry_doc["releases"]["v1_3"]
    threshold_metrics = v1_3_release["metrics"]

    cases_path = root / "data/evaluation/decision_support/v1_3/week9_case_memory_cases.jsonl"
    cases = load_case_memory_eval_cases(cases_path)
    eval_report = evaluate_case_memory_cases(cases)
    metrics_dump = eval_report.metrics.model_dump(mode="json")

    gate_results: dict[str, Any] = {}
    failures = list(eval_report.failures)
    for name, spec in threshold_metrics.items():
        if name not in _WEEK9_GATES:
            gate_results[name] = {
                "status": "PENDING_FUTURE_WEEK",
                "threshold": spec,
                "actual": None,
            }
            continue
        actual = metrics_dump.get(name)
        if actual is None:
            passed = False
            failures.append(f"week9 gate {name} returned null (zero denominator)")
        else:
            passed = _compare(actual, spec["op"], spec["value"])
            if not passed:
                failures.append(f"week9 gate {name} failed: {actual} {spec['op']} {spec['value']}")
        gate_results[name] = {
            "status": "PASS" if passed else "FAIL",
            "threshold": spec,
            "actual": actual,
        }

    report = {
        "release": "v1_3",
        "week": 9,
        "dataset_path": str(cases_path.relative_to(root).as_posix()),
        "frozen_final": any(case.frozen_final for case in cases),
        "thresholds_locked": bool(v1_3_release["signoff"].get("locked", False)),
        "threshold_lock_commit_sha": v1_3_release["signoff"].get("lock_commit_sha"),
        "dataset_sha256_frozen": v1_3_release["signoff"].get("dataset_sha256"),
        "offline_checks_passed": len(failures) == 0,
        "week9_gates_passed_count": sum(
            1 for name in _WEEK9_GATES if gate_results[name]["status"] == "PASS"
        ),
        "week9_gates_total": len(_WEEK9_GATES),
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
        default=Path(
            "evaluation/results/decision_support/v1_3/week9_case_memory_verification.json"
        ),
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, exit_code = verify_v1_3_week9_offline(root)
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
                "week9_gates_passed_count": report["week9_gates_passed_count"],
                "week9_gates_total": report["week9_gates_total"],
                "passed_cases": report["metrics"]["passed_cases"],
                "total_cases": report["metrics"]["total_cases"],
                "failures": report["failures"],
            },
            ensure_ascii=False,
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
