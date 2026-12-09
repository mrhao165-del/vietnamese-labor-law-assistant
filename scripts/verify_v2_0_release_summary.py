"""Aggregate Release v2.0 threshold verification (13 LOCKED gates) and generate manifest."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.security_and_release_v2 import (
    build_v2_0_checksums,
    build_v2_0_latency_cost_report,
    build_v2_0_release_manifest,
    build_v2_0_release_summary,
)


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.write_text(rendered, encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        "--write-output",
        dest="output",
        type=Path,
        default=Path("evaluation/results/decision_support/v2_0/v2_0_release_summary.json"),
    )
    parser.add_argument(
        "--write-manifest",
        action="store_true",
        help=(
            "Also write latency report, checksums inventory, and docs/releases/v2_0_manifest.json."
        ),
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]

    summary, code = build_v2_0_release_summary(root)
    output_path = args.output if args.output.is_absolute() else root / args.output
    _write_json(output_path, summary)

    if args.write_manifest:
        results_dir = root / "evaluation/results/decision_support/v2_0"
        latency_report = build_v2_0_latency_cost_report(root)
        _write_json(results_dir / "v2_0_latency_cost_report.json", latency_report)

        checksums = build_v2_0_checksums(root)
        _write_json(results_dir / "v2_0_checksums.json", checksums)

        manifest = build_v2_0_release_manifest(
            root,
            summary=summary,
            checksums=checksums,
            latency_report=latency_report,
        )
        _write_json(root / "docs/releases/v2_0_manifest.json", manifest)

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
