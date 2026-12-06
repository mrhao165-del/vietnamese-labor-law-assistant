"""Zero-LLM deterministic rule evaluation engine producing structured LegalApplications."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    FIXED_12_36_ALIASES,
    FIXED_TERM_ALIASES,
    FIXED_UNDER_12_ALIASES,
    INDEFINITE_FOLDED,
    group_facts,
    has_wage_delay_amount_or_duration,
    parse_positive_months,
    resolve_single_explicit_fact,
)
from vietnamese_labor_law_assistant.decision_support.issue_refinement import (
    NON_EMPLOYEE_TERMINATION_INITIATORS,
    NON_LABOR_CONTRACT_NATURES,
    UNSUPPORTED_CONTRACT_TYPES,
    clarification_report_for_unresolved_issues,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    ARTICLE_35_2_NO_NOTICE_CASES,
    SPECIAL_OCCUPATION_CASES,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactReport,
    detect_missing_facts,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
)
from vietnamese_labor_law_assistant.decision_support.provenance import (
    ProvisionVersionSnapshot,
    check_rule_source_compatibility,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    ConclusionStrength,
    ConditionScalar,
    DecisionRule,
    DecisionRuleRegistry,
    RuleCondition,
    RuleReviewStatus,
    VersionedLegalBasis,
    default_decision_rule_registry,
)

UNVERIFIED_FACTS_ASSUMPTION_VI = (
    "Mọi sự kiện vụ việc hiện được ghi nhận từ lời trình bày của người dùng ở trạng thái "
    "chưa xác minh (UNVERIFIED); kết luận áp dụng phụ thuộc tính chính xác của các tình tiết đó."
)

_TRUE_STRINGS: frozenset[str] = frozenset({"true", "yes", "có", "1"})
_FALSE_STRINGS: frozenset[str] = frozenset({"false", "no", "không", "0"})


class _StrictApplicationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CalculatorOutputRecord(_StrictApplicationModel):
    """Typed projection of one deterministic Legal Calculator MCP response."""

    call_id: str = Field(min_length=1, max_length=120)
    tool_name: str = Field(min_length=1, max_length=120)
    ok: bool
    rule_id: str | None = None
    limit_status: str | None = None
    support_status: str | None = None
    notice_required: bool | None = None
    notice_days: int | None = None
    unit: str | None = None
    elapsed_days: int | None = None
    error_code: str | None = None
    source_chunk_ids: tuple[str, ...] = ()


class RetrievedEvidenceSnapshot(_StrictApplicationModel):
    """Lightweight provenance metadata extracted from retrieved statute chunks."""

    chunk_id: str = Field(min_length=1, max_length=120)
    article_number: int | None = Field(default=None, gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    content_sha256: str | None = None


class LegalApplication(_StrictApplicationModel):
    """Structured Week-6 rule application output consumed by Guardrail v2 in Week 7."""

    application_id: str = Field(pattern=r"^APP-\d{3}$")
    issue_code: IssueCode
    rule_id: str | None = None
    rule_version: str | None = None
    facts_used: tuple[str, ...] = ()
    evidence_chunk_ids: tuple[str, ...] = ()
    calculator_call_ids: tuple[str, ...] = ()
    outcome_code: str = Field(min_length=1, max_length=80)
    outcome_summary_vi: str = Field(min_length=1, max_length=1000)
    conclusion_strength: ConclusionStrength
    assumptions: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ()
    legal_basis: tuple[VersionedLegalBasis, ...] = ()


class SkippedIssueApplication(_StrictApplicationModel):
    """Audit entry explaining why a resolved-out issue produced no LegalApplication."""

    issue_code: IssueCode
    status: RefinedIssueStatus
    reason_code: str = Field(min_length=1, max_length=80)
    supporting_fact_ids: tuple[str, ...] = ()


class CaseRuleEvaluationResult(_StrictApplicationModel):
    """Deterministic zero-LLM rule evaluation summary across all case issues."""

    applications: tuple[LegalApplication, ...] = ()
    skipped_issues: tuple[SkippedIssueApplication, ...] = ()
    llm_call_count: Literal[0] = 0
    critical_fact_leakage_blocked_count: int = Field(default=0, ge=0)
    incompatible_rule_count: int = Field(default=0, ge=0)
    provenance_verified: bool = False


@dataclass(frozen=True)
class ResolvedEvaluationValue:
    """Single resolved context entry carrying value lineage and assertion explicitness."""

    value: ConditionScalar
    fact_ids: tuple[str, ...] = ()
    explicit: bool = True
    conflicting: bool = False
    inferred_only: bool = False
    defaulted: bool = False


def _str_or_none(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _bool_or_none(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def parse_calculator_outputs(
    raw_outputs: Sequence[CalculatorOutputRecord | Mapping[str, Any]],
    *,
    call_ids: Sequence[str] | None = None,
) -> tuple[CalculatorOutputRecord, ...]:
    """Normalize raw MCP calculator envelopes or typed records into CalculatorOutputRecords."""
    parsed: list[CalculatorOutputRecord] = []
    for index, entry in enumerate(raw_outputs):
        if isinstance(entry, CalculatorOutputRecord):
            parsed.append(entry)
            continue

        raw_meta = entry.get("meta")
        raw_data = entry.get("data")
        raw_error = entry.get("error")
        meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
        data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}
        error: Mapping[str, Any] = raw_error if isinstance(raw_error, Mapping) else {}
        explicit_call_id = (
            call_ids[index] if call_ids is not None and index < len(call_ids) else None
        )
        call_id = (
            _str_or_none(explicit_call_id)
            or _str_or_none(meta.get("request_id"))
            or f"CALC-{index + 1:03d}"
        )
        tool_name = _str_or_none(meta.get("tool")) or _str_or_none(entry.get("tool_name")) or "calc"
        raw_basis = data.get("legal_basis")
        chunk_ids: list[str] = []
        if isinstance(raw_basis, Sequence) and not isinstance(raw_basis, (str, bytes)):
            for basis in raw_basis:
                if isinstance(basis, Mapping):
                    cid = _str_or_none(basis.get("source_chunk_id"))
                    if cid is not None:
                        chunk_ids.append(cid)
        parsed.append(
            CalculatorOutputRecord(
                call_id=call_id,
                tool_name=tool_name,
                ok=entry.get("ok") is True,
                rule_id=_str_or_none(data.get("rule_id")),
                limit_status=_str_or_none(data.get("limit_status")),
                support_status=_str_or_none(data.get("support_status")),
                notice_required=_bool_or_none(data.get("notice_required")),
                notice_days=_int_or_none(data.get("notice_days")),
                unit=_str_or_none(data.get("unit")),
                elapsed_days=_int_or_none(data.get("elapsed_days")),
                error_code=_str_or_none(error.get("code")),
                source_chunk_ids=tuple(dict.fromkeys(chunk_ids)),
            )
        )
    return tuple(parsed)


def extract_retrieved_chunk_ids(
    retrieved_evidence: Sequence[str | RetrievedEvidenceSnapshot | Mapping[str, Any]],
) -> frozenset[str]:
    """Collect canonical chunk IDs present in successful retrieval outputs or snapshots."""
    chunk_ids: list[str] = []
    for entry in retrieved_evidence:
        if isinstance(entry, str):
            stripped = entry.strip()
            if stripped:
                chunk_ids.append(stripped)
            continue
        if isinstance(entry, RetrievedEvidenceSnapshot):
            chunk_ids.append(entry.chunk_id)
            continue
        if entry.get("ok") is not True:
            continue
        data = entry.get("data")
        if not isinstance(data, Mapping):
            continue
        direct_cid = _str_or_none(data.get("chunk_id"))
        if direct_cid is not None:
            chunk_ids.append(direct_cid)
        for key in ("results", "clauses"):
            rows = data.get(key)
            if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
                for row in rows:
                    if isinstance(row, Mapping):
                        cid = _str_or_none(row.get("chunk_id"))
                        if cid is not None:
                            chunk_ids.append(cid)
    return frozenset(chunk_ids)


def _scalar_equal(actual: ConditionScalar, expected: ConditionScalar) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
    return actual == expected


def _is_finite_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def evaluate_condition(
    condition: RuleCondition,
    context: Mapping[str, ResolvedEvaluationValue],
) -> tuple[bool, tuple[str, ...]]:
    """Evaluate one RuleCondition strictly; fails closed on conflicts or inferred facts."""
    entry = context.get(condition.fact_key)
    if condition.operator == "absent":
        return entry is None, ()

    if entry is None or entry.conflicting:
        return False, ()
    if condition.require_explicit and not entry.explicit:
        return False, ()

    actual = entry.value
    if isinstance(actual, float) and not math.isfinite(actual):
        return False, ()

    if condition.operator == "exists":
        return True, entry.fact_ids

    exp = condition.expected
    matched = False
    if condition.operator == "eq":
        assert exp is not None and not isinstance(exp, tuple)
        matched = _scalar_equal(actual, exp)
    elif condition.operator == "ne":
        assert exp is not None and not isinstance(exp, tuple)
        matched = not _scalar_equal(actual, exp)
    elif condition.operator == "in":
        assert isinstance(exp, tuple)
        matched = any(_scalar_equal(actual, option) for option in exp)
    elif condition.operator in {"lt", "lte", "gt", "gte"}:
        if not _is_finite_number(actual) or not _is_finite_number(exp):
            return False, ()
        num_actual = float(actual)
        num_exp = float(exp)  # type: ignore[arg-type]
        if condition.operator == "lt":
            matched = num_actual < num_exp
        elif condition.operator == "lte":
            matched = num_actual <= num_exp
        elif condition.operator == "gt":
            matched = num_actual > num_exp
        else:
            matched = num_actual >= num_exp

    return (matched, entry.fact_ids if matched else ())


def _parse_strict_bool(fact: CaseFact) -> bool | None:
    val = fact.normalized_value
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        folded = val.strip().casefold()
        if folded in _TRUE_STRINGS:
            return True
        if folded in _FALSE_STRINGS:
            return False
    return None


def _fold_set(values: Sequence[str]) -> frozenset[str]:
    return frozenset(item.strip().casefold() for item in values)


_SPECIAL_OCC_FOLDED = _fold_set(SPECIAL_OCCUPATION_CASES)
_NON_EMP_INIT_FOLDED = _fold_set(NON_EMPLOYEE_TERMINATION_INITIATORS)
_NON_LABOR_NATURE_FOLDED = _fold_set(NON_LABOR_CONTRACT_NATURES)
_UNSUPPORTED_TYPES_FOLDED = _fold_set(UNSUPPORTED_CONTRACT_TYPES)


def _bucket_from_months(months: int) -> str | None:
    if 1 <= months < 12:
        return "FIXED_TERM_UNDER_12_MONTHS"
    if 12 <= months <= 36:
        return "FIXED_TERM_12_TO_36_MONTHS"
    return None


def _has_pre_refinement_blocking_fact(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> bool:
    for key in (
        "CONTRACT_TYPE",
        "EMPLOYEE_ROLE",
        "TERMINATION_SPECIAL_CASE",
        "TERMINATION_INITIATOR",
        "RESIGNATION_INTENT",
        "HAS_LABOR_CONTRACT",
        "CONTRACT_NATURE",
    ):
        _, err = resolve_single_explicit_fact(facts_by_key, key)
        if err == "CONFLICTING_FACTS":
            return True

    role_fact, _ = resolve_single_explicit_fact(facts_by_key, "EMPLOYEE_ROLE")
    if (
        issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION
        and role_fact is not None
        and isinstance(role_fact.normalized_value, str)
        and role_fact.normalized_value.strip().casefold() in _SPECIAL_OCC_FOLDED
    ):
        return True

    sc_pre_fact, _ = resolve_single_explicit_fact(facts_by_key, "TERMINATION_SPECIAL_CASE")
    if (
        issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION
        and sc_pre_fact is not None
        and isinstance(sc_pre_fact.normalized_value, str)
        and sc_pre_fact.normalized_value.strip().casefold() in _SPECIAL_OCC_FOLDED
    ):
        return True

    ct_fact, _ = resolve_single_explicit_fact(facts_by_key, "CONTRACT_TYPE")
    if ct_fact is not None and isinstance(ct_fact.normalized_value, str):
        ct_folded = ct_fact.normalized_value.strip().casefold()
        if ct_folded in _UNSUPPORTED_TYPES_FOLDED or ct_folded in _NON_LABOR_NATURE_FOLDED:
            return True

    if issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
        init_fact, _ = resolve_single_explicit_fact(facts_by_key, "TERMINATION_INITIATOR")
        if (
            init_fact is not None
            and isinstance(init_fact.normalized_value, str)
            and init_fact.normalized_value.strip().casefold() in _NON_EMP_INIT_FOLDED
        ):
            return True
        resign_fact, _ = resolve_single_explicit_fact(facts_by_key, "RESIGNATION_INTENT")
        if resign_fact is not None and _parse_strict_bool(resign_fact) is False:
            return True
    elif issue_code is IssueCode.CONTRACT_TERM:
        has_labor_fact, _ = resolve_single_explicit_fact(facts_by_key, "HAS_LABOR_CONTRACT")
        if has_labor_fact is not None and _parse_strict_bool(has_labor_fact) is False:
            return True
        nature_fact, _ = resolve_single_explicit_fact(facts_by_key, "CONTRACT_NATURE")
        if (
            nature_fact is not None
            and isinstance(nature_fact.normalized_value, str)
            and nature_fact.normalized_value.strip().casefold() in _NON_LABOR_NATURE_FOLDED
        ):
            return True
    return False


def _select_tool_outputs(
    outputs: Sequence[CalculatorOutputRecord],
    tool_name: str,
) -> tuple[list[CalculatorOutputRecord], bool]:
    matching = [rec for rec in outputs if rec.tool_name == tool_name and rec.ok]
    if len(matching) <= 1:
        return matching, False
    rule_ids = {rec.rule_id for rec in matching if rec.rule_id is not None}
    limits = {rec.limit_status for rec in matching if rec.limit_status is not None}
    if len(rule_ids) > 1 or len(limits) > 1:
        return matching, True
    return matching, False


def _build_rule_context(
    facts: Sequence[CaseFact],
    calc_records: Sequence[CalculatorOutputRecord],
) -> tuple[dict[str, ResolvedEvaluationValue], dict[str, str], bool]:
    """Assemble explicit normalized rule-condition context + calculator conflict indicator."""
    facts_by_key = group_facts(CaseIntakeResult(facts=list(facts), candidate_issues=[]))
    context: dict[str, ResolvedEvaluationValue] = {}
    defaulted_reasons: dict[str, str] = {}

    for key, key_facts in facts_by_key.items():
        fact, err = resolve_single_explicit_fact(facts_by_key, key)
        if err == "CONFLICTING_FACTS":
            context[key] = ResolvedEvaluationValue(value="", explicit=False, conflicting=True)
        elif err in {"INFERRED_FACT_NOT_ALLOWED", "NON_FINITE_VALUE"}:
            context[key] = ResolvedEvaluationValue(
                value="",
                fact_ids=tuple(item.fact_id for item in key_facts),
                explicit=False,
                inferred_only=True,
            )
        elif fact is not None:
            val = fact.normalized_value
            if isinstance(val, str):
                context[key] = ResolvedEvaluationValue(value=val.strip(), fact_ids=(fact.fact_id,))
            else:
                context[key] = ResolvedEvaluationValue(value=val, fact_ids=(fact.fact_id,))

    # 1. CONTRACT_DURATION_KIND (Điều 20.1)
    ct_fact, ct_err = resolve_single_explicit_fact(facts_by_key, "CONTRACT_TYPE")
    dur_fact, dur_err = resolve_single_explicit_fact(facts_by_key, "CONTRACT_DURATION")
    dur_months = (
        parse_positive_months(dur_fact) if dur_fact is not None and dur_err is None else None
    )
    if ct_err is not None:
        context["CONTRACT_DURATION_KIND"] = ResolvedEvaluationValue(
            value="", explicit=False, conflicting=(ct_err == "CONFLICTING_FACTS")
        )
    elif ct_fact is not None:
        folded = str(ct_fact.normalized_value).strip().casefold()
        if folded in INDEFINITE_FOLDED:
            context["CONTRACT_DURATION_KIND"] = ResolvedEvaluationValue(
                value="INDEFINITE", fact_ids=(ct_fact.fact_id,)
            )
        elif folded in (FIXED_TERM_ALIASES | FIXED_12_36_ALIASES | FIXED_UNDER_12_ALIASES):
            context["CONTRACT_DURATION_KIND"] = ResolvedEvaluationValue(
                value="FIXED_TERM", fact_ids=(ct_fact.fact_id,)
            )
    elif dur_fact is not None and dur_months is not None:
        context["CONTRACT_DURATION_KIND"] = ResolvedEvaluationValue(
            value="FIXED_TERM", fact_ids=(dur_fact.fact_id,)
        )

    # 2. CONTRACT_NOTICE_BUCKET (Điều 35.1)
    if ct_fact is not None and ct_err is None:
        folded = str(ct_fact.normalized_value).strip().casefold()
        if folded in INDEFINITE_FOLDED:
            context["CONTRACT_NOTICE_BUCKET"] = ResolvedEvaluationValue(
                value="INDEFINITE", fact_ids=(ct_fact.fact_id,)
            )
        elif folded in FIXED_12_36_ALIASES:
            context["CONTRACT_NOTICE_BUCKET"] = ResolvedEvaluationValue(
                value="FIXED_TERM_12_TO_36_MONTHS", fact_ids=(ct_fact.fact_id,)
            )
        elif folded in FIXED_UNDER_12_ALIASES:
            context["CONTRACT_NOTICE_BUCKET"] = ResolvedEvaluationValue(
                value="FIXED_TERM_UNDER_12_MONTHS", fact_ids=(ct_fact.fact_id,)
            )
        elif folded in FIXED_TERM_ALIASES and dur_fact is not None and dur_months is not None:
            bucket = _bucket_from_months(dur_months)
            if bucket is not None:
                context["CONTRACT_NOTICE_BUCKET"] = ResolvedEvaluationValue(
                    value=bucket, fact_ids=(ct_fact.fact_id, dur_fact.fact_id)
                )
    elif dur_fact is not None and dur_months is not None and ct_err is None:
        bucket = _bucket_from_months(dur_months)
        if bucket is not None:
            context["CONTRACT_NOTICE_BUCKET"] = ResolvedEvaluationValue(
                value=bucket, fact_ids=(dur_fact.fact_id,)
            )

    # 3. TERMINATION_SPECIAL_CASE (normalized uppercase + safe NONE default when unconfirmed absent)
    sc_fact, sc_err = resolve_single_explicit_fact(facts_by_key, "TERMINATION_SPECIAL_CASE")
    if sc_err is not None:
        context["TERMINATION_SPECIAL_CASE"] = ResolvedEvaluationValue(
            value="", explicit=False, conflicting=(sc_err == "CONFLICTING_FACTS")
        )
    elif sc_fact is not None:
        normalized_sc = str(sc_fact.normalized_value).strip().upper()
        if normalized_sc in {
            "NONE",
            *ARTICLE_35_2_NO_NOTICE_CASES,
            "SPECIAL_OCCUPATION_EXTERNAL_REGULATION",
        }:
            context["TERMINATION_SPECIAL_CASE"] = ResolvedEvaluationValue(
                value=normalized_sc, fact_ids=(sc_fact.fact_id,)
            )
    elif not has_wage_delay_amount_or_duration(facts_by_key):
        context["TERMINATION_SPECIAL_CASE"] = ResolvedEvaluationValue(
            value="NONE", fact_ids=(), explicit=True, defaulted=True
        )
        defaulted_reasons["TERMINATION_SPECIAL_CASE"] = (
            "Không có dữ kiện về trường hợp đặc biệt tại khoản 2 Điều 35; "
            "giả định thuộc nhóm báo trước thông thường (TERMINATION_SPECIAL_CASE=NONE)."
        )

    # 4. EFFECTIVE_SPECIAL_OCCUPATION
    role_fact, role_err = resolve_single_explicit_fact(facts_by_key, "EMPLOYEE_ROLE")
    sc_entry = context.get("TERMINATION_SPECIAL_CASE")
    if role_err is not None:
        context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
            value=False, explicit=False, conflicting=(role_err == "CONFLICTING_FACTS")
        )
    elif role_fact is not None:
        normalized_role = str(role_fact.normalized_value).strip().upper()
        if normalized_role == "SPECIAL_OCCUPATION":
            context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
                value=True, fact_ids=(role_fact.fact_id,)
            )
        elif normalized_role == "STANDARD":
            if sc_entry is not None and sc_entry.value == "SPECIAL_OCCUPATION_EXTERNAL_REGULATION":
                context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
                    value=False, explicit=False, conflicting=True
                )
            else:
                context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
                    value=False, fact_ids=(role_fact.fact_id,)
                )
    elif (
        sc_entry is not None
        and sc_entry.explicit
        and sc_entry.value == "SPECIAL_OCCUPATION_EXTERNAL_REGULATION"
    ):
        context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
            value=True, fact_ids=sc_entry.fact_ids
        )
    else:
        context["EFFECTIVE_SPECIAL_OCCUPATION"] = ResolvedEvaluationValue(
            value=False, fact_ids=(), explicit=True, defaulted=True
        )
        defaulted_reasons["EMPLOYEE_ROLE"] = (
            "Chưa ghi nhận nghề nghiệp đặc thù; giả định áp dụng cho vị trí lao động "
            "thông thường (EMPLOYEE_ROLE=STANDARD)."
        )

    # 5. FORCE_MAJEURE_WAGE_DELAY (strict boolean parser; never bool("false") == True)
    fm_fact, fm_err = resolve_single_explicit_fact(facts_by_key, "FORCE_MAJEURE_WAGE_DELAY")
    if fm_err is not None:
        context["FORCE_MAJEURE_WAGE_DELAY"] = ResolvedEvaluationValue(
            value=False, explicit=False, conflicting=(fm_err == "CONFLICTING_FACTS")
        )
    elif fm_fact is not None:
        parsed_fm = _parse_strict_bool(fm_fact)
        if parsed_fm is None:
            context["FORCE_MAJEURE_WAGE_DELAY"] = ResolvedEvaluationValue(
                value=False, explicit=False
            )
        else:
            context["FORCE_MAJEURE_WAGE_DELAY"] = ResolvedEvaluationValue(
                value=parsed_fm, fact_ids=(fm_fact.fact_id,)
            )

    # 6. Calculator MCP output projection (never duplicates duration/notice arithmetic locally)
    duration_outputs, duration_conflict = _select_tool_outputs(
        calc_records, "calculate_contract_duration"
    )
    _, notice_conflict = _select_tool_outputs(calc_records, "calculate_notice_period")
    if duration_outputs and not duration_conflict and duration_outputs[0].limit_status is not None:
        context["CALC_DURATION_LIMIT_STATUS"] = ResolvedEvaluationValue(
            value=duration_outputs[0].limit_status, fact_ids=()
        )

    return context, defaulted_reasons, (duration_conflict or notice_conflict)


def _match_single_rule(
    candidates: Sequence[DecisionRule],
    context: Mapping[str, ResolvedEvaluationValue],
) -> tuple[DecisionRule | None, tuple[str, ...], str | None]:
    matches: list[tuple[DecisionRule, tuple[str, ...]]] = []
    for rule in candidates:
        used_facts: list[str] = []
        ok = True
        for cond in rule.conditions:
            cond_ok, cond_fact_ids = evaluate_condition(cond, context)
            if not cond_ok:
                ok = False
                break
            used_facts.extend(cond_fact_ids)
        if ok:
            matches.append((rule, tuple(dict.fromkeys(used_facts))))

    if len(matches) == 1:
        matched_rule, matched_facts = matches[0]
        return matched_rule, matched_facts, None
    if len(matches) > 1:
        return None, (), "AMBIGUOUS_RULE_MATCH"
    return None, (), None


def _diagnose_no_match(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    context: Mapping[str, ResolvedEvaluationValue],
) -> str:
    if issue_code is IssueCode.CONTRACT_TERM:
        dur_kind = context.get("CONTRACT_DURATION_KIND")
        if dur_kind is not None and dur_kind.explicit and dur_kind.value == "FIXED_TERM":
            if "CALC_DURATION_LIMIT_STATUS" not in context:
                return "CALCULATOR_OUTPUT_UNAVAILABLE"
    elif issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
        if (
            has_wage_delay_amount_or_duration(facts_by_key)
            and context.get("TERMINATION_SPECIAL_CASE") is None
        ):
            return "UNCONFIRMED_SPECIAL_CASE_FOR_WAGE_DELAY"
        ct_fact, _ = resolve_single_explicit_fact(facts_by_key, "CONTRACT_TYPE")
        sc_entry = context.get("TERMINATION_SPECIAL_CASE")
        if (
            ct_fact is not None
            and str(ct_fact.normalized_value).strip().casefold() in FIXED_TERM_ALIASES
            and sc_entry is not None
            and sc_entry.value == "NONE"
            and "CONTRACT_NOTICE_BUCKET" not in context
        ):
            return "CONTRACT_DURATION_BUCKET_UNKNOWN"
    return "NO_MATCHING_ACTIVE_RULE"


def _matching_calculator_outputs(
    rule: DecisionRule,
    calc_records: Sequence[CalculatorOutputRecord],
) -> tuple[tuple[str, ...], bool]:
    tool_name = (
        "calculate_contract_duration"
        if rule.issue_code is IssueCode.CONTRACT_TERM
        else "calculate_notice_period"
    )
    ok_calls = [rec for rec in calc_records if rec.tool_name == tool_name and rec.ok]
    if not ok_calls:
        return (), False
    expected = rule.expected_calculator_rule_id
    for rec in ok_calls:
        if expected is None:
            if rec.rule_id not in {None, "CONTRACT_ART20_1_A_INDEFINITE"}:
                return (), True
        elif rec.rule_id is not None and rec.rule_id != expected:
            return (), True
    return tuple(dict.fromkeys(rec.call_id for rec in ok_calls)), False


def _insufficient_application(
    app_id: str,
    issue_code: IssueCode,
    outcome_code: str,
    summary_vi: str,
    *,
    supporting_fact_ids: tuple[str, ...] = (),
    strength: ConclusionStrength = ConclusionStrength.INSUFFICIENT_FACTS,
    caveats: tuple[str, ...] = (),
) -> LegalApplication:
    return LegalApplication(
        application_id=app_id,
        issue_code=issue_code,
        rule_id=None,
        rule_version=None,
        facts_used=supporting_fact_ids,
        evidence_chunk_ids=(),
        calculator_call_ids=(),
        outcome_code=outcome_code,
        outcome_summary_vi=summary_vi,
        conclusion_strength=strength,
        assumptions=(UNVERIFIED_FACTS_ASSUMPTION_VI,),
        caveats=caveats,
        legal_basis=(),
    )


def apply_decision_rules(
    refined_issues: Sequence[RefinedIssue],
    facts: Sequence[CaseFact],
    calculator_outputs: Sequence[CalculatorOutputRecord | Mapping[str, Any]] = (),
    retrieved_evidence: Sequence[str | RetrievedEvidenceSnapshot | Mapping[str, Any]] = (),
    rules: Sequence[DecisionRule] | DecisionRuleRegistry | None = None,
    *,
    missing_fact_report: MissingFactReport | None = None,
    issue_registry: IssueRegistry | None = None,
    require_retrieved_evidence: bool = True,
    as_of_date: date | None = None,
    provision_versions: Sequence[ProvisionVersionSnapshot] | None = None,
    provenance_verified: bool = False,
) -> CaseRuleEvaluationResult:
    """Apply active DecisionRules deterministically with zero LLM calls and fail-closed gates."""
    active_issue_registry = default_issue_registry() if issue_registry is None else issue_registry
    if rules is None:
        all_rules = default_decision_rule_registry().rules
    elif isinstance(rules, DecisionRuleRegistry):
        all_rules = rules.rules
    else:
        all_rules = tuple(rules)

    fact_ids_seen = [fact.fact_id for fact in facts]
    if len(fact_ids_seen) != len(set(fact_ids_seen)):
        apps = tuple(
            _insufficient_application(
                f"APP-{idx:03d}",
                issue.issue_code,
                "INVALID_CASE_FACTS",
                "Không thể áp dụng quy tắc do danh sách sự kiện chứa fact_id trùng lặp.",
            )
            for idx, issue in enumerate(refined_issues, start=1)
        )
        return CaseRuleEvaluationResult(
            applications=apps,
            skipped_issues=(),
            llm_call_count=0,
            critical_fact_leakage_blocked_count=len(apps),
            provenance_verified=provenance_verified,
        )

    calc_records = parse_calculator_outputs(calculator_outputs)
    retrieved_chunk_ids = extract_retrieved_chunk_ids(retrieved_evidence)

    candidate_codes = list(dict.fromkeys(issue.issue_code for issue in refined_issues))
    intake_proxy = CaseIntakeResult(
        facts=list(facts),
        candidate_issues=[CandidateIssue(issue_code=code) for code in candidate_codes],
    )
    computed_report = detect_missing_facts(intake_proxy, active_issue_registry)
    filtered_report = clarification_report_for_unresolved_issues(
        intake_proxy, computed_report, active_issue_registry
    )
    facts_by_key = group_facts(intake_proxy)
    context, defaulted_reasons, has_calc_conflict = _build_rule_context(facts, calc_records)

    applications: list[LegalApplication] = []
    skipped_issues: list[SkippedIssueApplication] = []
    leakage_blocked = 0
    incompatible_count = 0
    app_counter = 1

    def _next_app_id() -> str:
        nonlocal app_counter
        app_id = f"APP-{app_counter:03d}"
        app_counter += 1
        return app_id

    for issue in refined_issues:
        if issue.status is RefinedIssueStatus.RESOLVED_OUT:
            skipped_issues.append(
                SkippedIssueApplication(
                    issue_code=issue.issue_code,
                    status=issue.status,
                    reason_code=issue.rationale_code,
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        if issue.status is RefinedIssueStatus.POSSIBLE:
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "ISSUE_REQUIRES_CLARIFICATION",
                    "Chưa đủ sự kiện bắt buộc để áp dụng quy tắc; cần làm rõ thông tin còn thiếu.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        if issue.status is RefinedIssueStatus.UNSUPPORTED_SCOPE:
            eff_special = context.get("EFFECTIVE_SPECIAL_OCCUPATION")
            if issue.issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION and (
                issue.rationale_code == "SPECIAL_OCCUPATION_EXTERNAL_REGULATION"
                or (eff_special is not None and eff_special.explicit and eff_special.value is True)
            ):
                special_candidates = [
                    r
                    for r in all_rules
                    if r.review_status is RuleReviewStatus.REVIEWED_ACTIVE
                    and r.rule_id == "DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL"
                ]
                if (
                    as_of_date is not None or provision_versions is not None
                ) and special_candidates:
                    compat = check_rule_source_compatibility(
                        special_candidates[0], provision_versions or (), as_of_date
                    )
                    if not compat.compatible:
                        incompatible_count += 1
                        applications.append(
                            _insufficient_application(
                                _next_app_id(),
                                issue.issue_code,
                                "RULE_VERSION_UNAVAILABLE",
                                "Không có phiên bản quy tắc phù hợp với mốc thời gian/nguồn luật "
                                "yêu cầu.",
                                supporting_fact_ids=issue.supporting_fact_ids,
                            )
                        )
                        continue
                if special_candidates:
                    matched_special = special_candidates[0]
                    calc_ids, _ = _matching_calculator_outputs(matched_special, calc_records)
                    present_chunks = tuple(
                        b.source_chunk_id
                        for b in matched_special.legal_basis
                        if b.source_chunk_id in retrieved_chunk_ids
                    )
                    used = tuple(
                        dict.fromkeys(
                            [
                                *(eff_special.fact_ids if eff_special is not None else ()),
                                *issue.supporting_fact_ids,
                            ]
                        )
                    )
                    applications.append(
                        LegalApplication(
                            application_id=_next_app_id(),
                            issue_code=issue.issue_code,
                            rule_id=matched_special.rule_id,
                            rule_version=matched_special.rule_version,
                            facts_used=used,
                            evidence_chunk_ids=present_chunks,
                            calculator_call_ids=calc_ids,
                            outcome_code=matched_special.outcome_code,
                            outcome_summary_vi=matched_special.outcome_summary_vi,
                            conclusion_strength=ConclusionStrength.EXTERNAL_REGULATION_REQUIRED,
                            assumptions=(
                                UNVERIFIED_FACTS_ASSUMPTION_VI,
                                *matched_special.default_assumptions_vi,
                            ),
                            caveats=matched_special.caveats_vi,
                            legal_basis=matched_special.legal_basis,
                        )
                    )
                    continue

            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    issue.rationale_code,
                    "Tình huống nằm ngoài phạm vi Bộ luật Lao động mà quy tắc hiện tại hỗ trợ.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                    strength=ConclusionStrength.UNSUPPORTED_SCOPE,
                )
            )
            continue

        # issue.status is ACTIVE — enforce strict critical-fact anti-leakage gate.
        eligible_by_computed = filtered_report.is_issue_eligible(issue.issue_code)
        eligible_by_caller = (
            True
            if missing_fact_report is None
            else missing_fact_report.is_issue_eligible(issue.issue_code)
        )
        blocked_pre = _has_pre_refinement_blocking_fact(issue.issue_code, facts_by_key)
        if not (eligible_by_computed and eligible_by_caller) or blocked_pre:
            leakage_blocked += 1
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "CRITICAL_FACT_LEAKAGE_BLOCKED",
                    "Bị chặn áp dụng quy tắc vì còn thiếu hoặc xung đột dữ kiện trọng yếu.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        issue_active_rules = [
            r
            for r in all_rules
            if r.issue_code is issue.issue_code
            and r.review_status is RuleReviewStatus.REVIEWED_ACTIVE
        ]
        if not issue_active_rules:
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "NO_ACTIVE_RULES_AVAILABLE",
                    "Không có quy tắc đã rà soát (REVIEWED_ACTIVE) khả dụng cho vấn đề này.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        if as_of_date is not None or provision_versions is not None:
            compatible_rules = [
                r
                for r in issue_active_rules
                if check_rule_source_compatibility(
                    r, provision_versions or (), as_of_date
                ).compatible
            ]
            if not compatible_rules:
                incompatible_count += 1
                applications.append(
                    _insufficient_application(
                        _next_app_id(),
                        issue.issue_code,
                        "RULE_VERSION_UNAVAILABLE",
                        "Không có phiên bản quy tắc phù hợp với mốc thời gian/nguồn luật yêu cầu.",
                        supporting_fact_ids=issue.supporting_fact_ids,
                    )
                )
                continue
            issue_active_rules = compatible_rules

        if has_calc_conflict:
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "CALCULATOR_RULE_CONFLICT",
                    "Kết quả công cụ calculator không đồng nhất giữa các lần gọi.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        matched_rule, used_facts, match_err = _match_single_rule(issue_active_rules, context)
        if matched_rule is None:
            failure_code = match_err or _diagnose_no_match(issue.issue_code, facts_by_key, context)
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    failure_code,
                    "Không đủ điều kiện nhất quán để kết luận từ tập quy tắc hiện có.",
                    supporting_fact_ids=issue.supporting_fact_ids,
                )
            )
            continue

        calc_ids, calc_mismatch = _matching_calculator_outputs(matched_rule, calc_records)
        if calc_mismatch:
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "CALCULATOR_RULE_CONFLICT",
                    "Kết quả từ công cụ calculator mâu thuẫn với quy tắc pháp lý được chọn.",
                    supporting_fact_ids=used_facts or issue.supporting_fact_ids,
                )
            )
            continue

        required_chunks = tuple(dict.fromkeys(b.source_chunk_id for b in matched_rule.legal_basis))
        present_chunks = tuple(cid for cid in required_chunks if cid in retrieved_chunk_ids)
        if (
            require_retrieved_evidence
            and matched_rule.default_strength is not ConclusionStrength.EXTERNAL_REGULATION_REQUIRED
            and len(present_chunks) != len(required_chunks)
        ):
            applications.append(
                _insufficient_application(
                    _next_app_id(),
                    issue.issue_code,
                    "REQUIRED_EVIDENCE_NOT_RETRIEVED",
                    "Thiếu đoạn nguồn luật canonical bắt buộc trong bằng chứng đã truy xuất.",
                    supporting_fact_ids=used_facts or issue.supporting_fact_ids,
                )
            )
            continue

        assumptions: list[str] = [
            UNVERIFIED_FACTS_ASSUMPTION_VI,
            *matched_rule.default_assumptions_vi,
        ]
        if matched_rule.issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
            sc_ctx = context.get("TERMINATION_SPECIAL_CASE")
            if (
                sc_ctx is not None
                and sc_ctx.defaulted
                and "TERMINATION_SPECIAL_CASE" in defaulted_reasons
            ):
                assumptions.append(defaulted_reasons["TERMINATION_SPECIAL_CASE"])
            role_ctx = context.get("EFFECTIVE_SPECIAL_OCCUPATION")
            if role_ctx is not None and role_ctx.defaulted and "EMPLOYEE_ROLE" in defaulted_reasons:
                assumptions.append(defaulted_reasons["EMPLOYEE_ROLE"])

        caveats = list(matched_rule.caveats_vi)
        final_facts = list(used_facts)
        renewal_fact, renewal_err = resolve_single_explicit_fact(
            facts_by_key, "CONTRACT_RENEWAL_COUNT"
        )
        if (
            matched_rule.issue_code is IssueCode.CONTRACT_TERM
            and renewal_err is None
            and renewal_fact is not None
        ):
            final_facts.append(renewal_fact.fact_id)
            caveats.append(
                "Có thông tin về gia hạn/ký lại hợp đồng; số lần ký hợp đồng xác định thời hạn "
                "và hậu quả theo khoản 2 Điều 20 cần đối chiếu thêm toàn bộ lịch sử hợp đồng."
            )

        applications.append(
            LegalApplication(
                application_id=_next_app_id(),
                issue_code=issue.issue_code,
                rule_id=matched_rule.rule_id,
                rule_version=matched_rule.rule_version,
                facts_used=tuple(dict.fromkeys(final_facts)),
                evidence_chunk_ids=present_chunks,
                calculator_call_ids=calc_ids,
                outcome_code=matched_rule.outcome_code,
                outcome_summary_vi=matched_rule.outcome_summary_vi,
                conclusion_strength=matched_rule.default_strength,
                assumptions=tuple(dict.fromkeys(assumptions)),
                caveats=tuple(dict.fromkeys(caveats)),
                legal_basis=matched_rule.legal_basis,
            )
        )

    return CaseRuleEvaluationResult(
        applications=tuple(applications),
        skipped_issues=tuple(skipped_issues),
        llm_call_count=0,
        critical_fact_leakage_blocked_count=leakage_blocked,
        incompatible_rule_count=incompatible_count,
        provenance_verified=provenance_verified,
    )
