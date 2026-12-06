"""Offline unit tests for Week-6 DecisionRule provenance and v2.0 compatibility contracts."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.provenance import (
    CompatibilityFailureCode,
    ProvisionVersionSnapshot,
    check_rule_source_compatibility,
    validate_decision_rules_provenance,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    DEFAULT_SOURCE_SNAPSHOT_DATE,
    SHA256_ARTICLE_20_CLAUSE_1,
    SHA256_ARTICLE_35_CLAUSE_2,
    SHA256_ARTICLE_97_CLAUSE_4,
    RuleReviewStatus,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

CANONICAL_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "processed" / "labor_law_clauses.jsonl"
)


def test_all_default_rules_match_fixed_canonical_snapshot_and_source_registry() -> None:
    report_direct = validate_decision_rules_provenance(fail_on_non_active=True)
    assert report_direct.valid is True
    assert report_direct.active_rule_count == 16
    assert report_direct.active_rules_valid_count == 16
    assert report_direct.active_rules_with_provenance_rate == pytest.approx(1.0)
    assert report_direct.issues == ()

    canonical_registry = CanonicalSourceRegistry(CANONICAL_PATH)
    report_via_registry = validate_decision_rules_provenance(
        canonical_registry=canonical_registry,
        fail_on_non_active=True,
    )
    assert report_via_registry.valid is True
    assert report_via_registry.active_rules_with_provenance_rate == pytest.approx(1.0)


def test_provenance_validation_zero_active_returns_none_and_detects_tampering() -> None:
    registry = default_decision_rule_registry()
    draft_rule = registry.get("DS_ART20_1_A_INDEFINITE").model_copy(
        update={"review_status": RuleReviewStatus.DRAFT}
    )
    empty_report = validate_decision_rules_provenance((draft_rule,), fail_on_non_active=False)
    assert empty_report.active_rule_count == 0
    assert empty_report.active_rules_with_provenance_rate is None
    assert len(empty_report.non_active_rule_ids) == 1

    strict_draft = validate_decision_rules_provenance((draft_rule,), fail_on_non_active=True)
    assert strict_draft.valid is False
    assert strict_draft.issues[0].reason_code == "NON_ACTIVE_RULE_STATUS"

    base_rule = registry.get("DS_ART20_1_A_INDEFINITE")
    bad_sha = base_rule.model_copy(
        update={
            "legal_basis": (
                base_rule.legal_basis[0].model_copy(update={"content_sha256": "0" * 64}),
            )
        }
    )
    bad_coord = base_rule.model_copy(
        update={"legal_basis": (base_rule.legal_basis[0].model_copy(update={"article": 99}),)}
    )
    bad_point = base_rule.model_copy(
        update={"legal_basis": (base_rule.legal_basis[0].model_copy(update={"point": "z"}),)}
    )
    bad_doc = base_rule.model_copy(
        update={
            "legal_basis": (base_rule.legal_basis[0].model_copy(update={"document_id": "other"}),)
        }
    )
    missing_chunk = base_rule.model_copy(
        update={
            "legal_basis": (
                base_rule.legal_basis[0].model_copy(update={"source_chunk_id": "ll_missing"}),
            )
        }
    )
    bad_date = base_rule.model_copy(
        update={
            "legal_basis": (
                base_rule.legal_basis[0].model_copy(
                    update={"source_snapshot_date": date(2025, 1, 1)}
                ),
            )
        }
    )

    tamper_report = validate_decision_rules_provenance(
        (bad_sha, bad_coord, bad_point, bad_doc, missing_chunk, bad_date)
    )
    assert tamper_report.valid is False
    assert tamper_report.active_rules_valid_count == 0
    assert tamper_report.active_rules_with_provenance_rate == pytest.approx(0.0)
    reasons = {issue.reason_code for issue in tamper_report.issues}
    assert {
        "CONTENT_SHA256_MISMATCH",
        "COORDINATE_MISMATCH",
        "POINT_LABEL_MISMATCH",
        "DOCUMENT_ID_MISMATCH",
        "MISSING_CANONICAL_CHUNK",
        "SNAPSHOT_DATE_MISMATCH",
    }.issubset(reasons)


def test_v2_rule_source_compatibility_contract_matrix() -> None:
    registry = default_decision_rule_registry()
    rule_20 = registry.get("DS_ART20_1_A_INDEFINITE")
    snap_20 = ProvisionVersionSnapshot(
        provision_version_id="prov_art20_1@v1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=20,
        clause_number=1,
        point_labels=("a", "b"),
        source_chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        valid_from=date(2026, 7, 10),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )

    assert check_rule_source_compatibility(rule_20, snap_20, date(2026, 7, 10)).compatible is True
    # Half-open upper bound valid_to is exclusive.
    expired = check_rule_source_compatibility(rule_20, snap_20, date(2027, 1, 1))
    assert expired.compatible is False
    assert expired.error_code == "RULE_VERSION_UNAVAILABLE"
    assert CompatibilityFailureCode.PROVISION_NOT_EFFECTIVE_AT_DATE in expired.failure_codes

    # SUPERSEDED requires historical as_of_date inside window.
    superseded_snap = snap_20.model_copy(update={"status": "SUPERSEDED"})
    assert check_rule_source_compatibility(rule_20, superseded_snap).compatible is False
    assert (
        check_rule_source_compatibility(rule_20, superseded_snap, date(2026, 9, 1)).compatible
        is True
    )

    # DRAFT provision and non-active rule always fail closed.
    draft_snap = snap_20.model_copy(update={"status": "DRAFT"})
    assert (
        CompatibilityFailureCode.PROVISION_DRAFT_STATUS
        in check_rule_source_compatibility(rule_20, draft_snap, date(2026, 9, 1)).failure_codes
    )
    deprecated_rule = rule_20.model_copy(update={"review_status": RuleReviewStatus.DEPRECATED})
    assert (
        CompatibilityFailureCode.RULE_NOT_REVIEWED_ACTIVE
        in check_rule_source_compatibility(deprecated_rule, snap_20, date(2026, 9, 1)).failure_codes
    )

    # Content hash, document version, and provision version mismatches fail closed.
    pinned_rule = rule_20.model_copy(
        update={
            "legal_basis": (
                rule_20.legal_basis[0].model_copy(
                    update={"provision_version_id": "prov_art20_1@v1"}
                ),
            )
        }
    )
    mismatch_snap = snap_20.model_copy(
        update={
            "source_chunk_id": "ll_v2_changed",
            "provision_version_id": "prov_art20_1@v2",
            "document_version_id": "labor_law@2027-01-01",
            "content_sha256": "a" * 64,
        }
    )
    mismatch_res = check_rule_source_compatibility(pinned_rule, mismatch_snap, date(2026, 9, 1))
    assert mismatch_res.compatible is False
    assert mismatch_res.error_code == "RULE_VERSION_UNAVAILABLE"
    assert CompatibilityFailureCode.CONTENT_SHA256_MISMATCH in mismatch_res.failure_codes
    assert CompatibilityFailureCode.DOCUMENT_VERSION_MISMATCH in mismatch_res.failure_codes
    assert CompatibilityFailureCode.PROVISION_VERSION_MISMATCH in mismatch_res.failure_codes

    # Multi-basis rule (Art 35.2.b + Art 97.4) fails if any single basis snapshot is missing.
    multi_rule = registry.get("DS_ART35_2_B_UNPAID_WAGES_NO_FORCE_MAJEURE")
    snap_35_2 = ProvisionVersionSnapshot(
        provision_version_id="prov_35_2@v1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=35,
        clause_number=2,
        point_labels=("a", "b", "c", "d", "đ", "e", "g"),
        source_chunk_id="ll_610e9077fc973dabc980978eb3f3da54",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_2,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
    )
    snap_97_4 = ProvisionVersionSnapshot(
        provision_version_id="prov_97_4@v1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=97,
        clause_number=4,
        point_labels=(),
        source_chunk_id="ll_637097a07e629f3154a38864853c6790",
        content_sha256=SHA256_ARTICLE_97_CLAUSE_4,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
    )
    assert (
        check_rule_source_compatibility(multi_rule, (snap_35_2,), date(2026, 9, 1)).compatible
        is False
    )
    assert (
        check_rule_source_compatibility(
            multi_rule, (snap_35_2, snap_97_4), date(2026, 9, 1)
        ).compatible
        is True
    )

    with pytest.raises(ValidationError):
        ProvisionVersionSnapshot(
            provision_version_id="bad",
            document_id="labor_law",
            document_version_id="labor_law@v1",
            article_number=20,
            source_chunk_id="c1",
            content_sha256="a" * 64,
            valid_from=date(2027, 1, 1),
            valid_to=date(2027, 1, 1),
        )

    # Match snapshot via provision_version_id fallback and check doc/coordinate/point mismatches.
    pinned_rule = rule_20.model_copy(
        update={
            "legal_basis": (
                rule_20.legal_basis[0].model_copy(
                    update={"provision_version_id": "prov_art20_1@v1"}
                ),
            )
        }
    )
    via_prov_id = snap_20.model_copy(
        update={
            "source_chunk_id": "ll_moved_chunk",
            "document_id": "other_code",
            "article_number": 99,
            "clause_number": 2,
            "point_labels": ("b",),
        }
    )
    coord_mismatch = check_rule_source_compatibility(pinned_rule, via_prov_id, date(2026, 9, 1))
    assert coord_mismatch.compatible is False
    assert {
        CompatibilityFailureCode.DOCUMENT_MISMATCH,
        CompatibilityFailureCode.COORDINATE_MISMATCH,
        CompatibilityFailureCode.POINT_LABEL_MISSING,
    }.issubset(coord_mismatch.failure_codes)


def test_provenance_handles_corrupt_or_missing_canonical_file_and_bad_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vietnamese_labor_law_assistant.decision_support import provenance as prov_mod

    missing_file = tmp_path / "missing.jsonl"
    monkeypatch.setattr(prov_mod, "CANONICAL_CLAUSES_PATH", missing_file)
    missing_report = prov_mod.validate_decision_rules_provenance()
    assert missing_report.valid is False
    assert missing_report.issues[0].reason_code == "CANONICAL_CORPUS_UNAVAILABLE"

    bad_json = tmp_path / "bad_json.jsonl"
    bad_json.write_text("\n{not json\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(prov_mod, "CANONICAL_CLAUSES_PATH", bad_json)
    assert prov_mod.validate_decision_rules_provenance().issues[0].reason_code == (
        "CANONICAL_CORPUS_UNAVAILABLE"
    )

    non_obj = tmp_path / "non_obj.jsonl"
    non_obj.write_text("[]\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(prov_mod, "CANONICAL_CLAUSES_PATH", non_obj)
    assert prov_mod.validate_decision_rules_provenance().issues[0].reason_code == (
        "CANONICAL_CORPUS_UNAVAILABLE"
    )

    dup_id = tmp_path / "dup_id.jsonl"
    dup_id.write_text('{"chunk_id":"c1"}\n{"chunk_id":"c1"}\n', encoding="utf-8", newline="\n")
    monkeypatch.setattr(prov_mod, "CANONICAL_CLAUSES_PATH", dup_id)
    assert prov_mod.validate_decision_rules_provenance().issues[0].reason_code == (
        "CANONICAL_CORPUS_UNAVAILABLE"
    )

    class _BadDateRegistry:
        def get(self, chunk_id: str) -> object | None:
            rule = default_decision_rule_registry().get("DS_ART20_1_A_INDEFINITE")
            b = rule.legal_basis[0]
            if chunk_id != b.source_chunk_id:
                return None
            return {
                "chunk_id": chunk_id,
                "document_id": b.document_id,
                "article_number": b.article,
                "clause_number": b.clause,
                "point_labels": ["a"],
                "content_sha256": b.content_sha256,
                "data_snapshot_date": "not-a-date",
            }

    bad_date_rep = prov_mod.validate_decision_rules_provenance(
        (default_decision_rule_registry().get("DS_ART20_1_A_INDEFINITE"),),
        canonical_registry=_BadDateRegistry(),
    )
    assert bad_date_rep.valid is False
    assert bad_date_rep.issues[0].reason_code == "SNAPSHOT_DATE_MISMATCH"
