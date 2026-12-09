"""Offline unit tests for Week-5 CaseAnalysisPolicy and EvidenceToolName."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.agent.enums import ToolName
from vietnamese_labor_law_assistant.agent.policies import AgentPolicy
from vietnamese_labor_law_assistant.decision_support.policies import (
    CALCULATOR_TOOL_NAMES,
    RETRIEVAL_TOOL_NAMES,
    CaseAnalysisPolicy,
    EvidenceToolName,
)

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
    / "policies.py"
)


def test_evidence_tool_names_match_agent_tool_allowlist_1_to_1() -> None:
    assert [t.value for t in EvidenceToolName] == [t.value for t in ToolName]
    assert len(RETRIEVAL_TOOL_NAMES) == 4
    assert len(CALCULATOR_TOOL_NAMES) == 2


def test_case_analysis_policy_defaults_and_direct_qa_separation() -> None:
    policy = CaseAnalysisPolicy()
    direct_policy = AgentPolicy()

    assert direct_policy.max_tool_calls == 3
    assert direct_policy.max_articles_per_request == 3
    assert policy.max_issues_per_case == 4
    assert policy.max_evidence_items == 8
    assert policy.max_retrieval_calls == 4
    assert policy.max_calculator_calls == 2
    assert policy.max_total_tool_calls == 6
    assert policy.max_context_chars == 24000
    assert policy.max_clarification_questions == 3
    assert policy.allow_query_expansion is False
    assert policy.is_allowed_tool("get_article") is True
    assert policy.is_retrieval_tool("search_labor_law") is True
    assert policy.is_calculator_tool("calculate_notice_period") is True
    assert policy.is_allowed_tool("execute_shell") is False
    assert policy.is_retrieval_tool("calculate_notice_period") is False
    assert policy.is_calculator_tool("get_article") is False


def test_case_analysis_policy_rejects_invalid_bounds_and_booleans() -> None:
    with pytest.raises(ValueError, match="max_total_tool_calls"):
        CaseAnalysisPolicy(max_total_tool_calls=0)
    with pytest.raises(ValueError, match="max_retrieval_calls"):
        CaseAnalysisPolicy(max_retrieval_calls=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_retrieval_top_k"):
        CaseAnalysisPolicy(max_retrieval_top_k=11)
    with pytest.raises(ValueError, match="tool_timeout_seconds"):
        CaseAnalysisPolicy(tool_timeout_seconds=math.nan)
    with pytest.raises(ValueError, match="tool_timeout_seconds"):
        CaseAnalysisPolicy(tool_timeout_seconds=False)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="allow_query_expansion"):
        CaseAnalysisPolicy(allow_query_expansion=1)  # type: ignore[arg-type]


def test_sanitize_tool_arguments_redacts_secrets_and_non_finite_values() -> None:
    policy = CaseAnalysisPolicy()
    long_text = "a" * 300
    sanitized = policy.sanitize_tool_arguments(
        {
            "openai_api_key": "sk-secret",
            "auth_token": "bearer-xyz",
            "query": long_text,
            "top_k": 5,
            "flag": False,
            "empty": None,
            "bad_float": math.inf,
            "nested": {"x": 1},
        }
    )
    assert sanitized["openai_api_key"] == "<redacted>"
    assert sanitized["auth_token"] == "<redacted>"
    assert len(str(sanitized["query"])) == 240
    assert sanitized["top_k"] == 5
    assert sanitized["flag"] is False
    assert sanitized["empty"] is None
    assert sanitized["bad_float"] == "<non-finite>"
    assert sanitized["nested"] == "<non-scalar>"


def test_policies_module_has_zero_cross_area_imports() -> None:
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
