"""Standardized offline CPU load test CLI for Release v2.0 Week 15 Hardening."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.hardening_v2 import run_cpu_load_test


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--requests-per-workload",
        type=int,
        default=8,
        help="Number of HTTP requests issued per workload (default: 8).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Concurrent in-flight workers per workload (default: 4).",
    )
    parser.add_argument(
        "--max-latency-budget-ms",
        type=float,
        default=2000.0,
        help="Maximum allowed p95 latency budget per workload in milliseconds.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path to write the JSON load test report.",
    )
    args = parser.parse_args()
    report = run_cpu_load_test(
        requests_per_workload=max(1, args.requests_per_workload),
        concurrency=max(1, args.concurrency),
        max_latency_budget_ms=max(10.0, args.max_latency_budget_ms),
    )
    rendered = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        root = Path(__file__).resolve().parents[1]
        out_path = args.output if args.output.is_absolute() else root / args.output
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
