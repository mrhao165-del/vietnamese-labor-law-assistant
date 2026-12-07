"""Deterministic, pure-function detector for issue-driven missing and conflicting facts."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    AcceptancePolicy,
    FactCriticality,
    FactRequirement,
    FactTrigger,
    IssueDefinition,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
)
from vietnamese_labor_law_assistant.decision_support.timeline import (
    EVENT_TYPE_TO_PRIMARY_FACT_KEY,
    CaseEventType,
    CaseTimeline,
    TemporalConflict,
    build_timeline_from_facts,
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CRITICALITY_RANK: Mapping[FactCriticality, int] = {
    FactCriticality.CRITICAL: 3,
    FactCriticality.IMPORTANT: 2,
    FactCriticality.OPTIONAL: 1,
}


class _StrictMissingFactModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MissingFactReason(StrEnum):
    """Deterministic explanation of why a required fact cannot satisfy rule preconditions."""

    ABSENT = "ABSENT"
    INFERRED_NOT_ALLOWED = "INFERRED_NOT_ALLOWED"
    NON_EXACT_VALUE = "NON_EXACT_VALUE"
    CONFLICTING_VALUES = "CONFLICTING_VALUES"
    CONDITIONAL_TRIGGERED = "CONDITIONAL_TRIGGERED"


class MissingFactItem(_StrictMissingFactModel):
    """Single unresolved fact requirement scoped to an IssueCode."""

    issue_code: IssueCode
    fact_key: str = Field(min_length=1)
    criticality: FactCriticality
    reason: MissingFactReason
    information_value: int = Field(ge=1, le=100)
    related_fact_ids: tuple[str, ...] = ()


class IssueFactStatus(_StrictMissingFactModel):
    """Per-issue sufficiency status blocking substantive rules when critical facts are missing."""

    issue_code: IssueCode
    satisfied_fact_keys: tuple[str, ...] = ()
    missing_facts: tuple[MissingFactItem, ...] = ()
    has_critical_missing: bool
    eligible_for_substantive_rule: bool

    @model_validator(mode="after")
    def validate_critical_gate(self) -> IssueFactStatus:
        """Guarantee that missing critical facts always block substantive rule execution."""
        if self.has_critical_missing and self.eligible_for_substantive_rule:
            raise ValueError(
                "eligible_for_substantive_rule must be False when has_critical_missing is True"
            )
        return self


class MissingFactReport(_StrictMissingFactModel):
    """Aggregated missing-fact analysis across all candidate issues in a case intake."""

    issue_statuses: tuple[IssueFactStatus, ...] = ()
    missing_facts: tuple[MissingFactItem, ...] = ()
    requires_clarification: bool
    has_any_eligible_issue: bool

    def is_issue_eligible(self, issue_code: IssueCode) -> bool:
        """Return whether ``issue_code`` exists in the report and passed critical-fact gating."""
        for status in self.issue_statuses:
            if status.issue_code == issue_code:
                return status.eligible_for_substantive_rule
        return False


def _is_blank_value(value: NormalizedValue) -> bool:
    return isinstance(value, str) and not value.strip()


def _normalized_identity(value: NormalizedValue) -> tuple[str, NormalizedValue]:
    if isinstance(value, str):
        return ("str", value.strip().casefold())
    return (type(value).__name__, value)


def _is_valid_iso_date(value: NormalizedValue) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _facts_conflict(facts: Sequence[CaseFact]) -> bool:
    distinct = {
        _normalized_identity(fact.normalized_value)
        for fact in facts
        if not _is_blank_value(fact.normalized_value)
    }
    return len(distinct) >= 2


def _trigger_matches(
    trigger: FactTrigger,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    *,
    allow_conflicting: bool,
) -> bool:
    non_blank = [
        fact
        for fact in facts_by_key.get(trigger.fact_key, ())
        if not _is_blank_value(fact.normalized_value)
    ]
    if not non_blank:
        return False
    if not allow_conflicting and _facts_conflict(non_blank):
        return False
    explicit = [fact for fact in non_blank if fact.assertion_mode == AssertionMode.EXPLICIT]
    if not explicit:
        return False
    if not trigger.match_values:
        return True
    accepted = {_normalized_identity(val) for val in trigger.match_values}
    return any(_normalized_identity(fact.normalized_value) in accepted for fact in explicit)


def _is_fact_exact_for_requirement(fact: CaseFact, req: FactRequirement) -> bool:
    if _is_blank_value(fact.normalized_value):
        return False
    if not req.requires_exact_value:
        return True
    if fact.fact_type == "TEMPORAL_EXPRESSION":
        return False
    if fact.fact_key == req.fact_key and "DATE" in req.accepted_fact_types:
        return _is_valid_iso_date(fact.normalized_value)
    return True


def _is_mode_allowed(fact: CaseFact, req: FactRequirement) -> bool:
    if fact.assertion_mode == AssertionMode.EXPLICIT:
        return True
    return req.acceptance_policy == AcceptancePolicy.EXPLICIT_OR_INFERRED


def _check_alternate_satisfaction(
    defn: IssueDefinition,
    req: FactRequirement,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[bool, tuple[str, ...]]:
    inferred_ids: list[str] = []
    for alt_key in req.satisfied_by_any_of:
        alt_facts = facts_by_key.get(alt_key, ())
        if not alt_facts or _facts_conflict(alt_facts):
            continue
        alt_req = defn.requirement_for(alt_key)
        accepted_types = alt_req.accepted_fact_types if alt_req is not None else ()
        for fact in alt_facts:
            if _is_blank_value(fact.normalized_value) or fact.fact_type == "TEMPORAL_EXPRESSION":
                continue
            if accepted_types and fact.fact_type not in accepted_types:
                continue
            if _is_mode_allowed(fact, req):
                return (True, ())
            inferred_ids.append(fact.fact_id)
    return (False, tuple(inferred_ids))


def _evaluate_requirement(
    defn: IssueDefinition,
    req: FactRequirement,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    *,
    include_optional: bool,
) -> tuple[bool, MissingFactItem | None]:
    direct_facts = facts_by_key.get(req.fact_key, ())
    if len(direct_facts) >= 2 and _facts_conflict(direct_facts):
        return (
            False,
            MissingFactItem(
                issue_code=defn.issue_code,
                fact_key=req.fact_key,
                criticality=req.criticality,
                reason=MissingFactReason.CONFLICTING_VALUES,
                information_value=req.information_value,
                related_fact_ids=tuple(fact.fact_id for fact in direct_facts),
            ),
        )

    is_activated = False
    if req.activation_triggers:
        is_activated = any(
            _trigger_matches(trigger, facts_by_key, allow_conflicting=True)
            for trigger in req.activation_triggers
        )
        if not is_activated:
            return (False, None)

    is_bypassed = any(
        _trigger_matches(trigger, facts_by_key, allow_conflicting=False)
        for trigger in req.bypass_triggers
    )
    if is_bypassed:
        return (False, None)

    if direct_facts:
        return _evaluate_direct_facts(defn.issue_code, req, direct_facts)

    non_exact_hits = [
        fact
        for key in req.non_exact_fact_keys
        for fact in facts_by_key.get(key, ())
        if not _is_blank_value(fact.normalized_value)
    ]
    if non_exact_hits:
        return (
            False,
            MissingFactItem(
                issue_code=defn.issue_code,
                fact_key=req.fact_key,
                criticality=req.criticality,
                reason=MissingFactReason.NON_EXACT_VALUE,
                information_value=req.information_value,
                related_fact_ids=tuple(fact.fact_id for fact in non_exact_hits),
            ),
        )

    alt_satisfied, alt_inferred_ids = _check_alternate_satisfaction(defn, req, facts_by_key)
    if alt_satisfied:
        return (True, None)
    if alt_inferred_ids:
        return (
            False,
            MissingFactItem(
                issue_code=defn.issue_code,
                fact_key=req.fact_key,
                criticality=req.criticality,
                reason=MissingFactReason.INFERRED_NOT_ALLOWED,
                information_value=req.information_value,
                related_fact_ids=alt_inferred_ids,
            ),
        )

    if req.criticality == FactCriticality.OPTIONAL and not include_optional and not is_activated:
        return (False, None)

    reason = MissingFactReason.CONDITIONAL_TRIGGERED if is_activated else MissingFactReason.ABSENT
    return (
        False,
        MissingFactItem(
            issue_code=defn.issue_code,
            fact_key=req.fact_key,
            criticality=req.criticality,
            reason=reason,
            information_value=req.information_value,
        ),
    )


def _evaluate_direct_facts(
    issue_code: IssueCode,
    req: FactRequirement,
    direct_facts: Sequence[CaseFact],
) -> tuple[bool, MissingFactItem | None]:
    exact_typed = [
        fact
        for fact in direct_facts
        if fact.fact_type in req.accepted_fact_types and _is_fact_exact_for_requirement(fact, req)
    ]
    if any(_is_mode_allowed(fact, req) for fact in exact_typed):
        return (True, None)

    if exact_typed:
        return (
            False,
            MissingFactItem(
                issue_code=issue_code,
                fact_key=req.fact_key,
                criticality=req.criticality,
                reason=MissingFactReason.INFERRED_NOT_ALLOWED,
                information_value=req.information_value,
                related_fact_ids=tuple(fact.fact_id for fact in exact_typed),
            ),
        )

    non_blank = [fact for fact in direct_facts if not _is_blank_value(fact.normalized_value)]
    if non_blank:
        return (
            False,
            MissingFactItem(
                issue_code=issue_code,
                fact_key=req.fact_key,
                criticality=req.criticality,
                reason=MissingFactReason.NON_EXACT_VALUE,
                information_value=req.information_value,
                related_fact_ids=tuple(fact.fact_id for fact in non_blank),
            ),
        )

    return (
        False,
        MissingFactItem(
            issue_code=issue_code,
            fact_key=req.fact_key,
            criticality=req.criticality,
            reason=MissingFactReason.ABSENT,
            information_value=req.information_value,
        ),
    )


def _auxiliary_conflicts(
    defn: IssueDefinition,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    already_reported_keys: set[str],
) -> list[MissingFactItem]:
    referenced_keys: set[str] = set()
    for req in defn.fact_requirements:
        referenced_keys.update(req.non_exact_fact_keys)
        referenced_keys.update(trigger.fact_key for trigger in req.activation_triggers)
        referenced_keys.update(trigger.fact_key for trigger in req.bypass_triggers)

    conflicts: list[MissingFactItem] = []
    for key in sorted(referenced_keys - already_reported_keys):
        facts = facts_by_key.get(key, ())
        if len(facts) >= 2 and _facts_conflict(facts):
            conflicts.append(
                MissingFactItem(
                    issue_code=defn.issue_code,
                    fact_key=key,
                    criticality=FactCriticality.IMPORTANT,
                    reason=MissingFactReason.CONFLICTING_VALUES,
                    information_value=80,
                    related_fact_ids=tuple(fact.fact_id for fact in facts),
                )
            )
    return conflicts


def _timeline_conflict_items_for_issue(
    issue_code: IssueCode,
    timeline: CaseTimeline,
    already_reported_keys: set[str],
) -> list[MissingFactItem]:
    event_fact_ids = {ev.event_id: ev.source_fact_id for ev in timeline.events if ev.source_fact_id}
    items: list[MissingFactItem] = []

    def _related_ids(conflict: TemporalConflict) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                event_fact_ids[eid] for eid in conflict.event_ids if eid in event_fact_ids
            )
        )

    for conflict in timeline.conflicts:
        candidate_key: str | None = None
        if issue_code is IssueCode.CONTRACT_TERM:
            for et in (
                CaseEventType.CONTRACT_END,
                CaseEventType.CONTRACT_START,
                CaseEventType.CONTRACT_SIGNED,
            ):
                if et in conflict.event_types:
                    candidate_key = EVENT_TYPE_TO_PRIMARY_FACT_KEY[et]
                    break
        elif issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
            for et in (
                CaseEventType.TERMINATION_EFFECTIVE,
                CaseEventType.NOTICE_GIVEN,
                CaseEventType.WAGE_DUE,
                CaseEventType.CONTRACT_START,
                CaseEventType.CONTRACT_SIGNED,
            ):
                if et in conflict.event_types:
                    candidate_key = EVENT_TYPE_TO_PRIMARY_FACT_KEY[et]
                    break
        if candidate_key is None or candidate_key in already_reported_keys:
            continue
        already_reported_keys.add(candidate_key)
        items.append(
            MissingFactItem(
                issue_code=issue_code,
                fact_key=candidate_key,
                criticality=FactCriticality.CRITICAL,
                reason=MissingFactReason.CONFLICTING_VALUES,
                information_value=92,
                related_fact_ids=_related_ids(conflict),
            )
        )
    return items


def _sort_key(item: MissingFactItem) -> tuple[int, int, str, str]:
    return (
        -_CRITICALITY_RANK[item.criticality],
        -item.information_value,
        item.fact_key,
        item.issue_code.value,
    )


def detect_missing_facts(
    intake: CaseIntakeResult,
    registry: IssueRegistry | None = None,
    *,
    include_optional: bool = False,
) -> MissingFactReport:
    """Detect missing, non-exact, unconfirmed inferred, or conflicting facts per candidate issue."""
    if not intake.candidate_issues:
        return MissingFactReport(
            issue_statuses=(),
            missing_facts=(),
            requires_clarification=False,
            has_any_eligible_issue=False,
        )

    active_registry = default_issue_registry() if registry is None else registry
    timeline = build_timeline_from_facts(intake.facts)

    grouped_facts: dict[str, list[CaseFact]] = defaultdict(list)
    for fact in intake.facts:
        grouped_facts[fact.fact_key].append(fact)
    facts_by_key: dict[str, tuple[CaseFact, ...]] = {
        key: tuple(items) for key, items in grouped_facts.items()
    }

    seen_issues: set[IssueCode] = set()
    issue_statuses: list[IssueFactStatus] = []
    all_missing: list[MissingFactItem] = []

    for candidate in intake.candidate_issues:
        if candidate.issue_code in seen_issues:
            continue
        seen_issues.add(candidate.issue_code)
        defn = active_registry.get(candidate.issue_code)

        satisfied_keys: list[str] = []
        issue_missing: list[MissingFactItem] = []
        reported_keys: set[str] = set()

        for req in defn.fact_requirements:
            satisfied, missing_item = _evaluate_requirement(
                defn,
                req,
                facts_by_key,
                include_optional=include_optional,
            )
            if satisfied:
                satisfied_keys.append(req.fact_key)
            if missing_item is not None:
                issue_missing.append(missing_item)
                reported_keys.add(missing_item.fact_key)

        issue_missing.extend(_auxiliary_conflicts(defn, facts_by_key, reported_keys))
        issue_missing.extend(
            _timeline_conflict_items_for_issue(defn.issue_code, timeline, reported_keys)
        )
        sorted_issue_missing = tuple(sorted(issue_missing, key=_sort_key))
        has_critical = any(
            item.criticality == FactCriticality.CRITICAL for item in sorted_issue_missing
        )
        issue_statuses.append(
            IssueFactStatus(
                issue_code=defn.issue_code,
                satisfied_fact_keys=tuple(satisfied_keys),
                missing_facts=sorted_issue_missing,
                has_critical_missing=has_critical,
                eligible_for_substantive_rule=not has_critical,
            )
        )
        all_missing.extend(sorted_issue_missing)

    sorted_missing = tuple(sorted(all_missing, key=_sort_key))
    has_any_eligible = any(status.eligible_for_substantive_rule for status in issue_statuses)
    requires_clarification = any(
        status.has_critical_missing or bool(status.missing_facts) for status in issue_statuses
    )

    return MissingFactReport(
        issue_statuses=tuple(issue_statuses),
        missing_facts=sorted_missing,
        requires_clarification=requires_clarification,
        has_any_eligible_issue=has_any_eligible,
    )


def has_critical_gaps(report: MissingFactReport) -> bool:
    """Return True if any registered candidate issue lacks a critical fact."""
    return any(status.has_critical_missing for status in report.issue_statuses)


def assert_no_critical_fact_leakage(
    report: MissingFactReport,
    issue_code: IssueCode,
) -> None:
    """Fail closed if a caller attempts substantive rule execution while critical facts lack."""
    for status in report.issue_statuses:
        if status.issue_code == issue_code:
            if status.has_critical_missing or not status.eligible_for_substantive_rule:
                missing_keys = [
                    item.fact_key
                    for item in status.missing_facts
                    if item.criticality == FactCriticality.CRITICAL
                ]
                raise ValueError(
                    f"critical fact leakage blocked for {issue_code}: missing {missing_keys}"
                )
            return
    raise ValueError(f"issue {issue_code} is not present in MissingFactReport")
