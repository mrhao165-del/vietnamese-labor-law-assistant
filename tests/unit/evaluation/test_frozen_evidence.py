from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.evaluation.frozen_evidence import (
    FrozenEvidence,
    discover_frozen_evidence,
    load_lockfile_supersessions,
    resolve_lockfile_expected_sha256,
    validate_frozen_evidence,
)


def test_discovery_covers_all_current_week5_checkpoints() -> None:
    evidence = discover_frozen_evidence(Path.cwd())
    paths = {item.path for item in evidence}
    week5 = {
        path for path in paths if path.startswith("evaluation/results/week5_current_checkpoints/")
    }

    assert len(evidence) == 36
    assert len(week5) == 11
    assert "data/evaluation/labor_law_eval_v1_independent_review_packet.csv" in paths
    assert "evaluation/results/week4_current_retrieval_predictions.jsonl" in paths


def test_lockfile_supersession_rejects_tampering_and_disallowed_targets(tmp_path: Path) -> None:
    supersessions = load_lockfile_supersessions(Path.cwd())
    assert "uv.lock" in supersessions

    strict = discover_frozen_evidence(Path.cwd(), strict_v1_lockfiles=True)
    strict_uv = next(item for item in strict if item.path == "uv.lock")
    assert strict_uv.source_field == (
        "evaluation/results/week12/final_release_manifest.json:checksums[uv.lock]"
    )

    with pytest.raises(ValueError, match="lockfile supersession base mismatch"):
        resolve_lockfile_expected_sha256("uv.lock", "0" * 64, supersessions)

    bad_manifest_dir = tmp_path / "docs/releases"
    bad_manifest_dir.mkdir(parents=True)
    (bad_manifest_dir / "v1_3_lockfile_manifest.json").write_text(
        json.dumps(
            {
                "superseded_lockfiles": {
                    "data/processed/labor_law_clauses.jsonl": {
                        "supersedes_sha256": "a" * 64,
                        "active_sha256": "b" * 64,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="disallowed lockfile supersession target"):
        load_lockfile_supersessions(tmp_path)


def test_validation_hashes_raw_bytes_without_normalizing(tmp_path: Path) -> None:
    raw = b"first\r\nsecond\n"
    path = tmp_path / "mixed.txt"
    path.write_bytes(raw)
    expected = hashlib.sha256(raw).hexdigest()

    result = validate_frozen_evidence(
        tmp_path, [FrozenEvidence("mixed.txt", expected, "report.json:sha256")]
    )[0]

    assert result.matches
    assert result.actual_sha256 == expected


def test_validation_reports_every_mismatch(tmp_path: Path) -> None:
    (tmp_path / "one.txt").write_bytes(b"one")
    (tmp_path / "two.txt").write_bytes(b"two")
    evidence = [
        FrozenEvidence("one.txt", "0" * 64, "report.json:one"),
        FrozenEvidence("two.txt", "1" * 64, "report.json:two"),
    ]

    results = validate_frozen_evidence(tmp_path, evidence)

    assert [result.matches for result in results] == [False, False]
