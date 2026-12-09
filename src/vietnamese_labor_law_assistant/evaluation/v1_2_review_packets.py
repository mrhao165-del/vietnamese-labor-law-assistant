"""Generate and cross-check Release v1.2 draft review packets (Weeks 5-8).

This module preserves the separation between:
1. Automated AI canonical cross-check outputs (`v1_2_ai_pre_review_packet.csv`)
2. Official blank independent human review worksheets (`v1_2_independent_review_packet.csv`)

It never auto-populates independent human review signatures or freezes holdout hashes.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.rules import default_decision_rule_registry
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.ingestion.identifiers import calculate_file_sha256

from .case_decision_rules import load_decision_rule_eval_cases
from .case_evidence_plan import load_evidence_plan_eval_cases
from .case_guardrail_v2 import load_guardrail_v2_eval_cases
from .case_options_whatif import load_options_whatif_eval_cases
from .review_policy import (
    HUMAN_DECISIONS,
    independent_human_review_errors,
    reviewer_is_independent_human,
)

DEFAULT_V1_2_DATASET_DIR = Path("data/evaluation/decision_support/v1_2")

AI_PRE_REVIEW_LABEL = (
    "AI assistant (automated canonical cross-check - NOT independent human review)"
)

INDEPENDENT_PACKET_FILENAME = "v1_2_independent_review_packet.csv"
AI_PACKET_FILENAME = "v1_2_ai_pre_review_packet.csv"
METADATA_FILENAME = "metadata.json"

INDEPENDENT_PACKET_HEADER: tuple[str, ...] = (
    "review_id",
    "week",
    "dataset_file",
    "case_id",
    "category",
    "tags",
    "referenced_rule_ids",
    "referenced_chunk_ids",
    "expected_summary",
    "notes",
    "human_decision",
    "reviewer_name",
    "reviewer_role",
    "reviewed_at",
    "evidence_note",
)
REVIEW_COLUMNS: tuple[str, ...] = (
    "human_decision",
    "reviewer_name",
    "reviewer_role",
    "reviewed_at",
    "evidence_note",
)

AI_PACKET_HEADER: tuple[str, ...] = (
    "pre_review_id",
    "week",
    "dataset_file",
    "case_id",
    "category",
    "tags",
    "canonical_chunks_checked",
    "canonical_chunks_valid",
    "adversarial_negative_refs",
    "rules_checked",
    "rules_valid",
    "ai_pre_review_status",
    "ai_reviewer_label",
    "checked_at_utc",
    "ai_cross_check_note",
)

V1_2_DATASET_SPECS: tuple[tuple[int, str, Callable[[Path], Sequence[Any]]], ...] = (
    (5, "week5_evidence_plan_cases.jsonl", load_evidence_plan_eval_cases),
    (6, "week6_decision_rules_cases.jsonl", load_decision_rule_eval_cases),
    (7, "week7_guardrail_v2_cases.jsonl", load_guardrail_v2_eval_cases),
    (8, "week8_options_whatif_cases.jsonl", load_options_whatif_eval_cases),
)

_ADVERSARIAL_MARKERS: tuple[str, ...] = (
    "adversarial",
    "mismatch",
    "missing",
    "invalid",
    "spoof",
    "not_found",
    "version_compatibility",
    "unsupported",
)


def _is_expected_negative_case(raw_row: Mapping[str, Any]) -> bool:
    if bool(raw_row.get("expected_has_provenance_issues")):
        return True
    if int(raw_row.get("expected_incompatible_count") or 0) > 0:
        return True
    if raw_row.get("adversarial_claim") is not None:
        return True
    cat = str(raw_row.get("category") or "").casefold()
    tags = [str(tag).casefold() for tag in (raw_row.get("tags") or [])]
    return any(marker in cat for marker in _ADVERSARIAL_MARKERS) or any(
        any(marker in tag for marker in _ADVERSARIAL_MARKERS) for tag in tags
    )


def _collect_case_references(
    raw_row: Mapping[str, Any],
) -> tuple[list[str], list[tuple[str, str | None]], list[str]]:
    chunks_seen: list[str] = []
    chunk_sha_pairs: list[tuple[str, str | None]] = []
    rules_seen: list[str] = []

    def add_chunk(cid: str, sha: str | None = None) -> None:
        if cid not in chunks_seen:
            chunks_seen.append(cid)
        chunk_sha_pairs.append((cid, sha))

    def add_rule(rid: str) -> None:
        if rid not in rules_seen:
            rules_seen.append(rid)

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            cid_single = obj.get("chunk_id") or obj.get("source_chunk_id")
            if isinstance(cid_single, str) and cid_single.strip():
                sha_raw = obj.get("content_sha256")
                sha = sha_raw if isinstance(sha_raw, str) and sha_raw.strip() else None
                add_chunk(cid_single.strip(), sha)
            for list_key in (
                "retrieved_chunk_ids",
                "evidence_chunk_ids",
                "legal_basis_chunk_ids",
                "legal_chunk_ids",
                "linked_chunk_ids",
                "source_chunk_ids",
            ):
                values = obj.get(list_key)
                if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                    for item in values:
                        if isinstance(item, str) and item.strip():
                            add_chunk(item.strip(), None)
            rule_single = obj.get("rule_id")
            if isinstance(rule_single, str) and rule_single.startswith("DS_"):
                add_rule(rule_single)
            for rlist_key in ("expected_rule_ids", "expected_override_rule_ids", "linked_rule_ids"):
                values = obj.get(rlist_key)
                if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                    for item in values:
                        if isinstance(item, str) and item.startswith("DS_"):
                            add_rule(item)
            for val in obj.values():
                walk(val)
        elif isinstance(obj, Sequence) and not isinstance(obj, (str, bytes)):
            for item in obj:
                walk(item)

    walk(raw_row)
    return chunks_seen, chunk_sha_pairs, rules_seen


def _summarize_expected(week: int, raw_row: Mapping[str, Any]) -> str:
    if week == 5:
        tools = raw_row.get("expected_tools") or []
        dropped = raw_row.get("expected_dropped_count")
        skipped = raw_row.get("expected_skipped_reasons") or []
        return f"tools={tools}; dropped={dropped}; skipped={skipped}"
    if week == 6:
        rules = raw_row.get("expected_rule_ids") or []
        outcomes = raw_row.get("expected_outcome_codes") or []
        incompat = raw_row.get("expected_incompatible_count", 0)
        return f"rules={rules}; outcomes={outcomes}; incompatible={incompat}"
    if week == 7:
        status = raw_row.get("expected_overall_status")
        released = raw_row.get("expected_released_claim_ids") or []
        prov = bool(raw_row.get("expected_has_provenance_issues"))
        return f"status={status}; released={released}; provenance_issues={prov}"
    rules = raw_row.get("expected_rule_ids") or []
    opt_exact = raw_row.get("expected_exact_option_count")
    opt_min = raw_row.get("expected_min_option_count")
    ov_rules = raw_row.get("expected_override_rule_ids") or []
    return f"rules={rules}; exact_opts={opt_exact}; min_opts={opt_min}; override_rules={ov_rules}"


def _render_csv(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _load_live_evaluation_block(live_benchmark_path: Path | None) -> dict[str, Any]:
    if live_benchmark_path is None or not live_benchmark_path.is_file():
        return {
            "status": "LIVE_EVAL_NOT_RUN",
            "reason": "No opt-in live CPU LLM benchmark artefact recorded yet.",
        }
    payload = json.loads(live_benchmark_path.read_text(encoding="utf-8"))
    return {
        "status": str(payload.get("status", "UNKNOWN")),
        "mode": payload.get("mode"),
        "model": payload.get("model"),
        "recorded_at_utc": payload.get("recorded_at_utc"),
        "sample_count": payload.get("sample_count"),
        "failed_turn_count": payload.get("failed_turn_count"),
        "overall_case_analysis": payload.get("overall_case_analysis"),
        "full_pipeline_only": payload.get("full_pipeline_only"),
        "artifact_path": "evaluation/results/decision_support/v1_2/v1_2_live_cpu_benchmark.json",
    }


def _display_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _load_existing_review_columns(
    path: Path,
) -> dict[tuple[str, str], tuple[str, str, str, str, str]]:
    if not path.is_file():
        return {}
    preserved: dict[tuple[str, str], tuple[str, str, str, str, str]] = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        for raw_row in csv.DictReader(handle):
            review_id = (raw_row.get("review_id") or "").strip()
            case_id = (raw_row.get("case_id") or "").strip()
            if review_id and case_id:
                preserved[(review_id, case_id)] = (
                    raw_row.get("human_decision") or "",
                    raw_row.get("reviewer_name") or "",
                    raw_row.get("reviewer_role") or "",
                    raw_row.get("reviewed_at") or "",
                    raw_row.get("evidence_note") or "",
                )
    return preserved


def summarize_v1_2_review_packet(rows: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """Validate and summarize recorded review columns across the 100-row v1_2 worksheet."""
    total_rows = len(rows)
    if total_rows == 0:
        raise ValueError("v1_2 review packet contains no rows")

    blank_rows = 0
    filled_rows = 0
    independent_valid_rows = 0
    project_author_rows = 0
    decision_counts: dict[str, int] = {}

    for index, raw_row in enumerate(rows, start=1):
        row = {key: (value or "") for key, value in raw_row.items() if key is not None}
        review_id = row.get("review_id", "").strip() or f"row-{index}"
        if all(not row.get(col, "").strip() for col in REVIEW_COLUMNS):
            blank_rows += 1
            continue

        filled_rows += 1
        for col in REVIEW_COLUMNS:
            if not row.get(col, "").strip():
                raise ValueError(f"{review_id}: {col} is required")

        decision = row["human_decision"].strip().upper()
        if decision not in HUMAN_DECISIONS:
            raise ValueError(
                f"{review_id}: human_decision must be one of {sorted(HUMAN_DECISIONS)}"
            )
        decision_counts[decision] = decision_counts.get(decision, 0) + 1

        if not reviewer_is_independent_human(row["reviewer_name"]):
            raise ValueError(f"{review_id}: reviewer_name identifies AI/machine review")

        try:
            datetime.fromisoformat(row["reviewed_at"].strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{review_id}: reviewed_at must use ISO-8601 format") from exc

        if independent_human_review_errors(row):
            project_author_rows += 1
        else:
            independent_valid_rows += 1

    if filled_rows == 0:
        status = "BLANK_PENDING_REVIEW"
    elif independent_valid_rows == total_rows:
        status = "INDEPENDENT_REVIEW_RECORDED"
    elif filled_rows == total_rows and project_author_rows > 0:
        status = "PROJECT_AUTHOR_PRE_REVIEWED_PENDING_INDEPENDENT_REVIEW"
    else:
        status = "PARTIALLY_REVIEWED"

    return {
        "status": status,
        "total_rows": total_rows,
        "blank_rows": blank_rows,
        "filled_rows": filled_rows,
        "independent_valid_rows": independent_valid_rows,
        "project_author_rows": project_author_rows,
        "decision_counts": dict(sorted(decision_counts.items())),
    }


def generate_v1_2_review_packets(
    v1_2_dir: Path,
    *,
    canonical_path: Path = CANONICAL_CLAUSES_PATH,
    live_benchmark_path: Path | None = None,
    check_only: bool = False,
    checked_at_utc: str | None = None,
) -> dict[str, Any]:
    """Cross-check Weeks 5-8 draft JSONLs and emit blank review + AI pre-review packets."""
    canonical = CanonicalSourceRegistry(canonical_path)
    rule_ids = {rule.rule_id for rule in default_decision_rule_registry().rules}
    if checked_at_utc is not None:
        timestamp = checked_at_utc
    elif check_only and (v1_2_dir / AI_PACKET_FILENAME).is_file():
        with (v1_2_dir / AI_PACKET_FILENAME).open("r", encoding="utf-8", newline="") as handle:
            first_row = next(csv.DictReader(handle), None)
        existing_ts = (first_row or {}).get("checked_at_utc", "").strip()
        timestamp = existing_ts or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    root = Path.cwd().resolve()
    existing_reviews = _load_existing_review_columns(v1_2_dir / INDEPENDENT_PACKET_FILENAME)

    independent_rows: list[list[Any]] = []
    ind_dict_rows: list[dict[str, str]] = []
    ai_rows: list[list[Any]] = []
    dataset_entries: list[dict[str, Any]] = []
    non_adversarial_errors: list[str] = []
    passed_cases = 0
    adversarial_cases = 0
    flagged_cases = 0
    row_index = 1

    for week, filename, loader in V1_2_DATASET_SPECS:
        dataset_path = v1_2_dir / filename
        # Validate schema cleanly using the authoritative typed evaluator loader first.
        loaded_models = loader(dataset_path)
        raw_rows = [
            json.loads(line)
            for line in dataset_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if len(loaded_models) != len(raw_rows):
            raise ValueError(f"Line/model count mismatch in {dataset_path}")

        file_sha = calculate_file_sha256(dataset_path)
        file_frozen = any(bool(row.get("frozen_final")) for row in raw_rows)
        dataset_entries.append(
            {
                "week": week,
                "filename": filename,
                "case_count": len(raw_rows),
                "frozen_final": file_frozen,
                "sha256": file_sha,
            }
        )

        for raw_row in raw_rows:
            case_id = str(raw_row["case_id"])
            category = str(raw_row.get("category") or f"week{week}_draft")
            tags_str = ";".join(str(t) for t in (raw_row.get("tags") or []))
            notes = str(raw_row.get("notes") or "")
            chunks_seen, chunk_sha_pairs, rules_seen = _collect_case_references(raw_row)
            negative_expected = _is_expected_negative_case(raw_row)

            chunks_valid = 0
            negative_ref_count = 0
            bad_chunk_notes: list[str] = []
            for cid, expected_sha in chunk_sha_pairs:
                rec = canonical.get(cid)
                is_valid = rec is not None and (
                    expected_sha is None or rec.content_sha256 == expected_sha
                )
                if is_valid:
                    chunks_valid += 1
                elif negative_expected:
                    negative_ref_count += 1
                else:
                    bad_chunk_notes.append(f"invalid_chunk_or_sha:{cid}")

            rules_valid = 0
            bad_rule_notes: list[str] = []
            for rid in rules_seen:
                if rid in rule_ids:
                    rules_valid += 1
                elif negative_expected:
                    negative_ref_count += 1
                else:
                    bad_rule_notes.append(f"unknown_rule:{rid}")

            case_errors = bad_chunk_notes + bad_rule_notes
            if case_errors:
                ai_status = "REVIEW_REQUIRED"
                flagged_cases += 1
                non_adversarial_errors.extend(f"{case_id}:{err}" for err in case_errors)
                cross_note = (
                    "AI canonical cross-check flagged non-adversarial mismatches: "
                    + ", ".join(case_errors)
                )
            elif negative_ref_count > 0 or negative_expected:
                ai_status = "EXPECTED_ADVERSARIAL_NEGATIVE_REF"
                adversarial_cases += 1
                cross_note = (
                    "AI automated canonical cross-check: expected negative/adversarial fixture "
                    f"(valid_chunk_refs={chunks_valid}, negative_refs={negative_ref_count}, "
                    f"rules_valid={rules_valid}/{len(rules_seen)}). NOT independent human review."
                )
            else:
                ai_status = "PASS_CANONICAL_CROSS_CHECK"
                passed_cases += 1
                cross_note = (
                    "AI automated canonical cross-check passed "
                    f"(chunks_valid={chunks_valid}/{len(chunk_sha_pairs)}, "
                    f"rules_valid={rules_valid}/{len(rules_seen)}). NOT independent human review."
                )

            review_id = f"V12-HR-{row_index:03d}"
            ai_id = f"V12-AI-{row_index:03d}"
            review_values = existing_reviews.get((review_id, case_id), ("", "", "", "", ""))
            ind_row_values = [
                review_id,
                week,
                filename,
                case_id,
                category,
                tags_str,
                ";".join(rules_seen),
                ";".join(chunks_seen),
                _summarize_expected(week, raw_row),
                notes,
                *review_values,
            ]
            independent_rows.append(ind_row_values)
            ind_dict_rows.append(
                dict(
                    zip(
                        INDEPENDENT_PACKET_HEADER,
                        (str(value) for value in ind_row_values),
                        strict=True,
                    )
                )
            )
            ai_rows.append(
                [
                    ai_id,
                    week,
                    filename,
                    case_id,
                    category,
                    tags_str,
                    len(chunk_sha_pairs),
                    chunks_valid,
                    negative_ref_count,
                    len(rules_seen),
                    rules_valid,
                    ai_status,
                    AI_PRE_REVIEW_LABEL,
                    timestamp,
                    cross_note,
                ]
            )
            row_index += 1

    review_summary = summarize_v1_2_review_packet(ind_dict_rows)
    review_status_map = {
        "BLANK_PENDING_REVIEW": "AI_PRE_REVIEWED_PENDING_INDEPENDENT_HUMAN_REVIEW",
        "PROJECT_AUTHOR_PRE_REVIEWED_PENDING_INDEPENDENT_REVIEW": (
            "PROJECT_AUTHOR_PRE_REVIEWED_PENDING_INDEPENDENT_REVIEW"
        ),
        "INDEPENDENT_REVIEW_RECORDED": "INDEPENDENT_HUMAN_REVIEW_RECORDED_READY_FOR_FREEZE",
        "PARTIALLY_REVIEWED": "PARTIALLY_REVIEWED_PENDING_INDEPENDENT_REVIEW",
    }
    review_status = review_status_map[review_summary["status"]]
    if review_summary["status"] == "BLANK_PENDING_REVIEW":
        ai_note = (
            "AI canonical cross-check verifies chunk/rule/SHA-256 consistency only; all 100 "
            "official independent human review rows remain blank pending external review."
        )
    elif review_summary["independent_valid_rows"] == 0:
        ai_note = (
            "AI canonical cross-check verifies chunk/rule/SHA-256 consistency only; official "
            "review worksheet reflects project-author pre-review only (0 independent external "
            "human reviews recorded)."
        )
    else:
        ai_note = (
            "AI canonical cross-check verifies chunk/rule/SHA-256 consistency only; independent "
            "human review counts are tracked separately in review_packet_summary."
        )

    independent_csv_text = _render_csv(INDEPENDENT_PACKET_HEADER, independent_rows)
    ai_csv_text = _render_csv(AI_PACKET_HEADER, ai_rows)

    ind_path = v1_2_dir / INDEPENDENT_PACKET_FILENAME
    ai_path = v1_2_dir / AI_PACKET_FILENAME
    meta_path = v1_2_dir / METADATA_FILENAME

    bundle_manifest_lines = "".join(
        f"{entry['filename']}:{entry['sha256']}\n" for entry in dataset_entries
    )
    draft_bundle_sha256 = hashlib.sha256(bundle_manifest_lines.encode("utf-8")).hexdigest()
    ind_sha256 = hashlib.sha256(independent_csv_text.encode("utf-8")).hexdigest()
    ai_sha256 = hashlib.sha256(ai_csv_text.encode("utf-8")).hexdigest()

    decision_counts = review_summary.get("decision_counts") or {}
    is_independently_reviewed = (
        review_summary["status"] == "INDEPENDENT_REVIEW_RECORDED"
        and int(decision_counts.get("NEEDS_DISCUSSION", 0)) == 0
        and int(decision_counts.get("REJECTED", 0)) == 0
    )
    all_rows_frozen = bool(dataset_entries) and all(
        bool(entry["frozen_final"]) for entry in dataset_entries
    )
    fully_frozen = all_rows_frozen and is_independently_reviewed

    metadata = {
        "dataset_id": "v1_2_decision_support" if fully_frozen else "v1_2_decision_support_draft",
        "dataset_version": "v1_2" if fully_frozen else "v1_2_draft",
        "purpose": (
            "Weeks 5-8 frozen human-validated evaluation cases covering EvidencePlan, "
            "DecisionRules, Guardrail v2, DecisionOptions, and Controlled What-If."
            if fully_frozen
            else "Weeks 5-8 unfrozen evaluation cases covering EvidencePlan, DecisionRules, "
            "Guardrail v2, DecisionOptions, and Controlled What-If awaiting independent human "
            "review."
        ),
        "frozen_final": fully_frozen,
        "human_validated": is_independently_reviewed,
        "review_status": (
            "FROZEN_FINAL_INDEPENDENT_HUMAN_VALIDATED" if fully_frozen else review_status
        ),
        "dataset_sha256": draft_bundle_sha256 if fully_frozen else None,
        "draft_bundle_sha256": draft_bundle_sha256,
        "total_case_count": len(independent_rows),
        "datasets": dataset_entries,
        "independent_review_packet_path": _display_path(ind_path, root),
        "independent_review_packet_sha256": ind_sha256,
        "ai_pre_review_packet_path": _display_path(ai_path, root),
        "ai_pre_review_packet_sha256": ai_sha256,
        "source_chunks_sha256": calculate_file_sha256(canonical_path),
        "review_packet_summary": review_summary,
        "ai_pre_review_summary": {
            "total_cases": len(ai_rows),
            "passed_cases": passed_cases,
            "adversarial_negative_cases": adversarial_cases,
            "flagged_cases": flagged_cases,
            "non_adversarial_errors": non_adversarial_errors,
            "independent_human_validated_cases": review_summary["independent_valid_rows"],
            "note": ai_note,
        },
        "record_requirements": [
            (
                "Week 5: EvidencePlan dedup, calculator-first order, tight budget, and "
                "adversarial blocking"
            ),
            (
                "Week 6: all 16 REVIEWED_ACTIVE Article 20/35 rules, zero-LLM application, and "
                "v2.0 compatibility"
            ),
            (
                "Week 7: all 6 ClaimKinds, 5 ProvenanceRef trust domains, and zero unsupported "
                "APPLICATION leaks"
            ),
            "Week 8: 16/16 option rule templates, Controlled What-If isolation, overclaim blocking",
        ],
        "live_evaluation": _load_live_evaluation_block(live_benchmark_path),
    }
    meta_text = json.dumps(metadata, indent=2, ensure_ascii=False) + "\n"

    if check_only:
        for path, expected_text in (
            (ind_path, independent_csv_text),
            (ai_path, ai_csv_text),
            (meta_path, meta_text),
        ):
            if not path.is_file():
                raise ValueError(f"missing v1_2 review artifact: {path}")
            if path.read_text(encoding="utf-8") != expected_text:
                raise ValueError(f"stale v1_2 review artifact: {path}")
        return metadata

    v1_2_dir.mkdir(parents=True, exist_ok=True)
    ind_path.write_text(independent_csv_text, encoding="utf-8", newline="\n")
    ai_path.write_text(ai_csv_text, encoding="utf-8", newline="\n")
    meta_path.write_text(meta_text, encoding="utf-8", newline="\n")
    return metadata
