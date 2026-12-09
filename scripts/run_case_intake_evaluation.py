"""Run the opt-in live Week-2 Case Intake evaluation with optional JSON output."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from vietnamese_labor_law_assistant.common.settings import get_settings
from vietnamese_labor_law_assistant.evaluation.case_intake import (
    load_case_intake_evaluation_cases,
    run_live_case_intake_evaluation,
)

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="opt in to provider calls")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("data/evaluation/decision_support/v1_1/case_intake_dev.jsonl"),
    )
    parser.add_argument(
        "--inter-case-delay-seconds",
        type=float,
        default=0.0,
        help="Optional sleep in seconds between live cases to respect RPM limits.",
    )
    parser.add_argument(
        "--write-output",
        "--output",
        dest="output",
        type=Path,
        default=None,
        help="Optional path to save the measured live evaluation JSON report.",
    )
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required; pytest and default development stay offline")

    settings = get_settings()
    cases = load_case_intake_evaluation_cases(args.dataset)
    run = asyncio.run(
        run_live_case_intake_evaluation(
            cases,
            settings,
            inter_case_delay_seconds=args.inter_case_delay_seconds,
        )
    )
    prediction_errors = [row.model_dump(mode="json") for row in run.predictions if row.error_type]
    payload = {
        "mode": "LIVE_OPT_IN",
        "recorded_at_utc": datetime.now(UTC).isoformat(),
        "dataset_path": args.dataset.as_posix(),
        "dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        "case_count": len(cases),
        "error_count": len(prediction_errors),
        "model": settings.llm_model,
        "metrics": run.metrics.model_dump(mode="json"),
        "prediction_errors": prediction_errors,
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
