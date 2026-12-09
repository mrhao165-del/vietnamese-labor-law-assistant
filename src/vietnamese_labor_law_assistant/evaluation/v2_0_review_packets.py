"""Generate blank independent human review worksheets across all v2.0 Weeks 13-16 datasets."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .review_policy import (
    HUMAN_DECISIONS,
    independent_human_review_errors,
    reviewer_is_independent_human,
    reviewer_role_is_independent,
)

V2_0_PACKET_HEADER: tuple[str, ...] = (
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

V2_0_DATASET_FILES: tuple[tuple[int, str], ...] = (
    (13, "week13_corpus_identity_cases.jsonl"),
    (14, "temporal/week14_temporal_cases.jsonl"),
    (15, "hardening/week15_hardening_cases.jsonl"),
    (16, "security/week16_adversarial_security_cases.jsonl"),
)


def _summarize_expected(row: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "expected_behavior",
        "expected_document_id",
        "expected_version_id",
        "expected_error_code",
        "expected_status_code",
        "probe_kind",
    ):
        val = row.get(key)
        if val not in (None, "", [], {}):
            if isinstance(val, (dict, list)):
                parts.append(f"{key}={json.dumps(val, ensure_ascii=False)}")
            else:
                parts.append(f"{key}={val}")
    return "; ".join(parts) if parts else "PASS"


def _summarize_description(row: dict[str, Any]) -> str:
    for key in ("description_vi", "description", "query_text"):
        val = str(row.get(key) or "").strip()
        if val:
            return val
    return str(row.get("probe_kind") or "")


def build_v2_0_independent_review_rows(dataset_dir: Path) -> list[dict[str, str]]:
    """Build deterministic blank human-review rows for every Weeks 13-16 draft v2.0 case."""
    rows: list[dict[str, str]] = []
    seq = 1
    for week, filename in V2_0_DATASET_FILES:
        file_path = dataset_dir / filename
        if not file_path.is_file():
            continue
        for raw in file_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            item = json.loads(raw)
            rows.append(
                {
                    "review_id": f"V20-HR-{seq:03d}",
                    "week": str(week),
                    "dataset_file": filename,
                    "case_id": str(item.get("case_id", "")),
                    "category": str(item.get("category", "")),
                    "expected_summary": _summarize_expected(item),
                    "description_vi": _summarize_description(item),
                    "human_decision": "",
                    "reviewer_name": "",
                    "reviewer_role": "",
                    "reviewed_at": "",
                    "evidence_note": "",
                }
            )
            seq += 1
    return rows


def render_v2_0_review_packet_csv(rows: list[dict[str, str]]) -> str:
    """Render blank independent human review rows with LF line endings."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(V2_0_PACKET_HEADER), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def summarize_v2_0_review_packet(packet_path: Path) -> dict[str, Any]:
    """Summarize completion and independence of a populated v2.0 review packet CSV."""
    with packet_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    total_rows = len(rows)
    if total_rows == 0:
        raise ValueError("v2_0 review packet contains no rows")

    review_cols = (
        "human_decision",
        "reviewer_name",
        "reviewer_role",
        "reviewed_at",
        "evidence_note",
    )
    blank_rows = 0
    filled_rows = 0
    independent_valid_rows = 0
    project_author_rows = 0
    decision_counts: dict[str, int] = {}

    for index, raw_row in enumerate(rows, start=1):
        row = {key: (value or "") for key, value in raw_row.items() if key is not None}
        review_id = row.get("review_id", "").strip() or f"row-{index}"
        if all(not row.get(col, "").strip() for col in review_cols):
            blank_rows += 1
            continue

        filled_rows += 1
        for col in review_cols:
            if not row.get(col, "").strip():
                raise ValueError(f"{review_id}: {col} is required")
        decision = row["human_decision"].strip().upper()
        if decision not in HUMAN_DECISIONS:
            raise ValueError(
                f"{review_id}: human_decision must be one of {sorted(HUMAN_DECISIONS)}"
            )
        decision_counts[decision] = decision_counts.get(decision, 0) + 1
        if not reviewer_is_independent_human(row["reviewer_name"]):
            raise ValueError(f"{review_id}: reviewer_name identifies AI/machine review")
        datetime.fromisoformat(row["reviewed_at"].strip().replace("Z", "+00:00"))
        if not independent_human_review_errors(row):
            independent_valid_rows += 1
        elif not reviewer_role_is_independent(row.get("reviewer_role")):
            project_author_rows += 1
        else:
            raise ValueError(
                f"{review_id}: invalid independent review metadata: "
                f"{independent_human_review_errors(row)}"
            )

    if filled_rows == 0:
        status = "BLANK_PENDING_REVIEW"
    elif independent_valid_rows == total_rows:
        status = "INDEPENDENT_REVIEW_RECORDED"
    elif filled_rows == total_rows and project_author_rows > 0:
        status = "PROJECT_AUTHOR_PRE_REVIEWED_PENDING_INDEPENDENT_REVIEW"
    else:
        status = "PARTIALLY_REVIEWED"

    return {
        "status": status,
        "total_rows": total_rows,
        "blank_rows": blank_rows,
        "filled_rows": filled_rows,
        "independent_valid_rows": independent_valid_rows,
        "project_author_rows": project_author_rows,
        "decision_counts": dict(sorted(decision_counts.items())),
    }
