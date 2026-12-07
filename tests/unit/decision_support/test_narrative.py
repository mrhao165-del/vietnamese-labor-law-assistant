"""Offline unit tests for deterministic zero-LLM Week-7 narrative builder."""

from __future__ import annotations

import ast
from pathlib import Path

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
    LegalApplication,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    CANONICAL_CLAUSES_PATH,
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import CaseFact, SourceSpan
from vietnamese_labor_law_assistant.decision_support.narrative import (
    RetrievedChunkRecord,
    build_case_typed_claims,
)
from vietnamese_labor_law_assistant.decision_support.options import (
    DecisionOption,
    build_decision_options,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    ConclusionStrength,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "narrative.py"
)


def _chunk_rec(reg: CanonicalSourceRegistry, chunk_id: str) -> RetrievedChunkRecord:
    ch = reg.get(chunk_id)
    assert ch is not None
    return RetrievedChunkRecord(
        chunk_id=ch.chunk_id,
        article_number=ch.article_number,
        clause_number=ch.clause_number,
        point_labels=tuple(ch.point_labels),
        content=ch.content,
        content_sha256=ch.content_sha256,
    )


def test_build_case_typed_claims_handles_notice_duration_external_and_empty_apps() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    reg = default_decision_rule_registry()

    fact = CaseFact(
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="TEXT",
        raw_value="INDEFINITE",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:nar1",
        source_span=SourceSpan(start_offset=0, end_offset=10, text="INDEFINITE"),
    )
    refined = [
        RefinedIssue(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1",),
            rationale_code="OK",
        )
    ]

    # Empty / unmatched rule -> emits zero claims rather than unsupported Application claims.
    empty_draft = build_case_typed_claims(
        facts=[fact],
        refined_issues=refined,
        calculator_outputs=[],
        retrieved_chunks=[],
        rule_evaluation=CaseRuleEvaluationResult(
            applications=(
                LegalApplication(
                    application_id="APP-001",
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    rule_id=None,
                    outcome_code="ISSUE_REQUIRES_CLARIFICATION",
                    outcome_summary_vi="Cần làm rõ thêm.",
                    conclusion_strength=ConclusionStrength.INSUFFICIENT_FACTS,
                ),
            )
        ),
    )
    assert empty_draft.claims == ()
    assert empty_draft.llm_call_count == 0

    # Notice + Duration + External regulation + No-notice calculator formatting branches.
    r_notice = reg.get("DS_ART35_1_A_INDEFINITE_NOTICE_45D")
    r_dur = reg.get("DS_ART20_1_B_FIXED_WITHIN_LIMIT")
    r_ext = reg.get("DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL")
    draft = build_case_typed_claims(
        facts=[fact],
        refined_issues=refined,
        calculator_outputs=[
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_A_INDEFINITE",
                notice_days=45,
                unit="CALENDAR_DAYS",
            ),
            CalculatorOutputRecord(
                call_id="EVI-002",
                tool_name="calculate_contract_duration",
                ok=True,
                rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
                elapsed_days=365,
                limit_status="WITHIN_LIMIT",
            ),
            CalculatorOutputRecord(
                call_id="EVI-003",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
                notice_required=None,
                support_status="EXTERNAL_REGULATION_REQUIRED",
            ),
            CalculatorOutputRecord(
                call_id="EVI-004",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_2_A_NO_AGREED_WORK",
                notice_required=False,
                support_status="SUPPORTED",
            ),
        ],
        retrieved_chunks=[
            _chunk_rec(canonical, SOURCE_CHUNK_ARTICLE_35_CLAUSE_1),
            _chunk_rec(canonical, SOURCE_CHUNK_ARTICLE_20_CLAUSE_1),
        ],
        rule_evaluation=CaseRuleEvaluationResult(
            applications=(
                LegalApplication(
                    application_id="APP-001",
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    rule_id=r_notice.rule_id,
                    rule_version=r_notice.rule_version,
                    facts_used=("CF-1",),
                    evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
                    calculator_call_ids=("EVI-001", "EVI-004"),
                    outcome_code=r_notice.outcome_code,
                    outcome_summary_vi=r_notice.outcome_summary_vi,
                    conclusion_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
                    legal_basis=r_notice.legal_basis,
                ),
                LegalApplication(
                    application_id="APP-002",
                    issue_code=IssueCode.CONTRACT_TERM,
                    rule_id=r_dur.rule_id,
                    rule_version=r_dur.rule_version,
                    facts_used=("CF-1",),
                    evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
                    calculator_call_ids=("EVI-002",),
                    outcome_code=r_dur.outcome_code,
                    outcome_summary_vi=r_dur.outcome_summary_vi,
                    conclusion_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
                    legal_basis=r_dur.legal_basis,
                ),
                LegalApplication(
                    application_id="APP-003",
                    issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                    rule_id=r_ext.rule_id,
                    rule_version=r_ext.rule_version,
                    facts_used=("CF-1",),
                    evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
                    calculator_call_ids=("EVI-003",),
                    outcome_code=r_ext.outcome_code,
                    outcome_summary_vi=r_ext.outcome_summary_vi,
                    conclusion_strength=ConclusionStrength.EXTERNAL_REGULATION_REQUIRED,
                    legal_basis=r_ext.legal_basis,
                ),
            ),
            provenance_verified=True,
        ),
    )
    assert draft.llm_call_count == 0
    kinds = {c.kind for c in draft.claims}
    assert kinds == {
        ClaimKind.FACT,
        ClaimKind.LEGAL,
        ClaimKind.CALCULATION,
        ClaimKind.APPLICATION,
        ClaimKind.RECOMMENDATION,
    }


