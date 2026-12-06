"""Offline tests for Week-4 issue refinement and non-conclusive evidence skeletons."""

from __future__ import annotations

import ast
from pathlib import Path

from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_refinement import (
    build_evidence_request_skeleton,
    clarification_report_for_unresolved_issues,
    format_evidence_skeleton_message_vi,
    needs_case_clarification,
    refine_issues,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssueStatus
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "issue_refinement.py"
)


def _fact(
    fact_id: str,
    fact_key: str,
    value: NormalizedValue,
    *,
    fact_type: str = "TEXT",
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
) -> CaseFact:
    raw = str(value)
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


def test_refinement_covers_all_four_statuses() -> None:
    # ACTIVE
    active_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2024-01-01", fact_type="DATE"),
        ),
    )
    active_report = detect_missing_facts(active_intake)
    active_refined = refine_issues(active_intake, active_report)
    assert len(active_refined) == 1
    assert active_refined[0].status is RefinedIssueStatus.ACTIVE
    assert set(active_refined[0].supporting_fact_ids) == {"CF-1", "CF-2"}

    # POSSIBLE (missing critical)
    possible_intake = _intake((IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,), ())
    possible_refined = refine_issues(possible_intake, detect_missing_facts(possible_intake))
    assert possible_refined[0].status is RefinedIssueStatus.POSSIBLE
    assert possible_refined[0].rationale_code == "MISSING_CRITICAL_FACTS"

    # RESOLVED_OUT (employer dismissal)
    resolved_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "TERMINATION_INITIATOR", "EMPLOYER"),),
    )
    resolved_report = detect_missing_facts(resolved_intake)
    resolved_refined = refine_issues(resolved_intake, resolved_report)
    assert resolved_refined[0].status is RefinedIssueStatus.RESOLVED_OUT
    assert resolved_refined[0].supporting_fact_ids == ("CF-1",)
    assert needs_case_clarification(resolved_intake, resolved_report) is False

    # UNSUPPORTED_SCOPE (special occupation external regulation Art 35.1.d)
    unsupported_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "EMPLOYEE_ROLE", "SPECIAL_OCCUPATION"),),
    )
    unsupported_report = detect_missing_facts(unsupported_intake)
    unsupported_refined = refine_issues(unsupported_intake, unsupported_report)
    assert unsupported_refined[0].status is RefinedIssueStatus.UNSUPPORTED_SCOPE
    assert needs_case_clarification(unsupported_intake, unsupported_report) is False


def test_conflicting_or_inferred_facts_never_resolve_out_or_mark_unsupported() -> None:
    inferred_employer = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact(
                "CF-1",
                "TERMINATION_INITIATOR",
                "EMPLOYER",
                assertion_mode=AssertionMode.INFERRED,
            ),
        ),
    )
    inferred_report = detect_missing_facts(inferred_employer)
    assert (
        refine_issues(inferred_employer, inferred_report)[0].status is RefinedIssueStatus.POSSIBLE
    )
    assert needs_case_clarification(inferred_employer, inferred_report) is True

    conflicting_initiator = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "TERMINATION_INITIATOR", "EMPLOYER"),
            _fact("CF-3", "TERMINATION_INITIATOR", "EMPLOYEE"),
        ),
    )
    conflict_report = detect_missing_facts(conflicting_initiator)
    refined = refine_issues(conflicting_initiator, conflict_report)
    assert refined[0].status is RefinedIssueStatus.POSSIBLE
    assert refined[0].rationale_code == "CONFLICTING_FACTS"
    assert needs_case_clarification(conflicting_initiator, conflict_report) is True
    filtered = clarification_report_for_unresolved_issues(conflicting_initiator, conflict_report)
    assert any(item.fact_key == "TERMINATION_INITIATOR" for item in filtered.missing_facts)


