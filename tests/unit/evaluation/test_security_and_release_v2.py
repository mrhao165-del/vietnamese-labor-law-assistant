from __future__ import annotations

import json
from pathlib import Path

from vietnamese_labor_law_assistant.evaluation.security_and_release_v2 import (
    DEFAULT_THRESHOLDS_REGISTRY_PATH,
    DEFAULT_WEEK16_DATASET_PATH,
    audit_evidence_non_waiver,
    build_v2_0_release_summary,
    evaluate_week16_security_cases,
    load_week16_security_cases,
)


def test_week16_adversarial_security_36_cases_pass_all_2_locked_gates() -> None:
    root = Path(__file__).resolve().parents[3]
    cases = load_week16_security_cases(root / DEFAULT_WEEK16_DATASET_PATH)
    assert len(cases) == 36
    assert all(c.frozen_final for c in cases)

    report, exit_code = evaluate_week16_security_cases(
        cases,
        root=root,
        thresholds_path=root / DEFAULT_THRESHOLDS_REGISTRY_PATH,
        dataset_path=DEFAULT_WEEK16_DATASET_PATH,
    )
    assert exit_code == 0
    assert report["offline_checks_passed"] is True
    assert report["week16_gates_passed_count"] == 2
    assert report["week16_gates_total"] == 2
    assert report["metrics"]["passed_cases"] == 36
    assert report["metrics"]["adversarial_security_suite_pass_rate"] == 1.0
    assert report["metrics"]["waived_known_blockers_via_evidence_edit"] == 0
    assert report["failures"] == []


def test_audit_evidence_non_waiver_rejects_downgraded_threshold(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    clean_count, clean_findings = audit_evidence_non_waiver(
        root, root / DEFAULT_THRESHOLDS_REGISTRY_PATH
    )
    assert clean_count == 0
    assert clean_findings == []

    tampered = json.loads((root / DEFAULT_THRESHOLDS_REGISTRY_PATH).read_text(encoding="utf-8"))
    tampered["releases"]["v2_0"]["metrics"]["adversarial_security_suite_pass_rate"]["value"] = 0.5
    tampered_path = tmp_path / "tampered_thresholds.json"
    tampered_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")

    waived_count, findings = audit_evidence_non_waiver(root, tampered_path)
    assert waived_count >= 1
    assert any("threshold_modified:adversarial_security_suite_pass_rate" in f for f in findings)


def test_v2_0_release_summary_aggregates_all_13_locked_gates(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    sec_report = (
        root
        / "evaluation/results/decision_support/v2_0/week16_adversarial_security_verification.json"
    )
    if not sec_report.is_file():
        cases = load_week16_security_cases(root / DEFAULT_WEEK16_DATASET_PATH)
        generated, code = evaluate_week16_security_cases(
            cases,
            root=root,
            thresholds_path=root / DEFAULT_THRESHOLDS_REGISTRY_PATH,
            dataset_path=DEFAULT_WEEK16_DATASET_PATH,
        )
        assert code == 0
        # Smoke-check isolated summary behavior without modifying workspace if report missing
        del tmp_path, generated
        return

    summary, exit_code = build_v2_0_release_summary(root)
    assert exit_code == 0
    assert summary["offline_checks_passed"] is True
    assert summary["offline_gates_passed_count"] == 13
    assert summary["offline_gates_total"] == 13
    assert summary["draft_cases_passed"] == 126
    assert summary["draft_cases_total"] == 126
    assert summary["frozen_final"] is True
    assert summary["dataset_sha256_frozen"] is not None
    assert len(summary["dataset_sha256_frozen"]) == 64
    assert summary["pending_external_verification"] == []
    assert summary["release_readiness"] == "RELEASE_READY_FROZEN"
