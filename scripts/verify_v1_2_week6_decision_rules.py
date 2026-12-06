"""Offline Week-6 verifier for DecisionRule SHA-256 provenance, compatibility, and gates."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    validate_registry_provenance,
)
from vietnamese_labor_law_assistant.decision_support.provenance import (
    ProvisionVersionSnapshot,
    check_rule_source_compatibility,
    validate_decision_rules_provenance,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    DEFAULT_SOURCE_SNAPSHOT_DATE,
    SHA256_ARTICLE_20_CLAUSE_1,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.evaluation.case_decision_rules import (
    evaluate_decision_rules,
    load_decision_rule_eval_cases,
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
_WEEK6_OFFLINE_GATES: frozenset[str] = frozenset(
    {
        "active_rules_with_provenance_rate",
        "llm_calls_in_rule_application",
        "rule_matrix_unit_pass_rate",
    }
)
_WEEK7_TO_8_METRICS: frozenset[str] = frozenset(
    {
        "unsupported_application_claim_released",
        "provenance_integrity_rate",
        "guardrail_v2_claim_status_accuracy",
        "guardrail_v2_false_supported_rate",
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


def _run_v2_compatibility_self_checks() -> dict[str, Any]:
    registry = default_decision_rule_registry()
    rule = registry.get("DS_ART20_1_A_INDEFINITE")
    matching_snap = ProvisionVersionSnapshot(
        provision_version_id="prov_art20_1@snapshot-2026-07-10",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=20,
        clause_number=1,
        point_labels=("a", "b"),
        source_chunk_id=SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        status="EFFECTIVE",
    )
    ok_res = check_rule_source_compatibility(rule, matching_snap, as_of_date=date(2026, 8, 1))
    stale_snap = matching_snap.model_copy(
        update={
            "provision_version_id": "prov_art20_1@amended-2027",
            "content_sha256": "0" * 64,
        }
    )
    sha_fail = check_rule_source_compatibility(rule, stale_snap, as_of_date=date(2026, 8, 1))
    before_valid = check_rule_source_compatibility(rule, matching_snap, as_of_date=date(2021, 1, 1))
    passed = (
        ok_res.compatible
        and not sha_fail.compatible
        and sha_fail.error_code == "RULE_VERSION_UNAVAILABLE"
        and not before_valid.compatible
        and before_valid.error_code == "RULE_VERSION_UNAVAILABLE"
    )
    return {
        "passed": passed,
        "compatible_case_ok": ok_res.compatible,
        "sha256_mismatch_error_code": sha_fail.error_code,
        "before_valid_from_error_code": before_valid.error_code,
    }


def verify_v1_2_week6_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-6 DecisionRule provenance, compatibility, and matrix checks."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    thresholds_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_2_release = thresholds_doc["releases"]["v1_2"]
    threshold_metrics = v1_2_release["metrics"]

    issue_provenance = validate_registry_provenance()
    rule_provenance = validate_decision_rules_provenance(fail_on_non_active=True)
    cases_path = root / "data/evaluation/decision_support/v1_2/week6_decision_rules_cases.jsonl"
    cases = load_decision_rule_eval_cases(cases_path)
    eval_run = evaluate_decision_rules(cases)
    compat_checks = _run_v2_compatibility_self_checks()

    offline_failures: list[str] = []
    if not bool(v1_2_release["signoff"]["locked"]):
        offline_failures.append("v1_2_thresholds_not_locked")
    if not issue_provenance.valid:
        offline_failures.append("issue_registry_provenance")
    if not rule_provenance.valid:
        offline_failures.append("decision_rule_provenance")
    if not compat_checks["passed"]:
        offline_failures.append("rule_source_compatibility_self_check")
    if eval_run.mismatched_case_ids:
        offline_failures.append("decision_rule_case_mismatches")
    if eval_run.metrics.critical_fact_leakage_count > 0:
        offline_failures.append("critical_fact_leakage_detected")

    offline_actuals: dict[str, float | int | None] = {
        "active_rules_with_provenance_rate": eval_run.metrics.active_rules_with_provenance_rate,
        "llm_calls_in_rule_application": eval_run.metrics.llm_calls_in_rule_application,
        "rule_matrix_unit_pass_rate": eval_run.metrics.rule_matrix_unit_pass_rate,
    }

    gate_results: dict[str, dict[str, Any]] = {}
    for name, spec in threshold_metrics.items():
        if name in _WEEK6_OFFLINE_GATES:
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
        elif name in _WEEK7_TO_8_METRICS:
            gate_results[name] = {
                "status": "NOT_IMPLEMENTED_YET_W7_W8",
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
        "week": 6,
        "week6_readiness": (
            "OFFLINE_GATES_PASS_W7_W8_PENDING" if not offline_failures else "OFFLINE_GATES_FAILED"
        ),
        "thresholds_locked": bool(v1_2_release["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_2_release["signoff"]["lock_commit_sha"],
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "issue_registry_provenance": issue_provenance.model_dump(mode="json"),
        "decision_rule_provenance": rule_provenance.model_dump(mode="json"),
        "v2_compatibility_self_checks": compat_checks,
        "dataset_summary": {
            "dataset_path": (
                "data/evaluation/decision_support/v1_2/week6_decision_rules_cases.jsonl"
            ),
            "case_count": len(cases),
            "frozen_final": bool(cases) and all(c.frozen_final for c in cases),
            "mismatched_case_ids": list(eval_run.mismatched_case_ids),
        },
        "decision_rule_metrics": eval_run.metrics.model_dump(mode="json"),
        "threshold_gate_status": gate_results,
    }
    return payload, (1 if offline_failures else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional JSON path to record the offline Week-6 verification report.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, exit_code = verify_v1_2_week6_offline(root)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_output is not None:
        target = args.write_output if args.write_output.is_absolute() else root / args.write_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