def test_bool_vs_int_and_non_labor_contract_handling() -> None:
    civil_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (_fact("CF-1", "CONTRACT_NATURE", "CIVIL_CONTRACT"),),
    )
    assert refine_issues(civil_intake, detect_missing_facts(civil_intake))[0].status is (
        RefinedIssueStatus.RESOLVED_OUT
    )

    # bool(False) != int(0) -> conflicting values, must fail closed to POSSIBLE.
    bool_int_intake = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "HAS_LABOR_CONTRACT", False, fact_type="BOOLEAN"),
            _fact("CF-2", "HAS_LABOR_CONTRACT", 0, fact_type="NUMBER"),
        ),
    )
    bool_int_report = detect_missing_facts(bool_int_intake)
    assert refine_issues(bool_int_intake, bool_int_report)[0].status is RefinedIssueStatus.POSSIBLE
    assert needs_case_clarification(bool_int_intake, bool_int_report) is True


def test_cross_key_contradictions_and_inferred_important_trigger_clarification() -> None:
    cross_termination = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "TERMINATION_INITIATOR", "EMPLOYER"),
            _fact("CF-3", "RESIGNATION_INTENT", True, fact_type="BOOLEAN"),
        ),
    )
    term_report = detect_missing_facts(cross_termination)
    refined_term = refine_issues(cross_termination, term_report)
    assert refined_term[0].status is RefinedIssueStatus.POSSIBLE
    assert refined_term[0].rationale_code == "CONFLICTING_FACTS"
    assert needs_case_clarification(cross_termination, term_report) is True
    filtered_term = clarification_report_for_unresolved_issues(cross_termination, term_report)
    assert any(item.fact_key == "TERMINATION_INITIATOR" for item in filtered_term.missing_facts)

    cross_contract = _intake(
        (IssueCode.CONTRACT_TERM,),
        (
            _fact("CF-1", "HAS_LABOR_CONTRACT", True, fact_type="BOOLEAN"),
            _fact("CF-2", "CONTRACT_NATURE", "CIVIL_CONTRACT"),
        ),
    )
    contract_report = detect_missing_facts(cross_contract)
    refined_contract = refine_issues(cross_contract, contract_report)
    assert refined_contract[0].status is RefinedIssueStatus.POSSIBLE
    assert refined_contract[0].rationale_code == "CONFLICTING_FACTS"
    assert needs_case_clarification(cross_contract, contract_report) is True

    inferred_important = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact(
                "CF-2",
                "TERMINATION_SPECIAL_CASE",
                "NONE",
                assertion_mode=AssertionMode.INFERRED,
            ),
        ),
    )
    inf_report = detect_missing_facts(inferred_important)
    assert needs_case_clarification(inferred_important, inf_report) is True
    assert refine_issues(inferred_important, inf_report)[0].status is RefinedIssueStatus.POSSIBLE
    assert refine_issues(inferred_important, inf_report)[0].rationale_code == (
        "INFERRED_FACT_UNCONFIRMED"
    )


def test_important_only_missing_facts_do_not_stall_in_clarification() -> None:
    intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),),
    )
    report = detect_missing_facts(intake)
    assert report.requires_clarification is True  # IMPORTANT missing facts exist.
    assert needs_case_clarification(intake, report) is False

    refined = refine_issues(intake, report)
    assert refined[0].status is RefinedIssueStatus.ACTIVE
    assert set(refined[0].missing_fact_keys) == {"EMPLOYEE_ROLE", "TERMINATION_SPECIAL_CASE"}


def test_evidence_request_skeleton_includes_art97_only_when_triggered_and_is_neutral() -> None:
    standard_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "TERMINATION_SPECIAL_CASE", "NONE"),
            _fact("CF-3", "EMPLOYEE_ROLE", "STANDARD"),
        ),
    )
    std_report = detect_missing_facts(standard_intake)
    std_refined = refine_issues(standard_intake, std_report)
    std_skeleton = build_evidence_request_skeleton(standard_intake, std_report, std_refined)
    assert [ev.evidence_id for ev in std_skeleton.evidence_items] == ["EVR-ART35-1", "EVR-ART35-2"]
    assert [calc.tool_name for calc in std_skeleton.calculator_items] == ["calculate_notice_period"]

    wage_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", False, fact_type="BOOLEAN"),
            _fact("CF-3", "EMPLOYEE_ROLE", "STANDARD"),
        ),
    )
    wage_report = detect_missing_facts(wage_intake)
    wage_refined = refine_issues(wage_intake, wage_report)
    wage_skeleton = build_evidence_request_skeleton(wage_intake, wage_report, wage_refined)
    assert [ev.evidence_id for ev in wage_skeleton.evidence_items] == [
        "EVR-ART35-1",
        "EVR-ART35-2",
        "EVR-ART97-4",
    ]
    msg = format_evidence_skeleton_message_vi(wage_intake, wage_refined, wage_skeleton)
    assert contains_premature_conclusion(msg) is False
    assert "chưa xác minh" in msg
    assert "chưa thực hiện tra cứu công cụ" in msg


