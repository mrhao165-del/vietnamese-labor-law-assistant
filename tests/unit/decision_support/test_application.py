"""Offline unit tests for zero-LLM DecisionRule evaluation, anti-leakage, and safety."""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

from vietnamese_labor_law_assistant.decision_support.application import (
    UNVERIFIED_FACTS_ASSUMPTION_VI,
    CalculatorOutputRecord,
    ResolvedEvaluationValue,
    RetrievedEvidenceSnapshot,
    apply_decision_rules,
    evaluate_condition,
    extract_retrieved_chunk_ids,
    parse_calculator_outputs,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
    SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    IssueFactStatus,
    MissingFactReport,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.provenance import ProvisionVersionSnapshot
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    DEFAULT_SOURCE_SNAPSHOT_DATE,
    ConclusionStrength,
    DecisionRule,
    RuleCondition,
    RuleReviewStatus,
    default_decision_rule_registry,
)

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "application.py"
)


def _fact(
    fid: str,
    key: str,
    val: NormalizedValue,
    *,
    ftype: str = "TEXT",
    mode: AssertionMode = AssertionMode.EXPLICIT,
) -> CaseFact:
    raw = str(val)
    return CaseFact(
        fact_id=fid,
        fact_key=key,
        fact_type=ftype,
        raw_value=raw,
        normalized_value=val,
        assertion_mode=mode,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:test",
        source_span=SourceSpan(start_offset=0, end_offset=max(1, len(raw)), text=raw),
    )


