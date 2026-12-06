"""Offline unit tests for Week-6 DecisionRule schemas, 16-rule matrix, and isolation."""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.calculator.rules import DURATION_RULES, NOTICE_RULES
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DECISION_RULES,
    SHA256_ARTICLE_20_CLAUSE_1,
    ConclusionStrength,
    DecisionRule,
    DecisionRuleRegistry,
    RuleCondition,
    RuleReviewStatus,
    VersionedLegalBasis,
    default_decision_rule_registry,
)

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "rules.py"
)


def _sample_basis() -> VersionedLegalBasis:
    return VersionedLegalBasis(
        article=20,
        clause=1,
        point="a",
        source_chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
    )


def test_default_registry_has_16_reviewed_active_rules_aligned_with_calculator() -> None:
    registry = default_decision_rule_registry()
    assert len(DEFAULT_DECISION_RULES) == 16
    assert len(registry.active_rules()) == 16
    assert len(registry.active_rules(IssueCode.CONTRACT_TERM)) == 4
    assert len(registry.active_rules(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)) == 12
    assert (
        registry.get("DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION").default_strength
        is ConclusionStrength.QUALIFIED_EXCEPTION
    )
    with pytest.raises(KeyError):
        registry.get("DS_NON_EXISTENT")

    known_calc_rule_ids = {r.rule_id for r in (*NOTICE_RULES, *DURATION_RULES)}
    for rule in registry.active_rules():
        assert rule.review_status is RuleReviewStatus.REVIEWED_ACTIVE
        assert rule.legal_basis
        if rule.expected_calculator_rule_id is not None:
            assert rule.expected_calculator_rule_id in known_calc_rule_ids


def test_rule_condition_and_temporal_window_guards() -> None:
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_TYPE", operator="exists", expected="INDEFINITE")
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_TYPE", operator="in", expected=())
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_DURATION", operator="gt", expected=True)
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_DURATION", operator="eq", expected=float("nan"))
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_TYPE", operator="eq", expected=None)
    with pytest.raises(ValidationError):
        RuleCondition(fact_key="CONTRACT_DURATION", operator="in", expected=(float("nan"),))
    with pytest.raises(ValidationError):
        DecisionRule(
            rule_id="DS_BLANK_SUM",
            rule_version="1.0.0",
            issue_code=IssueCode.CONTRACT_TERM,
            conditions=(RuleCondition(fact_key="CONTRACT_TYPE", operator="exists"),),
            required_facts=("CONTRACT_TYPE",),
            outcome_code="OK_CODE",
            outcome_summary_vi="   ",
            default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
            legal_basis=(_sample_basis(),),
            review_status=RuleReviewStatus.DRAFT,
        )

    with pytest.raises(ValidationError):
        VersionedLegalBasis(
            article=20,
            clause=1,
            point="  ",
            source_chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
            content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        )

    with pytest.raises(ValidationError):
        DecisionRule(
            rule_id="DS_BAD_WINDOW",
            rule_version="1.0.0",
            issue_code=IssueCode.CONTRACT_TERM,
            conditions=(RuleCondition(fact_key="CONTRACT_TYPE", operator="exists"),),
            required_facts=("CONTRACT_TYPE",),
            outcome_code="OK_CODE",
            outcome_summary_vi="Tóm tắt",
            default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
            legal_basis=(_sample_basis(),),
            valid_from=date(2026, 7, 10),
            valid_to=date(2026, 7, 10),
            review_status=RuleReviewStatus.DRAFT,
        )

    with pytest.raises(ValidationError):
        DecisionRule(
            rule_id="DS_DUP_REQ",
            rule_version="1.0.0",
            issue_code=IssueCode.CONTRACT_TERM,
            conditions=(RuleCondition(fact_key="CONTRACT_TYPE", operator="exists"),),
            required_facts=("CONTRACT_TYPE", "CONTRACT_TYPE"),
            outcome_code="OK_CODE",
            outcome_summary_vi="Tóm tắt",
            default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
            legal_basis=(_sample_basis(),),
            review_status=RuleReviewStatus.DRAFT,
        )


def test_registry_rejects_duplicate_versions_and_overlapping_active_windows() -> None:
    r1 = DEFAULT_DECISION_RULES[0]
    with pytest.raises(ValidationError, match="duplicate rule version"):
        DecisionRuleRegistry(rules=(r1, r1))

    r_v2 = r1.model_copy(update={"rule_version": "2.0.0"})
    with pytest.raises(ValidationError, match="overlapping REVIEWED_ACTIVE windows"):
        DecisionRuleRegistry(rules=(r1, r_v2))

    # Non-overlapping sequential versions are valid regardless of order (v2.0 temporal splits).
    closed_v1 = r1.model_copy(update={"valid_to": date(2027, 1, 1)})
    future_v2 = r1.model_copy(update={"rule_version": "2.0.0", "valid_from": date(2027, 1, 1)})
    valid_reg = DecisionRuleRegistry(rules=(closed_v1, future_v2))
    assert valid_reg.get(r1.rule_id, "2.0.0").rule_version == "2.0.0"
    reverse_reg = DecisionRuleRegistry(rules=(future_v2, closed_v1))
    assert reverse_reg.get(r1.rule_id, "1.0.0").rule_version == "1.0.0"


def test_rules_module_stays_isolated() -> None:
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
