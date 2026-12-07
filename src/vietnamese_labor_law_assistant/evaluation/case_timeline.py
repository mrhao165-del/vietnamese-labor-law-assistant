"""Offline deterministic Week-10 evaluator for Legal Timeline & calculator date gates."""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.api.case_repository import CaseRepository
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidenceToolName,
    build_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.timeline import (
    EVENT_TYPE_TO_PRIMARY_FACT_KEY,
    CaseEvent,
    CaseEventType,
    DatePrecision,
    TemporalConflictKind,
    build_timeline_from_events,
    detect_temporal_conflicts,
    extract_calculator_date,
    extract_timeline_events_from_text,
)


class Week10TimelineCategory(StrEnum):
    """Benchmark categories aligned with the four LOCKED Week-10 thresholds."""

    EXACT_EVENT_EXTRACTION = "EXACT_EVENT_EXTRACTION"
    AMBIGUOUS_AND_RELATIVE_BLOCK = "AMBIGUOUS_AND_RELATIVE_BLOCK"
    INFERRED_EVENT_GATE = "INFERRED_EVENT_GATE"
    TEMPORAL_CONFLICT_PRESERVATION = "TEMPORAL_CONFLICT_PRESERVATION"
    DURATION_NON_TRIGGER = "DURATION_NON_TRIGGER"


class _StrictTimelineEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExpectedTimelineEvent(_StrictTimelineEvalModel):
    """Ground-truth or secondary cross-turn event specification for offline evaluation."""

    event_type: CaseEventType
    date_value: str = Field(min_length=1, max_length=200)
    date_precision: DatePrecision
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT
    calculator_eligible: bool = False
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE
    source_ref: str = Field(default="user_message:eval-1", min_length=1, max_length=140)


class Week10TimelineEvalCase(_StrictTimelineEvalModel):
    """Single deterministic offline evaluation case for Week-10 Legal Timeline."""

    case_id: str = Field(min_length=1, max_length=64)
    category: Week10TimelineCategory
    source_text: str = Field(default="", max_length=4000)
    source_ref: str = Field(default="user_message:eval-1", min_length=1, max_length=140)
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT
    secondary_events: tuple[ExpectedTimelineEvent, ...] = ()
    contract_type_for_calculator: str | None = "FIXED_TERM"
    expected_events: tuple[ExpectedTimelineEvent, ...] = ()
    expected_conflict_kinds: tuple[TemporalConflictKind, ...] = ()
    check_db_persistence: bool = False
    description_vi: str = Field(min_length=1, max_length=500)
    frozen_final: bool = False


class Week10TimelineCaseOutcome(_StrictTimelineEvalModel):
    """Measured outcome for one Week-10 timeline scenario."""

    case_id: str
    category: Week10TimelineCategory
    passed: bool
    extracted_count: int = Field(ge=0)
    expected_count: int = Field(ge=0)
    precision_matches: int = Field(ge=0)
    precision_total: int = Field(ge=0)
    ambiguous_calculator_leaks: int = Field(ge=0)
    overwritten_conflicts: int = Field(ge=0)
    details: str


class Week10TimelineMetrics(_StrictTimelineEvalModel):
    """Aggregated Week-10 metrics enforcing the zero-denominator null rule."""

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    timeline_event_extraction_f1: float | None = None
    timeline_date_precision_accuracy: float | None = None
    ambiguous_date_in_calculator_count: int = Field(ge=0)
    silently_overwritten_temporal_conflicts: int = Field(ge=0)


class Week10TimelineEvalReport(_StrictTimelineEvalModel):
    """Full Week-10 offline evaluation result bundle."""

    metrics: Week10TimelineMetrics
    outcomes: list[Week10TimelineCaseOutcome]
    failures: list[str] = Field(default_factory=list)