def test_evaluate_condition_handles_all_nine_operators_and_safety_guards() -> None:
    ctx = {
        "CONTRACT_DURATION": ResolvedEvaluationValue(value=18, fact_ids=("CF-1",)),
        "CONTRACT_TYPE": ResolvedEvaluationValue(value="FIXED_TERM", fact_ids=("CF-2",)),
        "FLAG_BOOL": ResolvedEvaluationValue(value=True, fact_ids=("CF-3",)),
        "INFERRED_KEY": ResolvedEvaluationValue(
            value="FIXED_TERM", fact_ids=("CF-4",), explicit=False
        ),
        "CONFLICT_KEY": ResolvedEvaluationValue(value="X", explicit=False, conflicting=True),
        "NAN_KEY": ResolvedEvaluationValue(value=float("nan"), fact_ids=("CF-5",)),
    }

    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_TYPE", operator="eq", expected="FIXED_TERM"), ctx
    ) == (True, ("CF-2",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_TYPE", operator="ne", expected="INDEFINITE"), ctx
    ) == (True, ("CF-2",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_TYPE", operator="in", expected=("FIXED_TERM", "A")), ctx
    ) == (True, ("CF-2",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_DURATION", operator="gt", expected=12), ctx
    ) == (True, ("CF-1",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_DURATION", operator="gte", expected=18), ctx
    ) == (True, ("CF-1",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_DURATION", operator="lt", expected=24), ctx
    ) == (True, ("CF-1",))
    assert evaluate_condition(
        RuleCondition(fact_key="CONTRACT_DURATION", operator="lte", expected=18), ctx
    ) == (True, ("CF-1",))
    assert evaluate_condition(RuleCondition(fact_key="CONTRACT_TYPE", operator="exists"), ctx) == (
        True,
        ("CF-2",),
    )
    assert evaluate_condition(RuleCondition(fact_key="MISSING_KEY", operator="absent"), ctx) == (
        True,
        (),
    )

    # bool does not equal 1 and cannot satisfy numeric ordering operators.
    assert (
        evaluate_condition(RuleCondition(fact_key="FLAG_BOOL", operator="eq", expected=1), ctx)[0]
        is False
    )
    assert (
        evaluate_condition(RuleCondition(fact_key="FLAG_BOOL", operator="gt", expected=0), ctx)[0]
        is False
    )
    # Conflicting / inferred / NaN values fail closed.
    assert (
        evaluate_condition(RuleCondition(fact_key="CONFLICT_KEY", operator="absent"), ctx)[0]
        is False
    )
    assert (
        evaluate_condition(
            RuleCondition(fact_key="INFERRED_KEY", operator="eq", expected="FIXED_TERM"), ctx
        )[0]
        is False
    )
    assert evaluate_condition(RuleCondition(fact_key="NAN_KEY", operator="exists"), ctx)[0] is False


def test_parse_calculator_outputs_handles_mcp_envelopes_and_errors() -> None:
    parsed = parse_calculator_outputs(
        [
            {
                "ok": True,
                "data": {
                    "rule_id": "CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
                    "limit_status": "WITHIN_LIMIT",
                    "elapsed_days": 546,
                    "legal_basis": [{"source_chunk_id": SOURCE_CHUNK_ARTICLE_20_CLAUSE_1}],
                },
                "meta": {"tool": "calculate_contract_duration", "request_id": ""},
            }
        ],
        call_ids=["EVI-001"],
    )
    assert parsed[0].call_id == "EVI-001"
    assert parsed[0].tool_name == "calculate_contract_duration"
    assert parsed[0].limit_status == "WITHIN_LIMIT"
    assert parsed[0].source_chunk_ids == (SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,)


def test_anti_leakage_blocks_forged_missing_fact_report_and_unconfirmed_bools() -> None:
    # Forged report claims eligibility even though FORCE_MAJEURE_WAGE_DELAY is missing.
    forged_report = MissingFactReport(
        issue_statuses=(
            IssueFactStatus(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                satisfied_fact_keys=("TERMINATION_SPECIAL_CASE",),
                missing_facts=(),
                has_critical_missing=False,
                eligible_for_substantive_rule=True,
            ),
        ),
        requires_clarification=False,
        has_any_eligible_issue=True,
    )
    result = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1",),
                rationale_code="FORGED",
            )
        ],
        [_fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM")],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_2, SOURCE_CHUNK_ARTICLE_97_CLAUSE_4],
        missing_fact_report=forged_report,
        issue_registry=default_issue_registry(),
    )
    assert result.llm_call_count == 0
    assert result.critical_fact_leakage_blocked_count == 1
    assert result.applications[0].rule_id is None
    assert result.applications[0].outcome_code == "CRITICAL_FACT_LEAKAGE_BLOCKED"

    # String "false" must parse to False (never bool("false") == True!).
    res_false_str = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1", "CF-2"),
                rationale_code="OK",
            )
        ],
        [
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", "false", ftype="TEXT"),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_2, SOURCE_CHUNK_ARTICLE_97_CLAUSE_4],
    )
    assert res_false_str.applications[0].rule_id == "DS_ART35_2_B_UNPAID_WAGES_NO_FORCE_MAJEURE"
    assert UNVERIFIED_FACTS_ASSUMPTION_VI in res_false_str.applications[0].assumptions


def test_force_majeure_true_and_renewal_caveat_and_ambiguity_and_draft_refusal() -> None:
    # 1. FORCE_MAJEURE_WAGE_DELAY=True emits QUALIFIED_EXCEPTION with Art 97.4 conditions.
    fm_true = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1", "CF-2"),
                rationale_code="OK",
            )
        ],
        [
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", True, ftype="BOOLEAN"),
        ],
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
            )
        ],
        retrieved_evidence=[
            RetrievedEvidenceSnapshot(chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_2),
            RetrievedEvidenceSnapshot(chunk_id=SOURCE_CHUNK_ARTICLE_97_CLAUSE_4),
        ],
    )
    app_fm = fm_true.applications[0]
    assert app_fm.rule_id == "DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION"
    assert app_fm.conclusion_strength is ConclusionStrength.QUALIFIED_EXCEPTION
    assert "30 ngày" in app_fm.outcome_summary_vi
    assert app_fm.calculator_call_ids == ("EVI-001",)

    # 2. CONTRACT_RENEWAL_COUNT adds Article 20.2 caveat and includes its fact_id.
    with_renewal = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1", "CF-2", "CF-3"),
                rationale_code="OK",
            )
        ],
        [
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", ftype="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-07-01", ftype="DATE"),
            _fact("CF-4", "CONTRACT_RENEWAL_COUNT", 2, ftype="COUNT"),
        ],
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_contract_duration",
                ok=True,
                rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
                limit_status="WITHIN_LIMIT",
            )
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert "CF-4" in with_renewal.applications[0].facts_used
    assert any("khoản 2 Điều 20" in c for c in with_renewal.applications[0].caveats)

    # 3. DRAFT rules never execute; overlapping active rules trigger AMBIGUOUS_RULE_MATCH.
    registry = default_decision_rule_registry()
    base_rule = registry.get("DS_ART20_1_A_INDEFINITE")
    draft_only = (base_rule.model_copy(update={"review_status": RuleReviewStatus.DRAFT}),)
    no_active = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                rationale_code="OK",
            )
        ],
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", ftype="DATE"),
        ],
        rules=draft_only,
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert no_active.applications[0].outcome_code == "NO_ACTIVE_RULES_AVAILABLE"

    dup_rule: DecisionRule = base_rule.model_copy(update={"rule_id": "DS_ALT_DUP"})
    ambig = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                rationale_code="OK",
            )
        ],
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", ftype="DATE"),
        ],
        rules=(base_rule, dup_rule),
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert ambig.applications[0].outcome_code == "AMBIGUOUS_RULE_MATCH"


