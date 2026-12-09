from __future__ import annotations

import csv
import io
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.v2_0_review_packets import (
    V2_0_PACKET_HEADER,
    build_v2_0_independent_review_rows,
    render_v2_0_review_packet_csv,
    summarize_v2_0_review_packet,
)


def test_build_and_render_v2_0_review_packet_126_blank_rows() -> None:
    root = Path(__file__).resolve().parents[3]
    rows = build_v2_0_independent_review_rows(root / "data/evaluation/decision_support/v2_0")
    assert len(rows) == 126
    assert rows[0]["review_id"] == "V20-HR-001"
    assert rows[-1]["review_id"] == "V20-HR-126"

    week_counts: dict[str, int] = {}
    for row in rows:
        week_counts[row["week"]] = week_counts.get(row["week"], 0) + 1
        assert row["human_decision"] == ""
        assert row["reviewer_name"] == ""
        assert row["reviewer_role"] == ""
        assert row["reviewed_at"] == ""
        assert row["evidence_note"] == ""
        assert row["expected_summary"]
        assert row["description_vi"]

    assert week_counts == {"13": 20, "14": 40, "15": 30, "16": 36}

    rendered = render_v2_0_review_packet_csv(rows)
    assert "\r\n" not in rendered
    reader = csv.DictReader(io.StringIO(rendered))
    assert tuple(reader.fieldnames or ()) == V2_0_PACKET_HEADER
    parsed_rows = list(reader)
    assert len(parsed_rows) == 126


def test_summarize_v2_0_review_packet_detects_independent_review(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    rows = build_v2_0_independent_review_rows(root / "data/evaluation/decision_support/v2_0")
    blank_path = tmp_path / "blank.csv"
    blank_path.write_text(render_v2_0_review_packet_csv(rows), encoding="utf-8", newline="\n")
    assert summarize_v2_0_review_packet(blank_path)["status"] == "BLANK_PENDING_REVIEW"

    for row in rows:
        row["human_decision"] = "PASS"
        row["reviewer_name"] = "Trần Phú Hào"
        row["reviewer_role"] = "External independent human reviewer (Law student)"
        row["reviewed_at"] = "2026-12-08T11:30:00+07:00"
        row["evidence_note"] = "Independent review verified."
    reviewed_path = tmp_path / "reviewed.csv"
    reviewed_path.write_text(render_v2_0_review_packet_csv(rows), encoding="utf-8", newline="\n")
    summary = summarize_v2_0_review_packet(reviewed_path)
    assert summary["status"] == "INDEPENDENT_REVIEW_RECORDED"
    assert summary["independent_valid_rows"] == 126
    assert summary["decision_counts"] == {"PASS": 126}
