"""Generate blank independent human review worksheets across all v1.3 Weeks 9-12 datasets."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

V1_3_PACKET_HEADER: tuple[str, ...] = (
    "review_id",
    "week",
    "dataset_file",
    "case_id",
    "category",
    "expected_summary",
    "description_vi",
    "human_decision",
    "reviewer_name",
    "reviewer_role",
    "reviewed_at",
    "evidence_note",
)

V1_3_DATASET_FILES: tuple[tuple[int, str], ...] = (
    (9, "week9_case_memory_cases.jsonl"),
    (10, "week10_timeline_cases.jsonl"),
    (11, "week11_document_analysis_cases.jsonl"),
    (12, "week12_contract_calculator_cases.jsonl"),
)


def _summarize_expected(row: dict[str, Any]) -> str:
    for key in (
        "expected_topic_statuses",
        "expected_calc_fields",
        "expected_events",
        "expected_rejection_code",
        "expected_quality",
        "expected_conflation_codes",
        "scenario_id",
        "probe_kind",
    ):
        val = row.get(key)
        if val not in (None, "", [], {}):
            if isinstance(val, (dict, list)):
                return f"{key}={json.dumps(val, ensure_ascii=False)}"
            return f"{key}={val}"
    return "PASS"


def build_v1_3_independent_review_rows(dataset_dir: Path) -> list[dict[str, str]]:
    """Build deterministic blank human-review rows for every Weeks 9-12 draft v1.3 case."""
    rows: list[dict[str, str]] = []
    seq = 1
    for week, filename in V1_3_DATASET_FILES:
        file_path = dataset_dir / filename
        if not file_path.is_file():
            continue
        for raw in file_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            item = json.loads(raw)
            rows.append(
                {
                    "review_id": f"V13-HR-{seq:03d}",
                    "week": str(week),
                    "dataset_file": filename,
                    "case_id": str(item.get("case_id", "")),
                    "category": str(item.get("category", "")),
                    "expected_summary": _summarize_expected(item),
                    "description_vi": str(item.get("description_vi", "")),
                    "human_decision": "",
                    "reviewer_name": "",
                    "reviewer_role": "",
                    "reviewed_at": "",
                    "evidence_note": "",
                }
            )
            seq += 1
    return rows


def render_v1_3_review_packet_csv(rows: list[dict[str, str]]) -> str:
    """Render blank independent human review rows with LF line endings."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(V1_3_PACKET_HEADER), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()