def test_duplicate_fact_ids_possible_issue_and_v2_date_compatibility_edge_cases() -> None:
    dup_res = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.POSSIBLE,
                rationale_code="WAIT",
            )
        ],
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-1", "CONTRACT_START_DATE", "2025-01-01", ftype="DATE"),
        ],
    )
    assert dup_res.applications[0].outcome_code == "INVALID_CASE_FACTS"

    possible_res = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.POSSIBLE,
                rationale_code="MISSING",
            )
        ],
        [_fact("CF-1", "CONTRACT_TYPE", "INDEFINITE")],
    )
    assert possible_res.applications[0].outcome_code == "ISSUE_REQUIRES_CLARIFICATION"

    snap = ProvisionVersionSnapshot(
        provision_version_id="prov_art35_1@v1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=35,
        clause_number=1,
        point_labels=("a", "b", "c", "d"),
        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
        content_sha256="f" * 64,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        status="EFFECTIVE",
    )
    incompat_special = apply_decision_rules(
        [
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.UNSUPPORTED_SCOPE,
                rationale_code="SPECIAL_OCCUPATION_EXTERNAL_REGULATION",
            )
        ],
        [_fact("CF-1", "EMPLOYEE_ROLE", "SPECIAL_OCCUPATION")],
        as_of_date=date(2026, 8, 1),
        provision_versions=(snap,),
    )
    assert incompat_special.incompatible_rule_count == 1
    assert incompat_special.applications[0].outcome_code == "RULE_VERSION_UNAVAILABLE"


