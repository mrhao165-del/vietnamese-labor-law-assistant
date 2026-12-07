"""Controlled, immutable, zero-LLM what-if fact override comparison for Week 8."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    LegalApplication,
    RetrievedEvidenceSnapshot,
    parse_calculator_outputs,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_refinement import refine_issues
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    FACT_KEY_PATTERN,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssue
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.options import (
    DecisionOption,
    build_decision_options,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService

_EXACT_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_AUXILIARY_DEFAULT_FACT_TYPES: Mapping[str, str] = {
    "UNPAID_WAGES_AMOUNT": "MONEY",
    "UNPAID_WAGES_DURATION": "DURATION",
    "TERMINATION_INITIATOR": "ENUM",
    "RESIGNATION_INTENT": "BOOLEAN",
    "HAS_LABOR_CONTRACT": "BOOLEAN",
    "CONTRACT_NATURE": "ENUM",
}

CALCULATOR_DEPENDENT_FACT_KEYS: frozenset[str] = frozenset(
    {
        "CONTRACT_TYPE",
        "CONTRACT_DURATION",
        "CONTRACT_START_DATE",
        "CONTRACT_END_DATE",
        "TERMINATION_SPECIAL_CASE",
        "EMPLOYEE_ROLE",
    }
)


def allowed_what_if_fact_types(registry: IssueRegistry | None = None) -> dict[str, str]:
    """Return mapping of allowlisted fact_key -> default fact_type from IssueRegistry."""
    active_registry = default_issue_registry() if registry is None else registry
    mapping: dict[str, str] = {}
    for defn in active_registry.issues:
        for req in defn.fact_requirements:
            default_type = req.accepted_fact_types[0]
            mapping.setdefault(req.fact_key, default_type)
            for alt_key in req.satisfied_by_any_of + req.non_exact_fact_keys:
                mapping.setdefault(alt_key, default_type)
    for key, ftype in _AUXILIARY_DEFAULT_FACT_TYPES.items():
        mapping.setdefault(key, ftype)
    return mapping


ALLOWED_WHAT_IF_FACT_KEYS: frozenset[str] = frozenset(allowed_what_if_fact_types().keys())


class _StrictWhatIfModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WhatIfOverride(_StrictWhatIfModel):
    """Single explicit user-stated fact override without hidden assumptions."""

    fact_key: str = Field(pattern=FACT_KEY_PATTERN)
    override_value: NormalizedValue
    source_ref: str = Field(pattern=r"^user_message:[A-Za-z0-9_-]{1,80}$")
    override_raw_value: str | None = Field(default=None, min_length=1, max_length=2000)
    fact_type: str | None = Field(default=None, pattern=FACT_KEY_PATTERN)

    @field_validator("override_value")
    @classmethod
    def reject_non_finite_or_blank(cls, value: NormalizedValue) -> NormalizedValue:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("override_value float must be finite")
        if isinstance(value, str) and not value.strip():
            raise ValueError("override_value string must not be blank")
        return value

    @field_validator("override_raw_value")
    @classmethod
    def reject_blank_raw_value(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("override_raw_value must not be blank")
        return value

    @model_validator(mode="after")
    def validate_key_and_date_literal(self) -> WhatIfOverride:
        if self.fact_key not in ALLOWED_WHAT_IF_FACT_KEYS:
            raise ValueError(f"unsupported what-if override fact_key {self.fact_key!r}")
        raw_text = (
            self.override_raw_value
            if self.override_raw_value is not None
            else str(self.override_value)
        )
        if (
            isinstance(self.override_value, str)
            and _EXACT_ISO_DATE_RE.fullmatch(self.override_value)
            and self.override_value not in raw_text
        ):
            raise ValueError("exact ISO override_value must appear literally in override_raw_value")
        return self


class WhatIfOutcomeDelta(_StrictWhatIfModel):
    """Structured per-issue difference between base and overridden legal applications."""

    issue_code: IssueCode
    base_rule_id: str | None = None
    override_rule_id: str | None = None
    base_outcome_code: str | None = None
    override_outcome_code: str | None = None
    base_strength: str | None = None
    override_strength: str | None = None
    summary_vi: str = Field(min_length=1, max_length=600)


class WhatIfComparison(_StrictWhatIfModel):
    """Immutable comparison between base case and explicitly overridden what-if case."""

    base_applications: tuple[LegalApplication, ...]
    override_applications: tuple[LegalApplication, ...]
    base_options: tuple[DecisionOption, ...] = ()
    override_options: tuple[DecisionOption, ...] = ()
    applied_overrides: tuple[WhatIfOverride, ...]
    changed_outcomes: tuple[str, ...]
    outcome_deltas: tuple[WhatIfOutcomeDelta, ...] = ()
    unchanged_assumptions: tuple[str, ...]
    recalculated_calculator_required: bool = False
    dropped_stale_calculator_call_ids: tuple[str, ...] = ()
    override_missing_facts: tuple[str, ...] = ()
    hidden_assumption_count: int = Field(default=0, ge=0)
    warnings: tuple[str, ...] = ()


def _next_whatif_fact_id(used_ids: set[str], counter: int) -> tuple[str, int]:
    idx = counter
    while f"CF-WHATIF-{idx:03d}" in used_ids:
        idx += 1
    fid = f"CF-WHATIF-{idx:03d}"
    used_ids.add(fid)
    return fid, idx + 1


def _resolve_fact_type(
    override: WhatIfOverride,
    existing_facts: Sequence[CaseFact],
    default_types: Mapping[str, str],
) -> str:
    if override.fact_type is not None:
        return override.fact_type
    for fact in existing_facts:
        if fact.fact_key == override.fact_key:
            return fact.fact_type
    return default_types[override.fact_key]


def _count_hidden_assumptions(
    base_snapshot: tuple[dict[str, Any], ...],
    base_facts_after: Sequence[CaseFact],
    override_facts: Sequence[CaseFact],
    requested_keys: set[str],
) -> int:
    violations = 0
    if tuple(f.model_dump(mode="json") for f in base_facts_after) != base_snapshot:
        violations += 1

    base_untouched = [f for f in base_facts_after if f.fact_key not in requested_keys]
    override_untouched = [f for f in override_facts if f.fact_key not in requested_keys]
    if base_untouched != override_untouched:
        base_set = {f.model_dump_json() for f in base_untouched}
        over_set = {f.model_dump_json() for f in override_untouched}
        violations += max(1, len(base_set ^ over_set))

    overridden_entries = [f for f in override_facts if f.fact_key in requested_keys]
    overridden_keys = {f.fact_key for f in overridden_entries}
    if overridden_keys != requested_keys or len(overridden_entries) != len(requested_keys):
        violations += max(1, len(overridden_keys ^ requested_keys))
    if any(f.assertion_mode is not AssertionMode.EXPLICIT for f in overridden_entries):
        violations += sum(
            1 for f in overridden_entries if f.assertion_mode is not AssertionMode.EXPLICIT
        )
    return violations


def _build_outcome_deltas(
    base_apps: Sequence[LegalApplication],
    override_apps: Sequence[LegalApplication],
) -> tuple[tuple[str, ...], tuple[WhatIfOutcomeDelta, ...]]:
    base_by_issue = {app.issue_code: app for app in base_apps}
    over_by_issue = {app.issue_code: app for app in override_apps}
    ordered_issues = tuple(dict.fromkeys([*base_by_issue.keys(), *over_by_issue.keys()]))
    changed: list[str] = []
    deltas: list[WhatIfOutcomeDelta] = []
    for issue_code in ordered_issues:
        b_app = base_by_issue.get(issue_code)
        o_app = over_by_issue.get(issue_code)
        b_sig = (
            (b_app.rule_id, b_app.outcome_code, b_app.conclusion_strength.value)
            if b_app is not None
            else (None, None, None)
        )
        o_sig = (
            (o_app.rule_id, o_app.outcome_code, o_app.conclusion_strength.value)
            if o_app is not None
            else (None, None, None)
        )
        if b_sig == o_sig:
            continue
        changed.append(f"{issue_code.value}: {b_sig[1] or 'NONE'} -> {o_sig[1] or 'NONE'}")
        summary = (
            f"Với vấn đề {issue_code.value}, kết quả giả định đổi từ "
            f"{b_sig[1] or 'NONE'} ({b_sig[2] or 'N/A'}) sang "
            f"{o_sig[1] or 'NONE'} ({o_sig[2] or 'N/A'})."
        )
        deltas.append(
            WhatIfOutcomeDelta(
                issue_code=issue_code,
                base_rule_id=b_sig[0],
                override_rule_id=o_sig[0],
                base_outcome_code=b_sig[1],
                override_outcome_code=o_sig[1],
                base_strength=b_sig[2],
                override_strength=o_sig[2],
                summary_vi=summary,
            )
        )
    return tuple(changed), tuple(deltas)


def compare_what_if(
    base_intake: CaseIntakeResult,
    overrides: Sequence[WhatIfOverride],
    *,
    rule_service: DecisionSupportRuleService,
    base_refined_issues: Sequence[RefinedIssue] | None = None,
    base_calculator_outputs: Sequence[CalculatorOutputRecord | Mapping[str, Any]] = (),
    override_calculator_outputs: Sequence[CalculatorOutputRecord | Mapping[str, Any]] | None = None,
    retrieved_evidence: Sequence[str | RetrievedEvidenceSnapshot | Mapping[str, Any]] = (),
    as_of_date: date | None = None,
) -> WhatIfComparison:
    """Evaluate explicit fact overrides on an immutable copy without hidden assumptions."""
    if not overrides:
        raise ValueError("at least one explicit WhatIfOverride is required")

    requested_keys: set[str] = set()
    for item in overrides:
        if item.fact_key in requested_keys:
            raise ValueError(f"duplicate what-if override fact_key {item.fact_key!r}")
        requested_keys.add(item.fact_key)

    base_snapshot = tuple(f.model_dump(mode="json") for f in base_intake.facts)
    issue_registry = rule_service.issue_registry
    default_types = allowed_what_if_fact_types(issue_registry)

    base_missing = detect_missing_facts(base_intake, registry=issue_registry)
    effective_base_refined = (
        tuple(refine_issues(base_intake, base_missing, registry=issue_registry))
        if base_refined_issues is None
        else tuple(base_refined_issues)
    )
    parsed_base_calcs = parse_calculator_outputs(base_calculator_outputs)
    base_eval = rule_service.evaluate_case(
        base_intake,
        effective_base_refined,
        missing_fact_report=base_missing,
        calculator_outputs=parsed_base_calcs,
        retrieved_evidence=retrieved_evidence,
        as_of_date=as_of_date,
    )
    base_options = build_decision_options(base_eval, facts=base_intake.facts)

    # Construct an isolated fact list modifying strictly the user-requested fact keys.
    preserved_facts = [
        f.model_copy(deep=True) for f in base_intake.facts if f.fact_key not in requested_keys
    ]
    used_ids = {f.fact_id for f in preserved_facts} | {f.fact_id for f in base_intake.facts}
    counter = 1
    injected_facts: list[CaseFact] = []
    for item in overrides:
        raw_text = (
            item.override_raw_value
            if item.override_raw_value is not None
            else str(item.override_value)
        )
        fid, counter = _next_whatif_fact_id(used_ids, counter)
        injected_facts.append(
            CaseFact(
                fact_id=fid,
                fact_key=item.fact_key,
                fact_type=_resolve_fact_type(item, base_intake.facts, default_types),
                raw_value=raw_text,
                normalized_value=item.override_value,
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref=item.source_ref,
                source_span=SourceSpan(start_offset=0, end_offset=len(raw_text), text=raw_text),
            )
        )

    override_facts = [*preserved_facts, *injected_facts]
    override_intake = CaseIntakeResult(
        facts=override_facts,
        candidate_issues=[ci.model_copy(deep=True) for ci in base_intake.candidate_issues],
    )
    override_missing = detect_missing_facts(override_intake, registry=issue_registry)
    override_refined = tuple(
        refine_issues(override_intake, override_missing, registry=issue_registry)
    )

    warnings: list[str] = []
    touches_calc = bool(requested_keys & CALCULATOR_DEPENDENT_FACT_KEYS)
    dropped_calc_ids: tuple[str, ...] = ()
    recalc_required = False
    if override_calculator_outputs is not None:
        effective_override_calcs = parse_calculator_outputs(override_calculator_outputs)
    elif touches_calc and parsed_base_calcs:
        effective_override_calcs = ()
        dropped_calc_ids = tuple(c.call_id for c in parsed_base_calcs)
        recalc_required = True
        warnings.append("STALE_CALCULATOR_OUTPUTS_DROPPED_FOR_OVERRIDE")
    else:
        effective_override_calcs = parsed_base_calcs

    override_eval = rule_service.evaluate_case(
        override_intake,
        override_refined,
        missing_fact_report=override_missing,
        calculator_outputs=effective_override_calcs,
        retrieved_evidence=retrieved_evidence,
        as_of_date=as_of_date,
    )
    override_options = build_decision_options(override_eval, facts=override_intake.facts)

    changed_outcomes, outcome_deltas = _build_outcome_deltas(
        base_eval.applications, override_eval.applications
    )
    base_assumptions = {a for app in base_eval.applications for a in app.assumptions}
    override_assumptions = {a for app in override_eval.applications for a in app.assumptions}
    unchanged_assumptions = tuple(
        dict.fromkeys(
            a
            for app in base_eval.applications
            for a in app.assumptions
            if a in base_assumptions and a in override_assumptions
        )
    )

    missing_keys = tuple(dict.fromkeys(item.fact_key for item in override_missing.missing_facts))
    if missing_keys:
        warnings.append("OVERRIDE_REQUIRES_ADDITIONAL_FACTS")

    hidden_count = _count_hidden_assumptions(
        base_snapshot,
        base_intake.facts,
        override_intake.facts,
        requested_keys,
    )

    return WhatIfComparison(
        base_applications=base_eval.applications,
        override_applications=override_eval.applications,
        base_options=base_options,
        override_options=override_options,
        applied_overrides=tuple(overrides),
        changed_outcomes=changed_outcomes,
        outcome_deltas=outcome_deltas,
        unchanged_assumptions=unchanged_assumptions,
        recalculated_calculator_required=recalc_required,
        dropped_stale_calculator_call_ids=dropped_calc_ids,
        override_missing_facts=missing_keys,
        hidden_assumption_count=hidden_count,
        warnings=tuple(dict.fromkeys(warnings)),
    )