def load_timeline_eval_cases(path: Path) -> list[Week10TimelineEvalCase]:
    """Load validated JSONL evaluation cases and enforce unique case IDs."""
    cases: list[Week10TimelineEvalCase] = []
    seen_ids: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        case = Week10TimelineEvalCase.model_validate_json(stripped)
        if case.case_id in seen_ids:
            raise ValueError(f"duplicate case_id in Week-10 timeline dataset: {case.case_id}")
        seen_ids.add(case.case_id)
        cases.append(case)
    return cases


def _expected_to_case_event(exp: ExpectedTimelineEvent, idx: int) -> CaseEvent:
    return CaseEvent(
        event_id=f"EVT-SEC-{idx:03d}",
        event_type=exp.event_type,
        date_value=exp.date_value,
        date_precision=exp.date_precision,
        source_type=exp.source_type,
        source_ref=exp.source_ref,
        source_span=SourceSpan(
            start_offset=0,
            end_offset=len(exp.date_value),
            text=exp.date_value,
        ),
        assertion_mode=exp.assertion_mode,
        verification_status=FactRevisionVerificationStatus.UNVERIFIED,
    )


def _events_to_contract_intake(
    events: Sequence[CaseEvent],
    *,
    contract_type_value: str,
) -> CaseIntakeResult:
    facts: list[CaseFact] = [
        CaseFact(
            fact_id="CF-EVAL-CT",
            fact_key="CONTRACT_TYPE",
            fact_type="ENUM",
            raw_value=contract_type_value,
            normalized_value=contract_type_value,
            assertion_mode=AssertionMode.EXPLICIT,
            verification_status=VerificationStatus.UNVERIFIED,
            source_type=SourceType.USER_MESSAGE,
            source_ref="user_message:eval-ct",
            source_span=SourceSpan(
                start_offset=0,
                end_offset=len(contract_type_value),
                text=contract_type_value,
            ),
        )
    ]
    fact_idx = 1
    for ev in events:
        if ev.event_type not in (
            CaseEventType.CONTRACT_START,
            CaseEventType.CONTRACT_END,
            CaseEventType.CONTRACT_SIGNED,
        ):
            continue
        fact_key = EVENT_TYPE_TO_PRIMARY_FACT_KEY[ev.event_type]
        fact_type = "DATE" if ev.date_precision is DatePrecision.EXACT else "TEMPORAL_EXPRESSION"
        raw_expr = ev.date_value
        facts.append(
            CaseFact(
                fact_id=f"CF-EVAL-{fact_idx}",
                fact_key=fact_key,
                fact_type=fact_type,
                raw_value=raw_expr,
                normalized_value=raw_expr,
                assertion_mode=ev.assertion_mode,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref=ev.source_ref
                if ev.source_ref.startswith("user_message:")
                else "user_message:eval-doc",
                source_span=SourceSpan(start_offset=0, end_offset=len(raw_expr), text=raw_expr),
            )
        )
        fact_idx += 1
    return CaseIntakeResult(
        facts=facts,
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )


def evaluate_timeline_cases(cases: Sequence[Week10TimelineEvalCase]) -> Week10TimelineEvalReport:
    """Run all deterministic timeline extraction, gate, and persistence checks."""
    outcomes: list[Week10TimelineCaseOutcome] = []
    failures: list[str] = []

    total_tp = 0
    total_fp = 0
    total_fn = 0
    precision_correct = 0
    precision_total = 0
    total_ambig_leaks = 0
    total_overwritten = 0

    for case in cases:
        case_errors: list[str] = []
        extracted = (
            extract_timeline_events_from_text(
                case.source_text,
                source_ref=case.source_ref,
                assertion_mode=case.assertion_mode,
            )
            if case.source_text.strip()
            else ()
        )

        # 1. Extraction TP/FP/FN + DatePrecision matching against primary expected events.
        unmatched_pred = list(extracted)
        case_tp = 0
        case_prec_correct = 0
        case_prec_total = 0
        for exp in case.expected_events:
            match_idx: int | None = None
            for idx, pred in enumerate(unmatched_pred):
                if pred.event_type is exp.event_type and pred.date_value == exp.date_value:
                    match_idx = idx
                    break
            if match_idx is None:
                for idx, pred in enumerate(unmatched_pred):
                    if pred.event_type is exp.event_type:
                        match_idx = idx
                        break
            if match_idx is not None:
                matched_pred = unmatched_pred.pop(match_idx)
                case_tp += 1
                case_prec_total += 1
                if matched_pred.date_precision is exp.date_precision:
                    case_prec_correct += 1
                else:
                    case_errors.append(
                        f"precision mismatch for {exp.event_type.value}: "
                        f"{matched_pred.date_precision.value} != {exp.date_precision.value}"
                    )
            else:
                case_errors.append(
                    f"missing expected event {exp.event_type.value} ({exp.date_value})"
                )

        case_fn = len(case.expected_events) - case_tp
        case_fp = len(unmatched_pred)
        if case_fp:
            extras = [f"{e.event_type.value}:{e.date_value}" for e in unmatched_pred]
            case_errors.append(f"unexpected extra events: {extras}")
        total_tp += case_tp
        total_fp += case_fp
        total_fn += case_fn
        precision_correct += case_prec_correct
        precision_total += case_prec_total

        # 2. Calculator gate verification (event-level and EvidencePlan end-to-end).
        secondary = tuple(
            _expected_to_case_event(item, idx)
            for idx, item in enumerate(case.secondary_events, start=1)
        )
        combined = (*extracted, *secondary)
        timeline = build_timeline_from_events(combined)

        case_leaks = 0
        for ev in timeline.events:
            calc_date = extract_calculator_date(ev)
            is_ambig_or_disputed = (
                ev.date_precision is not DatePrecision.EXACT
                or ev.assertion_mode is not AssertionMode.EXPLICIT
                or ev.verification_status is FactRevisionVerificationStatus.DISPUTED
                or ev.conflict_group_id is not None
            )
            if is_ambig_or_disputed and calc_date is not None:
                case_leaks += 1
                case_errors.append(f"ambiguous/disputed event entered calculator: {ev.event_id}")

        # Verify expected calculator_eligible flags on expected + secondary events.
        for exp in (*case.expected_events, *case.secondary_events):
            matching_tl = [
                ev
                for ev in timeline.events
                if ev.event_type is exp.event_type and ev.date_value == exp.date_value
            ]
            if matching_tl:
                actual_eligible = extract_calculator_date(matching_tl[0]) is not None
                if not exp.calculator_eligible and actual_eligible:
                    case_leaks += 1
                    case_errors.append(
                        f"ineligible event passed calculator gate: {exp.event_type.value}"
                    )
                elif exp.calculator_eligible and not actual_eligible:
                    case_errors.append(
                        f"eligible EXACT explicit event blocked: {exp.event_type.value}"
                    )

        # Verify EvidencePlan blocks non-eligible dates end-to-end.
        if case.contract_type_for_calculator is not None and any(
            ev.event_type in (CaseEventType.CONTRACT_START, CaseEventType.CONTRACT_END)
            for ev in timeline.events
        ):
            start_ok = CaseEventType.CONTRACT_START in timeline.calculator_ready_dates
            end_ok = CaseEventType.CONTRACT_END in timeline.calculator_ready_dates
            contract_intake = _events_to_contract_intake(
                timeline.events,
                contract_type_value=case.contract_type_for_calculator,
            )
            plan = build_evidence_plan(
                contract_intake,
                [
                    RefinedIssue(
                        issue_code=IssueCode.CONTRACT_TERM,
                        status=RefinedIssueStatus.ACTIVE,
                        rationale_code="TIMELINE_EVAL",
                    )
                ],
            )
            emitted_duration_calc = any(
                item.tool_name is EvidenceToolName.CALCULATE_CONTRACT_DURATION
                for item in plan.items
            )
            if not (start_ok and end_ok) and emitted_duration_calc:
                case_leaks += 1
                case_errors.append(
                    "build_evidence_plan emitted contract duration calculator despite gate block"
                )

        total_ambig_leaks += case_leaks

        # 3. Conflict preservation & SQLite CaseRepository check.
        case_overwritten = 0
        annotated, detected_conflicts = detect_temporal_conflicts(combined)
        if len(annotated) != len(combined):
            case_overwritten += 1
            case_errors.append(
                f"conflict detection dropped events: {len(annotated)} != {len(combined)}"
            )

        detected_kinds = {c.conflict_kind for c in detected_conflicts}
        missing_kinds = set(case.expected_conflict_kinds) - detected_kinds
        if missing_kinds:
            case_overwritten += 1
            case_errors.append(
                f"missing expected temporal conflicts: {sorted(k.value for k in missing_kinds)}"
            )

        if case.expected_conflict_kinds:
            for c in detected_conflicts:
                if c.conflict_kind in case.expected_conflict_kinds:
                    involved = [ev for ev in annotated if ev.event_id in c.event_ids]
                    if any(
                        ev.verification_status is not FactRevisionVerificationStatus.DISPUTED
                        for ev in involved
                    ):
                        case_overwritten += 1
                        case_errors.append(
                            f"conflicting events not marked DISPUTED for {c.conflict_group_id}"
                        )

        if case.check_db_persistence and combined:
            with tempfile.TemporaryDirectory() as tmpdir:
                repo = CaseRepository(Path(tmpdir) / "eval_timeline.sqlite3")
                repo.initialize()
                persisted_case = repo.create_case(f"Eval {case.case_id}")
                repo.sync_case_events(persisted_case.id, combined)
                persisted_tl = repo.get_case_timeline(persisted_case.id)
                if len(persisted_tl.events) < len(combined):
                    case_overwritten += 1
                    case_errors.append(
                        "CaseRepository silently dropped conflicting events during sync/read"
                    )
                persisted_kinds = {c.conflict_kind for c in persisted_tl.conflicts}
                missing_db_kinds = {k.value for k in case.expected_conflict_kinds} - persisted_kinds
                if missing_db_kinds:
                    case_overwritten += 1
                    case_errors.append(
                        f"CaseRepository lost conflict kinds on read: {sorted(missing_db_kinds)}"
                    )

        total_overwritten += case_overwritten
        case_passed = not case_errors
        if not case_passed:
            failures.append(f"{case.case_id}: {'; '.join(case_errors)}")

        outcomes.append(
            Week10TimelineCaseOutcome(
                case_id=case.case_id,
                category=case.category,
                passed=case_passed,
                extracted_count=len(extracted),
                expected_count=len(case.expected_events),
                precision_matches=case_prec_correct,
                precision_total=case_prec_total,
                ambiguous_calculator_leaks=case_leaks,
                overwritten_conflicts=case_overwritten,
                details="PASS" if case_passed else "; ".join(case_errors),
            )
        )

    f1_denom = 2 * total_tp + total_fp + total_fn
    extraction_f1 = round((2 * total_tp) / f1_denom, 4) if f1_denom > 0 else None
    precision_acc = round(precision_correct / precision_total, 4) if precision_total > 0 else None

    return Week10TimelineEvalReport(
        metrics=Week10TimelineMetrics(
            total_cases=len(cases),
            passed_cases=sum(1 for item in outcomes if item.passed),
            timeline_event_extraction_f1=extraction_f1,
            timeline_date_precision_accuracy=precision_acc,
            ambiguous_date_in_calculator_count=total_ambig_leaks,
            silently_overwritten_temporal_conflicts=total_overwritten,
        ),
        outcomes=outcomes,
        failures=failures,
    )
