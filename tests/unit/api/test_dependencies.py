"""Offline unit tests for Week-8 runtime CaseGraph wiring in api.dependencies."""

from __future__ import annotations

from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.api import dependencies
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry


def test_get_assistant_service_wires_week5_to_7_case_graph_offline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    guardrail_service = CitationGuardrailService(canonical)
    settings = Settings(
        app_db_path=tmp_path / "test_deps.sqlite3",
        guardrail_canonical_source_path=CANONICAL_CLAUSES_PATH,
    )
    fake_agent_service = object()

    dependencies.get_assistant_service.cache_clear()
    dependencies.get_conversation_repository.cache_clear()
    try:
        monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
        monkeypatch.setattr(dependencies, "get_guardrail_service", lambda: guardrail_service)
        monkeypatch.setattr(dependencies, "get_agent_service", lambda: fake_agent_service)

        assistant = dependencies.get_assistant_service()
        assert assistant.direct_qa_service is fake_agent_service
        case_graph = assistant.case_graph
        assert isinstance(case_graph, CaseGraph)
        assert isinstance(case_graph.evidence_executor, CaseEvidenceExecutor)
        assert isinstance(case_graph.rule_runner, BundleCaseRuleRunner)
        assert isinstance(case_graph.guardrail_runner, BundleCaseGuardrailRunner)
        assert case_graph.guardrail_runner.canonical_registry is canonical
        assert case_graph.guardrail_runner.guardrail_service.citation_service is guardrail_service

        repo = dependencies.get_conversation_repository()
        assert repo is dependencies.get_conversation_repository()
    finally:
        dependencies.get_assistant_service.cache_clear()
        dependencies.get_conversation_repository.cache_clear()
