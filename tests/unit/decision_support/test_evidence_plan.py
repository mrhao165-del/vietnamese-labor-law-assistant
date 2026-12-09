"""Offline unit tests for Week-5 EvidencePlan building, dedup, safety, and validation."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.calculator.enums import (
    ContractDurationType,
    ContractType,
    EmployeeRole,
    NoticeSpecialCase,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    DURATION_CONTRACT_TYPES,
    EMPLOYEE_ROLES,
    NOTICE_CONTRACT_TYPES,
    NOTICE_SPECIAL_CASES,
    EvidenceItemKind,
    EvidencePlan,
    EvidencePlanItem,
    QueryExpansionSuggestion,
    build_evidence_plan,
    validate_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import default_issue_registry
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.policies import (
    CaseAnalysisPolicy,
    EvidenceToolName,
)

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "evidence_plan.py"
)


def _fact(
    fact_id: str,
    fact_key: str,
    value: NormalizedValue,
    *,
    raw_value: str | None = None,
    fact_type: str = "TEXT",
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
) -> CaseFact:
    raw = raw_value if raw_value is not None else str(value)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw,
        normalized_value=value,
        assertion_mode=assertion_mode,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:test",
        source_span=SourceSpan(start_offset=0, end_offset=max(1, len(raw)), text=raw),
    )


def _intake(issues: tuple[IssueCode, ...], facts: tuple[CaseFact, ...]) -> CaseIntakeResult:
    return CaseIntakeResult(
        facts=list(facts),
        candidate_issues=[CandidateIssue(issue_code=code) for code in issues],
    )


def _refined(issue: IssueCode, status: RefinedIssueStatus) -> RefinedIssue:
    return RefinedIssue(
        issue_code=issue,
        status=status,
        rationale_code="TEST_STATUS",
    )


def test_calculator_enums_stay_aligned_with_evidence_plan_constants() -> None:
    assert NOTICE_CONTRACT_TYPES == {e.value for e in ContractType}
    assert DURATION_CONTRACT_TYPES == {e.value for e in ContractDurationType}
    assert NOTICE_SPECIAL_CASES == {e.value for e in NoticeSpecialCase}
    assert EMPLOYEE_ROLES == {e.value for e in EmployeeRole}


def test_multi_issue_coalescing_dedup_and_calculator_first_ordering() -> None:
    intake = _intake(
        (IssueCode.CONTRACT_TERM, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM_12_TO_36_MONTHS"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-07-01", fact_type="DATE"),
            _fact("CF-4", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", fact_type="ENUM"),
            _fact("CF-5", "FORCE_MAJEURE_WAGE_DELAY", False, fact_type="BOOLEAN"),
        ),
    )
    refined = [
        _refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE),
        _refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE),
    ]
    plan = build_evidence_plan(intake, refined, registry=default_issue_registry())

    validation = validate_evidence_plan(plan)
    assert validation.valid is True
    assert validation.unauthorized_tool_request_count == 0
    assert plan.total_calculator_calls == 2
    assert plan.total_retrieval_calls == 3
    assert plan.dedup_savings_count >= 1
    assert [item.tool_name for item in plan.items] == [
        EvidenceToolName.CALCULATE_CONTRACT_DURATION,
        EvidenceToolName.CALCULATE_NOTICE_PERIOD,
        EvidenceToolName.GET_ARTICLE,
        EvidenceToolName.GET_CLAUSE,
        EvidenceToolName.GET_CLAUSE,
    ]
    art35 = next(item for item in plan.items if item.tool_name is EvidenceToolName.GET_ARTICLE)
    assert art35.arguments == {"article_number": 35}
    assert set(art35.source_evidence_ids) == {"EVR-ART35-1", "EVR-ART35-2"}


def test_indefinite_contract_without_end_date_skips_duration_calculator() -> None:
    intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2024-03-01", fact_type="DATE"),
        ),
    )
    plan = build_evidence_plan(
        intake, [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    )
    assert [item.tool_name for item in plan.items] == [EvidenceToolName.GET_CLAUSE]
    assert any(
        entry.reason_code == "INDEFINITE_CONTRACT_HAS_NO_END_DATE" for entry in plan.skipped_entries
    )
    assert validate_evidence_plan(plan).valid is True


def test_unsafe_facts_never_leak_into_calculator_arguments() -> None:
    # 1. Generic FIXED_TERM without duration bucket
    no_bucket = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),),
    )
    plan_bucket = build_evidence_plan(
        no_bucket, [_refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE)]
    )
    assert plan_bucket.total_calculator_calls == 0
    assert any(
        e.reason_code == "CONTRACT_DURATION_BUCKET_UNKNOWN" for e in plan_bucket.skipped_entries
    )

    # 2. INFERRED start date
    inferred_start = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact(
                "CF-2",
                "CONTRACT_START_DATE",
                "2025-01-01",
                fact_type="DATE",
                assertion_mode=AssertionMode.INFERRED,
            ),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-01-01", fact_type="DATE"),
        ),
    )
    plan_inf = build_evidence_plan(
        inferred_start, [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    )
    assert plan_inf.total_calculator_calls == 0
    assert any(e.reason_code == "INFERRED_FACT_NOT_ALLOWED" for e in plan_inf.skipped_entries)

    # 3. Conflicting CONTRACT_TYPE
    conflicting = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-3", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
            _fact("CF-4", "CONTRACT_END_DATE", "2026-01-01", fact_type="DATE"),
        ),
    )
    plan_conf = build_evidence_plan(
        conflicting, [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    )
    assert plan_conf.total_calculator_calls == 0
    assert any(e.reason_code == "CONFLICTING_FACTS" for e in plan_conf.skipped_entries)

    # 4. Wage delay without explicit TERMINATION_SPECIAL_CASE skips notice calculator
    wage_unconfirmed = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "UNPAID_WAGES_DURATION", 2, raw_value="2 tháng", fact_type="DURATION"),
        ),
    )
    plan_wage = build_evidence_plan(
        wage_unconfirmed,
        [_refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE)],
    )
    assert plan_wage.total_calculator_calls == 0
    assert any(
        e.reason_code == "UNCONFIRMED_SPECIAL_CASE_FOR_WAGE_DELAY"
        for e in plan_wage.skipped_entries
    )
    assert plan_wage.total_retrieval_calls == 2


def test_budget_enforcement_query_expansion_and_adversarial_blocking() -> None:
    intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-01-01", fact_type="DATE"),
        ),
    )
    refined = [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    suggestions = [
        QueryExpansionSuggestion(
            issue_code=IssueCode.CONTRACT_TERM,
            query="rm -rf /",
            requested_tool_name="run_shell",
        ),
        QueryExpansionSuggestion(
            issue_code=IssueCode.CONTRACT_TERM,
            query="gia hạn hợp đồng lao động",
            top_k=9,
        ),
    ]

    # Disabled query expansion skips valid suggestion AND blocks malicious tool.
    plan_disabled = build_evidence_plan(intake, refined, query_expansions=suggestions)
    assert plan_disabled.unauthorized_requests_blocked == 1
    assert [i.tool_name for i in plan_disabled.items] == [
        EvidenceToolName.CALCULATE_CONTRACT_DURATION,
        EvidenceToolName.GET_CLAUSE,
    ]
    assert any(e.reason_code == "QUERY_EXPANSION_DISABLED" for e in plan_disabled.skipped_entries)

    # Enabled with tight cap drops lower-priority query expansion, keeping required items intact.
    tight_policy = CaseAnalysisPolicy(
        max_retrieval_calls=1,
        max_calculator_calls=1,
        max_total_tool_calls=2,
        max_retrieval_top_k=4,
        allow_query_expansion=True,
    )
    plan_tight = build_evidence_plan(
        intake, refined, policy=tight_policy, query_expansions=suggestions
    )
    assert plan_tight.unauthorized_requests_blocked == 1
    assert len(plan_tight.dropped_due_to_budget) == 1
    assert [i.tool_name for i in plan_tight.items] == [
        EvidenceToolName.CALCULATE_CONTRACT_DURATION,
        EvidenceToolName.GET_CLAUSE,
    ]
    assert validate_evidence_plan(plan_tight, tight_policy).valid is True


def test_validate_evidence_plan_catches_tampered_and_overbudget_plans() -> None:
    tampered = EvidencePlan.model_construct(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.HYBRID_SEARCH,
                tool_name=EvidenceToolName.SEARCH_LABOR_LAW,
                arguments={"query": "hợp đồng", "top_k": 5},
                required=False,
                is_query_expansion=True,
                reason_code="BYPASS",
                priority=30,
            ),
            EvidencePlanItem.model_construct(
                item_id="EVI-002",
                issue_code=IssueCode.CONTRACT_TERM,
                benefiting_issue_codes=(),
                source_evidence_ids=(),
                expected_chunk_ids=(),
                kind=EvidenceItemKind.CALCULATOR,
                tool_name="evil_tool",  # type: ignore[arg-type]
                arguments={},
                required=True,
                is_query_expansion=False,
                fact_dependencies=(),
                reason_code="TAMPER",
                priority=90,
            ),
        ),
        total_retrieval_calls=1,
        total_calculator_calls=1,
    )
    report = validate_evidence_plan(tampered, CaseAnalysisPolicy(allow_query_expansion=False))
    assert report.valid is False
    assert report.unauthorized_tool_request_count >= 2
    assert any("disallowed query expansion" in err for err in report.errors)
    assert any("unauthorized tool" in err for err in report.errors)


def test_non_active_and_possible_issue_handling() -> None:
    intake = _intake(
        (IssueCode.CONTRACT_TERM, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        (),
    )
    refined = [
        _refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.POSSIBLE),
        _refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.RESOLVED_OUT),
    ]
    plan_default = build_evidence_plan(intake, refined)
    assert plan_default.items == ()

    plan_with_possible = build_evidence_plan(intake, refined, include_possible_issues=True)
    assert len(plan_with_possible.items) == 1
    assert plan_with_possible.items[0].required is False
    assert plan_with_possible.items[0].tool_name is EvidenceToolName.GET_CLAUSE
    assert plan_with_possible.required_evidence_ids == ()


def test_evidence_plan_module_stays_isolated() -> None:
    forbidden = (
        "openai",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.calculator",
        "vietnamese_labor_law_assistant.mcp_clients",
        "vietnamese_labor_law_assistant.mcp_servers",
        "vietnamese_labor_law_assistant.retrieval",
    )
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith(forbidden), node.module


def test_validate_evidence_plan_catches_kind_mismatch_and_invalid_search_filters() -> None:
    bad = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.CLAUSE_LOOKUP,
                tool_name=EvidenceToolName.GET_ARTICLE,
                arguments={"article_number": 35},
                required=True,
                reason_code="MISMATCH",
                priority=90,
            ),
            EvidencePlanItem(
                item_id="EVI-002",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.HYBRID_SEARCH,
                tool_name=EvidenceToolName.SEARCH_LABOR_LAW,
                arguments={
                    "query": "điều 35",
                    "top_k": 3,
                    "article_number": 0,
                    "clause_number": True,
                },
                required=False,
                is_query_expansion=True,
                reason_code="BAD_FILTER",
                priority=30,
            ),
        ),
        total_retrieval_calls=2,
        total_calculator_calls=0,
    )
    report = validate_evidence_plan(bad, CaseAnalysisPolicy(allow_query_expansion=True))
    assert report.valid is False
    assert any("must use kind=ARTICLE_LOOKUP" in err for err in report.errors)
    assert any("search_labor_law article_number" in err for err in report.errors)
    assert any("search_labor_law clause_number" in err for err in report.errors)


def test_build_evidence_plan_inverted_dates_deterministic_coalesce_and_unknown_calc() -> None:
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        CalculatorRequirement,
        EvidenceRequirement,
        IssueDefinition,
    )

    # 1. Inverted contract dates skip duration calculator cleanly.
    inverted_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2026-01-01", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2025-01-01", fact_type="DATE"),
        ),
    )
    inv_plan = build_evidence_plan(
        inverted_intake, [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    )
    assert inv_plan.total_calculator_calls == 0
    assert any(entry.reason_code == "INVALID_DATE_RANGE" for entry in inv_plan.skipped_entries)

    # 2. Coalescing and unknown calculator tool handling remain order-independent.
    base_reg = default_issue_registry()
    base_ct = base_reg.get(IssueCode.CONTRACT_TERM)
    base_term = base_reg.get(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
    ev35_1 = next(e for e in base_term.evidence_requirements if e.evidence_id == "EVR-ART35-1")
    ev35_2 = next(e for e in base_term.evidence_requirements if e.evidence_id == "EVR-ART35-2")
    custom_ct = IssueDefinition.model_construct(
        issue_code=IssueCode.CONTRACT_TERM,
        title_vi=base_ct.title_vi,
        applicability_scope_vi=base_ct.applicability_scope_vi,
        fact_requirements=base_ct.fact_requirements,
        evidence_requirements=(ev35_2,),
        calculator_requirements=(
            CalculatorRequirement.model_construct(
                tool_name="evil_calc_tool",
                required_fact_keys=("CONTRACT_TYPE",),
                optional_fact_keys=(),
            ),
        ),
        allow_rule_bypass_fact_keys=(),
    )
    custom_term = IssueDefinition.model_construct(
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        title_vi=base_term.title_vi,
        applicability_scope_vi=base_term.applicability_scope_vi,
        fact_requirements=base_term.fact_requirements,
        evidence_requirements=(
            EvidenceRequirement(
                evidence_id=ev35_1.evidence_id,
                article_number=35,
                clause_number=1,
                canonical_chunk_ids=ev35_1.canonical_chunk_ids,
                required=True,
                description_vi=ev35_1.description_vi,
            ),
        ),
        calculator_requirements=(),
        allow_rule_bypass_fact_keys=(),
    )

    class _StubRegistry:
        _defs = {
            IssueCode.CONTRACT_TERM: custom_ct,
            IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: custom_term,
        }

        def get(self, code: IssueCode) -> Any:
            return self._defs[code]

    multi_intake = _intake(
        (IssueCode.CONTRACT_TERM, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        (_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),),
    )
    r_ct = _refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)
    r_term = _refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE)

    plan_forward = build_evidence_plan(
        multi_intake,
        [r_ct, r_term],
        registry=_StubRegistry(),  # type: ignore[arg-type]
    )
    plan_reverse = build_evidence_plan(
        multi_intake,
        [r_term, r_ct],
        registry=_StubRegistry(),  # type: ignore[arg-type]
    )
    assert plan_forward.items == plan_reverse.items
    assert plan_forward.unauthorized_requests_blocked == 1
    assert any(e.reason_code == "UNSUPPORTED_CALCULATOR_TOOL" for e in plan_forward.skipped_entries)


def test_validate_evidence_plan_checks_all_item_argument_and_budget_invariants() -> None:
    def _item(
        item_id: str,
        tool: EvidenceToolName,
        kind: EvidenceItemKind,
        arguments: dict[str, Any],
    ) -> EvidencePlanItem:
        return EvidencePlanItem(
            item_id=item_id,
            issue_code=IssueCode.CONTRACT_TERM,
            kind=kind,
            tool_name=tool,
            arguments=arguments,
            required=True,
            reason_code="CHECK",
            priority=80,
        )

    invalid_plan = EvidencePlan(
        items=(
            _item("EVI-001", EvidenceToolName.GET_ARTICLE, EvidenceItemKind.ARTICLE_LOOKUP, {}),
            _item(
                "EVI-001",
                EvidenceToolName.GET_CLAUSE,
                EvidenceItemKind.CLAUSE_LOOKUP,
                {"article_number": 0},
            ),
            _item(
                "EVI-003",
                EvidenceToolName.SEARCH_LABOR_LAW,
                EvidenceItemKind.HYBRID_SEARCH,
                {"query": " ", "top_k": 99, "extra": "x"},
            ),
            _item(
                "EVI-004",
                EvidenceToolName.GET_DOCUMENT_METADATA,
                EvidenceItemKind.ARTICLE_LOOKUP,
                {"unexpected": True},
            ),
            _item(
                "EVI-005",
                EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                EvidenceItemKind.CALCULATOR,
                {
                    "contract_type": "UNKNOWN",
                    "special_case": "BAD",
                    "employee_role": "ALIEN",
                    "extra": 1,
                },
            ),
            _item(
                "EVI-006",
                EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                EvidenceItemKind.CALCULATOR,
                {"contract_type": None, "special_case": "NONE", "employee_role": "STANDARD"},
            ),
            _item(
                "EVI-007",
                EvidenceToolName.CALCULATE_CONTRACT_DURATION,
                EvidenceItemKind.CALCULATOR,
                {"contract_type": "BAD", "start_date": "2025-99-99", "end_date": "bad"},
            ),
            _item(
                "EVI-008",
                EvidenceToolName.GET_ARTICLE,
                EvidenceItemKind.ARTICLE_LOOKUP,
                {"article_number": 35},
            ),
            _item(
                "EVI-009",
                EvidenceToolName.GET_CLAUSE,
                EvidenceItemKind.CLAUSE_LOOKUP,
                {"article_number": 35, "clause_number": 1},
            ),
            _item(
                "EVI-010",
                EvidenceToolName.GET_ARTICLE,
                EvidenceItemKind.ARTICLE_LOOKUP,
                {"article_number": 35},
            ),
        ),
        total_calculator_calls=99,
        total_retrieval_calls=99,
    )
    policy = CaseAnalysisPolicy(
        max_evidence_items=2,
        max_calculator_calls=1,
        max_retrieval_calls=2,
        max_total_tool_calls=2,
        allow_query_expansion=True,
    )
    report = validate_evidence_plan(invalid_plan, policy)
    assert report.valid is False
    assert any("duplicate item_id" in e for e in report.errors)
    assert any("duplicate canonical call" in e for e in report.errors)
    assert any("redundant get_clause" in e for e in report.errors)
    assert any("calculator items must precede retrieval items" in e for e in report.errors)
    assert any("exceed max_evidence_items" in e for e in report.errors)
    assert any("total_calculator_calls" in e for e in report.errors)


def test_build_evidence_plan_duration_parsing_special_occupation_and_issue_cap() -> None:
    # 1. Text duration "2 năm" maps to 24 months (FIXED_TERM_12_TO_36_MONTHS).
    years_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "CONTRACT_DURATION", "2 năm", raw_value="2 năm", fact_type="DURATION"),),
    )
    years_plan = build_evidence_plan(
        years_intake,
        [_refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE)],
    )
    calc = next(
        i for i in years_plan.items if i.tool_name is EvidenceToolName.CALCULATE_NOTICE_PERIOD
    )
    assert calc.arguments["contract_type"] == "FIXED_TERM_12_TO_36_MONTHS"

    # 2. SPECIAL_OCCUPATION skips notice calculator cleanly.
    special_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "EMPLOYEE_ROLE", "SPECIAL_OCCUPATION"),
        ),
    )
    special_plan = build_evidence_plan(
        special_intake,
        [_refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE)],
    )
    assert special_plan.total_calculator_calls == 0
    assert any(e.reason_code == "EXTERNAL_REGULATION_SCOPE" for e in special_plan.skipped_entries)

    # 3. Invalid non-exact dates, bad special case, and ISSUE_CAP_EXCEEDED are handled safely.
    bad_intake = _intake(
        (IssueCode.CONTRACT_TERM, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "tháng 1/2025", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-01-01", fact_type="DATE"),
            _fact("CF-4", "TERMINATION_SPECIAL_CASE", "NOT_REAL", fact_type="ENUM"),
        ),
    )
    capped_plan = build_evidence_plan(
        bad_intake,
        [
            _refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE),
            _refined(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION, RefinedIssueStatus.ACTIVE),
        ],
        policy=CaseAnalysisPolicy(max_issues_per_case=1),
    )
    assert any(e.reason_code == "ISSUE_CAP_EXCEEDED" for e in capped_plan.skipped_entries)
    assert any(e.reason_code == "NON_EXACT_DATE" for e in capped_plan.skipped_entries)

    # 4. Timeline gate blocks RELATIVE/INVALID end dates and CONTRACT_END_BEFORE_SIGNED conflicts.
    rel_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
            _fact(
                "CF-3",
                "CONTRACT_END_DATE",
                "khoảng ngày 15/03/2026",
                fact_type="TEMPORAL_EXPRESSION",
            ),
        ),
    )
    rel_plan = build_evidence_plan(
        rel_intake, [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)]
    )
    assert rel_plan.total_calculator_calls == 0
    assert any(e.reason_code == "MISSING_OR_NON_EXACT_END_DATE" for e in rel_plan.skipped_entries)

    signed_conflict_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_SIGNED_DATE", "2026-09-01", fact_type="DATE"),
            _fact("CF-3", "CONTRACT_START_DATE", "2025-01-01", fact_type="DATE"),
            _fact("CF-4", "CONTRACT_END_DATE", "2026-06-01", fact_type="DATE"),
        ),
    )
    signed_conflict_plan = build_evidence_plan(
        signed_conflict_intake,
        [_refined(IssueCode.CONTRACT_TERM, RefinedIssueStatus.ACTIVE)],
    )
    assert signed_conflict_plan.total_calculator_calls == 0
    assert any(e.reason_code == "CONFLICTING_FACTS" for e in signed_conflict_plan.skipped_entries)
