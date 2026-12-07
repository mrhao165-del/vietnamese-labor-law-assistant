"""Offline unit tests for Week-8 zero-LLM DecisionOption builder."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.application import (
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
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import CaseFact, SourceSpan
from vietnamese_labor_law_assistant.decision_support.options import (
    SUPPORTED_OPTION_RULE_IDS,
    DecisionOption,
    build_decision_options,
    to_decision_option_records,
)
from vietnamese_labor_law_assistant.decision_support.rules import (
    SHA256_ARTICLE_35_CLAUSE_1,
    ConclusionStrength,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DecisionRuleRef,
    UserMessageRef,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    claims_unverified_fact_is_verified_vi,
    contains_legal_advice_overclaim_vi,
)


def _sample_fact(
    fid: str = "CF-1", key: str = "CONTRACT_TYPE", raw: str = "INDEFINITE"
) -> CaseFact:
    return CaseFact(
        fact_id=fid,
        fact_key=key,
        fact_type="TEXT",
        raw_value=raw,
        normalized_value=raw,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:opt",
        source_span=SourceSpan(start_offset=0, end_offset=len(raw), text=raw),
    )


def test_build_decision_options_covers_all_16_active_rules_without_overclaim() -> None:
    registry = default_decision_rule_registry()
    active_ids = {r.rule_id for r in registry.rules}
    assert SUPPORTED_OPTION_RULE_IDS == active_ids

    apps = tuple(
        LegalApplication(
            application_id=f"APP-{idx:03d}",
            issue_code=rule.issue_code,
            rule_id=rule.rule_id,
            rule_version=rule.rule_version,
            facts_used=("CF-1",),
            evidence_chunk_ids=(rule.legal_basis[0].source_chunk_id,),
            outcome_code=rule.outcome_code,
            outcome_summary_vi=rule.outcome_summary_vi,
            conclusion_strength=rule.default_strength,
            caveats=rule.caveats_vi,
            legal_basis=rule.legal_basis,
        )
        for idx, rule in enumerate(registry.rules, start=1)
    )
    renewal_fact = _sample_fact("CF-RENEW", "CONTRACT_RENEWAL_COUNT", "1")
    options = build_decision_options(
        CaseRuleEvaluationResult(applications=apps, provenance_verified=True),
        facts=(_sample_fact(), renewal_fact),
    )
    assert len(options) == 18

    # Check every rule's options pass hedging/overclaim checks and critical caveats.
    app_by_id = {a.application_id: a for a in apps}
    for opt in options:
        app = app_by_id[opt.application_id]
        for txt in (
            opt.condition_vi,
            opt.possible_action_vi,
            opt.expected_effect_vi,
            *opt.risks_vi,
            *opt.assumptions_vi,
            *opt.next_checks_vi,
        ):
            assert not contains_legal_advice_overclaim_vi(txt)
            assert not claims_unverified_fact_is_verified_vi(txt)
        if app.rule_id == "DS_ART35_1_C_FIXED_UNDER_12_NOTICE_3WD":
            assert "ngày làm việc" in opt.possible_action_vi
            assert "không được tự quy đổi sang ngày lịch" in opt.possible_action_vi
        if app.rule_id == "DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL":
            assert (
                "45 ngày" not in opt.possible_action_vi and "30 ngày" not in opt.possible_action_vi
            )
        if app.rule_id == "DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION":
            assert "bất khả kháng" in opt.condition_vi
        if opt.issue_code is IssueCode.CONTRACT_TERM:
            assert any("Khoản 2 Điều 20" in r for r in opt.risks_vi)

    records = to_decision_option_records(options)
    assert len(records) == len(options)
    assert all(rec.linked_rule_ids and rec.linked_chunk_ids for rec in records)


def test_build_decision_options_skips_insufficient_unsupported_and_validates_schema() -> None:
    skipped = build_decision_options(
        CaseRuleEvaluationResult(
            applications=(
                LegalApplication(
                    application_id="APP-001",
                    issue_code=IssueCode.CONTRACT_TERM,
                    rule_id=None,
                    outcome_code="ISSUE_REQUIRES_CLARIFICATION",
                    outcome_summary_vi="Cần làm rõ thêm.",
                    conclusion_strength=ConclusionStrength.INSUFFICIENT_FACTS,
                ),
                LegalApplication(
                    application_id="APP-002",
                    issue_code=IssueCode.CONTRACT_TERM,
                    rule_id="DS_UNKNOWN_RULE",
                    rule_version="1.0.0",
                    outcome_code="OUTSIDE",
                    outcome_summary_vi="Ngoài phạm vi.",
                    conclusion_strength=ConclusionStrength.UNSUPPORTED_SCOPE,
                ),
            ),
            provenance_verified=True,
        )
    )
    assert skipped == ()

    rule_ref = DecisionRuleRef(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    law_ref = CanonicalLawRef(
        chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    user_ref = UserMessageRef(
        source_ref="user_message:t",
        fact_id="CF-1",
        start_offset=0,
        end_offset=3,
        quote="abc",
    )

    with pytest.raises(ValidationError):
        DecisionOption(
            option_id="OPT-001",
            application_id="APP-001",
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            condition_vi="   ",
            possible_action_vi="Kiểm tra hợp đồng.",
            expected_effect_vi="Rõ ràng hơn.",
            risks_vi=("Rủi ro A",),
            evidence_refs=(rule_ref, law_ref),
            assumptions_vi=("Giả định A",),
            next_checks_vi=("Kiểm tra B",),
            recommended_action_category="VERIFY_CONTRACT",
        )

    with pytest.raises(ValidationError):
        DecisionOption(
            option_id="OPT-001",
            application_id="APP-001",
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            condition_vi="Điều kiện A.",
            possible_action_vi="Hành động B.",
            expected_effect_vi="Hệ quả C.",
            risks_vi=("Rủi ro A",),
            evidence_refs=(rule_ref, law_ref),
            assumptions_vi=("Giả định A",),
            next_checks_vi=("Kiểm tra B",),
            recommended_action_category="UNBOUNDED_FREE_ADVICE",
        )

    with pytest.raises(ValidationError):
        DecisionOption(
            option_id="OPT-001",
            application_id="APP-001",
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            condition_vi="Điều kiện A.",
            possible_action_vi="Hành động B.",
            expected_effect_vi="Hệ quả C.",
            risks_vi=("Rủi ro A",),
            evidence_refs=(rule_ref, law_ref, user_ref),
            assumptions_vi=("Giả định A",),
            next_checks_vi=("Kiểm tra B",),
            recommended_action_category="VERIFY_CONTRACT",
        )

    with pytest.raises(ValidationError):
        DecisionOption(
            option_id="OPT-001",
            application_id="APP-001",
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            condition_vi="Điều kiện A.",
            possible_action_vi="Hành động B.",
            expected_effect_vi="Hệ quả C.",
            risks_vi=("Rủi ro A",),
            evidence_refs=(rule_ref, rule_ref, law_ref),
            assumptions_vi=("Giả định A",),
            next_checks_vi=("Kiểm tra B",),
            recommended_action_category="VERIFY_CONTRACT",
        )

    with pytest.raises(ValidationError):
        DecisionOption(
            option_id="OPT-001",
            application_id="APP-001",
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            condition_vi="Điều kiện A.",
            possible_action_vi="Hành động B.",
            expected_effect_vi="Hệ quả C.",
            risks_vi=("",),
            evidence_refs=(rule_ref,),
            assumptions_vi=("Giả định A",),
            next_checks_vi=("Kiểm tra B",),
            recommended_action_category="VERIFY_CONTRACT",
        )
