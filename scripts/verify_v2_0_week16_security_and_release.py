"""Offline verifier for Release v2.0 Week 16 Adversarial Security Suite (36 cases, 2 gates)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.security_and_release_v2 import (
    DEFAULT_THRESHOLDS_REGISTRY_PATH,
    DEFAULT_WEEK16_DATASET_PATH,
    evaluate_week16_security_cases,
    load_week16_security_cases,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_WEEK16_DATASET_PATH,
        help="Path to the 36-case Week 16 adversarial security dataset JSONL.",
    )
    parser.add_argument(
        "--thresholds",
        type=Path,
        default=DEFAULT_THRESHOLDS_REGISTRY_PATH,
        help="Path to docs/decision_support/thresholds_registry.json.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path to write the JSON verification summary.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    dataset_path = args.dataset if args.dataset.is_absolute() else root / args.dataset
    thresholds_path = args.thresholds if args.thresholds.is_absolute() else root / args.thresholds

    cases = load_week16_security_cases(dataset_path)
    report, exit_code = evaluate_week16_security_cases(
        cases,
        root=root,
        thresholds_path=thresholds_path,
        dataset_path=args.dataset,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        out_path = args.output if args.output.is_absolute() else root / args.output
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
