"""Offline real stdio MCP protocol integration tests for Week-5 batch session reuse."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from vietnamese_labor_law_assistant.agent.case_evidence_executor import CaseEvidenceExecutor
from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus, CaseGraph
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    PlannedGatewayCall,
    RetrievalMcpGateway,
)
from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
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
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

ROOT = Path(__file__).resolve().parents[3]


class _CountingCalculatorClient(LegalCalculatorMcpClient):
    def __init__(self) -> None:
        super().__init__(timeout_seconds=15.0, cwd=ROOT)
        self.session_count = 0

    @asynccontextmanager
    async def session(self):
        self.session_count += 1
        async with super().session() as active:
            yield active


class _CountingStubRetrievalClient(LegalRetrievalMcpClient):
    def __init__(self) -> None:
        super().__init__(
            timeout_seconds=15.0,
            server_command=sys.executable,
            server_args=["-m", "tests.integration.week7_mcp_test_server"],
            cwd=ROOT,
        )
        self.session_count = 0

    @asynccontextmanager
    async def session(self):
        self.session_count += 1
        async with super().session() as active:
            yield active


class _ScriptedIntake:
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
async def test_real_stdio_mcp_batch_reuses_one_session_per_server() -> None:
    calc_client = _CountingCalculatorClient()
    ret_client = _CountingStubRetrievalClient()

    calc_gateway = CalculatorMcpGateway(calc_client)
    ret_gateway = RetrievalMcpGateway(ret_client)

    calc_results = await calc_gateway.execute_batch(
        [
            PlannedGatewayCall(
                tool_name="calculate_contract_duration",
                arguments={
                    "contract_type": "FIXED_TERM",
                    "start_date": "2025-01-01",
                    "end_date": "2026-07-01",
                },
            ),
            PlannedGatewayCall(
                tool_name="calculate_notice_period",
                arguments={
                    "contract_type": "INDEFINITE",
                    "special_case": "NONE",
                    "employee_role": "STANDARD",
                },
            ),
        ]
    )
    assert calc_client.session_count == 1
    assert [r["ok"] for r in calc_results] == [True, True]

    ret_results = await ret_gateway.execute_batch(
        [
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 35, "clause_number": 1}
            ),
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 35, "clause_number": 2}
            ),
            PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35}),
        ]
    )
    assert ret_client.session_count == 1
    assert [r["ok"] for r in ret_results] == [True, True, True]


@pytest.mark.asyncio
async def test_case_graph_runs_evidence_executor_over_real_stdio_mcp_offline() -> None:
    calc_client = _CountingCalculatorClient()
    ret_client = _CountingStubRetrievalClient()
    executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(ret_client),
        CalculatorMcpGateway(calc_client),
        policy=CaseAnalysisPolicy(),
    )
    graph = CaseGraph(
        extractor=_ScriptedIntake(),
        policy=CaseAnalysisPolicy(),
        evidence_executor=executor,
    )
    result = await graph.run(
        "Tôi làm hợp đồng không xác định thời hạn, lao động thông thường, "
        "không thuộc ngoại lệ và muốn nghỉ việc."
    )

    assert result.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert result.reason_code == "EVIDENCE_COLLECTED_PENDING_RULES_V1_2"
    assert contains_premature_conclusion(result.message) is False
    assert result.evidence_bundle is not None
    assert result.evidence_bundle.all_required_succeeded is True
    assert result.telemetry is not None
    assert result.telemetry.calculator_session_count == 1
    assert result.telemetry.retrieval_session_count == 1
    assert calc_client.session_count == 1
    assert ret_client.session_count == 1
    assert result.telemetry.llm_call_count == 1
    assert "execute_evidence_plan" in result.telemetry.node_timings_ms
    calc_data: dict[str, Any] = result.evidence_bundle.calculator_responses[0]["data"]
    assert calc_data["notice_days"] == 45
