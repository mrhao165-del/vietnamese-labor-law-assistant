from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.v1_3_review_packets import (
    V1_3_PACKET_HEADER,
    build_v1_3_independent_review_rows,
    render_v1_3_review_packet_csv,
)


def test_v1_3_independent_review_packet_covers_all_weeks_9_to_12_and_stays_blank() -> None:
    root = Path(__file__).resolve().parents[3]
    rows = build_v1_3_independent_review_rows(root / "data/evaluation/decision_support/v1_3")
    assert len(rows) == 102
    assert {r["week"] for r in rows} == {"9", "10", "11", "12"}
    for row in rows:
        assert row["human_decision"] == ""
        assert row["reviewer_name"] == ""
    csv_text = render_v1_3_review_packet_csv(rows)
    first_line = csv_text.splitlines()[0]
    assert first_line.split(",") == list(V1_3_PACKET_HEADER)
