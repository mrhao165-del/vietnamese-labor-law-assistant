"""Generate or verify Release v1.2 blank independent review and AI pre-review packets."""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.v1_2_review_packets import (
    DEFAULT_V1_2_DATASET_DIR,
    generate_v1_2_review_packets,
)

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_V1_2_DATASET_DIR,
        help="Directory containing Week 5-8 v1_2 draft JSONLs and review packets.",
    )
    parser.add_argument(
        "--live-benchmark-file",
        type=Path,
        default=None,
        help="Optional v1_2 live CPU benchmark JSON to record in metadata.json.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing packets match deterministic generation without writing.",
    )
    args = parser.parse_args()
    metadata = generate_v1_2_review_packets(
        args.output_dir,
        live_benchmark_path=args.live_benchmark_file,
        check_only=args.check,
    )
    print(json.dumps(metadata, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