def test_narrative_module_stays_isolated() -> None:
    forbidden = (
        "openai",
        "httpx",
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


def test_build_case_typed_claims_emits_and_caps_option_and_recommendation_claims() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    reg = default_decision_rule_registry()
    r_notice = reg.get("DS_ART35_1_A_INDEFINITE_NOTICE_45D")
    r_dur = reg.get("DS_ART20_1_B_FIXED_WITHIN_LIMIT")
    fact = CaseFact(
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="TEXT",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:opt1",
        source_span=SourceSpan(
            start_offset=9,
            end_offset=32,
            text="không xác định thời hạn",
        ),
    )
    app_1 = LegalApplication(
        application_id="APP-001",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        rule_id=r_notice.rule_id,
        rule_version=r_notice.rule_version,
        facts_used=("CF-1",),
        evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
        calculator_call_ids=("EVI-001",),
        outcome_code=r_notice.outcome_code,
        outcome_summary_vi=r_notice.outcome_summary_vi,
        conclusion_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis=r_notice.legal_basis,
    )
    app_2 = LegalApplication(
        application_id="APP-002",
        issue_code=IssueCode.CONTRACT_TERM,
        rule_id=r_dur.rule_id,
        rule_version=r_dur.rule_version,
        facts_used=("CF-1",),
        evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
        calculator_call_ids=(),
        outcome_code=r_dur.outcome_code,
        outcome_summary_vi=r_dur.outcome_summary_vi,
        conclusion_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis=r_dur.legal_basis,
    )
    rule_eval = CaseRuleEvaluationResult(
        applications=(app_1, app_2),
        provenance_verified=True,
    )
    base_kwargs = {
        "facts": [fact],
        "refined_issues": [
            RefinedIssue(
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1",),
                rationale_code="OK",
            )
        ],
        "calculator_outputs": [
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_A_INDEFINITE",
                notice_days=45,
                unit="CALENDAR_DAYS",
            )
        ],
        "retrieved_chunks": [
            _chunk_rec(canonical, SOURCE_CHUNK_ARTICLE_35_CLAUSE_1),
            _chunk_rec(canonical, SOURCE_CHUNK_ARTICLE_20_CLAUSE_1),
        ],
        "rule_evaluation": rule_eval,
    }

    fallback_draft = build_case_typed_claims(**base_kwargs)
    assert [c for c in fallback_draft.claims if c.kind is ClaimKind.OPTION] == []
    assert [c.claim_id for c in fallback_draft.claims if c.kind is ClaimKind.RECOMMENDATION] == [
        "CLM-REC-001"
    ]

    built_options = build_decision_options(rule_eval, facts=[fact])
    assert len(built_options) >= 2
    base_opt = built_options[0]
    five_options = tuple(
        DecisionOption(
            option_id=f"OPT-{idx:03d}",
            application_id=base_opt.application_id,
            issue_code=base_opt.issue_code,
            condition_vi=base_opt.condition_vi,
            possible_action_vi=f"{base_opt.possible_action_vi} (#{idx})",
            expected_effect_vi=base_opt.expected_effect_vi,
            risks_vi=base_opt.risks_vi,
            evidence_refs=base_opt.evidence_refs,
            assumptions_vi=base_opt.assumptions_vi,
            next_checks_vi=(
                base_opt.next_checks_vi
                if idx <= 2
                else (f"{base_opt.next_checks_vi[0]} (Bước {idx})",)
            ),
            recommended_action_category=cat,
        )
        for idx, cat in enumerate(
            (
                "PREPARE_NOTICE",
                "PREPARE_NOTICE",
                "GATHER_EVIDENCE",
                "VERIFY_CONTRACT",
                "CONSULT_COUNSEL",
            ),
            start=1,
        )
    )
    opt_draft = build_case_typed_claims(**base_kwargs, options=five_options)
    opt_claims = [c for c in opt_draft.claims if c.kind is ClaimKind.OPTION]
    rec_claims = [c for c in opt_draft.claims if c.kind is ClaimKind.RECOMMENDATION]
    assert [c.claim_id for c in opt_claims] == [
        "CLM-OPT-001",
        "CLM-OPT-002",
        "CLM-OPT-003",
        "CLM-OPT-004",
    ]
    assert all(
        c.option_id is not None and c.has_condition and c.has_risks and c.has_assumptions
        for c in opt_claims
    )
    assert len(rec_claims) == 3
    assert len({c.action_category for c in rec_claims}) == 3