def test_extract_chunk_ids_and_pre_refinement_blocks_and_edge_branches() -> None:
    extracted = extract_retrieved_chunk_ids(
        [
            "   ",
            {"ok": False, "data": {"chunk_id": "ignored"}},
            {"ok": True, "data": "non-mapping"},
            {
                "ok": True,
                "data": {
                    "chunk_id": "c-direct",
                    "results": ["bad", {"chunk_id": "c-res-1"}],
                    "clauses": [{"chunk_id": "c-cls-1"}],
                },
            },
        ]
    )
    assert extracted == frozenset({"c-direct", "c-res-1", "c-cls-1"})

    # Test absent on present key & numeric false branches & _parse_strict_bool ("có", invalid).
    ctx_edge = {
        "N": ResolvedEvaluationValue(value=12, fact_ids=("CF-1",)),
        "INF": ResolvedEvaluationValue(value=5, fact_ids=("CF-2",), explicit=False),
    }
    assert evaluate_condition(RuleCondition(fact_key="N", operator="absent"), ctx_edge) == (
        False,
        (),
    )
    assert evaluate_condition(
        RuleCondition(fact_key="N", operator="lt", expected=10), ctx_edge
    ) == (
        False,
        (),
    )
    assert evaluate_condition(
        RuleCondition(fact_key="N", operator="lte", expected=10), ctx_edge
    ) == (
        False,
        (),
    )
    assert evaluate_condition(
        RuleCondition(fact_key="N", operator="gt", expected=12), ctx_edge
    ) == (
        False,
        (),
    )
    assert evaluate_condition(
        RuleCondition(fact_key="N", operator="gte", expected=13), ctx_edge
    ) == (
        False,
        (),
    )
    assert evaluate_condition(
        RuleCondition(fact_key="INF", operator="gt", expected=1, require_explicit=False), ctx_edge
    ) == (True, ("CF-2",))

    # Forged MissingFactReport must still be blocked by pre-refinement guards (conflict,
    # special occ, probation, non-employee initiator, negative resignation, no labor, freelance).
    clean_report = MissingFactReport(
        issue_statuses=(),
        requires_clarification=False,
        has_any_eligible_issue=True,
    )
    notice_issue = [
        RefinedIssue(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1",),
            rationale_code="FORGED",
        )
    ]
    term_issue = [
        RefinedIssue(
            issue_code=IssueCode.CONTRACT_TERM,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1",),
            rationale_code="FORGED",
        )
    ]
    for facts in (
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_TYPE", "FIXED_TERM"),
        ],
        [_fact("CF-1", "EMPLOYEE_ROLE", "SPECIAL_OCCUPATION")],
        [_fact("CF-1", "TERMINATION_SPECIAL_CASE", "SPECIAL_OCCUPATION_EXTERNAL_REGULATION")],
        [_fact("CF-1", "CONTRACT_TYPE", "PROBATION")],
        [_fact("CF-1", "TERMINATION_INITIATOR", "EMPLOYER")],
        [_fact("CF-1", "RESIGNATION_INTENT", False, ftype="BOOLEAN")],
    ):
        blocked = apply_decision_rules(
            notice_issue,
            facts,
            missing_fact_report=clean_report,
            require_retrieved_evidence=False,
        )
        assert blocked.critical_fact_leakage_blocked_count == 1
        assert blocked.applications[0].outcome_code == "CRITICAL_FACT_LEAKAGE_BLOCKED"

    for term_facts in (
        [_fact("CF-1", "HAS_LABOR_CONTRACT", False, ftype="BOOLEAN")],
        [_fact("CF-1", "CONTRACT_NATURE", "FREELANCE")],
    ):
        blocked_term = apply_decision_rules(
            term_issue,
            term_facts,
            missing_fact_report=clean_report,
            require_retrieved_evidence=False,
        )
        assert blocked_term.critical_fact_leakage_blocked_count == 1

    # Positive string "có" for FORCE_MAJEURE_WAGE_DELAY resolves to force majeure exception;
    # non-bool string fails closed cleanly without leaking exception.
    fm_vi = apply_decision_rules(
        notice_issue,
        [
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", "có"),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_2, SOURCE_CHUNK_ARTICLE_97_CLAUSE_4],
    )
    assert fm_vi.applications[0].rule_id == "DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION"

    fm_invalid_str = apply_decision_rules(
        notice_issue,
        [
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", "maybe"),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_2, SOURCE_CHUNK_ARTICLE_97_CLAUSE_4],
    )
    assert fm_invalid_str.applications[0].rule_id is None
    assert fm_invalid_str.applications[0].outcome_code == "NO_MATCHING_ACTIVE_RULE"

    # Conflicting / unparsed context paths + identical vs conflicting calculator calls + buckets.
    dup_identical_calc = apply_decision_rules(
        notice_issue,
        [
            _fact("CF-1", "CONTRACT_DURATION", 18, ftype="DURATION"),
        ],
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_B_FIXED_12_TO_36",
            ),
            CalculatorOutputRecord(
                call_id="EVI-002",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_B_FIXED_12_TO_36",
            ),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_1],
    )
    assert dup_identical_calc.applications[0].rule_id == "DS_ART35_1_B_FIXED_12_36_NOTICE_30D"

    conflicting_calcs = apply_decision_rules(
        notice_issue,
        [_fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM_UNDER_12_MONTHS")],
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_C_FIXED_UNDER_12",
            ),
            CalculatorOutputRecord(
                call_id="EVI-002",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_A_INDEFINITE",
            ),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_1],
    )
    assert conflicting_calcs.applications[0].outcome_code == "CALCULATOR_RULE_CONFLICT"

    rule_calc_mismatch = apply_decision_rules(
        term_issue,
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2024-01-01", ftype="DATE"),
        ],
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_contract_duration",
                ok=True,
                rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
                limit_status="WITHIN_LIMIT",
            )
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert rule_calc_mismatch.applications[0].outcome_code == "CALCULATOR_RULE_CONFLICT"

    # Fixed-term ContractTerm without calculator output -> CALCULATOR_OUTPUT_UNAVAILABLE.
    no_calc_term = apply_decision_rules(
        term_issue,
        [
            _fact("CF-1", "CONTRACT_DURATION", 18, ftype="DURATION"),
            _fact("CF-2", "CONTRACT_START_DATE", "2024-01-01", ftype="DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2025-07-01", ftype="DATE"),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert no_calc_term.applications[0].outcome_code == "CALCULATOR_OUTPUT_UNAVAILABLE"

    # Fixed-term > 36 months without specific bucket -> CONTRACT_DURATION_BUCKET_UNKNOWN.
    over36_bucket = apply_decision_rules(
        notice_issue,
        [
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_DURATION", 48, ftype="DURATION"),
        ],
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_35_CLAUSE_1],
    )
    assert over36_bucket.applications[0].outcome_code == "CONTRACT_DURATION_BUCKET_UNKNOWN"

    # Standard EMPLOYEE_ROLE vs SPECIAL_OCCUPATION_EXTERNAL_REGULATION conflict fails closed.
    role_sc_conflict = apply_decision_rules(
        notice_issue,
        [
            _fact("CF-1", "EMPLOYEE_ROLE", "STANDARD"),
            _fact("CF-2", "TERMINATION_SPECIAL_CASE", "SPECIAL_OCCUPATION_EXTERNAL_REGULATION"),
        ],
        missing_fact_report=clean_report,
        require_retrieved_evidence=False,
    )
    assert role_sc_conflict.critical_fact_leakage_blocked_count == 1

    # Partial compatibility via as_of_date keeps only valid rule version.
    base_indef = default_decision_rule_registry().get("DS_ART20_1_A_INDEFINITE")
    v1_closed = base_indef.model_copy(update={"valid_to": date(2026, 8, 1)})
    v2_future = base_indef.model_copy(
        update={"rule_version": "2.0.0", "valid_from": date(2026, 8, 1)}
    )
    snap_20 = ProvisionVersionSnapshot(
        provision_version_id="prov_art20_1@v1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=20,
        clause_number=1,
        point_labels=("a", "b"),
        source_chunk_id=SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        content_sha256=base_indef.legal_basis[0].content_sha256,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        status="EFFECTIVE",
    )
    versioned_eval = apply_decision_rules(
        term_issue,
        [
            _fact("CF-1", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "CONTRACT_START_DATE", "2024-01-01", ftype="DATE"),
        ],
        rules=(v1_closed, v2_future),
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
        as_of_date=date(2026, 9, 1),
        provision_versions=(snap_20,),
    )
    assert versioned_eval.incompatible_rule_count == 0
    assert versioned_eval.applications[0].rule_version == "2.0.0"


def test_application_module_stays_isolated() -> None:
    forbidden = (
        "openai",
        "httpx",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.calculator",
        "vietnamese_labor_law_assistant.generation",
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
