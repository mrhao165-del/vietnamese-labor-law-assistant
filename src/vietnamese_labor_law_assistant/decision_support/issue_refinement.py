"""Deterministic Week-4 issue refinement and non-conclusive evidence request skeleton."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SPECIAL_OCCUPATION_CASES,
    FactCriticality,
    IssueDefinition,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    EvidenceRequestSkeleton,
    IssueCode,
    PlannedCalculatorItem,
    PlannedEvidenceItem,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    IssueFactStatus,
    MissingFactItem,
    MissingFactReason,
    MissingFactReport,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
)

UNSUPPORTED_CONTRACT_TYPES: tuple[str, ...] = (
    "PROBATION",
    "thử việc",
    "hợp đồng thử việc",
    "APPRENTICESHIP",
    "học nghề",
    "tập nghề",
    "SEASONAL_LEGACY",
    "FOREIGN_WORKER_PERMIT",
)

NON_LABOR_CONTRACT_NATURES: tuple[str, ...] = (
    "CIVIL_CONTRACT",
    "SERVICE_CONTRACT",
    "FREELANCE",
    "hợp đồng dịch vụ",
    "hợp đồng dân sự",
    "cộng tác viên",
)

NON_EMPLOYEE_TERMINATION_INITIATORS: tuple[str, ...] = (
    "EMPLOYER",
    "MUTUAL",
    "EXPIRY",
    "người sử dụng lao động",
    "công ty sa thải",
    "sa thải",
    "thỏa thuận chấm dứt",
    "hết hạn hợp đồng",
)

WAGE_DELAY_TRIGGER_KEYS: tuple[str, ...] = (
    "UNPAID_WAGES_AMOUNT",
    "UNPAID_WAGES_DURATION",
)

_AUXILIARY_PRE_REFINEMENT_KEYS: Mapping[IssueCode, tuple[str, ...]] = {
    IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: (
        "TERMINATION_INITIATOR",
        "RESIGNATION_INTENT",
    ),
    IssueCode.CONTRACT_TERM: (
        "HAS_LABOR_CONTRACT",
        "CONTRACT_NATURE",
    ),
}

_ALL_PRE_REFINEMENT_KEYS: Mapping[IssueCode, tuple[str, ...]] = {
    IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: (
        "TERMINATION_INITIATOR",
        "RESIGNATION_INTENT",
        "EMPLOYEE_ROLE",
        "TERMINATION_SPECIAL_CASE",
        "CONTRACT_TYPE",
    ),
    IssueCode.CONTRACT_TERM: (
        "HAS_LABOR_CONTRACT",
        "CONTRACT_NATURE",
        "CONTRACT_TYPE",
    ),
}

_CRITICALITY_RANK: Mapping[FactCriticality, int] = {
    FactCriticality.CRITICAL: 3,
    FactCriticality.IMPORTANT: 2,
    FactCriticality.OPTIONAL: 1,
}

_ISSUE_LABEL_VI: Mapping[IssueCode, str] = {
    IssueCode.CONTRACT_TERM: "Loại và thời hạn hợp đồng lao động (Điều 20)",
    IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: (
        "Đơn phương chấm dứt hợp đồng từ phía người lao động (Điều 35, Điều 97.4)"
    ),
}


def _is_blank(value: NormalizedValue) -> bool:
    return isinstance(value, str) and not value.strip()


def _normalized_identity(value: NormalizedValue) -> tuple[str, NormalizedValue]:
    if isinstance(value, str):
        return ("str", value.strip().casefold())
    return (type(value).__name__, value)


def _group_facts_by_key(intake: CaseIntakeResult) -> dict[str, tuple[CaseFact, ...]]:
    grouped: dict[str, list[CaseFact]] = defaultdict(list)
    for fact in intake.facts:
        grouped[fact.fact_key].append(fact)
    return {key: tuple(items) for key, items in grouped.items()}


def _has_conflict(facts: Sequence[CaseFact]) -> bool:
    distinct = {
        _normalized_identity(fact.normalized_value)
        for fact in facts
        if not _is_blank(fact.normalized_value)
    }
    return len(distinct) >= 2


def _explicit_facts(facts: Sequence[CaseFact]) -> tuple[CaseFact, ...]:
    return tuple(
        fact
        for fact in facts
        if fact.assertion_mode is AssertionMode.EXPLICIT and not _is_blank(fact.normalized_value)
    )


def _matching_explicit_ids(
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    fact_key: str,
    allowed_values: Sequence[NormalizedValue],
) -> tuple[str, ...]:
    facts = facts_by_key.get(fact_key, ())
    if _has_conflict(facts):
        return ()
    accepted = {_normalized_identity(val) for val in allowed_values}
    return tuple(
        fact.fact_id
        for fact in _explicit_facts(facts)
        if _normalized_identity(fact.normalized_value) in accepted
    )


def _matching_exact_bool_ids(
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
    fact_key: str,
    expected: bool,
) -> tuple[str, ...]:
    facts = facts_by_key.get(fact_key, ())
    if _has_conflict(facts):
        return ()
    return tuple(
        fact.fact_id
        for fact in _explicit_facts(facts)
        if isinstance(fact.normalized_value, bool) and fact.normalized_value is expected
    )


def _cross_key_conflicts(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[MissingFactItem, ...]:
    if issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
        non_emp_ids = _matching_explicit_ids(
            facts_by_key, "TERMINATION_INITIATOR", NON_EMPLOYEE_TERMINATION_INITIATORS
        )
        resign_true_ids = _matching_exact_bool_ids(facts_by_key, "RESIGNATION_INTENT", True)
        if non_emp_ids and resign_true_ids:
            return (
                MissingFactItem(
                    issue_code=issue_code,
                    fact_key="TERMINATION_INITIATOR",
                    criticality=FactCriticality.IMPORTANT,
                    reason=MissingFactReason.CONFLICTING_VALUES,
                    information_value=85,
                    related_fact_ids=tuple(dict.fromkeys((*non_emp_ids, *resign_true_ids))),
                ),
            )
        emp_ids = _matching_explicit_ids(
            facts_by_key, "TERMINATION_INITIATOR", ("EMPLOYEE", "người lao động")
        )
        resign_false_ids = _matching_exact_bool_ids(facts_by_key, "RESIGNATION_INTENT", False)
        if emp_ids and resign_false_ids:
            return (
                MissingFactItem(
                    issue_code=issue_code,
                    fact_key="TERMINATION_INITIATOR",
                    criticality=FactCriticality.IMPORTANT,
                    reason=MissingFactReason.CONFLICTING_VALUES,
                    information_value=85,
                    related_fact_ids=tuple(dict.fromkeys((*emp_ids, *resign_false_ids))),
                ),
            )
        return ()

    if issue_code is IssueCode.CONTRACT_TERM:
        labor_true_ids = _matching_exact_bool_ids(facts_by_key, "HAS_LABOR_CONTRACT", True)
        non_labor_nature_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_NATURE", NON_LABOR_CONTRACT_NATURES
        )
        non_labor_type_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_TYPE", NON_LABOR_CONTRACT_NATURES
        )
        conflicting_nature = tuple(dict.fromkeys((*non_labor_nature_ids, *non_labor_type_ids)))
        if labor_true_ids and conflicting_nature:
            return (
                MissingFactItem(
                    issue_code=issue_code,
                    fact_key="CONTRACT_NATURE",
                    criticality=FactCriticality.IMPORTANT,
                    reason=MissingFactReason.CONFLICTING_VALUES,
                    information_value=85,
                    related_fact_ids=tuple(dict.fromkeys((*labor_true_ids, *conflicting_nature))),
                ),
            )
    return ()


def _has_any_pre_refinement_conflict(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> bool:
    for key in _ALL_PRE_REFINEMENT_KEYS.get(issue_code, ()):
        if _has_conflict(facts_by_key.get(key, ())):
            return True
    return bool(_cross_key_conflicts(issue_code, facts_by_key))


def _detect_pre_refinement_status(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[RefinedIssueStatus, str, tuple[str, ...]] | None:
    if _has_any_pre_refinement_conflict(issue_code, facts_by_key):
        return None

    if issue_code is IssueCode.EMPLOYEE_UNILATERAL_TERMINATION:
        initiator_ids = _matching_explicit_ids(
            facts_by_key,
            "TERMINATION_INITIATOR",
            NON_EMPLOYEE_TERMINATION_INITIATORS,
        )
        resignation_false_ids = _matching_exact_bool_ids(facts_by_key, "RESIGNATION_INTENT", False)
        resolved_ids = tuple(dict.fromkeys((*initiator_ids, *resignation_false_ids)))
        if resolved_ids:
            return (
                RefinedIssueStatus.RESOLVED_OUT,
                "NON_EMPLOYEE_INITIATED_TERMINATION",
                resolved_ids,
            )

        role_ids = _matching_explicit_ids(facts_by_key, "EMPLOYEE_ROLE", SPECIAL_OCCUPATION_CASES)
        special_case_ids = _matching_explicit_ids(
            facts_by_key,
            "TERMINATION_SPECIAL_CASE",
            ("SPECIAL_OCCUPATION_EXTERNAL_REGULATION",),
        )
        unsupported_ids = tuple(dict.fromkeys((*role_ids, *special_case_ids)))
        if unsupported_ids:
            return (
                RefinedIssueStatus.UNSUPPORTED_SCOPE,
                "SPECIAL_OCCUPATION_EXTERNAL_REGULATION",
                unsupported_ids,
            )

        unsupported_type_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_TYPE", UNSUPPORTED_CONTRACT_TYPES
        )
        if unsupported_type_ids:
            return (
                RefinedIssueStatus.UNSUPPORTED_SCOPE,
                "CONTRACT_TYPE_OUTSIDE_ART35_SCOPE",
                unsupported_type_ids,
            )
        return None

    if issue_code is IssueCode.CONTRACT_TERM:
        no_labor_ids = _matching_exact_bool_ids(facts_by_key, "HAS_LABOR_CONTRACT", False)
        nature_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_NATURE", NON_LABOR_CONTRACT_NATURES
        )
        non_labor_type_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_TYPE", NON_LABOR_CONTRACT_NATURES
        )
        resolved_ids = tuple(dict.fromkeys((*no_labor_ids, *nature_ids, *non_labor_type_ids)))
        if resolved_ids:
            return (
                RefinedIssueStatus.RESOLVED_OUT,
                "NOT_LABOR_CONTRACT_RELATIONSHIP",
                resolved_ids,
            )

        unsupported_type_ids = _matching_explicit_ids(
            facts_by_key, "CONTRACT_TYPE", UNSUPPORTED_CONTRACT_TYPES
        )
        if unsupported_type_ids:
            return (
                RefinedIssueStatus.UNSUPPORTED_SCOPE,
                "CONTRACT_TYPE_OUTSIDE_ART20_SCOPE",
                unsupported_type_ids,
            )
    return None


def _auxiliary_pre_refinement_conflicts(
    issue_code: IssueCode,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[MissingFactItem, ...]:
    conflicts: list[MissingFactItem] = []
    seen_keys: set[str] = set()
    for key in _AUXILIARY_PRE_REFINEMENT_KEYS.get(issue_code, ()):
        facts = facts_by_key.get(key, ())
        if len(facts) >= 2 and _has_conflict(facts):
            seen_keys.add(key)
            conflicts.append(
                MissingFactItem(
                    issue_code=issue_code,
                    fact_key=key,
                    criticality=FactCriticality.IMPORTANT,
                    reason=MissingFactReason.CONFLICTING_VALUES,
                    information_value=85,
                    related_fact_ids=tuple(fact.fact_id for fact in facts),
                )
            )
    for item in _cross_key_conflicts(issue_code, facts_by_key):
        if item.fact_key not in seen_keys:
            seen_keys.add(item.fact_key)
            conflicts.append(item)
    return tuple(conflicts)


def _missing_sort_key(item: MissingFactItem) -> tuple[int, int, str, str]:
    return (
        -_CRITICALITY_RANK[item.criticality],
        -item.information_value,
        item.fact_key,
        item.issue_code.value,
    )


def clarification_report_for_unresolved_issues(
    intake: CaseIntakeResult,
    report: MissingFactReport,
    registry: IssueRegistry | None = None,
) -> MissingFactReport:
    """Filter out issues already resolved out or outside scope while surfacing signal conflicts."""
    del registry  # Reserved for consistent signature across refinement helpers.
    facts_by_key = _group_facts_by_key(intake)
    filtered_statuses: list[IssueFactStatus] = []
    filtered_missing: list[MissingFactItem] = []

    for status in report.issue_statuses:
        pre_status = _detect_pre_refinement_status(status.issue_code, facts_by_key)
        if pre_status is not None:
            continue

        aux_conflicts = _auxiliary_pre_refinement_conflicts(status.issue_code, facts_by_key)
        existing_pairs = {(item.issue_code, item.fact_key) for item in status.missing_facts}
        extra_conflicts = tuple(
            item for item in aux_conflicts if (item.issue_code, item.fact_key) not in existing_pairs
        )
        merged_missing = tuple(
            sorted((*status.missing_facts, *extra_conflicts), key=_missing_sort_key)
        )
        has_critical = any(item.criticality is FactCriticality.CRITICAL for item in merged_missing)
        filtered_statuses.append(
            IssueFactStatus(
                issue_code=status.issue_code,
                satisfied_fact_keys=status.satisfied_fact_keys,
                missing_facts=merged_missing,
                has_critical_missing=has_critical,
                eligible_for_substantive_rule=not has_critical,
            )
        )
        filtered_missing.extend(merged_missing)

    sorted_missing = tuple(sorted(filtered_missing, key=_missing_sort_key))
    return MissingFactReport(
        issue_statuses=tuple(filtered_statuses),
        missing_facts=sorted_missing,
        requires_clarification=bool(sorted_missing),
        has_any_eligible_issue=any(s.eligible_for_substantive_rule for s in filtered_statuses),
    )


def needs_case_clarification(
    intake: CaseIntakeResult,
    report: MissingFactReport,
    registry: IssueRegistry | None = None,
) -> bool:
    """Return True when unresolved issues lack critical facts or contain blocking ambiguities."""
    filtered = clarification_report_for_unresolved_issues(intake, report, registry)
    if any(status.has_critical_missing for status in filtered.issue_statuses):
        return True
    return any(
        item.reason
        in {
            MissingFactReason.CONFLICTING_VALUES,
            MissingFactReason.INFERRED_NOT_ALLOWED,
            MissingFactReason.NON_EXACT_VALUE,
        }
        for item in filtered.missing_facts
    )


def _possible_rationale_code(items: Sequence[MissingFactItem]) -> str:
    reasons = {item.reason for item in items}
    if MissingFactReason.CONFLICTING_VALUES in reasons:
        return "CONFLICTING_FACTS"
    if MissingFactReason.NON_EXACT_VALUE in reasons:
        return "AMBIGUOUS_TEMPORAL_VALUE"
    if MissingFactReason.INFERRED_NOT_ALLOWED in reasons:
        return "INFERRED_FACT_UNCONFIRMED"
    if MissingFactReason.CONDITIONAL_TRIGGERED in reasons:
        return "CONDITIONAL_FACT_REQUIRED"
    return "MISSING_CRITICAL_FACTS"


def _supporting_fact_ids_for_issue(
    defn: IssueDefinition,
    status: IssueFactStatus,
    facts_by_key: Mapping[str, tuple[CaseFact, ...]],
) -> tuple[str, ...]:
    collected: list[str] = []
    for key in status.satisfied_fact_keys:
        direct_ids = [fact.fact_id for fact in _explicit_facts(facts_by_key.get(key, ()))]
        if direct_ids:
            collected.extend(direct_ids)
            continue
        req = defn.requirement_for(key)
        if req is not None:
            for alt_key in req.satisfied_by_any_of:
                collected.extend(
                    fact.fact_id for fact in _explicit_facts(facts_by_key.get(alt_key, ()))
                )

    for bypass_key in defn.allow_rule_bypass_fact_keys:
        collected.extend(fact.fact_id for fact in _explicit_facts(facts_by_key.get(bypass_key, ())))

    for req in defn.fact_requirements:
        for trigger in req.bypass_triggers:
            accepted = {_normalized_identity(val) for val in trigger.match_values}
            for fact in _explicit_facts(facts_by_key.get(trigger.fact_key, ())):
                if not accepted or _normalized_identity(fact.normalized_value) in accepted:
                    collected.append(fact.fact_id)

    return tuple(dict.fromkeys(collected))


def refine_issues(
    intake: CaseIntakeResult,
    report: MissingFactReport,
    registry: IssueRegistry | None = None,
) -> tuple[RefinedIssue, ...]:
    """Deterministically classify each candidate issue after missing-fact evaluation."""
    if not report.issue_statuses:
        return ()

    active_registry = default_issue_registry() if registry is None else registry
    facts_by_key = _group_facts_by_key(intake)
    refined: list[RefinedIssue] = []

    for status in report.issue_statuses:
        pre_status = _detect_pre_refinement_status(status.issue_code, facts_by_key)
        if pre_status is not None:
            resolved_status, rationale_code, support_ids = pre_status
            refined.append(
                RefinedIssue(
                    issue_code=status.issue_code,
                    status=resolved_status,
                    supporting_fact_ids=support_ids,
                    missing_fact_keys=(),
                    rationale_code=rationale_code,
                )
            )
            continue

        aux_conflicts = _auxiliary_pre_refinement_conflicts(status.issue_code, facts_by_key)
        combined_missing = tuple((*status.missing_facts, *aux_conflicts))

        if any(item.reason is MissingFactReason.CONFLICTING_VALUES for item in combined_missing):
            conflict_keys = tuple(
                dict.fromkeys(
                    item.fact_key
                    for item in combined_missing
                    if item.reason is MissingFactReason.CONFLICTING_VALUES
                )
            )
            refined.append(
                RefinedIssue(
                    issue_code=status.issue_code,
                    status=RefinedIssueStatus.POSSIBLE,
                    supporting_fact_ids=(),
                    missing_fact_keys=conflict_keys,
                    rationale_code="CONFLICTING_FACTS",
                )
            )
            continue

        if status.has_critical_missing:
            critical_items = [
                item for item in combined_missing if item.criticality is FactCriticality.CRITICAL
            ]
            refined.append(
                RefinedIssue(
                    issue_code=status.issue_code,
                    status=RefinedIssueStatus.POSSIBLE,
                    supporting_fact_ids=(),
                    missing_fact_keys=tuple(
                        dict.fromkeys(item.fact_key for item in critical_items)
                    ),
                    rationale_code=_possible_rationale_code(critical_items),
                )
            )
            continue

        blocking_non_critical = [
            item
            for item in combined_missing
            if item.reason
            in {MissingFactReason.INFERRED_NOT_ALLOWED, MissingFactReason.NON_EXACT_VALUE}
        ]
        if blocking_non_critical:
            refined.append(
                RefinedIssue(
                    issue_code=status.issue_code,
                    status=RefinedIssueStatus.POSSIBLE,
                    supporting_fact_ids=(),
                    missing_fact_keys=tuple(
                        dict.fromkeys(item.fact_key for item in blocking_non_critical)
                    ),
                    rationale_code=_possible_rationale_code(blocking_non_critical),
                )
            )
            continue

        defn = active_registry.get(status.issue_code)
        support_ids = _supporting_fact_ids_for_issue(defn, status, facts_by_key)
        remaining_keys = tuple(dict.fromkeys(item.fact_key for item in status.missing_facts))
        refined.append(
            RefinedIssue(
                issue_code=status.issue_code,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=support_ids,
                missing_fact_keys=remaining_keys,
                rationale_code="CRITICAL_FACTS_SATISFIED",
            )
        )

    return tuple(refined)


def _has_wage_delay_trigger(facts_by_key: Mapping[str, tuple[CaseFact, ...]]) -> bool:
    if _matching_explicit_ids(facts_by_key, "TERMINATION_SPECIAL_CASE", ("UNPAID_OR_LATE_WAGES",)):
        return True
    for key in WAGE_DELAY_TRIGGER_KEYS:
        if _explicit_facts(facts_by_key.get(key, ())):
            return True
    return False


def build_evidence_request_skeleton(
    intake: CaseIntakeResult,
    report: MissingFactReport,
    refined_issues: Sequence[RefinedIssue],
    registry: IssueRegistry | None = None,
) -> EvidenceRequestSkeleton:
    """Assemble planned canonical evidence and calculator requests without executing them."""
    del report  # Refinement already encodes missing keys and status per issue.
    active_registry = default_issue_registry() if registry is None else registry
    facts_by_key = _group_facts_by_key(intake)
    wage_delay_triggered = _has_wage_delay_trigger(facts_by_key)

    active_codes: list[IssueCode] = []
    evidence_items: list[PlannedEvidenceItem] = []
    calculator_items: list[PlannedCalculatorItem] = []
    seen_evidence: set[tuple[IssueCode, str]] = set()
    seen_calculators: set[tuple[IssueCode, str]] = set()
    caveats: list[str] = []

    for item in refined_issues:
        if item.status is RefinedIssueStatus.ACTIVE:
            if item.issue_code not in active_codes:
                active_codes.append(item.issue_code)
            defn = active_registry.get(item.issue_code)
            for ev in defn.evidence_requirements:
                if not ev.required and ev.evidence_id == "EVR-ART97-4" and not wage_delay_triggered:
                    continue
                ev_key = (item.issue_code, ev.evidence_id)
                if ev_key in seen_evidence:
                    continue
                seen_evidence.add(ev_key)
                evidence_items.append(
                    PlannedEvidenceItem(
                        evidence_id=ev.evidence_id,
                        issue_code=item.issue_code,
                        article_number=ev.article_number,
                        clause_number=ev.clause_number,
                        canonical_chunk_ids=ev.canonical_chunk_ids,
                        required=ev.required,
                        description_vi=ev.description_vi,
                    )
                )
            for calc in defn.calculator_requirements:
                calc_key = (item.issue_code, calc.tool_name)
                if calc_key in seen_calculators:
                    continue
                seen_calculators.add(calc_key)
                calculator_items.append(
                    PlannedCalculatorItem(
                        issue_code=item.issue_code,
                        tool_name=calc.tool_name,
                        required_fact_keys=calc.required_fact_keys,
                        optional_fact_keys=calc.optional_fact_keys,
                    )
                )
            if item.missing_fact_keys:
                caveats.append(
                    f"Vấn đề {item.issue_code.value} đã đủ dữ kiện trọng yếu nhưng còn thiếu "
                    f"dữ kiện bổ sung cần lưu ý khi đối chiếu ở bước sau: "
                    f"{', '.join(item.missing_fact_keys)}."
                )
        elif item.status is RefinedIssueStatus.UNSUPPORTED_SCOPE:
            caveats.append(
                f"Vấn đề {item.issue_code.value} thuộc phạm vi chưa được tự động áp dụng quy tắc "
                f"trong v1.1 ({item.rationale_code}); cần đối chiếu văn bản quy định riêng ngoài "
                "phạm vi Điều 20/35 thông thường."
            )
        elif item.status is RefinedIssueStatus.POSSIBLE and item.missing_fact_keys:
            caveats.append(
                f"Vấn đề {item.issue_code.value} mới ở trạng thái khả nghi ({item.rationale_code}) "
                f"do chưa rõ các trường: {', '.join(item.missing_fact_keys)}."
            )

    return EvidenceRequestSkeleton(
        active_issue_codes=tuple(active_codes),
        evidence_items=tuple(evidence_items),
        calculator_items=tuple(calculator_items),
        scope_caveats=tuple(caveats),
    )


def format_evidence_skeleton_message_vi(
    intake: CaseIntakeResult,
    refined_issues: Sequence[RefinedIssue],
    skeleton: EvidenceRequestSkeleton,
) -> str:
    """Render a neutral, non-conclusive Vietnamese summary for Week-4 CaseGraph."""
    status_counts: dict[RefinedIssueStatus, int] = defaultdict(int)
    for item in refined_issues:
        status_counts[item.status] += 1

    lines = [
        (
            f"Đã ghi nhận {len(intake.facts)} dữ kiện từ nội dung bạn cung cấp "
            "(trạng thái: chưa xác minh pháp lý)."
        ),
        (
            "Kết quả phân loại sơ bộ vấn đề: "
            f"{status_counts[RefinedIssueStatus.ACTIVE]} vấn đề đủ dữ kiện trọng yếu (ACTIVE), "
            f"{status_counts[RefinedIssueStatus.UNSUPPORTED_SCOPE]} ngoài phạm vi quy tắc tự động, "
            f"{status_counts[RefinedIssueStatus.RESOLVED_OUT]} đã loại trừ, "
            f"{status_counts[RefinedIssueStatus.POSSIBLE]} cần làm rõ thêm."
        ),
    ]

    if skeleton.evidence_items:
        targets = ", ".join(
            f"Điều {item.article_number}"
            + (f" Khoản {item.clause_number}" if item.clause_number else "")
            for item in skeleton.evidence_items
        )
        lines.append(f"Căn cứ điều luật dự kiến cần đối chiếu ở bước tiếp theo: {targets}.")
    elif status_counts[RefinedIssueStatus.UNSUPPORTED_SCOPE] > 0:
        lines.append(
            "Tình huống có yếu tố thuộc phạm vi ngoài quy tắc Điều 20/35 thông thường nên chưa "
            "lập kế hoạch tra cứu quy tắc tự động."
        )
    elif status_counts[RefinedIssueStatus.RESOLVED_OUT] > 0:
        lines.append(
            "Các vấn đề sơ bộ ban đầu đã được loại trừ theo dữ kiện bạn nêu, chưa cần đối chiếu "
            "quy tắc Điều 20/35."
        )

    for issue in refined_issues:
        label = _ISSUE_LABEL_VI.get(issue.issue_code, issue.issue_code.value)
        lines.append(f"- {label}: {issue.status.value} ({issue.rationale_code}).")

    for caveat in skeleton.scope_caveats:
        lines.append(f"Lưu ý phạm vi: {caveat}")

    lines.append(
        "Lưu ý v1.1: Hệ thống mới hoàn tất bước trích xuất, kiểm tra thiếu dữ kiện và lập khung "
        "yêu cầu đối chiếu; chưa thực hiện tra cứu công cụ hay đưa ra đánh giá, khuyến nghị pháp "
        "lý cuối cùng."
    )

    rendered = "\n".join(lines)
    if contains_premature_conclusion(rendered):
        raise ValueError("generated Week-4 summary accidentally violated conclusion guard")
    return rendered
