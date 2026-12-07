"""Run Week 13 Legal Corpus Identity v2 verification and check LOCKED v2_0 thresholds."""

from __future__ import annotations

import argparse
import json
import operator
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.evaluation.corpus_identity_v2 import (
    evaluate_week13_cases,
    load_week13_cases,
)

_OPS = {
    "==": operator.eq,
    ">=": operator.ge,
    "<=": operator.le,
}
_WEEK13_METRICS = (
    "v1_0_snapshot_682_chunks_unchanged",
    "version_chunk_id_collision_count",
    "unreviewed_source_in_canonical_count",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("data/evaluation/decision_support/v2_0/week13_corpus_identity_cases.jsonl"),
    )
    parser.add_argument(
        "--thresholds",
        type=Path,
        default=Path("docs/decision_support/thresholds_registry.json"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    dataset_path = args.dataset if args.dataset.is_absolute() else root / args.dataset
    thresholds_path = args.thresholds if args.thresholds.is_absolute() else root / args.thresholds

    cases = load_week13_cases(dataset_path)
    report = evaluate_week13_cases(cases, repo_root=root)

    registry = json.loads(thresholds_path.read_text(encoding="utf-8"))
    v2_0 = registry["releases"]["v2_0"]
    metric_dict = report.metrics.model_dump(mode="json")

    gate_results: dict[str, dict[str, Any]] = {}
    gates_passed = 0
    for name in _WEEK13_METRICS:
        spec = v2_0["metrics"][name]
        actual = metric_dict.get(name)
        passed = actual is not None and _OPS[spec["op"]](actual, spec["value"])
        if passed:
            gates_passed += 1
        gate_results[name] = {
            "status": "PASS" if passed else "FAIL",
            "threshold": spec,
            "actual": actual,
        }

    all_passed = (
        gates_passed == len(_WEEK13_METRICS)
        and len(report.failures) == 0
        and report.metrics.passed_cases == report.metrics.total_cases
    )
    payload = {
        "release": "v2_0",
        "week": 13,
        "dataset_path": dataset_path.relative_to(root).as_posix(),
        "frozen_final": any(c.frozen_final for c in cases),
        "thresholds_locked": bool(v2_0["signoff"]["locked"]),
        "threshold_lock_commit_sha": v2_0["signoff"]["lock_commit_sha"],
        "dataset_sha256_frozen": v2_0["signoff"]["dataset_sha256"],
        "offline_checks_passed": all_passed,
        "week13_gates_passed_count": gates_passed,
        "week13_gates_total": len(_WEEK13_METRICS),
        "metrics": metric_dict,
        "gate_results": gate_results,
        "outcomes": [item.model_dump(mode="json") for item in report.outcomes],
        "failures": list(report.failures),
    }

    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output is not None:
        out_path = args.output if args.output.is_absolute() else root / args.output
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
