"""Deterministic Week-5 evidence planning, deduplication, and validation contracts."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    ARTICLE_35_2_NO_NOTICE_CASES,
    INDEFINITE_CONTRACT_VALUES,
    EvidenceRequirement,
    IssueDefinition,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
)
from vietnamese_labor_law_assistant.decision_support.policies import (
    CALCULATOR_TOOL_NAMES,
    RETRIEVAL_TOOL_NAMES,
    CaseAnalysisPolicy,
    EvidenceToolName,
    ToolScalar,
)
from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseEventType,
    TemporalConflictKind,
    TimelineGateReason,
    build_timeline_from_facts,
    resolve_calculator_date_for_event,
)

NOTICE_CONTRACT_TYPES: frozenset[str] = frozenset(
    {
        "INDEFINITE",
        "FIXED_TERM_12_TO_36_MONTHS",
        "FIXED_TERM_UNDER_12_MONTHS",
    }
)
DURATION_CONTRACT_TYPES: frozenset[str] = frozenset({"INDEFINITE", "FIXED_TERM"})
NOTICE_SPECIAL_CASES: frozenset[str] = frozenset(
    {
        "NONE",
        *ARTICLE_35_2_NO_NOTICE_CASES,
        "SPECIAL_OCCUPATION_EXTERNAL_REGULATION",
    }
)
EMPLOYEE_ROLES: frozenset[str] = frozenset({"STANDARD", "SPECIAL_OCCUPATION"})

_FIXED_TERM_ALIASES: frozenset[str] = frozenset(
    {
        "fixed_term",
        "xác định thời hạn",
        "hợp đồng xác định thời hạn",
        "hợp đồng lao động xác định thời hạn",
    }
)
FIXED_TERM_ALIASES = _FIXED_TERM_ALIASES
_FIXED_12_36_ALIASES: frozenset[str] = frozenset({"fixed_term_12_to_36_months"})
FIXED_12_36_ALIASES = _FIXED_12_36_ALIASES
_FIXED_UNDER_12_ALIASES: frozenset[str] = frozenset({"fixed_term_under_12_months"})
FIXED_UNDER_12_ALIASES = _FIXED_UNDER_12_ALIASES
_INDEFINITE_FOLDED: frozenset[str] = frozenset(v.casefold() for v in INDEFINITE_CONTRACT_VALUES)
INDEFINITE_FOLDED = _INDEFINITE_FOLDED
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTHS_RE = re.compile(r"^(\d{1,3})\s*tháng$", re.IGNORECASE)
_YEARS_RE = re.compile(r"^(\d{1,2})\s*năm$", re.IGNORECASE)
_WAGE_DELAY_KEYS: tuple[str, ...] = ("UNPAID_WAGES_AMOUNT", "UNPAID_WAGES_DURATION")


class _StrictPlanModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceItemKind(StrEnum):
    """Typed step kind within a deterministic EvidencePlan."""

    ARTICLE_LOOKUP = "ARTICLE_LOOKUP"
    CLAUSE_LOOKUP = "CLAUSE_LOOKUP"
    HYBRID_SEARCH = "HYBRID_SEARCH"
    CALCULATOR = "CALCULATOR"


class QueryExpansionSuggestion(_StrictPlanModel):
    """Optional caller/LLM search suggestion strictly constrained to search_labor_law."""

    issue_code: IssueCode
    query: str = Field(min_length=1, max_length=400)
    top_k: int = Field(default=5, ge=1, le=10)
    article_number: int | None = Field(default=None, gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    reason_code: str = Field(default="OPTIONAL_QUERY_EXPANSION", min_length=1, max_length=80)
    requested_tool_name: str = Field(default="search_labor_law", min_length=1, max_length=80)

    @field_validator("query")
    @classmethod
    def require_non_blank_query(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("query expansion text must not be blank")
        return stripped


class EvidencePlanItem(_StrictPlanModel):
    """Single deduplicated, budget-validated MCP tool request in a Case-Analysis plan."""

    item_id: str = Field(pattern=r"^EVI-\d{3}$")
    issue_code: IssueCode
    benefiting_issue_codes: tuple[IssueCode, ...] = ()
    source_evidence_ids: tuple[str, ...] = ()
    expected_chunk_ids: tuple[str, ...] = ()
    kind: EvidenceItemKind
    tool_name: EvidenceToolName
    arguments: dict[str, ToolScalar] = Field(default_factory=dict)
    required: bool
    is_query_expansion: bool = False
    fact_dependencies: tuple[str, ...] = ()
    reason_code: str = Field(min_length=1, max_length=80)
    priority: int = Field(ge=1, le=100)


class SkippedPlanEntry(_StrictPlanModel):
    """Audit record explaining why a candidate tool or issue was intentionally skipped."""

    issue_code: IssueCode | None = None
    target: str = Field(min_length=1, max_length=120)
    reason_code: str = Field(min_length=1, max_length=80)
    detail: str = Field(default="", max_length=240)


class EvidencePlan(_StrictPlanModel):
    """Bounded, deterministic execution plan ordered calculator-first, retrieval-second."""

    items: tuple[EvidencePlanItem, ...] = ()
    dropped_due_to_budget: tuple[str, ...] = ()
    skipped_entries: tuple[SkippedPlanEntry, ...] = ()
    unauthorized_requests_blocked: int = Field(default=0, ge=0)
    dedup_savings_count: int = Field(default=0, ge=0)
    total_retrieval_calls: int = Field(default=0, ge=0)
    total_calculator_calls: int = Field(default=0, ge=0)
    required_evidence_ids: tuple[str, ...] = ()
    required_chunk_ids: tuple[str, ...] = ()
    required_calculator_tools: tuple[str, ...] = ()


class EvidencePlanValidationReport(_StrictPlanModel):
    """Result of defending against tampered, over-budget, or disallowed plan items."""

    valid: bool
    errors: tuple[str, ...] = ()
    unauthorized_tool_request_count: int = Field(default=0, ge=0)


class _DraftCandidate:
    __slots__ = (
        "canonical_key",
        "kind",
        "tool_name",
        "arguments",
        "issue_code",
        "benefiting_issue_codes",
        "source_evidence_ids",
        "expected_chunk_ids",
        "required",
        "is_query_expansion",
        "fact_dependencies",
        "reason_code",
        "priority",
    )

    def __init__(
        self,
        *,
        canonical_key: str,
        kind: EvidenceItemKind,
        tool_name: EvidenceToolName,
        arguments: dict[str, ToolScalar],
        issue_code: IssueCode,
        benefiting_issue_codes: list[IssueCode],
        source_evidence_ids: list[str],
        expected_chunk_ids: list[str],
        required: bool,
        is_query_expansion: bool,
        fact_dependencies: list[str],
        reason_code: str,
        priority: int,
    ) -> None:
        self.canonical_key = canonical_key
        self.kind = kind
        self.tool_name = tool_name
        self.arguments = arguments
        self.issue_code = issue_code
        self.benefiting_issue_codes = benefiting_issue_codes
        self.source_evidence_ids = source_evidence_ids
        self.expected_chunk_ids = expected_chunk_ids
        self.required = required
        self.is_query_expansion = is_query_expansion
        self.fact_dependencies = fact_dependencies
        self.reason_code = reason_code
        self.priority = priority


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_iso_date(value: object) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_blank(value: NormalizedValue) -> bool:
    return isinstance(value, str) and not value.strip()


def _normalized_identity(value: NormalizedValue) -> tuple[str, NormalizedValue]:
    if isinstance(value, str):
        return ("str", value.strip().casefold())
    return (type(value).__name__, value)


def _group_facts(intake: CaseIntakeResult) -> dict[str, tuple[CaseFact, ...]]:
    grouped: dict[str, list[CaseFact]] = defaultdict(list)
    for fact in intake.facts:
        grouped[fact.fact_key].append(fact)
    return {key: tuple(items) for key, items in grouped.items()}


def _resolve_single_explicit_fact(
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    fact_key: str,
) -> tuple[CaseFact | None, str | None]:
    facts = [
        fact for fact in facts_by_key.get(fact_key, ()) if not _is_blank(fact.normalized_value)
    ]
    if not facts:
        return None, None
    identities = {_normalized_identity(fact.normalized_value) for fact in facts}
    if len(identities) >= 2:
        return None, "CONFLICTING_FACTS"
    explicit = [fact for fact in facts if fact.assertion_mode is AssertionMode.EXPLICIT]
    if not explicit:
        return None, "INFERRED_FACT_NOT_ALLOWED"
    if isinstance(explicit[0].normalized_value, float) and not math.isfinite(
        explicit[0].normalized_value
    ):
        return None, "NON_FINITE_VALUE"
    return explicit[0], None


def _has_explicit_wage_delay(facts_by_key: Mapping[str, tuple[CaseFact, ...]]) -> bool:
    special_fact, special_err = _resolve_single_explicit_fact(
        facts_by_key, "TERMINATION_SPECIAL_CASE"
    )
    if (
        special_err is None
        and special_fact is not None
        and isinstance(special_fact.normalized_value, str)
        and special_fact.normalized_value.strip().upper() == "UNPAID_OR_LATE_WAGES"
    ):
        return True
    for key in _WAGE_DELAY_KEYS:
        fact, err = _resolve_single_explicit_fact(facts_by_key, key)
        if err is None and fact is not None:
            return True
    return False


def _has_wage_delay_amount_or_duration(facts_by_key: Mapping[str, tuple[CaseFact, ...]]) -> bool:
    for key in _WAGE_DELAY_KEYS:
        if facts_by_key.get(key):
            return True
    return False


def _parse_positive_months(fact: CaseFact) -> int | None:
    value = fact.normalized_value
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, float) and math.isfinite(value) and value > 0 and value.is_integer():
        return int(value)
    text_candidates = [fact.raw_value.strip()]
    if isinstance(value, str) and value.strip():
        text_candidates.insert(0, value.strip())
    for text in text_candidates:
        match_m = _MONTHS_RE.fullmatch(text)
        if match_m:
            months = int(match_m.group(1))
            return months if months > 0 else None
        match_y = _YEARS_RE.fullmatch(text)
        if match_y:
            years = int(match_y.group(1))
            return years * 12 if years > 0 else None
    return None


group_facts = _group_facts
resolve_single_explicit_fact = _resolve_single_explicit_fact
parse_positive_months = _parse_positive_months
has_wage_delay_amount_or_duration = _has_wage_delay_amount_or_duration


def _build_contract_duration_candidate(
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[_DraftCandidate | None, SkippedPlanEntry | None]:
    ct_fact, ct_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_TYPE")
    dur_fact, dur_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_DURATION")
    start_fact, start_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_START_DATE")
    end_fact, end_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_END_DATE")

    for key, err in (
        ("CONTRACT_TYPE", ct_err),
        ("CONTRACT_START_DATE", start_err),
        ("CONTRACT_END_DATE", end_err),
    ):
        if err is not None:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code=err,
                detail=f"Blocked on {key}: {err}",
            )

    deps: list[str] = []
    mapped_type: str | None = None
    if ct_fact is not None:
        raw_ct = str(ct_fact.normalized_value).strip().casefold()
        if raw_ct in _INDEFINITE_FOLDED:
            mapped_type = "INDEFINITE"
        elif raw_ct in (_FIXED_TERM_ALIASES | _FIXED_12_36_ALIASES | _FIXED_UNDER_12_ALIASES):
            mapped_type = "FIXED_TERM"
        else:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code="UNSUPPORTED_CONTRACT_TYPE",
                detail="CONTRACT_TYPE cannot be mapped to INDEFINITE or FIXED_TERM",
            )
        deps.append(ct_fact.fact_id)
    elif dur_err is None and dur_fact is not None and _parse_positive_months(dur_fact) is not None:
        mapped_type = "FIXED_TERM"
        deps.append(dur_fact.fact_id)
    elif dur_err is not None:
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code=dur_err,
            detail=f"Blocked on CONTRACT_DURATION: {dur_err}",
        )
    else:
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code="MISSING_REQUIRED_CALCULATOR_FACTS",
            detail="Missing CONTRACT_TYPE",
        )

    if start_fact is None:
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code="MISSING_START_DATE",
            detail="CONTRACT_START_DATE must be exact YYYY-MM-DD",
        )

    all_facts = [fact for items in facts_by_key.values() for fact in items]
    timeline = build_timeline_from_facts(all_facts)
    start_only_timeline = build_timeline_from_facts(facts_by_key.get("CONTRACT_START_DATE", ()))
    start_single_gate = resolve_calculator_date_for_event(
        start_only_timeline, CaseEventType.CONTRACT_START
    )
    if start_single_gate.allowed_date is None:
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code="NON_EXACT_DATE",
            detail="CONTRACT_START_DATE must be exact YYYY-MM-DD",
        )
    deps.append(start_fact.fact_id)

    end_only_timeline = build_timeline_from_facts(facts_by_key.get("CONTRACT_END_DATE", ()))
    end_single_gate = resolve_calculator_date_for_event(
        end_only_timeline, CaseEventType.CONTRACT_END
    )
    end_date_arg: str | None = None
    if mapped_type == "FIXED_TERM":
        if end_fact is None or end_single_gate.allowed_date is None:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code="MISSING_OR_NON_EXACT_END_DATE",
                detail="FIXED_TERM duration calculator requires exact YYYY-MM-DD CONTRACT_END_DATE",
            )
        end_date_arg = end_single_gate.allowed_date.isoformat()
        deps.append(end_fact.fact_id)
    elif end_fact is not None:
        if end_single_gate.allowed_date is None:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code="NON_EXACT_DATE",
                detail="CONTRACT_END_DATE must be exact YYYY-MM-DD",
            )
        end_date_arg = end_single_gate.allowed_date.isoformat()
        deps.append(end_fact.fact_id)
    else:
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code="INDEFINITE_CONTRACT_HAS_NO_END_DATE",
            detail="calculate_contract_duration requires end_date; skipped for INDEFINITE contract",
        )

    for conflict in timeline.conflicts:
        if conflict.conflict_kind is TemporalConflictKind.CONTRACT_END_BEFORE_START:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code="INVALID_DATE_RANGE",
                detail="CONTRACT_END_DATE precedes CONTRACT_START_DATE",
            )
        if conflict.blocks_calculator and (
            CaseEventType.CONTRACT_START in conflict.event_types
            or CaseEventType.CONTRACT_END in conflict.event_types
        ):
            return None, SkippedPlanEntry(
                issue_code=IssueCode.CONTRACT_TERM,
                target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
                reason_code="CONFLICTING_FACTS",
                detail=f"Blocked on temporal conflict {conflict.conflict_group_id}",
            )

    start_gate = resolve_calculator_date_for_event(timeline, CaseEventType.CONTRACT_START)
    end_gate = resolve_calculator_date_for_event(timeline, CaseEventType.CONTRACT_END)
    if (
        start_gate.reason is not TimelineGateReason.OK
        or end_gate.reason is not TimelineGateReason.OK
        or start_gate.allowed_date is None
        or end_gate.allowed_date is None
    ):
        return None, SkippedPlanEntry(
            issue_code=IssueCode.CONTRACT_TERM,
            target=EvidenceToolName.CALCULATE_CONTRACT_DURATION.value,
            reason_code=start_gate.blocked_reason_code
            or end_gate.blocked_reason_code
            or "NON_EXACT_DATE",
            detail="Timeline calculator date gate blocked non-exact or disputed date",
        )

    start_iso = start_gate.allowed_date.isoformat()
    end_date_arg = end_gate.allowed_date.isoformat()

    arguments: dict[str, ToolScalar] = {
        "contract_type": mapped_type,
        "start_date": start_iso,
        "end_date": end_date_arg,
    }
    return (
        _DraftCandidate(
            canonical_key=f"calc:contract_duration:{mapped_type}:{start_iso}:{end_date_arg}",
            kind=EvidenceItemKind.CALCULATOR,
            tool_name=EvidenceToolName.CALCULATE_CONTRACT_DURATION,
            arguments=arguments,
            issue_code=IssueCode.CONTRACT_TERM,
            benefiting_issue_codes=[IssueCode.CONTRACT_TERM],
            source_evidence_ids=[],
            expected_chunk_ids=[],
            required=True,
            is_query_expansion=False,
            fact_dependencies=list(dict.fromkeys(deps)),
            reason_code="ACTIVE_CONTRACT_TERM_DURATION_CHECK",
            priority=95,
        ),
        None,
    )


def _build_notice_period_candidate(
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[_DraftCandidate | None, SkippedPlanEntry | None]:
    ct_fact, ct_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_TYPE")
    dur_fact, dur_err = _resolve_single_explicit_fact(facts_by_key, "CONTRACT_DURATION")
    sc_fact, sc_err = _resolve_single_explicit_fact(facts_by_key, "TERMINATION_SPECIAL_CASE")
    role_fact, role_err = _resolve_single_explicit_fact(facts_by_key, "EMPLOYEE_ROLE")
    fm_fact, fm_err = _resolve_single_explicit_fact(facts_by_key, "FORCE_MAJEURE_WAGE_DELAY")

    for key, err in (
        ("CONTRACT_TYPE", ct_err),
        ("CONTRACT_DURATION", dur_err),
        ("TERMINATION_SPECIAL_CASE", sc_err),
        ("EMPLOYEE_ROLE", role_err),
        ("FORCE_MAJEURE_WAGE_DELAY", fm_err),
    ):
        if err is not None:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code=err,
                detail=f"Blocked on {key}: {err}",
            )

    deps: list[str] = []
    special_case = "NONE"
    if sc_fact is not None:
        candidate_sc = str(sc_fact.normalized_value).strip().upper()
        if candidate_sc not in NOTICE_SPECIAL_CASES:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code="INVALID_SPECIAL_CASE",
                detail="TERMINATION_SPECIAL_CASE outside closed enum",
            )
        special_case = candidate_sc
        deps.append(sc_fact.fact_id)
    elif _has_wage_delay_amount_or_duration(facts_by_key):
        return None, SkippedPlanEntry(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
            reason_code="UNCONFIRMED_SPECIAL_CASE_FOR_WAGE_DELAY",
            detail="Wage delay asserted without explicit TERMINATION_SPECIAL_CASE",
        )

    if fm_fact is not None:
        deps.append(fm_fact.fact_id)

    employee_role = "STANDARD"
    if role_fact is not None:
        candidate_role = str(role_fact.normalized_value).strip().upper()
        if candidate_role not in EMPLOYEE_ROLES:
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code="INVALID_EMPLOYEE_ROLE",
                detail="EMPLOYEE_ROLE outside closed enum",
            )
        if candidate_role == "SPECIAL_OCCUPATION":
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code="EXTERNAL_REGULATION_SCOPE",
                detail="Special occupation handled as UNSUPPORTED_SCOPE",
            )
        employee_role = candidate_role
        deps.append(role_fact.fact_id)

    notice_contract_type: str | None = None
    months = _parse_positive_months(dur_fact) if dur_fact is not None else None
    if ct_fact is not None:
        folded = str(ct_fact.normalized_value).strip().casefold()
        if folded in _INDEFINITE_FOLDED:
            notice_contract_type = "INDEFINITE"
            deps.append(ct_fact.fact_id)
        elif folded in _FIXED_12_36_ALIASES:
            notice_contract_type = "FIXED_TERM_12_TO_36_MONTHS"
            deps.append(ct_fact.fact_id)
        elif folded in _FIXED_UNDER_12_ALIASES:
            notice_contract_type = "FIXED_TERM_UNDER_12_MONTHS"
            deps.append(ct_fact.fact_id)
        elif folded in _FIXED_TERM_ALIASES:
            if months is not None and 1 <= months < 12 and dur_fact is not None:
                notice_contract_type = "FIXED_TERM_UNDER_12_MONTHS"
                deps.extend((ct_fact.fact_id, dur_fact.fact_id))
            elif months is not None and 12 <= months <= 36 and dur_fact is not None:
                notice_contract_type = "FIXED_TERM_12_TO_36_MONTHS"
                deps.extend((ct_fact.fact_id, dur_fact.fact_id))
            elif special_case == "NONE":
                return None, SkippedPlanEntry(
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                    reason_code="CONTRACT_DURATION_BUCKET_UNKNOWN",
                    detail="Generic FIXED_TERM requires 1-11 or 12-36 month bucket",
                )
        elif special_case == "NONE":
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code="UNSUPPORTED_CONTRACT_TYPE",
                detail="CONTRACT_TYPE outside Art 35 notice buckets",
            )
    elif dur_fact is not None:
        if months is not None and 1 <= months < 12:
            notice_contract_type = "FIXED_TERM_UNDER_12_MONTHS"
            deps.append(dur_fact.fact_id)
        elif months is not None and 12 <= months <= 36:
            notice_contract_type = "FIXED_TERM_12_TO_36_MONTHS"
            deps.append(dur_fact.fact_id)
        elif special_case == "NONE":
            return None, SkippedPlanEntry(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
                reason_code="CONTRACT_DURATION_BUCKET_UNKNOWN",
                detail="CONTRACT_DURATION cannot be bucketed for Art 35.1",
            )

    if notice_contract_type is None and special_case == "NONE":
        return None, SkippedPlanEntry(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            target=EvidenceToolName.CALCULATE_NOTICE_PERIOD.value,
            reason_code="MISSING_REQUIRED_CALCULATOR_FACTS",
            detail="Either contract_type bucket or Art 35.2 special_case is required",
        )

    arguments: dict[str, ToolScalar] = {
        "contract_type": notice_contract_type,
        "special_case": special_case,
        "employee_role": employee_role,
    }
    return (
        _DraftCandidate(
            canonical_key=f"calc:notice_period:{notice_contract_type}:{special_case}:{employee_role}",
            kind=EvidenceItemKind.CALCULATOR,
            tool_name=EvidenceToolName.CALCULATE_NOTICE_PERIOD,
            arguments=arguments,
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            benefiting_issue_codes=[IssueCode.EMPLOYEE_UNILATERAL_TERMINATION],
            source_evidence_ids=[],
            expected_chunk_ids=[],
            required=True,
            is_query_expansion=False,
            fact_dependencies=list(dict.fromkeys(deps)),
            reason_code="ACTIVE_UNILATERAL_TERMINATION_NOTICE_CHECK",
            priority=95,
        ),
        None,
    )


def _merge_candidate(existing: _DraftCandidate, incoming: _DraftCandidate) -> None:
    existing.benefiting_issue_codes = list(
        dict.fromkeys([*existing.benefiting_issue_codes, *incoming.benefiting_issue_codes])
    )
    existing.source_evidence_ids = list(
        dict.fromkeys([*existing.source_evidence_ids, *incoming.source_evidence_ids])
    )
    existing.expected_chunk_ids = list(
        dict.fromkeys([*existing.expected_chunk_ids, *incoming.expected_chunk_ids])
    )
    existing.fact_dependencies = list(
        dict.fromkeys([*existing.fact_dependencies, *incoming.fact_dependencies])
    )
    existing.required = existing.required or incoming.required
    existing.priority = max(existing.priority, incoming.priority)


def _coalesce_and_deduplicate_candidates(
    raw_candidates: list[_DraftCandidate],
    *,
    coalesce_article_clauses: bool,
) -> tuple[list[_DraftCandidate], int]:
    deduped_by_key: dict[str, _DraftCandidate] = {}
    savings = 0

    for cand in raw_candidates:
        existing = deduped_by_key.get(cand.canonical_key)
        if existing is not None:
            _merge_candidate(existing, cand)
            savings += 1
        else:
            deduped_by_key[cand.canonical_key] = cand

    clauses_by_article: dict[int, list[_DraftCandidate]] = defaultdict(list)
    articles_present: dict[int, _DraftCandidate] = {}
    other_candidates: list[_DraftCandidate] = []

    for cand in deduped_by_key.values():
        if cand.kind is EvidenceItemKind.CLAUSE_LOOKUP:
            art = cand.arguments["article_number"]
            assert isinstance(art, int)
            clauses_by_article[art].append(cand)
        elif cand.kind is EvidenceItemKind.ARTICLE_LOOKUP:
            art = cand.arguments["article_number"]
            assert isinstance(art, int)
            articles_present[art] = cand
        else:
            other_candidates.append(cand)

    for art, clause_cands in clauses_by_article.items():
        if art in articles_present:
            target = articles_present[art]
            for cand in clause_cands:
                _merge_candidate(target, cand)
                savings += 1
            continue
        if coalesce_article_clauses and len(clause_cands) >= 2:
            ordered_clauses = sorted(
                clause_cands,
                key=lambda item: (
                    not item.required,
                    -item.priority,
                    item.canonical_key,
                    item.issue_code.value,
                ),
            )
            first = ordered_clauses[0]
            coalesced = _DraftCandidate(
                canonical_key=f"ret:article:{art}",
                kind=EvidenceItemKind.ARTICLE_LOOKUP,
                tool_name=EvidenceToolName.GET_ARTICLE,
                arguments={"article_number": art},
                issue_code=first.issue_code,
                benefiting_issue_codes=list(first.benefiting_issue_codes),
                source_evidence_ids=list(first.source_evidence_ids),
                expected_chunk_ids=list(first.expected_chunk_ids),
                required=first.required,
                is_query_expansion=False,
                fact_dependencies=list(first.fact_dependencies),
                reason_code="ISSUE_REGISTRY_COALESCED_ARTICLE",
                priority=first.priority,
            )
            for cand in ordered_clauses[1:]:
                _merge_candidate(coalesced, cand)
                savings += 1
            articles_present[art] = coalesced
        else:
            other_candidates.extend(clause_cands)

    return [*other_candidates, *articles_present.values()], savings


def _make_evidence_candidate(
    defn: IssueDefinition,
    ev: EvidenceRequirement,
    *,
    is_active: bool,
    triggered_optional: bool,
) -> _DraftCandidate:
    item_required = is_active and (ev.required or triggered_optional)
    priority = 90 if (is_active and ev.required) else (82 if is_active else 55)
    reason_code = (
        "ISSUE_REGISTRY_REQUIRED"
        if ev.required
        else ("CONDITIONAL_WAGE_DELAY_ART97_4" if triggered_optional else "ISSUE_REGISTRY_OPTIONAL")
    )
    if ev.clause_number is not None:
        return _DraftCandidate(
            canonical_key=f"ret:clause:{ev.article_number}:{ev.clause_number}",
            kind=EvidenceItemKind.CLAUSE_LOOKUP,
            tool_name=EvidenceToolName.GET_CLAUSE,
            arguments={"article_number": ev.article_number, "clause_number": ev.clause_number},
            issue_code=defn.issue_code,
            benefiting_issue_codes=[defn.issue_code],
            source_evidence_ids=[ev.evidence_id],
            expected_chunk_ids=list(ev.canonical_chunk_ids),
            required=item_required,
            is_query_expansion=False,
            fact_dependencies=[],
            reason_code=reason_code,
            priority=priority,
        )
    return _DraftCandidate(
        canonical_key=f"ret:article:{ev.article_number}",
        kind=EvidenceItemKind.ARTICLE_LOOKUP,
        tool_name=EvidenceToolName.GET_ARTICLE,
        arguments={"article_number": ev.article_number},
        issue_code=defn.issue_code,
        benefiting_issue_codes=[defn.issue_code],
        source_evidence_ids=[ev.evidence_id],
        expected_chunk_ids=list(ev.canonical_chunk_ids),
        required=item_required,
        is_query_expansion=False,
        fact_dependencies=[],
        reason_code=reason_code,
        priority=priority,
    )


def build_evidence_plan(
    intake: CaseIntakeResult,
    refined_issues: Sequence[RefinedIssue],
    *,
    registry: IssueRegistry | None = None,
    policy: CaseAnalysisPolicy | None = None,
    include_possible_issues: bool = False,
    query_expansions: Sequence[QueryExpansionSuggestion] = (),
    coalesce_article_clauses: bool = True,
) -> EvidencePlan:
    """Deterministically compile Registry-derived statute and calculator calls within budget."""
    active_registry = default_issue_registry() if registry is None else registry
    active_policy = CaseAnalysisPolicy() if policy is None else policy
    facts_by_key = _group_facts(intake)
    wage_delay_active = _has_explicit_wage_delay(facts_by_key)

    active_refined = [r for r in refined_issues if r.status is RefinedIssueStatus.ACTIVE]
    possible_refined = (
        [r for r in refined_issues if r.status is RefinedIssueStatus.POSSIBLE]
        if include_possible_issues
        else []
    )
    skipped_entries: list[SkippedPlanEntry] = []

    ordered_eligible = [*active_refined, *possible_refined]
    selected_refined = ordered_eligible[: active_policy.max_issues_per_case]
    for overflow in ordered_eligible[active_policy.max_issues_per_case :]:
        skipped_entries.append(
            SkippedPlanEntry(
                issue_code=overflow.issue_code,
                target=overflow.issue_code.value,
                reason_code="ISSUE_CAP_EXCEEDED",
                detail=f"Exceeded max_issues_per_case={active_policy.max_issues_per_case}",
            )
        )

    raw_candidates: list[_DraftCandidate] = []
    req_ev_ids: list[str] = []
    req_chunk_ids: list[str] = []
    req_calc_tools: list[str] = []

    unauthorized_blocked = 0
    for refined in selected_refined:
        defn = active_registry.get(refined.issue_code)
        is_active = refined.status is RefinedIssueStatus.ACTIVE

        for ev in defn.evidence_requirements:
            triggered_optional = (
                not ev.required and ev.evidence_id == "EVR-ART97-4" and wage_delay_active
            )
            if not ev.required and not triggered_optional:
                continue
            cand = _make_evidence_candidate(
                defn,
                ev,
                is_active=is_active,
                triggered_optional=triggered_optional,
            )
            raw_candidates.append(cand)
            if is_active and cand.required:
                req_ev_ids.append(ev.evidence_id)
                req_chunk_ids.extend(ev.canonical_chunk_ids)

        if is_active:
            for calc in defn.calculator_requirements:
                if calc.tool_name == EvidenceToolName.CALCULATE_CONTRACT_DURATION.value:
                    calc_cand, skip_entry = _build_contract_duration_candidate(facts_by_key)
                elif calc.tool_name == EvidenceToolName.CALCULATE_NOTICE_PERIOD.value:
                    calc_cand, skip_entry = _build_notice_period_candidate(facts_by_key)
                else:
                    calc_cand = None
                    if not active_policy.is_allowed_tool(calc.tool_name):
                        unauthorized_blocked += 1
                    skip_entry = SkippedPlanEntry(
                        issue_code=defn.issue_code,
                        target=calc.tool_name[:120],
                        reason_code="UNSUPPORTED_CALCULATOR_TOOL",
                        detail=f"Unsupported calculator tool {calc.tool_name!r} skipped.",
                    )
                if skip_entry is not None:
                    skipped_entries.append(skip_entry)
                if calc_cand is not None:
                    raw_candidates.append(calc_cand)
                    req_calc_tools.append(calc.tool_name)

    for suggestion in query_expansions:
        if suggestion.requested_tool_name != EvidenceToolName.SEARCH_LABOR_LAW.value:
            unauthorized_blocked += 1
            skipped_entries.append(
                SkippedPlanEntry(
                    issue_code=suggestion.issue_code,
                    target=suggestion.requested_tool_name,
                    reason_code="UNAUTHORIZED_TOOL_REQUEST",
                    detail="Query expansion may only suggest search_labor_law",
                )
            )
            continue
        if not active_policy.allow_query_expansion:
            skipped_entries.append(
                SkippedPlanEntry(
                    issue_code=suggestion.issue_code,
                    target=suggestion.query[:80],
                    reason_code="QUERY_EXPANSION_DISABLED",
                    detail="Policy allow_query_expansion is False",
                )
            )
            continue
        bounded_top_k = min(suggestion.top_k, active_policy.max_retrieval_top_k)
        args: dict[str, ToolScalar] = {"query": suggestion.query, "top_k": bounded_top_k}
        if suggestion.article_number is not None:
            args["article_number"] = suggestion.article_number
        if suggestion.clause_number is not None:
            args["clause_number"] = suggestion.clause_number
        norm_query = " ".join(suggestion.query.split()).casefold()
        raw_candidates.append(
            _DraftCandidate(
                canonical_key=(
                    f"ret:search:{norm_query}:{bounded_top_k}:"
                    f"{suggestion.article_number}:{suggestion.clause_number}"
                ),
                kind=EvidenceItemKind.HYBRID_SEARCH,
                tool_name=EvidenceToolName.SEARCH_LABOR_LAW,
                arguments=args,
                issue_code=suggestion.issue_code,
                benefiting_issue_codes=[suggestion.issue_code],
                source_evidence_ids=[],
                expected_chunk_ids=[],
                required=False,
                is_query_expansion=True,
                fact_dependencies=[],
                reason_code=suggestion.reason_code,
                priority=30,
            )
        )

    merged_candidates, dedup_savings = _coalesce_and_deduplicate_candidates(
        raw_candidates, coalesce_article_clauses=coalesce_article_clauses
    )

    # Budget selection prioritizes required items and higher priorities deterministically.
    ranked_for_budget = sorted(
        merged_candidates,
        key=lambda item: (
            not item.required,
            -item.priority,
            0 if item.kind is EvidenceItemKind.CALCULATOR else 1,
            item.canonical_key,
        ),
    )

    selected: list[_DraftCandidate] = []
    dropped_due_to_budget: list[str] = []
    calc_count = 0
    retrieval_count = 0

    for cand in ranked_for_budget:
        if len(selected) >= active_policy.max_evidence_items:
            dropped_due_to_budget.append(f"{cand.tool_name.value}:{cand.canonical_key}")
            continue
        if (calc_count + retrieval_count) >= active_policy.max_total_tool_calls:
            dropped_due_to_budget.append(f"{cand.tool_name.value}:{cand.canonical_key}")
            continue
        if cand.kind is EvidenceItemKind.CALCULATOR:
            if calc_count >= active_policy.max_calculator_calls:
                dropped_due_to_budget.append(f"{cand.tool_name.value}:{cand.canonical_key}")
                continue
            calc_count += 1
        else:
            if retrieval_count >= active_policy.max_retrieval_calls:
                dropped_due_to_budget.append(f"{cand.tool_name.value}:{cand.canonical_key}")
                continue
            retrieval_count += 1
        selected.append(cand)

    # Execute calculators first, then retrieval items.
    ordered_selected = sorted(
        selected,
        key=lambda item: (
            0 if item.kind is EvidenceItemKind.CALCULATOR else 1,
            -item.priority,
            item.canonical_key,
        ),
    )

    plan_items = tuple(
        EvidencePlanItem(
            item_id=f"EVI-{idx:03d}",
            issue_code=cand.issue_code,
            benefiting_issue_codes=tuple(cand.benefiting_issue_codes),
            source_evidence_ids=tuple(cand.source_evidence_ids),
            expected_chunk_ids=tuple(cand.expected_chunk_ids),
            kind=cand.kind,
            tool_name=cand.tool_name,
            arguments=dict(cand.arguments),
            required=cand.required,
            is_query_expansion=cand.is_query_expansion,
            fact_dependencies=tuple(cand.fact_dependencies),
            reason_code=cand.reason_code,
            priority=cand.priority,
        )
        for idx, cand in enumerate(ordered_selected, start=1)
    )

    return EvidencePlan(
        items=plan_items,
        dropped_due_to_budget=tuple(dropped_due_to_budget),
        skipped_entries=tuple(skipped_entries),
        unauthorized_requests_blocked=unauthorized_blocked,
        dedup_savings_count=dedup_savings,
        total_retrieval_calls=retrieval_count,
        total_calculator_calls=calc_count,
        required_evidence_ids=tuple(dict.fromkeys(req_ev_ids)),
        required_chunk_ids=tuple(dict.fromkeys(req_chunk_ids)),
        required_calculator_tools=tuple(dict.fromkeys(req_calc_tools)),
    )


def _canonical_arg_signature(
    tool: EvidenceToolName, args: Mapping[str, ToolScalar]
) -> tuple[object, ...]:
    if tool is EvidenceToolName.GET_ARTICLE:
        return (tool.value, args.get("article_number"))
    if tool is EvidenceToolName.GET_CLAUSE:
        return (tool.value, args.get("article_number"), args.get("clause_number"))
    if tool is EvidenceToolName.SEARCH_LABOR_LAW:
        query = str(args.get("query") or "")
        return (
            tool.value,
            " ".join(query.split()).casefold(),
            args.get("top_k"),
            args.get("article_number"),
            args.get("clause_number"),
        )
    return (tool.value, tuple(sorted(args.items())))


def _validate_item_arguments(
    item: EvidencePlanItem,
    tool: EvidenceToolName,
    policy: CaseAnalysisPolicy,
) -> tuple[list[str], int]:
    errors: list[str] = []
    unauthorized = 0
    args = item.arguments
    if tool is EvidenceToolName.GET_ARTICLE:
        if set(args) != {"article_number"} or not _is_positive_int(args.get("article_number")):
            errors.append(f"{item.item_id}: get_article requires integer article_number")
    elif tool is EvidenceToolName.GET_CLAUSE:
        if (
            set(args) != {"article_number", "clause_number"}
            or not _is_positive_int(args.get("article_number"))
            or not _is_positive_int(args.get("clause_number"))
        ):
            errors.append(
                f"{item.item_id}: get_clause requires integer article_number and clause_number"
            )
    elif tool is EvidenceToolName.SEARCH_LABOR_LAW:
        query = args.get("query")
        top_k = args.get("top_k", policy.max_retrieval_top_k)
        allowed_keys = {"query", "top_k", "article_number", "clause_number"}
        if not set(args).issubset(allowed_keys):
            errors.append(f"{item.item_id}: search_labor_law contains disallowed argument keys")
            unauthorized += 1
        if not isinstance(query, str) or not query.strip():
            errors.append(f"{item.item_id}: search_labor_law requires non-blank query")
        if (
            isinstance(top_k, bool)
            or not isinstance(top_k, int)
            or top_k <= 0
            or top_k > policy.max_retrieval_top_k
        ):
            errors.append(f"{item.item_id}: search_labor_law top_k violates policy limit")
            unauthorized += 1
        for filter_key in ("article_number", "clause_number"):
            if filter_key in args and args[filter_key] is not None:
                if not _is_positive_int(args[filter_key]):
                    errors.append(
                        f"{item.item_id}: search_labor_law {filter_key} must be a positive integer"
                    )
    elif tool is EvidenceToolName.GET_DOCUMENT_METADATA:
        if args:
            errors.append(f"{item.item_id}: get_document_metadata accepts no arguments")
    elif tool is EvidenceToolName.CALCULATE_NOTICE_PERIOD:
        allowed_keys = {"contract_type", "special_case", "employee_role"}
        if not set(args).issubset(allowed_keys):
            errors.append(f"{item.item_id}: calculate_notice_period has unexpected arguments")
        ct = args.get("contract_type")
        sc = args.get("special_case", "NONE")
        role = args.get("employee_role", "STANDARD")
        if ct is not None and ct not in NOTICE_CONTRACT_TYPES:
            errors.append(f"{item.item_id}: invalid notice contract_type {ct!r}")
        if sc not in NOTICE_SPECIAL_CASES:
            errors.append(f"{item.item_id}: invalid special_case {sc!r}")
        if role not in EMPLOYEE_ROLES:
            errors.append(f"{item.item_id}: invalid employee_role {role!r}")
        if ct is None and sc in {None, "NONE"}:
            errors.append(f"{item.item_id}: calculate_notice_period missing contract_type or case")
    elif tool is EvidenceToolName.CALCULATE_CONTRACT_DURATION:
        if set(args) != {"contract_type", "start_date", "end_date"}:
            errors.append(f"{item.item_id}: calculate_contract_duration has invalid keys")
        ct = args.get("contract_type")
        if ct not in DURATION_CONTRACT_TYPES:
            errors.append(f"{item.item_id}: invalid duration contract_type {ct!r}")
        if not _is_iso_date(args.get("start_date")):
            errors.append(f"{item.item_id}: start_date must be exact YYYY-MM-DD")
        if not _is_iso_date(args.get("end_date")):
            errors.append(f"{item.item_id}: end_date must be exact YYYY-MM-DD")
    return errors, unauthorized


_EXPECTED_TOOL_KIND: dict[EvidenceToolName, EvidenceItemKind] = {
    EvidenceToolName.GET_ARTICLE: EvidenceItemKind.ARTICLE_LOOKUP,
    EvidenceToolName.GET_CLAUSE: EvidenceItemKind.CLAUSE_LOOKUP,
    EvidenceToolName.SEARCH_LABOR_LAW: EvidenceItemKind.HYBRID_SEARCH,
    EvidenceToolName.CALCULATE_NOTICE_PERIOD: EvidenceItemKind.CALCULATOR,
    EvidenceToolName.CALCULATE_CONTRACT_DURATION: EvidenceItemKind.CALCULATOR,
}


def validate_evidence_plan(
    plan: EvidencePlan,
    policy: CaseAnalysisPolicy | None = None,
) -> EvidencePlanValidationReport:
    """Validate allowlist membership, arguments, dedup, calculator-first order, and budget."""
    active_policy = CaseAnalysisPolicy() if policy is None else policy
    errors: list[str] = []
    unauthorized = 0

    seen_ids: set[str] = set()
    seen_signatures: set[tuple[object, ...]] = set()
    article_lookups: set[int] = set()
    clause_pairs: list[tuple[str, int]] = []
    retrieval_seen = False
    calc_count = 0
    retrieval_count = 0

    for item in plan.items:
        if item.item_id in seen_ids:
            errors.append(f"duplicate item_id {item.item_id!r}")
        seen_ids.add(item.item_id)

        raw_tool_value = (
            item.tool_name.value
            if isinstance(item.tool_name, EvidenceToolName)
            else str(item.tool_name)
        )
        if not active_policy.is_allowed_tool(raw_tool_value):
            errors.append(f"{item.item_id}: unauthorized tool {raw_tool_value!r}")
            unauthorized += 1
            continue
        tool = EvidenceToolName(raw_tool_value)

        if item.is_query_expansion and (
            not active_policy.allow_query_expansion or tool is not EvidenceToolName.SEARCH_LABOR_LAW
        ):
            errors.append(f"{item.item_id}: disallowed query expansion")
            unauthorized += 1

        expected_kind = _EXPECTED_TOOL_KIND.get(tool)
        if expected_kind is not None and item.kind is not expected_kind:
            errors.append(f"{item.item_id}: tool {tool.value} must use kind={expected_kind.value}")
        if tool in CALCULATOR_TOOL_NAMES:
            calc_count += 1
            if retrieval_seen:
                errors.append(f"{item.item_id}: calculator items must precede retrieval items")
        elif tool in RETRIEVAL_TOOL_NAMES:
            retrieval_count += 1
            retrieval_seen = True
            if item.kind is EvidenceItemKind.CALCULATOR:
                errors.append(f"{item.item_id}: retrieval tool cannot use kind=CALCULATOR")

        sig = _canonical_arg_signature(tool, item.arguments)
        if sig in seen_signatures:
            errors.append(f"{item.item_id}: duplicate canonical call {sig!r}")
        seen_signatures.add(sig)

        art_num = item.arguments.get("article_number")
        if (
            tool is EvidenceToolName.GET_ARTICLE
            and isinstance(art_num, int)
            and not isinstance(art_num, bool)
            and art_num > 0
        ):
            article_lookups.add(art_num)
        elif (
            tool is EvidenceToolName.GET_CLAUSE
            and isinstance(art_num, int)
            and not isinstance(art_num, bool)
            and art_num > 0
        ):
            clause_pairs.append((item.item_id, art_num))

        arg_errors, arg_unauthorized = _validate_item_arguments(item, tool, active_policy)
        errors.extend(arg_errors)
        unauthorized += arg_unauthorized

    for item_id, art in clause_pairs:
        if art in article_lookups:
            errors.append(
                f"{item_id}: redundant get_clause for article {art} already covered by get_article"
            )

    if len(plan.items) > active_policy.max_evidence_items:
        errors.append(
            f"plan items ({len(plan.items)}) exceed max_evidence_items="
            f"{active_policy.max_evidence_items}"
        )
        unauthorized += 1
    if calc_count > active_policy.max_calculator_calls:
        errors.append(
            f"calculator calls ({calc_count}) exceed max_calculator_calls="
            f"{active_policy.max_calculator_calls}"
        )
        unauthorized += 1
    if retrieval_count > active_policy.max_retrieval_calls:
        errors.append(
            f"retrieval calls ({retrieval_count}) exceed max_retrieval_calls="
            f"{active_policy.max_retrieval_calls}"
        )
        unauthorized += 1
    if (calc_count + retrieval_count) > active_policy.max_total_tool_calls:
        errors.append(
            f"total tool calls ({calc_count + retrieval_count}) exceed max_total_tool_calls="
            f"{active_policy.max_total_tool_calls}"
        )
        unauthorized += 1
    if plan.total_calculator_calls != calc_count:
        errors.append("total_calculator_calls does not match planned calculator items")
    if plan.total_retrieval_calls != retrieval_count:
        errors.append("total_retrieval_calls does not match planned retrieval items")

    return EvidencePlanValidationReport(
        valid=not errors and unauthorized == 0,
        errors=tuple(errors),
        unauthorized_tool_request_count=unauthorized,
    )
