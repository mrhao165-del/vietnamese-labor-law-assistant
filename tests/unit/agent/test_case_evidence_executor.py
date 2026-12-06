"""Offline unit tests for Week-5 CaseEvidenceExecutor batch execution and safety."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceBundle,
    CaseEvidenceExecutor,
    CaseExecutionTelemetry,
    ExecutedEvidenceItem,
)
from vietnamese_labor_law_assistant.agent.mcp_gateways import PlannedGatewayCall
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidenceItemKind,
    EvidencePlan,
    EvidencePlanItem,
    build_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.policies import (
    CaseAnalysisPolicy,
    EvidenceToolName,
)


def _fact(fact_id: str, fact_key: str, val: str, fact_type: str = "TEXT") -> CaseFact:
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=val,
        normalized_value=val,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:test",
        source_span=SourceSpan(start_offset=0, end_offset=len(val), text=val),
    )


class _BatchGateway:
    def __init__(self, responses: dict[str, dict[str, Any]], *, execution_log: list[str]) -> None:
        self.responses = responses
        self.execution_log = execution_log
        self.batch_calls = 0

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        del arguments
        self.execution_log.append(f"single:{tool_name}")
        return self.responses[tool_name]

    async def execute_batch(
        self,
        calls: list[PlannedGatewayCall],
        *,
        per_call_timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        del per_call_timeout_seconds
        self.batch_calls += 1
        for call in calls:
            self.execution_log.append(f"batch:{call.tool_name}")
        return [self.responses[call.tool_name] for call in calls]


class _SingleOnlyGateway:
    def __init__(self, *, slow: bool = False) -> None:
        self.slow = slow
        self.calls: list[str] = []

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        del arguments
        self.calls.append(tool_name)
        if self.slow:
            await asyncio.sleep(0.1)
        return {
            "ok": True,
            "data": {"chunk_id": "ll_test", "content": "Nội dung điều luật"},
            "error": None,
            "meta": {"tool": tool_name, "schema_version": "1.0", "request_id": "req-1"},
        }


@pytest.mark.asyncio
async def test_executor_runs_calculator_first_reuses_batch_session_and_bounds_context() -> None:
    intake = CaseIntakeResult(
        facts=[
            _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM"),
            _fact("CF-2", "CONTRACT_START_DATE", "2025-01-01", "DATE"),
            _fact("CF-3", "CONTRACT_END_DATE", "2026-07-01", "DATE"),
            _fact("CF-4", "TERMINATION_SPECIAL_CASE", "NONE", "ENUM"),
            _fact("CF-5", "CONTRACT_DURATION", "18 tháng", "DURATION"),
        ],
        candidate_issues=[
            CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
            CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
        ],
    )
    # Use bucket explicitly on CONTRACT_TYPE so notice_period builds cleanly
    intake = intake.model_copy(
        update={
            "facts": [
                _fact("CF-1", "CONTRACT_TYPE", "FIXED_TERM_12_TO_36_MONTHS"),
                *intake.facts[1:],
            ]
        }
    )
    refined = [
        RefinedIssue(
            issue_code=IssueCode.CONTRACT_TERM,
            status=RefinedIssueStatus.ACTIVE,
            rationale_code="OK",
        ),
        RefinedIssue(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            status=RefinedIssueStatus.ACTIVE,
            rationale_code="OK",
        ),
    ]
    policy = CaseAnalysisPolicy(max_context_chars=25)
    plan = build_evidence_plan(intake, refined, policy=policy)

    execution_log: list[str] = []
    source_article_payload = {
        "ok": True,
        "data": {
            "article_number": 35,
            "clauses": [
                {"chunk_id": "chunk-35-1", "content": "12345678901234567890"},
                {"chunk_id": "chunk-35-2", "content": "ABCDEFGHIJ"},
            ],
        },
        "error": None,
        "meta": {"tool": "get_article", "schema_version": "1.0", "request_id": "1"},
    }
    calc_gw = _BatchGateway(
        {
            "calculate_contract_duration": {"ok": True, "data": {"elapsed_days": 546}},
            "calculate_notice_period": {"ok": True, "data": {"notice_days": 30}},
        },
        execution_log=execution_log,
    )
    ret_gw = _BatchGateway(
        {
            "get_article": source_article_payload,
            "get_clause": {
                "ok": True,
                "data": {"chunk_id": "chunk-20-1", "content": "1234567890"},
                "error": None,
            },
        },
        execution_log=execution_log,
    )

    executor = CaseEvidenceExecutor(ret_gw, calc_gw, policy=policy)
    bundle = await executor.execute(plan, request_id="req-w5-1")

    assert bundle.all_required_succeeded is True
    assert calc_gw.batch_calls == 1
    assert ret_gw.batch_calls == 1
    assert execution_log[:2] == [
        "batch:calculate_contract_duration",
        "batch:calculate_notice_period",
    ]
    assert bundle.telemetry.calculator_session_count == 1
    assert bundle.telemetry.retrieval_session_count == 1
    assert bundle.telemetry.context_chars_used == 25
    assert bundle.telemetry.truncated_items == 2
    assert bundle.collected_chunk_ids == ("chunk-35-1", "chunk-35-2", "chunk-20-1")
    assert source_article_payload["data"]["clauses"][1]["content"] == "ABCDEFGHIJ"
    assert [trace.sequence for trace in bundle.tool_trace] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_executor_rejects_invalid_plan_without_calling_gateways() -> None:
    log: list[str] = []
    calc_gw = _BatchGateway({}, execution_log=log)
    ret_gw = _BatchGateway({}, execution_log=log)
    bad_plan = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.HYBRID_SEARCH,
                tool_name=EvidenceToolName.SEARCH_LABOR_LAW,
                arguments={"query": "hợp đồng", "top_k": 5},
                required=True,
                is_query_expansion=True,
                reason_code="BYPASS",
                priority=30,
            ),
        ),
        total_retrieval_calls=1,
        total_calculator_calls=0,
    )
    bundle = await CaseEvidenceExecutor(
        ret_gw, calc_gw, policy=CaseAnalysisPolicy(allow_query_expansion=False)
    ).execute(bad_plan, request_id="req-bad")

    assert log == []
    assert bundle.all_required_succeeded is False
    assert bundle.failed_required_item_ids == ("EVI-001",)
    assert bundle.telemetry.unauthorized_tool_request_count >= 1


@pytest.mark.asyncio
async def test_executor_falls_back_to_single_execute_and_handles_timeout() -> None:
    ret_gw = _SingleOnlyGateway(slow=True)
    calc_gw = _SingleOnlyGateway(slow=False)
    plan = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.CLAUSE_LOOKUP,
                tool_name=EvidenceToolName.GET_CLAUSE,
                arguments={"article_number": 20, "clause_number": 1},
                required=True,
                reason_code="REQUIRED",
                priority=90,
            ),
        ),
        total_retrieval_calls=1,
        total_calculator_calls=0,
    )
    bundle = await CaseEvidenceExecutor(
        ret_gw, calc_gw, policy=CaseAnalysisPolicy(tool_timeout_seconds=0.01)
    ).execute(plan, request_id="req-timeout")

    assert ret_gw.calls == ["get_clause"]
    assert bundle.telemetry.retrieval_session_count == 1
    assert bundle.all_required_succeeded is False
    assert bundle.failed_required_item_ids == ("EVI-001",)
    assert bundle.items[0].error_code == "MCP_CALL_TIMEOUT"


@pytest.mark.asyncio
async def test_executor_handles_non_bool_ok_non_dict_fallback_and_phase_timestamps() -> None:
    class _WeirdGateway:
        def __init__(self, payload: Any, *, delay_seconds: float = 0.0) -> None:
            self.payload = payload
            self.delay_seconds = delay_seconds

        async def execute(self, tool_name: str, arguments: dict[str, Any]) -> Any:
            del tool_name, arguments
            if self.delay_seconds > 0.0:
                await asyncio.sleep(self.delay_seconds)
            return self.payload

    plan = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.CALCULATOR,
                tool_name=EvidenceToolName.CALCULATE_CONTRACT_DURATION,
                arguments={
                    "contract_type": "FIXED_TERM",
                    "start_date": "2025-01-01",
                    "end_date": "2026-01-01",
                },
                required=True,
                reason_code="TEST",
                priority=95,
            ),
            EvidencePlanItem(
                item_id="EVI-002",
                issue_code=IssueCode.CONTRACT_TERM,
                kind=EvidenceItemKind.CLAUSE_LOOKUP,
                tool_name=EvidenceToolName.GET_CLAUSE,
                arguments={"article_number": 20, "clause_number": 1},
                required=True,
                reason_code="TEST",
                priority=90,
            ),
        ),
        total_calculator_calls=1,
        total_retrieval_calls=1,
    )
    bundle = await CaseEvidenceExecutor(
        _WeirdGateway("invalid-non-dict", delay_seconds=0.01),  # type: ignore[arg-type]
        _WeirdGateway({"ok": "yes", "data": {}}),  # type: ignore[arg-type]
    ).execute(plan, request_id="req-weird")

    assert bundle.all_required_succeeded is False
    assert bundle.failed_required_item_ids == ("EVI-001", "EVI-002")
    assert bundle.items[0].ok is False
    assert bundle.items[0].error_code == "MCP_CALL_FAILED"
    assert bundle.items[1].ok is False
    assert bundle.items[1].error_code == "MCP_INVALID_RESPONSE"
    assert bundle.tool_trace[0].completed_at <= bundle.tool_trace[1].started_at


def test_bundle_case_rule_runner_handles_missing_bundle_and_missing_meta() -> None:
    runner = BundleCaseRuleRunner()
    intake_indef = CaseIntakeResult(
        facts=[
            CaseFact(
                fact_id="CF-1",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                raw_value="INDEFINITE",
                normalized_value="INDEFINITE",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:runner",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="INDEFINITE"),
            ),
            CaseFact(
                fact_id="CF-2",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2025-01-01",
                normalized_value="2025-01-01",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:runner",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-01-01"),
            ),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    refined = [
        RefinedIssue(
            issue_code=IssueCode.CONTRACT_TERM,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1", "CF-2"),
            rationale_code="OK",
        )
    ]
    missing_res = runner.evaluate(
        intake_indef,
        refined,
        detect_missing_facts(intake_indef),
        None,
    )
    assert missing_res.applications[0].outcome_code == "REQUIRED_EVIDENCE_NOT_RETRIEVED"

    empty_plan = build_evidence_plan(intake_indef, [])
    bundle = CaseEvidenceBundle(
        request_id="req-meta-fill",
        plan=empty_plan,
        items=(
            ExecutedEvidenceItem(
                item_id="EVI-001",
                issue_code=IssueCode.CONTRACT_TERM,
                tool_name=EvidenceToolName.CALCULATE_CONTRACT_DURATION,
                kind=EvidenceItemKind.CALCULATOR,
                ok=True,
                latency_ms=1.0,
                response={
                    "ok": True,
                    "data": {"rule_id": "CONTRACT_ART20_1_A_INDEFINITE"},
                    "meta": {},
                },
            ),
            ExecutedEvidenceItem(
                item_id="EVI-002",
                issue_code=IssueCode.CONTRACT_TERM,
                tool_name=EvidenceToolName.CALCULATE_CONTRACT_DURATION,
                kind=EvidenceItemKind.CALCULATOR,
                ok=True,
                latency_ms=1.0,
                response={"ok": True, "data": {"rule_id": "CONTRACT_ART20_1_A_INDEFINITE"}},
            ),
        ),
        collected_chunk_ids=("ll_d0c5f537983c0aad635529f412e426f5",),
        telemetry=CaseExecutionTelemetry(),
    )
    filled_res = runner.evaluate(
        intake_indef,
        refined,
        detect_missing_facts(intake_indef),
        bundle,
    )
    assert filled_res.applications[0].rule_id == "DS_ART20_1_A_INDEFINITE"
    assert filled_res.applications[0].calculator_call_ids == ("EVI-001", "EVI-002")
