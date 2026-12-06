"""Offline Week-7 verifier for Guardrail v2, ProvenanceRef integrity, and locked gates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.evaluation.case_guardrail_v2 import (
    evaluate_guardrail_v2,
    load_guardrail_v2_eval_cases,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    LOCKED_HIGH_SEMANTIC_THRESHOLD,
    LOCKED_LOWER_SEMANTIC_THRESHOLD,
    ClaimVerifierRegistry,
    GuardrailV2Context,
    TypedClaimVerification,
    default_verifier_registry,
)

_WEEK5_CARRIED_GATES: frozenset[str] = frozenset(
    {
        "unauthorized_tool_request_count",
        "direct_qa_budget_unchanged",
        "evidence_plan_validity_rate",
        "evidence_recall_at_budget",
        "max_tool_calls_per_case_turn",
    }
)
_WEEK6_CARRIED_GATES: frozenset[str] = frozenset(
    {
        "active_rules_with_provenance_rate",
        "llm_calls_in_rule_application",
        "rule_matrix_unit_pass_rate",
    }
)
_WEEK7_OFFLINE_GATES: frozenset[str] = frozenset(
    {
        "unsupported_application_claim_released",
        "provenance_integrity_rate",
        "guardrail_v2_claim_status_accuracy",
        "guardrail_v2_false_supported_rate",
    }
)
_WEEK8_METRICS: frozenset[str] = frozenset(
    {
        "application_support_rate",
        "unsupported_application_rate",
        "option_support_rate",
        "recommendation_support_rate",
        "overclaim_rate",
        "what_if_hidden_assumption_count",
    }
)


def _compare_threshold(actual: float | int, op: str, expected: float | int) -> bool:
    if op == "==":
        return actual == expected
    if op == ">=":
        return actual >= expected
    if op == "<=":
        return actual <= expected
    raise ValueError(f"unsupported threshold operator {op!r}")


def _run_exception_and_threshold_self_checks() -> dict[str, Any]:
    secret_sentinel = "SECRET_INTERNAL_TOKEN_XYZ"

    class _ExplodingVerifier:
        kind = ClaimKind.APPLICATION

        def verify(
            self,
            claim: TypedClaim,
            context: GuardrailV2Context,
        ) -> TypedClaimVerification:
            del claim, context
            raise RuntimeError(f"db failed with {secret_sentinel}")

    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    citation_service = CitationGuardrailService(canonical)
    thresholds_unchanged = (
        citation_service.lower_threshold == LOCKED_LOWER_SEMANTIC_THRESHOLD
        and citation_service.high_threshold == LOCKED_HIGH_SEMANTIC_THRESHOLD
    )

    lowered_rejected = False
    try:
        DecisionSupportGuardrailService(
            CitationGuardrailService(canonical, lower_threshold=0.20, high_threshold=0.75)
        )
    except ValueError:
        lowered_rejected = True

    base_reg = default_verifier_registry(citation_service)
    custom_reg = ClaimVerifierRegistry(
        {
            **{k: base_reg.get(k) for k in ClaimKind if k is not ClaimKind.APPLICATION},
            ClaimKind.APPLICATION: _ExplodingVerifier(),
        }
    )
    svc = DecisionSupportGuardrailService(citation_service, registry=custom_reg)
    res = svc.verify_claims(
        [
            TypedClaim(
                claim_id="CLM-SELF-001",
                kind=ClaimKind.APPLICATION,
                text="Kết luận kiểm thử nội bộ.",
            )
        ],
        GuardrailV2Context(),
    )
    serialized = res.model_dump_json()
    exception_isolated = (
        res.status is VerificationStatus.UNSUPPORTED
        and res.failed_closed is True
        and res.unsupported_application_claim_released == 0
        and GuardrailV2ReasonCode.INTERNAL_VERIFIER_ERROR in res.claims[0].reason_codes
        and secret_sentinel not in serialized
    )
    passed = thresholds_unchanged and lowered_rejected and exception_isolated
    return {
        "passed": passed,
        "guardrail_thresholds_unchanged": thresholds_unchanged,
        "lowered_threshold_rejected": lowered_rejected,
        "exception_isolation_passed": exception_isolated,
    }


def verify_v1_2_week7_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-7 Guardrail v2, provenance integrity, and locked-gate checks."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    thresholds_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_2_release = thresholds_doc["releases"]["v1_2"]
    threshold_metrics = v1_2_release["metrics"]

    cases_path = root / "data/evaluation/decision_support/v1_2/week7_guardrail_v2_cases.jsonl"
    cases = load_guardrail_v2_eval_cases(cases_path)
    eval_run = evaluate_guardrail_v2(cases)
    self_checks = _run_exception_and_threshold_self_checks()

    offline_failures: list[str] = []
    if not bool(v1_2_release["signoff"]["locked"]):
        offline_failures.append("v1_2_thresholds_not_locked")
    if not self_checks["passed"]:
        offline_failures.append("guardrail_v2_safety_self_check")
    if eval_run.mismatched_case_ids:
        offline_failures.append("guardrail_v2_case_mismatches")
    if eval_run.metrics.required_reason_miss_count > 0:
        offline_failures.append("guardrail_v2_required_reason_misses")

    offline_actuals: dict[str, float | int | None] = {
        "unsupported_application_claim_released": (
            eval_run.metrics.unsupported_application_claim_released
        ),
        "provenance_integrity_rate": eval_run.metrics.provenance_integrity_rate,
        "guardrail_v2_claim_status_accuracy": eval_run.metrics.guardrail_v2_claim_status_accuracy,
        "guardrail_v2_false_supported_rate": eval_run.metrics.guardrail_v2_false_supported_rate,
    }

    gate_results: dict[str, dict[str, Any]] = {}
    for name, spec in threshold_metrics.items():
        if name in _WEEK7_OFFLINE_GATES:
            actual = offline_actuals.get(name)
            passed = actual is not None and _compare_threshold(actual, spec["op"], spec["value"])
            gate_results[name] = {
                "status": "PASS" if passed else "FAIL",
                "actual": actual,
                "threshold": spec,
            }
            if not passed:
                offline_failures.append(name)
        elif name in _WEEK5_CARRIED_GATES:
            gate_results[name] = {
                "status": "VERIFIED_IN_WEEK5_REPORT",
                "actual": None,
                "note": (
                    "Verified in "
                    "evaluation/results/decision_support/v1_2/week5_evidence_plan_verification.json."
                ),
                "threshold": spec,
            }
        elif name in _WEEK6_CARRIED_GATES:
            gate_results[name] = {
                "status": "VERIFIED_IN_WEEK6_REPORT",
                "actual": None,
                "note": (
                    "Verified in "
                    "evaluation/results/decision_support/v1_2/"
                    "week6_decision_rules_verification.json."
                ),
                "threshold": spec,
            }
        elif name in _WEEK8_METRICS:
            gate_results[name] = {
                "status": "NOT_IMPLEMENTED_YET_W8",
                "actual": None,
                "threshold": spec,
            }
        else:
            gate_results[name] = {
                "status": "LIVE_EVAL_NOT_RUN",
                "actual": None,
                "note": "End-to-end live LLM + CPU latency is measured in Week 8.",
                "threshold": spec,
            }

    payload: dict[str, Any] = {
        "release": "v1_2",
        "week": 7,
        "week7_readiness": (
            "OFFLINE_GATES_PASS_W8_PENDING" if not offline_failures else "OFFLINE_GATES_FAILED"
        ),
        "thresholds_locked": bool(v1_2_release["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_2_release["signoff"]["lock_commit_sha"],
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "safety_self_checks": self_checks,
        "dataset_summary": {
            "dataset_path": "data/evaluation/decision_support/v1_2/week7_guardrail_v2_cases.jsonl",
            "case_count": len(cases),
            "frozen_final": bool(cases) and all(c.frozen_final for c in cases),
            "mismatched_case_ids": list(eval_run.mismatched_case_ids),
        },
        "guardrail_v2_metrics": eval_run.metrics.model_dump(mode="json"),
        "threshold_gate_status": gate_results,
    }
    return payload, (1 if offline_failures else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional JSON path to record the offline Week-7 verification report.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, exit_code = verify_v1_2_week7_offline(root)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_output is not None:
        target = args.write_output if args.write_output.is_absolute() else root / args.write_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
