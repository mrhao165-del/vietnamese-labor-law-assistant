"""Offline unit tests for Week-7 Guardrail v2 evaluator, 36-case dataset, and verifier."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.evaluation.case_guardrail_v2 import (
    GuardrailV2EvalCase,
    evaluate_guardrail_v2,
    load_guardrail_v2_eval_cases,
    validate_guardrail_v2_eval_cases,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.verifier_registry import GuardrailV2Context

W7_DATASET = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "evaluation"
    / "decision_support"
    / "v1_2"
    / "week7_guardrail_v2_cases.jsonl"
)


def test_week7_draft_dataset_passes_all_36_cases_and_locked_targets() -> None:
    cases = load_guardrail_v2_eval_cases(W7_DATASET)
    assert len(cases) == 36
    assert all(case.frozen_final is False for case in cases)

    run = evaluate_guardrail_v2(cases)
    assert run.mismatched_case_ids == ()
    assert run.metrics.exact_case_match_count == 36
    assert run.metrics.case_exact_match_rate == pytest.approx(1.0)
    assert run.metrics.unsupported_application_claim_released == 0
    assert run.metrics.provenance_integrity_rate == pytest.approx(1.0)
    assert run.metrics.guardrail_v2_claim_status_accuracy == pytest.approx(1.0)
    assert run.metrics.guardrail_v2_false_supported_rate == pytest.approx(0.0)
    assert run.metrics.adversarial_provenance_detection_rate == pytest.approx(1.0)
    assert run.metrics.required_reason_miss_count == 0


def test_zero_denominator_and_dataset_validation_guards() -> None:
    empty_only = GuardrailV2EvalCase(
        case_id="dsgv2-zero",
        category="empty",
        claims=(),
        context=GuardrailV2Context(),
        expected_overall_status=VerificationStatus.INSUFFICIENT_CONTEXT,
        notes="Zero claim/ref denominators must yield None.",
    )
    run = evaluate_guardrail_v2([empty_only])
    assert run.metrics.guardrail_v2_claim_status_accuracy is None
    assert run.metrics.guardrail_v2_false_supported_rate is None
    assert run.metrics.provenance_integrity_rate is None
    assert run.metrics.adversarial_provenance_detection_rate is None

    with pytest.raises(ValueError, match="missing ClaimKind coverage"):
        validate_guardrail_v2_eval_cases([empty_only])

    with pytest.raises(ValueError, match="must reference declared claims"):
        GuardrailV2EvalCase(
            case_id="bad-map",
            category="invalid",
            claims=(),
            context=GuardrailV2Context(),
            expected_overall_status=VerificationStatus.INSUFFICIENT_CONTEXT,
            expected_claim_statuses={"MISSING": VerificationStatus.SUPPORTED},
            notes="Bad status link.",
        )

    with pytest.raises(ValueError, match="must reference declared claims"):
        GuardrailV2EvalCase(
            case_id="bad-rel",
            category="invalid",
            claims=(),
            context=GuardrailV2Context(),
            expected_overall_status=VerificationStatus.INSUFFICIENT_CONTEXT,
            expected_released_claim_ids=("MISSING",),
            notes="Bad release link.",
        )

    # Mismatch tracking + false-supported counter guard.
    all_cases = load_guardrail_v2_eval_cases(W7_DATASET)
    with pytest.raises(ValueError, match="unique non-empty IDs"):
        validate_guardrail_v2_eval_cases([empty_only, empty_only])

    fact_only = GuardrailV2EvalCase(
        case_id="dsgv2-fact-only",
        category="fact_missing",
        claims=(TypedClaim(claim_id="C1", kind=ClaimKind.FACT, text="abc"),),
        context=GuardrailV2Context(),
        expected_overall_status=VerificationStatus.SUPPORTED,
        expected_claim_statuses={"C1": VerificationStatus.SUPPORTED},
        expected_released_claim_ids=("C1",),
        notes="Expect SUPPORTED for unsupported claim to test mismatch tracking.",
    )
    mismatch_run = evaluate_guardrail_v2([fact_only])
    assert mismatch_run.mismatched_case_ids == ("dsgv2-fact-only",)

    no_ref_tag_cases = [c for c in all_cases if "legal_cross_domain" not in c.tags]
    with pytest.raises(ValueError, match="missing required tag coverage"):
        validate_guardrail_v2_eval_cases(no_ref_tag_cases)


def test_verify_v1_2_week7_script_fails_closed_when_thresholds_unlocked(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    script_path = root / "scripts" / "verify_v1_2_week7_guardrail_v2.py"
    spec = importlib.util.spec_from_file_location("verify_v1_2_week7_guardrail_v2", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    thresholds = json.loads(
        (root / "docs/decision_support/thresholds_registry.json").read_text(encoding="utf-8")
    )
    thresholds["releases"]["v1_2"]["signoff"]["locked"] = False
    (tmp_path / "docs/decision_support").mkdir(parents=True)
    (tmp_path / "docs/decision_support/thresholds_registry.json").write_text(
        json.dumps(thresholds), encoding="utf-8", newline="\n"
    )
    (tmp_path / "data/evaluation/decision_support/v1_2").mkdir(parents=True)
    (tmp_path / "data/evaluation/decision_support/v1_2/week7_guardrail_v2_cases.jsonl").write_text(
        W7_DATASET.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
    )

    report, exit_code = mod.verify_v1_2_week7_offline(tmp_path)
    assert exit_code == 1
    assert report["offline_checks_passed"] is False
    assert "v1_2_thresholds_not_locked" in report["offline_failures"]
    assert report["week7_readiness"] == "OFFLINE_GATES_FAILED"
    assert report["dataset_summary"]["frozen_final"] is False
