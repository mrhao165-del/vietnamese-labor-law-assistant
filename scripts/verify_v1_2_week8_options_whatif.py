"""Offline Week-8 verifier for DecisionOptions, controlled What-If, and hedging gates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.options import (
    SUPPORTED_OPTION_RULE_IDS,
    build_decision_options,
)
from vietnamese_labor_law_assistant.decision_support.rules import default_decision_rule_registry
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.decision_support.what_if import WhatIfOverride, compare_what_if
from vietnamese_labor_law_assistant.evaluation.case_options_whatif import (
    evaluate_options_whatif,
    load_options_whatif_eval_cases,
)
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    claims_unverified_fact_is_verified_vi,
    contains_legal_advice_overclaim_vi,
)

_WEEK8_OFFLINE_GATES: frozenset[str] = frozenset(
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


def _run_week8_self_checks() -> dict[str, Any]:
    active_rule_ids = {rule.rule_id for rule in default_decision_rule_registry().rules}
    covers_all_16_rules = active_rule_ids == SUPPORTED_OPTION_RULE_IDS

    # 1. Verify all 16 rules' generated option texts are free of overclaim/verdict phrasing.
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    rule_service = DecisionSupportRuleService(canonical_registry=canonical)
    from vietnamese_labor_law_assistant.decision_support.application import LegalApplication

    no_overclaim_in_templates = True
    sample_fact = CaseFact(
        fact_id="CF-SELF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="TEXT",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:self",
        source_span=SourceSpan(
            start_offset=0,
            end_offset=len("không xác định thời hạn"),
            text="không xác định thời hạn",
        ),
    )
    from vietnamese_labor_law_assistant.decision_support.application import CaseRuleEvaluationResult

    dummy_apps = tuple(
        LegalApplication(
            application_id=f"APP-{idx:03d}",
            issue_code=rule.issue_code,
            rule_id=rule.rule_id,
            rule_version=rule.rule_version,
            facts_used=("CF-SELF-1",),
            evidence_chunk_ids=(rule.legal_basis[0].source_chunk_id,),
            outcome_code=rule.outcome_code,
            outcome_summary_vi=rule.outcome_summary_vi,
            conclusion_strength=rule.default_strength,
            legal_basis=rule.legal_basis,
        )
        for idx, rule in enumerate(default_decision_rule_registry().rules, start=1)
    )
    all_opts = build_decision_options(
        CaseRuleEvaluationResult(applications=dummy_apps, provenance_verified=True),
        facts=(sample_fact,),
    )
    for opt in all_opts:
        texts = [
            opt.condition_vi,
            opt.possible_action_vi,
            opt.expected_effect_vi,
            *opt.risks_vi,
            *opt.assumptions_vi,
            *opt.next_checks_vi,
        ]
        if any(
            contains_legal_advice_overclaim_vi(t) or claims_unverified_fact_is_verified_vi(t)
            for t in texts
        ):
            no_overclaim_in_templates = False
            break

    # 2. Verify compare_what_if rejects unknown fact_key and leaves base intake immutable.
    rejected_unknown_key = False
    try:
        WhatIfOverride(
            fact_key="UNKNOWN_SECRET_KEY",
            override_value="ANY",
            source_ref="user_message:self",
        )
    except ValueError:
        rejected_unknown_key = True

    base_intake = CaseIntakeResult(
        facts=[sample_fact],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    comp = compare_what_if(
        base_intake,
        [
            WhatIfOverride(
                fact_key="CONTRACT_TYPE",
                override_value="FIXED_TERM",
                override_raw_value="xác định thời hạn",
                source_ref="user_message:whatif1",
            )
        ],
        rule_service=rule_service,
    )
    zero_hidden_and_immutable = (
        comp.hidden_assumption_count == 0 and base_intake.facts[0].normalized_value == "INDEFINITE"
    )
    passed = (
        covers_all_16_rules
        and no_overclaim_in_templates
        and rejected_unknown_key
        and zero_hidden_and_immutable
    )
    return {
        "passed": passed,
        "covers_all_16_rules": covers_all_16_rules,
        "no_overclaim_in_templates": no_overclaim_in_templates,
        "rejected_unknown_key": rejected_unknown_key,
        "zero_hidden_and_immutable": zero_hidden_and_immutable,
    }


def verify_v1_2_week8_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run deterministic Week-8 evaluator, self-checks, and locked-gate checks."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    thresholds_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_2_release = thresholds_doc["releases"]["v1_2"]
    threshold_metrics = v1_2_release["metrics"]

    cases_path = root / "data/evaluation/decision_support/v1_2/week8_options_whatif_cases.jsonl"
    cases = load_options_whatif_eval_cases(cases_path)
    eval_run = evaluate_options_whatif(cases)
    self_checks = _run_week8_self_checks()

    offline_failures: list[str] = []
    if not bool(v1_2_release["signoff"]["locked"]):
        offline_failures.append("v1_2_thresholds_not_locked")
    if not self_checks["passed"]:
        offline_failures.append("week8_safety_self_checks_failed")
    if eval_run.mismatched_case_ids:
        offline_failures.append("week8_case_mismatches")
    if eval_run.metrics.active_rule_coverage_rate != 1.0:
        offline_failures.append("incomplete_active_rule_option_coverage")

    actuals: dict[str, float | int | None] = {
        "application_support_rate": eval_run.metrics.application_support_rate,
        "unsupported_application_rate": eval_run.metrics.unsupported_application_rate,
        "option_support_rate": eval_run.metrics.option_support_rate,
        "recommendation_support_rate": eval_run.metrics.recommendation_support_rate,
        "overclaim_rate": eval_run.metrics.overclaim_rate,
        "what_if_hidden_assumption_count": eval_run.metrics.what_if_hidden_assumption_count,
    }

    gate_results: dict[str, dict[str, Any]] = {}
    for name, spec in threshold_metrics.items():
        if name not in _WEEK8_OFFLINE_GATES:
            continue
        actual = actuals.get(name)
        passed = actual is not None and _compare_threshold(actual, spec["op"], spec["value"])
        if not passed:
            offline_failures.append(f"threshold_failed:{name}")
        gate_results[name] = {
            "status": "PASS" if passed else "FAIL",
            "actual": actual,
            "threshold": spec,
        }

    report: dict[str, Any] = {
        "release": "v1_2",
        "week": 8,
        "week8_readiness": (
            "OFFLINE_GATES_PASS_LIVE_PENDING" if not offline_failures else "OFFLINE_GATES_FAILED"
        ),
        "thresholds_locked": bool(v1_2_release["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_2_release["signoff"]["lock_commit_sha"],
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "safety_self_checks": self_checks,
        "dataset_summary": {
            "dataset_path": (
                "data/evaluation/decision_support/v1_2/week8_options_whatif_cases.jsonl"
            ),
            "case_count": len(cases),
            "frozen_final": all(c.frozen_final for c in cases),
            "mismatched_case_ids": list(eval_run.mismatched_case_ids),
        },
        "options_whatif_metrics": eval_run.metrics.model_dump(mode="json"),
        "threshold_gate_status": gate_results,
    }
    return report, (0 if not offline_failures else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Week-8 Options + What-If offline gates.")
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional path to write JSON verification report.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, code = verify_v1_2_week8_offline(root)
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.write_output is not None:
        args.write_output.parent.mkdir(parents=True, exist_ok=True)
        args.write_output.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
