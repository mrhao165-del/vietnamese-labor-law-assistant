from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.corpus_identity_v2 import (
    evaluate_week13_cases,
    load_week13_cases,
)


def test_week13_corpus_identity_draft_dataset_passes_all_20_cases() -> None:
    root = Path(__file__).resolve().parents[3]
    cases = load_week13_cases(
        root / "data/evaluation/decision_support/v2_0/week13_corpus_identity_cases.jsonl"
    )
    assert len(cases) == 20
    assert all(not c.frozen_final for c in cases)
    report = evaluate_week13_cases(cases, repo_root=root)
    assert report.failures == ()
    assert report.metrics.total_cases == 20
    assert report.metrics.passed_cases == 20
    assert report.metrics.v1_0_snapshot_682_chunks_unchanged == 1.0
    assert report.metrics.version_chunk_id_collision_count == 0
    assert report.metrics.unreviewed_source_in_canonical_count == 0