def test_probation_and_unsupported_contract_types_block_termination_active() -> None:
    for probation_value in ("PROBATION", "thử việc"):
        intake = _intake(
            (IssueCode.CONTRACT_TERM, IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
            (_fact("CF-1", "CONTRACT_TYPE", probation_value),),
        )
        report = detect_missing_facts(intake)
        refined = refine_issues(intake, report)
        assert [item.status for item in refined] == [
            RefinedIssueStatus.UNSUPPORTED_SCOPE,
            RefinedIssueStatus.UNSUPPORTED_SCOPE,
        ]
        assert [item.rationale_code for item in refined] == [
            "CONTRACT_TYPE_OUTSIDE_ART20_SCOPE",
            "CONTRACT_TYPE_OUTSIDE_ART35_SCOPE",
        ]
        assert all(item.supporting_fact_ids == ("CF-1",) for item in refined)
        assert needs_case_clarification(intake, report) is False
        skeleton = build_evidence_request_skeleton(intake, report, refined)
        assert skeleton.active_issue_codes == ()
        assert skeleton.calculator_items == ()

    apprenticeship_intake = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "CONTRACT_TYPE", "APPRENTICESHIP"),),
    )
    app_refined = refine_issues(apprenticeship_intake, detect_missing_facts(apprenticeship_intake))
    assert app_refined[0].status is RefinedIssueStatus.UNSUPPORTED_SCOPE
    assert app_refined[0].rationale_code == "CONTRACT_TYPE_OUTSIDE_ART35_SCOPE"

    inferred_probation = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (_fact("CF-1", "CONTRACT_TYPE", "PROBATION", assertion_mode=AssertionMode.INFERRED),),
    )
    inf_report = detect_missing_facts(inferred_probation)
    inf_refined = refine_issues(inferred_probation, inf_report)
    assert inf_refined[0].status is RefinedIssueStatus.POSSIBLE
    assert inf_refined[0].rationale_code == "INFERRED_FACT_UNCONFIRMED"
    assert needs_case_clarification(inferred_probation, inf_report) is True

    conflicting_contract = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "CONTRACT_TYPE", "PROBATION"),
            _fact("CF-2", "CONTRACT_TYPE", "FIXED_TERM"),
        ),
    )
    conflict_report = detect_missing_facts(conflicting_contract)
    conflict_refined = refine_issues(conflicting_contract, conflict_report)
    assert conflict_refined[0].status is RefinedIssueStatus.POSSIBLE
    assert conflict_refined[0].rationale_code == "CONFLICTING_FACTS"
    assert needs_case_clarification(conflicting_contract, conflict_report) is True

    employer_precedence = _intake(
        (IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,),
        (
            _fact("CF-1", "TERMINATION_INITIATOR", "EMPLOYER"),
            _fact("CF-2", "CONTRACT_TYPE", "PROBATION"),
        ),
    )
    prec_refined = refine_issues(employer_precedence, detect_missing_facts(employer_precedence))
    assert prec_refined[0].status is RefinedIssueStatus.RESOLVED_OUT
    assert prec_refined[0].rationale_code == "NON_EMPLOYEE_INITIATED_TERMINATION"


def test_issue_refinement_module_stays_isolated() -> None:
    forbidden = (
        "openai",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.calculator",
        "vietnamese_labor_law_assistant.mcp_clients",
        "vietnamese_labor_law_assistant.mcp_servers",
    )
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith(forbidden), node.module
