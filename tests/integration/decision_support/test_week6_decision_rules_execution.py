"""Offline real stdio MCP integration test wiring Week-5 executor into Week-6 rules."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus, CaseGraph
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    RetrievalMcpGateway,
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
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.policies import CaseAnalysisPolicy
from vietnamese_labor_law_assistant.decision_support.rules import ConclusionStrength
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

ROOT = Path(__file__).resolve().parents[3]


class _ScriptedNoticeIntake:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        def _f(
            fid: str,
            key: str,
            needle: str,
            val: NormalizedValue,
            ftype: str = "TEXT",
        ) -> CaseFact:
            start = case_input.source_text.index(needle)
            return CaseFact(
                fact_id=fid,
                fact_key=key,
                fact_type=ftype,
                raw_value=needle,
                normalized_value=val,
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref=case_input.source_ref,
                source_span=SourceSpan(
                    start_offset=start,
                    end_offset=start + len(needle),
                    text=needle,
                ),
            )

        return CaseIntakeResult(
            facts=[
                _f("CF-1", "CONTRACT_TYPE", "không xác định thời hạn", "INDEFINITE"),
                _f("CF-2", "TERMINATION_SPECIAL_CASE", "không thuộc ngoại lệ", "NONE", "ENUM"),
                _f("CF-3", "EMPLOYEE_ROLE", "lao động thông thường", "STANDARD"),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )


@pytest.mark.asyncio
async def test_case_graph_end_to_end_real_stdio_mcp_to_week6_legal_application() -> None:
    calc_client = LegalCalculatorMcpClient(timeout_seconds=15.0, cwd=ROOT)
    ret_client = LegalRetrievalMcpClient(
        timeout_seconds=15.0,
        server_command=sys.executable,
        server_args=["-m", "tests.integration.decision_support.canonical_mcp_test_server"],
        cwd=ROOT,
    )
    executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(ret_client),
        CalculatorMcpGateway(calc_client),
        policy=CaseAnalysisPolicy(),
    )
    rule_runner = BundleCaseRuleRunner(DecisionSupportRuleService())
    graph = CaseGraph(
        extractor=_ScriptedNoticeIntake(),
        policy=CaseAnalysisPolicy(),
        evidence_executor=executor,
        rule_runner=rule_runner,
    )
    result = await graph.run(
        "Tôi làm hợp đồng không xác định thời hạn, lao động thông thường, "
        "không thuộc ngoại lệ và muốn nghỉ việc."
    )

    assert result.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert result.reason_code == "RULES_APPLIED_PENDING_GUARDRAIL_V2"
    assert len(result.legal_applications) == 1
    app = result.legal_applications[0]
    assert app.rule_id == "DS_ART35_1_A_INDEFINITE_NOTICE_45D"
    assert app.outcome_code == "NOTICE_REQUIRED_45_CALENDAR_DAYS"
    assert app.conclusion_strength is ConclusionStrength.CONDITIONAL_SUPPORTED
    assert app.calculator_call_ids == ("EVI-001",)
    assert app.evidence_chunk_ids == (SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,)
    assert SOURCE_CHUNK_ARTICLE_35_CLAUSE_2 in (
        result.evidence_bundle.collected_chunk_ids if result.evidence_bundle else ()
    )
    assert result.rule_evaluation is not None
    assert result.rule_evaluation.llm_call_count == 0
    assert result.rule_evaluation.provenance_verified is True
    assert result.telemetry is not None
    assert result.telemetry.llm_call_count == 1
    assert "apply_case_rules" in result.telemetry.node_timings_ms


class _ScriptedContractTermIntake:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        def _f(fid: str, key: str, needle: str, val: NormalizedValue, ftype: str) -> CaseFact:
            start = case_input.source_text.index(needle)
            return CaseFact(
                fact_id=fid,
                fact_key=key,
                fact_type=ftype,
                raw_value=needle,
                normalized_value=val,
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref=case_input.source_ref,
                source_span=SourceSpan(
                    start_offset=start, end_offset=start + len(needle), text=needle
                ),
            )

        return CaseIntakeResult(
            facts=[
                _f("CF-1", "CONTRACT_TYPE", "hợp đồng xác định thời hạn", "FIXED_TERM", "TEXT"),
                _f("CF-2", "CONTRACT_START_DATE", "2025-01-01", "2025-01-01", "DATE"),
                _f("CF-3", "CONTRACT_END_DATE", "2026-07-01", "2026-07-01", "DATE"),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )


@pytest.mark.asyncio
async def test_case_graph_end_to_end_real_stdio_mcp_duration_contract_term() -> None:
    calc_client = LegalCalculatorMcpClient(timeout_seconds=15.0, cwd=ROOT)
    ret_client = LegalRetrievalMcpClient(
        timeout_seconds=15.0,
        server_command=sys.executable,
        server_args=["-m", "tests.integration.decision_support.canonical_mcp_test_server"],
        cwd=ROOT,
    )
    executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(ret_client),
        CalculatorMcpGateway(calc_client),
        policy=CaseAnalysisPolicy(),
    )
    graph = CaseGraph(
        extractor=_ScriptedContractTermIntake(),
        policy=CaseAnalysisPolicy(),
        evidence_executor=executor,
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
    )
    result = await graph.run(
        "Kiểm tra thời hạn hợp đồng xác định thời hạn từ 2025-01-01 đến 2026-07-01."
    )

    assert result.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert result.reason_code == "RULES_APPLIED_PENDING_GUARDRAIL_V2"
    assert len(result.legal_applications) == 1
    app = result.legal_applications[0]
    assert app.rule_id == "DS_ART20_1_B_FIXED_WITHIN_LIMIT"
    assert app.outcome_code == "CONTRACT_TERM_FIXED_WITHIN_36_MONTHS"
    assert app.calculator_call_ids == ("EVI-001",)
    assert app.evidence_chunk_ids == (SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,)
    assert result.rule_evaluation is not None
    assert result.rule_evaluation.llm_call_count == 0
