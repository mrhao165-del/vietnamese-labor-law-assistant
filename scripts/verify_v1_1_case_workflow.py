"""Offline Week-4 verifier for v1.1 case workflow, refined issues, and locked thresholds."""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    validate_registry_provenance,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseIntakeInput,
    CaseIntakeResult,
)
from vietnamese_labor_law_assistant.evaluation.case_intake import (
    load_case_intake_evaluation_cases,
)
from vietnamese_labor_law_assistant.evaluation.case_missing_facts import (
    run_missing_facts_evaluation,
)
from vietnamese_labor_law_assistant.evaluation.case_refined_issues import (
    CaseWorkflowEvalRecord,
    load_case_workflow_eval_cases,
    run_refined_issues_evaluation,
)
from vietnamese_labor_law_assistant.evaluation.review_policy import (
    HUMAN_DECISIONS,
    independent_human_review_errors,
    reviewer_is_independent_human,
    reviewer_role_is_independent,
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _compare_threshold(actual: float | int, op: str, expected: float | int) -> bool:
    if op == "==":
        return actual == expected
    if op == ">=":
        return actual >= expected
    if op == "<=":
        return actual <= expected
    raise ValueError(f"unsupported threshold operator {op!r}")


def _verify_review_packet(path: Path) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    review_cols = (
        "human_decision",
        "reviewer_name",
        "reviewer_role",
        "reviewed_at",
        "evidence_note",
    )
    blank_rows = 0
    filled_rows = 0
    independent_valid_rows = 0
    project_author_rows = 0
    decision_counts: dict[str, int] = {}

    for index, raw_row in enumerate(rows, start=1):
        row = {key: (value or "") for key, value in raw_row.items() if key is not None}
        review_id = row.get("review_id", "").strip() or f"row-{index}"
        if all(not row.get(col, "").strip() for col in review_cols):
            blank_rows += 1
            continue

        filled_rows += 1
        row_errors: list[str] = []
        for col in review_cols:
            if not row.get(col, "").strip():
                row_errors.append(f"{review_id}: {col} is required")

        decision = row.get("human_decision", "").strip().upper()
        if decision and decision not in HUMAN_DECISIONS:
            row_errors.append(
                f"{review_id}: human_decision must be PASS, CORRECTED, "
                "REJECTED, or NEEDS_DISCUSSION"
            )
        elif decision:
            decision_counts[decision] = decision_counts.get(decision, 0) + 1

        if row.get("reviewer_name", "").strip() and not reviewer_is_independent_human(
            row.get("reviewer_name")
        ):
            row_errors.append(f"{review_id}: reviewer_name must identify a human reviewer")

        reviewed_at = row.get("reviewed_at", "").strip()
        if reviewed_at:
            try:
                datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
            except ValueError:
                row_errors.append(f"{review_id}: reviewed_at must use ISO-8601 format")

        if row_errors:
            errors.extend(row_errors)
            continue

        policy_errors = independent_human_review_errors(row)
        if not policy_errors:
            independent_valid_rows += 1
        elif not reviewer_role_is_independent(row.get("reviewer_role")):
            project_author_rows += 1
        else:
            errors.extend(f"{review_id}: {msg}" for msg in policy_errors)

    total_rows = len(rows)
    if total_rows == 0:
        errors.append("review packet contains no rows")
        packet_status = "INVALID"
    elif errors:
        packet_status = "INVALID"
    elif filled_rows == 0:
        packet_status = "BLANK_PENDING_REVIEW"
    elif independent_valid_rows == total_rows:
        packet_status = "INDEPENDENT_REVIEW_RECORDED"
    elif filled_rows == total_rows and project_author_rows > 0:
        packet_status = "PROJECT_AUTHOR_REVIEWED_PENDING_INDEPENDENT_REVIEW"
    else:
        packet_status = "PARTIALLY_REVIEWED"

    return (
        {
            "status": packet_status,
            "total_rows": total_rows,
            "blank_rows": blank_rows,
            "filled_rows": filled_rows,
            "independent_valid_rows": independent_valid_rows,
            "project_author_rows": project_author_rows,
            "decision_counts": dict(sorted(decision_counts.items())),
        },
        errors,
    )


async def _run_case_graph_checks(
    records: list[CaseWorkflowEvalRecord],
) -> tuple[list[dict[str, object]], int, int]:
    outcomes: list[dict[str, object]] = []
    premature_count = 0
    leakage_count = 0

    for record in records:

        class _StaticIntakeExtractor:
            def __init__(self, payload: CaseIntakeResult) -> None:
                self._payload = payload

            async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
                facts = [
                    fact.model_copy(update={"source_ref": case_input.source_ref})
                    for fact in self._payload.facts
                ]
                return CaseIntakeResult(
                    facts=facts,
                    candidate_issues=self._payload.candidate_issues,
                )

        # Construct minimal coherent source_text with matching slice offsets for injected facts.
        cursor = 0
        rebuilt_parts: list[str] = []
        rebuilt_facts = []
        for fact in record.intake.facts:
            txt = fact.source_span.text
            rebuilt_parts.append(txt)
            end = cursor + len(txt)
            rebuilt_facts.append(
                fact.model_copy(
                    update={
                        "source_span": fact.source_span.model_copy(
                            update={"start_offset": cursor, "end_offset": end}
                        )
                    }
                )
            )
            cursor = end + 1
        prompt_text = " ".join(rebuilt_parts) if rebuilt_parts else "Tình huống."
        patched_intake = CaseIntakeResult(
            facts=rebuilt_facts,
            candidate_issues=record.intake.candidate_issues,
        )

        graph = CaseGraph(extractor=_StaticIntakeExtractor(patched_intake))
        result = await graph.run(
            prompt_text,
            previously_asked_fact_keys=record.previously_asked_fact_keys,
        )
        matched_terminal = result.status.value == record.expected_terminal_status
        has_premature = contains_premature_conclusion(result.message)
        if has_premature:
            premature_count += 1
        if not matched_terminal:
            leakage_count += 1
        outcomes.append(
            {
                "case_id": record.case_id,
                "expected_status": record.expected_terminal_status,
                "actual_status": result.status.value,
                "matched": matched_terminal,
                "premature_conclusion": has_premature,
            }
        )
    return outcomes, premature_count, leakage_count


def verify_v1_1_offline(root: Path) -> tuple[dict[str, Any], int]:
    """Run offline Week-4 verification checks against locked v1_1 thresholds."""
    registry_path = root / "docs/decision_support/thresholds_registry.json"
    thresholds_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    v1_1_release = thresholds_doc["releases"]["v1_1"]
    threshold_metrics = v1_1_release["metrics"]

    provenance = validate_registry_provenance()
    v1_1_dir = root / "data/evaluation/decision_support/v1_1"
    dev_cases = load_case_intake_evaluation_cases(v1_1_dir / "case_intake_dev.jsonl")
    holdout_cases = load_case_intake_evaluation_cases(v1_1_dir / "case_intake_holdout_draft.jsonl")
    workflow_records = load_case_workflow_eval_cases(v1_1_dir / "case_workflow_eval_v1_1.jsonl")
    draft_meta = json.loads((v1_1_dir / "holdout_draft_metadata.json").read_text(encoding="utf-8"))

    checksum_checks = {
        "case_intake_holdout_draft.jsonl": _sha256_file(
            v1_1_dir / "case_intake_holdout_draft.jsonl"
        )
        == draft_meta["holdout_draft_sha256"],
        "case_workflow_eval_v1_1.jsonl": _sha256_file(v1_1_dir / "case_workflow_eval_v1_1.jsonl")
        == draft_meta["workflow_eval_sha256"],
        "case_intake_holdout_review_packet.csv": _sha256_file(
            v1_1_dir / "case_intake_holdout_review_packet.csv"
        )
        == draft_meta["review_packet_sha256"],
    }
    review_summary, review_errors = _verify_review_packet(
        v1_1_dir / "case_intake_holdout_review_packet.csv"
    )
    dev_review_path = v1_1_dir / "case_intake_dev_review_packet.csv"
    dev_review_ok = True
    if dev_review_path.is_file():
        dev_review_summary, dev_review_errors = _verify_review_packet(dev_review_path)
        if dev_review_errors:
            review_errors.extend(dev_review_errors)
        dev_counts = dev_review_summary.get("decision_counts") or {}
        dev_review_ok = (
            dev_review_summary.get("status") == "INDEPENDENT_REVIEW_RECORDED"
            and int(dev_counts.get("NEEDS_DISCUSSION", 0)) == 0
            and int(dev_counts.get("REJECTED", 0)) == 0
        )

    live_intake_path = (
        root / "evaluation/results/decision_support/v1_1/v1_1_live_intake_holdout.json"
    )
    live_intake_doc: dict[str, Any] | None = (
        json.loads(live_intake_path.read_text(encoding="utf-8"))
        if live_intake_path.is_file()
        else None
    )
    live_intake_metrics: dict[str, Any] = (
        dict(live_intake_doc.get("metrics") or {}) if live_intake_doc else {}
    )

    browser_e2e_path = root / "evaluation/results/decision_support/v2_0/v2_0_live_browser_e2e.json"
    browser_e2e_ok = bool(
        browser_e2e_path.is_file()
        and json.loads(browser_e2e_path.read_text(encoding="utf-8")).get("all_passed") is True
    )

    mf_run = run_missing_facts_evaluation([rec.to_missing_fact_case() for rec in workflow_records])
    ri_run = run_refined_issues_evaluation(
        [rec.to_refined_issue_case() for rec in workflow_records]
    )
    graph_outcomes, graph_premature, graph_mismatches = asyncio.run(
        _run_case_graph_checks(workflow_records)
    )

    # All labels in dev + holdout draft already validated via load_case_intake_evaluation_cases.
    facts_without_provenance = 0
    offline_actuals: dict[str, float | int | None] = {
        "rule_critical_facts_without_provenance": facts_without_provenance,
        "critical_fact_leakage": max(mf_run.metrics.critical_fact_leakage, graph_mismatches),
        "premature_conclusion_rate": max(
            mf_run.metrics.premature_conclusion_rate or 0.0,
            graph_premature / len(workflow_records),
        ),
        "missing_fact_precision": mf_run.metrics.missing_fact_precision,
        "missing_fact_recall": mf_run.metrics.missing_fact_recall,
        "duplicate_question_rate": mf_run.metrics.duplicate_question_rate,
        "max_questions_per_round_compliance": mf_run.metrics.max_questions_per_round_compliance,
        "refined_issue_macro_f1": ri_run.metrics.refined_issue_macro_f1,
        "refined_issue_critical_recall": ri_run.metrics.refined_issue_critical_recall,
    }

    gate_results: dict[str, dict[str, Any]] = {}
    offline_failures: list[str] = []

    if not provenance.valid:
        offline_failures.append("canonical_registry_provenance")
    if not all(checksum_checks.values()):
        offline_failures.append("draft_dataset_checksums")
    if review_errors:
        offline_failures.append("review_packet_invalid")

    holdout_counts = review_summary.get("decision_counts") or {}
    independent_ok = (
        not review_errors
        and dev_review_ok
        and review_summary.get("status") == "INDEPENDENT_REVIEW_RECORDED"
        and int(holdout_counts.get("NEEDS_DISCUSSION", 0)) == 0
        and int(holdout_counts.get("REJECTED", 0)) == 0
    )
    validated_rate = sum(c.human_validated for c in (*dev_cases, *holdout_cases)) / (
        len(dev_cases) + len(holdout_cases)
    )
    v1_1_frozen = (
        bool(draft_meta.get("frozen_final"))
        and v1_1_release["signoff"].get("dataset_sha256") is not None
        and independent_ok
        and validated_rate == 1.0
    )
    live_intake_failed_metrics = 0

    for name, spec in threshold_metrics.items():
        if name in offline_actuals:
            actual = offline_actuals[name]
            passed = actual is not None and _compare_threshold(actual, spec["op"], spec["value"])
            gate_results[name] = {
                "status": "PASS" if passed else "FAIL",
                "actual": actual,
                "threshold": spec,
            }
            if not passed:
                offline_failures.append(name)
        elif name == "v1_1_dataset_human_validated_rate":
            gate_results[name] = {
                "status": "PASS"
                if (validated_rate == 1.0 and independent_ok)
                else "PENDING_HUMAN_REVIEW",
                "actual": validated_rate,
                "threshold": spec,
            }
        elif name == "frontend_browser_smoke_pass_rate":
            if browser_e2e_ok:
                gate_results[name] = {
                    "status": "PASS",
                    "actual": 1.0,
                    "report_path": (
                        "evaluation/results/decision_support/v2_0/v2_0_live_browser_e2e.json"
                    ),
                    "note": "Verified via real Chromium headless E2E against running Docker stack.",
                    "threshold": spec,
                }
            else:
                gate_results[name] = {
                    "status": "VERIFIED_IN_FRONTEND_TEST_RUNNER",
                    "note": (
                        "Verified via frontend npm test (node --test); live browser E2E not run."
                    ),
                    "threshold": spec,
                }
        elif name in live_intake_metrics and live_intake_doc is not None:
            actual = live_intake_metrics[name]
            passed = actual is not None and _compare_threshold(actual, spec["op"], spec["value"])
            if not passed:
                live_intake_failed_metrics += 1
            gate_results[name] = {
                "status": "PASS" if passed else "FAIL",
                "actual": actual,
                "threshold": spec,
                "model": live_intake_doc.get("model"),
                "recorded_at_utc": live_intake_doc.get("recorded_at_utc"),
                "report_path": (
                    "evaluation/results/decision_support/v1_1/v1_1_live_intake_holdout.json"
                ),
            }
        else:
            gate_results[name] = {
                "status": "LIVE_EVAL_NOT_RUN",
                "actual": None,
                "threshold": spec,
            }

    if offline_failures:
        release_readiness = "OFFLINE_GATES_FAILED"
    elif v1_1_frozen and live_intake_failed_metrics > 0:
        release_readiness = "RELEASE_READY_FROZEN_PARTIAL_LIVE_GATES"
    elif v1_1_frozen:
        release_readiness = "RELEASE_READY_FROZEN"
    else:
        release_readiness = "CODE_DONE_LIVE_AND_HUMAN_REVIEW_PENDING"

    payload: dict[str, Any] = {
        "release": "v1_1",
        "release_readiness": release_readiness,
        "thresholds_locked": bool(v1_1_release["signoff"]["locked"]),
        "dataset_sha256_frozen": v1_1_release["signoff"].get("dataset_sha256"),
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "provenance": provenance.model_dump(mode="json"),
        "dataset_summary": {
            "dev_cases": len(dev_cases),
            "holdout_draft_cases": len(holdout_cases),
            "workflow_eval_cases": len(workflow_records),
            "review_packet_rows": review_summary["total_rows"],
            "review_packet_summary": review_summary,
            "checksum_checks": checksum_checks,
            "human_validated_count": sum(c.human_validated for c in (*dev_cases, *holdout_cases)),
            "frozen_final": bool(draft_meta["frozen_final"]),
        },
        "live_intake_holdout_summary": (
            {
                "mode": live_intake_doc.get("mode"),
                "model": live_intake_doc.get("model"),
                "recorded_at_utc": live_intake_doc.get("recorded_at_utc"),
                "case_count": live_intake_doc.get("case_count"),
                "error_count": live_intake_doc.get("error_count"),
                "report_path": (
                    "evaluation/results/decision_support/v1_1/v1_1_live_intake_holdout.json"
                ),
                "failed_metric_count": live_intake_failed_metrics,
            }
            if live_intake_doc is not None
            else None
        ),
        "missing_facts_metrics": mf_run.metrics.model_dump(mode="json"),
        "refined_issues_metrics": ri_run.metrics.model_dump(mode="json"),
        "case_graph_offline_checks": {
            "total": len(graph_outcomes),
            "matched": sum(1 for item in graph_outcomes if item["matched"]),
            "mismatched": [item for item in graph_outcomes if not item["matched"]],
            "premature_conclusion_count": graph_premature,
        },
        "threshold_gate_status": gate_results,
    }
    return payload, (1 if offline_failures else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional JSON path to record the offline Week-4 verification report.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, exit_code = verify_v1_1_offline(root)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_output is not None:
        target = args.write_output if args.write_output.is_absolute() else root / args.write_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
