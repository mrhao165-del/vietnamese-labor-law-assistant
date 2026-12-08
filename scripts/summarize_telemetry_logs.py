"""CLI summarizing sanitized assistant telemetry JSONL logs (Week 15 v2.0)."""

from __future__ import annotations

import argparse
from pathlib import Path

from vietnamese_labor_law_assistant.common.telemetry import summarize_telemetry_jsonl


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Input JSONL log file path.")
    parser.add_argument("--output", type=Path, help="Optional output summary JSON path.")
    args = parser.parse_args()

    lines = args.input.read_text(encoding="utf-8").splitlines()
    report = summarize_telemetry_jsonl(lines)
    rendered = report.model_dump_json(indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(rendered.encode("utf-8"))
    else:
        print(rendered, end="")
    return 0 if report.pii_leak_detected == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
