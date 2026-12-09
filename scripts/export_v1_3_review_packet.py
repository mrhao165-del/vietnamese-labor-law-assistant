"""Export blank independent human review CSV packet across all 102 draft v1.3 cases."""

from __future__ import annotations

import argparse
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.v1_3_review_packets import (
    build_v1_3_independent_review_rows,
    render_v1_3_review_packet_csv,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-output",
        "--output",
        dest="output",
        type=Path,
        default=Path("evaluation/review/v1_3_independent_review_packet.csv"),
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    rows = build_v1_3_independent_review_rows(root / "data/evaluation/decision_support/v1_3")
    output_path = args.output if args.output.is_absolute() else root / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_v1_3_review_packet_csv(rows), encoding="utf-8", newline="\n")
    print(f"wrote {len(rows)} rows to {output_path.relative_to(root).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
