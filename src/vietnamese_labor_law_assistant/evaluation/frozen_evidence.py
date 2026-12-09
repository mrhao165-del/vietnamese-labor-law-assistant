"""Discover and validate frozen artifacts protected by raw-byte SHA-256 evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ACTIVE_LOCKFILE_MANIFEST_PATH = "docs/releases/v1_3_lockfile_manifest.json"
ALLOWED_SUPERSEDED_LOCKFILES: frozenset[str] = frozenset({"uv.lock"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class FrozenEvidence:
    """One artifact and the authoritative field that protects its exact bytes."""

    path: str
    expected_sha256: str
    source_field: str


@dataclass(frozen=True)
class FrozenEvidenceResult:
    """Raw-checksum validation result for one frozen artifact."""

    evidence: FrozenEvidence
    actual_sha256: str

    @property
    def matches(self) -> bool:
        return self.actual_sha256 == self.evidence.expected_sha256


def _read_json(root: Path, relative_path: str) -> dict[str, Any]:
    value = json.loads((root / relative_path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object: {relative_path}")
    return value


def load_lockfile_supersessions(root: Path) -> dict[str, tuple[str, str]]:
    """Load and validate authorized active lockfile checksum supersessions."""
    manifest_path = root / ACTIVE_LOCKFILE_MANIFEST_PATH
    if not manifest_path.is_file():
        return {}
    payload = _read_json(root, ACTIVE_LOCKFILE_MANIFEST_PATH)
    raw_superseded = payload.get("superseded_lockfiles")
    if not isinstance(raw_superseded, dict):
        raise ValueError("active lockfile manifest must contain superseded_lockfiles object")
    supersessions: dict[str, tuple[str, str]] = {}
    for target, entry in raw_superseded.items():
        if not isinstance(target, str) or target not in ALLOWED_SUPERSEDED_LOCKFILES:
            raise ValueError(f"disallowed lockfile supersession target: {target!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"invalid lockfile supersession entry for {target}")
        historical = entry.get("supersedes_sha256")
        active = entry.get("active_sha256")
        if not isinstance(historical, str) or not _SHA256_RE.fullmatch(historical):
            raise ValueError(f"invalid supersedes_sha256 for {target}")
        if not isinstance(active, str) or not _SHA256_RE.fullmatch(active):
            raise ValueError(f"invalid active_sha256 for {target}")
        supersessions[target] = (historical, active)
    return supersessions


def resolve_lockfile_expected_sha256(
    path: str,
    historical_sha256: str,
    supersessions: Mapping[str, tuple[str, str]],
) -> tuple[str, str | None]:
    """Return the active expected SHA-256 and override source if ``path`` was superseded."""
    if path not in supersessions:
        return (historical_sha256, None)
    expected_historical, active_sha256 = supersessions[path]
    if expected_historical != historical_sha256:
        raise ValueError(
            f"lockfile supersession base mismatch for {path}: "
            f"expected {historical_sha256}, got {expected_historical}"
        )
    return (
        active_sha256,
        f"{ACTIVE_LOCKFILE_MANIFEST_PATH}:superseded_lockfiles[{path}].active_sha256",
    )


def discover_frozen_evidence(
    root: Path, *, strict_v1_lockfiles: bool = False
) -> list[FrozenEvidence]:
    """Read active authoritative reports and return their raw-checksum targets."""
    discovered: dict[str, FrozenEvidence] = {}
    supersessions = {} if strict_v1_lockfiles else load_lockfile_supersessions(root)

    def add(path: object, expected: object, source_field: str) -> None:
        if not isinstance(path, str) or not isinstance(expected, str):
            raise ValueError(f"invalid frozen evidence reference: {source_field}")
        evidence = FrozenEvidence(path, expected, source_field)
        previous = discovered.get(path)
        if previous and previous.expected_sha256 != expected:
            raise ValueError(f"conflicting frozen evidence checksums for {path}")
        if previous is None:
            discovered[path] = evidence

    metadata = _read_json(root, "data/raw/source_metadata.json")
    add(metadata["source_file"], metadata["sha256"], "data/raw/source_metadata.json:sha256")

    validation = _read_json(root, "data/processed/validation_report.json")
    add(
        "docs/week1_manual_validation.csv",
        validation["manual_review_evidence_sha256"],
        "data/processed/validation_report.json:manual_review_evidence_sha256",
    )

    dataset_manifest_path = "data/evaluation/labor_law_eval_v1_manifest.json"
    dataset_manifest = _read_json(root, dataset_manifest_path)
    add(
        "data/evaluation/labor_law_eval_v1.jsonl",
        dataset_manifest["dataset_sha256"],
        f"{dataset_manifest_path}:dataset_sha256",
    )
    add(
        "data/processed/labor_law_clauses.jsonl",
        dataset_manifest["source_chunks_sha256"],
        f"{dataset_manifest_path}:source_chunks_sha256",
    )
    independent = dataset_manifest["independent_review"]
    add(
        independent["packet_path"],
        independent["packet_sha256"],
        f"{dataset_manifest_path}:independent_review.packet_sha256",
    )

    week4_path = "evaluation/results/week4_current_retrieval_comparison.json"
    week4 = _read_json(root, week4_path)
    add(
        "evaluation/results/week4_current_retrieval_predictions.jsonl",
        week4["predictions_sha256"],
        f"{week4_path}:predictions_sha256",
    )

    week5_path = "evaluation/results/week5_current_reranker_comparison.json"
    week5 = _read_json(root, week5_path)
    for result in week5["dev_results"]:
        configuration_id = result["configuration"]["id"]
        add(
            f"evaluation/results/week5_current_checkpoints/dev/{configuration_id}/predictions.jsonl",
            result["predictions_sha256"],
            f"{week5_path}:dev_results[{configuration_id}].predictions_sha256",
        )
    test_result = week5["test_result"]
    test_configuration_id = test_result["configuration"]["id"]
    add(
        "evaluation/results/week5_current_checkpoints/"
        f"test/{test_configuration_id}/predictions.jsonl",
        test_result["predictions_sha256"],
        f"{week5_path}:test_result[{test_configuration_id}].predictions_sha256",
    )

    final_manifest_path = "evaluation/results/week12/final_release_manifest.json"
    final_manifest = _read_json(root, final_manifest_path)
    for path, expected in final_manifest["checksums"].items():
        if isinstance(path, str) and isinstance(expected, str) and path in supersessions:
            resolved_sha256, resolved_source = resolve_lockfile_expected_sha256(
                path, expected, supersessions
            )
            add(
                path, resolved_sha256, resolved_source or f"{final_manifest_path}:checksums[{path}]"
            )
        else:
            add(path, expected, f"{final_manifest_path}:checksums[{path}]")
    for name, expected in final_manifest["historical_manifests"].items():
        path = f"evaluation/results/week12/{name}"
        add(path, expected, f"{final_manifest_path}:historical_manifests[{name}]")

    for round_number in (1, 2, 3):
        report_path = f"evaluation/results/week12/review_round{round_number}_validation.json"
        report = _read_json(root, report_path)
        for field in (
            "source",
            "reviewed_packet",
            "blank_packet",
            "ai_pre_review_packet",
            "ai_assisted_packet",
            "archive",
        ):
            reference = report.get(field)
            if isinstance(reference, dict) and reference.get("sha256") is not None:
                add(reference.get("path"), reference.get("sha256"), f"{report_path}:{field}.sha256")

    live_path = "evaluation/results/week12/final_live_validation.json"
    live = _read_json(root, live_path)
    for matrix in live["matrices"]:
        add(
            matrix["path"],
            matrix["sha256"],
            f"{live_path}:matrices[{matrix['name']}].sha256",
        )

    return [discovered[path] for path in sorted(discovered)]


def validate_frozen_evidence(
    root: Path, evidence: list[FrozenEvidence]
) -> list[FrozenEvidenceResult]:
    """Hash exact file bytes without rewriting or normalizing any artifact."""
    results: list[FrozenEvidenceResult] = []
    for item in evidence:
        path = root / item.path
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "MISSING"
        results.append(FrozenEvidenceResult(item, actual))
    return results
