"""Aggregate Release v1.3 threshold verification across Weeks 9, 10, 11, and 12 (17 gates)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

_WEEK_REPORT_FILES: dict[int, str] = {
    9: "evaluation/results/decision_support/v1_3/week9_case_memory_verification.json",
    10: "evaluation/results/decision_support/v1_3/week10_timeline_verification.json",
    11: "evaluation/results/decision_support/v1_3/week11_document_analysis_verification.json",
    12: "evaluation/results/decision_support/v1_3/week12_contract_calculator_verification.json",
}


def build_v1_3_release_summary(root: Path) -> tuple[dict[str, Any], int]:
    """Verify all 17 LOCKED releases.v1_3 thresholds and record deployment profiles."""
    registry = json.loads(
        (root / "docs/decision_support/thresholds_registry.json").read_text(encoding="utf-8")
    )
    v1_3 = registry["releases"]["v1_3"]
    metrics_spec: dict[str, dict[str, Any]] = v1_3["metrics"]

    week_reports: dict[int, dict[str, Any]] = {}
    offline_failures: list[str] = []

    for week_num, rel_path in _WEEK_REPORT_FILES.items():
        report_path = root / rel_path
        if not report_path.is_file():
            offline_failures.append(f"missing_week_report:week{week_num}:{rel_path}")
            continue
        doc = json.loads(report_path.read_text(encoding="utf-8"))
        week_reports[week_num] = doc
        if not bool(doc.get("offline_checks_passed")):
            offline_failures.append(f"week{week_num}_offline_failed")

    combined_gates: dict[str, dict[str, Any]] = {}
    for metric_name, spec in metrics_spec.items():
        matched_entry: dict[str, Any] | None = None
        source_week: int | None = None
        for week_num in (9, 10, 11, 12):
            doc = week_reports.get(week_num)
            if doc is None:
                continue
            gate = (doc.get("gate_results") or {}).get(metric_name)
            if isinstance(gate, dict) and gate.get("status") in {"PASS", "FAIL"}:
                matched_entry = gate
                source_week = week_num
                break

        if matched_entry is None:
            offline_failures.append(f"missing_gate_result:{metric_name}")
            combined_gates[metric_name] = {
                "status": "MISSING",
                "actual": None,
                "threshold": spec,
            }
        else:
            if matched_entry["status"] != "PASS":
                offline_failures.append(f"gate_failed:{metric_name}")
            combined_gates[metric_name] = {
                "status": matched_entry["status"],
                "actual": matched_entry.get("actual"),
                "threshold": spec,
                "verified_in_week": source_week,
            }

    total_gates = len(metrics_spec)
    passed_count = sum(1 for entry in combined_gates.values() if entry["status"] == "PASS")
    dataset_frozen = bool(week_reports) and all(
        bool(doc.get("frozen_final")) for doc in week_reports.values()
    )
    if offline_failures:
        release_readiness = "OFFLINE_GATES_FAILED"
    elif dataset_frozen and v1_3["signoff"].get("dataset_sha256") is not None:
        release_readiness = "RELEASE_READY_FROZEN"
    else:
        release_readiness = "OFFLINE_GATES_PASS_HUMAN_REVIEW_AND_HOLDOUT_FREEZE_PENDING"

    total_draft_cases = sum(
        int((doc.get("metrics") or {}).get("total_cases") or 0) for doc in week_reports.values()
    )
    passed_draft_cases = sum(
        int((doc.get("metrics") or {}).get("passed_cases") or 0) for doc in week_reports.values()
    )

    summary = {
        "release": "v1_3",
        "release_readiness": release_readiness,
        "thresholds_locked": bool(v1_3["signoff"]["locked"]),
        "threshold_lock_commit_sha": v1_3["signoff"]["lock_commit_sha"],
        "frozen_final": dataset_frozen,
        "dataset_sha256_frozen": v1_3["signoff"]["dataset_sha256"],
        "offline_gates_passed_count": passed_count,
        "offline_gates_total": total_gates,
        "offline_checks_passed": not offline_failures,
        "offline_failures": offline_failures,
        "draft_cases_total": total_draft_cases,
        "draft_cases_passed": passed_draft_cases,
        "deployment_profiles": {
            "local": {
                "status": "SUPPORTED_OFFLINE_AND_LOCAL_UI",
                "upload_enabled": True,
                "ownership_header_required_for_case_analysis": False,
                "retention_cleanup": "enabled",
                "note": "Single-user local deployment with 12-layer DOCX/PDF security checks.",
            },
            "public": {
                "status": "FAIL_CLOSED_PENDING_WEEK15_AUTH_AND_RATE_LIMIT",
                "upload_enabled": False,
                "upload_rejection_code": "403 PUBLIC_UPLOAD_DISABLED",
                "ownership_header_required_for_case_analysis": True,
                "note": (
                    "Document upload intentionally blocked on public profile until Week 15 "
                    "authentication, authorization, and rate limiting land."
                ),
            },
        },
        "pending_external_verification": [
            (
                "Independent human legal review of all 102 draft v1.3 cases "
                "before freezing dataset_sha256"
            ),
            "Live browser E2E smoke test on running Docker CPU stack (frontend + API + SQLite)",
        ],
        "source_reports": {f"week{w}": path for w, path in _WEEK_REPORT_FILES.items()},
        "threshold_gate_status": combined_gates,
    }
    return summary, (0 if not offline_failures else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        "--write-output",
        dest="output",
        type=Path,
        default=Path("evaluation/results/decision_support/v1_3/v1_3_release_summary.json"),
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    summary, code = build_v1_3_release_summary(root)
    output_path = args.output if args.output.is_absolute() else root / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(summary, indent=2, ensure_ascii=False)
    output_path.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
