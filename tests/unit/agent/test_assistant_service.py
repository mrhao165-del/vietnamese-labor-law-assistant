from __future__ import annotations

from typing import Any

import pytest

from vietnamese_labor_law_assistant.agent.assistant_service import (
    AssistantResult,
    AssistantService,
)
from vietnamese_labor_law_assistant.agent.case_graph import (
    CaseAnalysisResult,
    CaseAnalysisStatus,
)
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, WorkflowStatus
from vietnamese_labor_law_assistant.agent.errors import RequestModeRoutingError
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult


class ModeRouter:
    def __init__(self, outcome: RequestMode | Exception) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def route(self, question: str) -> RequestMode:
        self.calls.append(question)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class DirectService:
    def __init__(self, result: AgentResult) -> None:
        self.result = result
        self.calls: list[tuple[str, bool]] = []

    async def run(self, question: str, *, include_trace: bool = False) -> AgentResult:
        self.calls.append((question, include_trace))
        return self.result


class CaseRunner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run(self, question: str) -> CaseAnalysisResult:
        self.calls.append(question)
        return CaseAnalysisResult(
            request_id="case-request",
            status=CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY,
            message="Case analysis is not ready.",
        )


def direct_result(**updates: Any) -> AgentResult:
    result = AgentResult(
        request_id="direct-request",
        question="question",
        intent=AgentIntent.RETRIEVAL_ONLY,
        status=WorkflowStatus.WORKFLOW_VALID,
        answer="verified answer",
        disclaimer="disclaimer",
        citations=[],
        tool_trace=[],
        workflow_verification={"status": "PASS"},
        verification={"status": "SUPPORTED", "claims": [], "warnings": []},
        latency_ms=1,
    )
    return result.model_copy(update=updates)


def refusal_verification() -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.INSUFFICIENT_CONTEXT,
        warnings=[ReasonCode.OUT_OF_SCOPE_REFUSAL.value],
    )


@pytest.mark.asyncio
async def test_direct_qa_delegates_and_preserves_exact_agent_result() -> None:
    expected = direct_result()
    direct, case = DirectService(expected), CaseRunner()
    service = AssistantService(
        ModeRouter(RequestMode.DIRECT_QA), direct, case, refusal_verification
    )

    result = await service.run("Điều 35 quy định gì?", include_trace=True)

    assert isinstance(result, AssistantResult)
    assert result.request_mode is RequestMode.DIRECT_QA
    assert result.agent_result is expected
    assert direct.calls == [("Điều 35 quy định gì?", True)]
    assert case.calls == []


@pytest.mark.asyncio
async def test_case_analysis_uses_only_case_graph_and_has_no_legal_answer() -> None:
    direct, case = DirectService(direct_result()), CaseRunner()
    service = AssistantService(
        ModeRouter(RequestMode.CASE_ANALYSIS), direct, case, refusal_verification
    )

    result = await service.run("Phân tích tranh chấp của tôi.", include_trace=True)

    assert result.request_mode is RequestMode.CASE_ANALYSIS
    assert result.agent_result.status is WorkflowStatus.INSUFFICIENT_CONTEXT
    assert result.agent_result.answer == "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert result.agent_result.router_decision == "CASE_ANALYSIS_NOT_READY"
    assert result.agent_result.citations == [] and result.agent_result.tool_trace == []
    assert direct.calls == []
    assert case.calls == ["Phân tích tranh chấp của tôi."]


@pytest.mark.asyncio
async def test_outer_out_of_scope_reuses_refusal_semantics_without_direct_execution() -> None:
    direct, case = DirectService(direct_result()), CaseRunner()
    service = AssistantService(
        ModeRouter(RequestMode.OUT_OF_SCOPE), direct, case, refusal_verification
    )

    result = await service.run("Tư vấn ly hôn.")

    assert result.request_mode is RequestMode.OUT_OF_SCOPE
    assert result.agent_result.intent is AgentIntent.OUT_OF_SCOPE
    assert result.agent_result.status is WorkflowStatus.OUT_OF_SCOPE
    assert result.agent_result.answer == (
        "Yêu cầu này nằm ngoài phạm vi hỗ trợ (ngoài snapshot pháp luật)."
    )
    assert result.agent_result.verification == {
        "status": "INSUFFICIENT_CONTEXT",
        "claims": [],
        "warnings": ["OUT_OF_SCOPE_REFUSAL"],
    }
    assert direct.calls == [] and case.calls == []


@pytest.mark.asyncio
async def test_typed_mode_router_failure_is_fail_closed_and_calls_no_branch() -> None:
    direct, case = DirectService(direct_result()), CaseRunner()
    router = ModeRouter(RequestModeRoutingError("REQUEST_MODE_SCHEMA_INVALID"))
    service = AssistantService(router, direct, case, refusal_verification)

    result = await service.run("ambiguous request")

    assert result.request_mode is None
    assert result.agent_result.status is WorkflowStatus.ROUTING_ERROR
    assert result.agent_result.workflow_verification == {
        "status": "FAIL",
        "reason": "REQUEST_MODE_ROUTING_ERROR",
    }
    assert direct.calls == [] and case.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reason_code", "expected_workflow_status", "expected_verif_status"),
    [
        (
            CaseAnalysisStatus.CLARIFICATION_REQUIRED,
            "MISSING_CRITICAL_FACTS",
            WorkflowStatus.CLARIFICATION_REQUIRED,
            "CLARIFICATION_REQUIRED",
        ),
        (
            CaseAnalysisStatus.NO_SUPPORTED_ISSUES,
            "NO_SUPPORTED_ISSUES",
            WorkflowStatus.INSUFFICIENT_CONTEXT,
            "INSUFFICIENT_CONTEXT",
        ),
        (
            CaseAnalysisStatus.CASE_INTAKE_FAILED,
            "CASE_INTAKE_TIMEOUT",
            WorkflowStatus.INSUFFICIENT_CONTEXT,
            "INSUFFICIENT_CONTEXT",
        ),
        (
            CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
            "EVIDENCE_RETRIEVAL_PENDING_V1_2",
            WorkflowStatus.WORKFLOW_VALID,
            "INSUFFICIENT_CONTEXT",
        ),
    ],
)
async def test_case_analysis_maps_all_week4_statuses_without_leaking_tools_or_ruling(
    status: CaseAnalysisStatus,
    reason_code: str,
    expected_workflow_status: WorkflowStatus,
    expected_verif_status: str,
) -> None:
    class _FixedCaseRunner:
        def __init__(self) -> None:
            self.received_prior: frozenset[str] = frozenset()

        async def run(
            self,
            question: str,
            *,
            previously_asked_fact_keys: frozenset[str] = frozenset(),
        ) -> CaseAnalysisResult:
            del question
            self.received_prior = previously_asked_fact_keys
            return CaseAnalysisResult(
                request_id="req-w4",
                status=status,
                reason_code=reason_code,
                message="Thông điệp an toàn.",
            )

    direct = DirectService(direct_result())
    runner = _FixedCaseRunner()
    service = AssistantService(
        ModeRouter(RequestMode.CASE_ANALYSIS), direct, runner, refusal_verification
    )

    res = await service.run(
        "Trình bày tình huống.",
        previously_asked_fact_keys=frozenset({"CONTRACT_TYPE"}),
    )

    assert runner.received_prior == frozenset({"CONTRACT_TYPE"})
    assert res.request_mode is RequestMode.CASE_ANALYSIS
    assert res.case_analysis is not None
    assert res.agent_result.status is expected_workflow_status
    assert res.agent_result.citations == []
    assert res.agent_result.tool_trace == []
    assert res.agent_result.planned_tools == []
    assert res.agent_result.verification is not None
    assert res.agent_result.verification["status"] == expected_verif_status
    assert direct.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_reason",
    [
        "EVIDENCE_EXECUTION_ERROR",
        "RULE_APPLICATION_ERROR",
        "GUARDRAIL_V2_ERROR",
    ],
)
async def test_assistant_service_maps_week5_to_7_errors_fail_closed(error_reason: str) -> None:
    class _ErrorRunner:
        async def run(
            self,
            question: str,
            *,
            previously_asked_fact_keys: frozenset[str] = frozenset(),
        ) -> CaseAnalysisResult:
            del question, previously_asked_fact_keys
            return CaseAnalysisResult(
                request_id="req-err",
                status=CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
                reason_code=error_reason,
                message="Lỗi nội bộ.",
            )

    direct = DirectService(direct_result())
    service = AssistantService(
        ModeRouter(RequestMode.CASE_ANALYSIS), direct, _ErrorRunner(), refusal_verification
    )
    res = await service.run("Tình huống thử nghiệm.")
    assert res.agent_result.status is WorkflowStatus.INSUFFICIENT_CONTEXT
    assert res.agent_result.router_decision == error_reason
    assert res.agent_result.answer == "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert res.agent_result.citations == []
    assert res.agent_result.verification is not None
    assert res.agent_result.verification["status"] == "INSUFFICIENT_CONTEXT"
    assert error_reason in res.agent_result.verification["warnings"]


@pytest.mark.asyncio
async def test_assistant_service_maps_guardrail_v2_verified_and_fail_closed_states() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.agent.enums import ToolName
    from vietnamese_labor_law_assistant.agent.models import ToolTrace
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
        EvidenceItemKind,
        EvidencePlan,
        EvidencePlanItem,
    )
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    )
    from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
    from vietnamese_labor_law_assistant.decision_support.policies import EvidenceToolName
    from vietnamese_labor_law_assistant.decision_support.rules import SHA256_ARTICLE_35_CLAUSE_1
    from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
        ClaimKind,
        GuardrailV2ReasonCode,
        TypedClaim,
    )
    from vietnamese_labor_law_assistant.guardrails.decision_support import GuardrailV2Result
    from vietnamese_labor_law_assistant.guardrails.provenance import CanonicalLawRef
    from vietnamese_labor_law_assistant.guardrails.verifier_registry import TypedClaimVerification

    chunk_id = SOURCE_CHUNK_ARTICLE_35_CLAUSE_1
    law_ref = CanonicalLawRef(
        chunk_id=chunk_id,
        article_number=35,
        clause_number=1,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    plan = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                kind=EvidenceItemKind.CALCULATOR,
                tool_name=EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                arguments={"contract_type": "INDEFINITE"},
                required=True,
                reason_code="CALC_NOTICE",
                priority=1,
            ),
        )
    )
    trace_item = ToolTrace(
        request_id="req-gv2",
        call_id="EVI-001",
        sequence=1,
        server="legal-calculator",
        tool_name=ToolName.CALCULATE_NOTICE_PERIOD,
        sanitized_arguments={"contract_type": "INDEFINITE"},
        started_at="2026-12-06T00:00:00Z",
        completed_at="2026-12-06T00:00:01Z",
        latency_ms=1.0,
        status="ok",
        retry_count=0,
    )
    bundle = CaseEvidenceBundle(
        request_id="req-gv2",
        plan=plan,
        tool_trace=(trace_item,),
        telemetry=CaseExecutionTelemetry(tool_count=1, calculator_call_count=1),
    )

    class _Gv2Runner:
        def __init__(self, gv2: GuardrailV2Result, reason_code: str) -> None:
            self.gv2 = gv2
            self.reason_code = reason_code

        async def run(
            self,
            question: str,
            *,
            previously_asked_fact_keys: frozenset[str] = frozenset(),
        ) -> CaseAnalysisResult:
            del question, previously_asked_fact_keys
            return CaseAnalysisResult(
                request_id="req-gv2",
                status=CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
                reason_code=self.reason_code,
                message=self.gv2.safe_narrative_vi,
                evidence_bundle=bundle,
                guardrail_v2_result=self.gv2,
            )

    verified_gv2 = GuardrailV2Result(
        status=VerificationStatus.SUPPORTED,
        claims=(
            TypedClaimVerification(
                claim_id="CLM-LAW-001",
                kind=ClaimKind.LEGAL,
                status=VerificationStatus.SUPPORTED,
                valid_ref_count=1,
                total_ref_count=1,
                score=0.95,
            ),
            TypedClaimVerification(
                claim_id="CLM-OPT-001",
                kind=ClaimKind.OPTION,
                status=VerificationStatus.SUPPORTED,
                valid_ref_count=1,
                total_ref_count=1,
            ),
        ),
        released_claims=(
            TypedClaim(
                claim_id="CLM-LAW-001",
                kind=ClaimKind.LEGAL,
                text="Theo khoản 1 Điều 35.",
                provenance_refs=(law_ref,),
            ),
            TypedClaim(
                claim_id="CLM-OPT-001",
                kind=ClaimKind.OPTION,
                option_id="OPT-001",
                text="Phương án có điều kiện.",
                provenance_refs=(law_ref,),
                has_condition=True,
                has_risks=True,
                has_assumptions=True,
            ),
        ),
        safe_narrative_vi="Nội dung đã kiểm chứng.",
        provenance_integrity_rate=1.0,
        released_provenance_integrity_rate=1.0,
        failed_closed=False,
    )
    direct = DirectService(direct_result())
    ok_res = await AssistantService(
        ModeRouter(RequestMode.CASE_ANALYSIS),
        direct,
        _Gv2Runner(verified_gv2, "GUARDRAIL_V2_VERIFIED"),
        refusal_verification,
    ).run("Kiểm tra case verified.")
    assert ok_res.agent_result.status is WorkflowStatus.WORKFLOW_VALID
    assert ok_res.agent_result.answer == "Nội dung đã kiểm chứng."
    assert ok_res.agent_result.citations == [{"chunk_id": chunk_id}]
    assert ok_res.agent_result.planned_tools == [ToolName.CALCULATE_NOTICE_PERIOD]
    assert len(ok_res.agent_result.tool_trace) == 1
    assert ok_res.agent_result.verification is not None
    assert ok_res.agent_result.verification["provenance_integrity_rate"] == 1.0
    assert ok_res.agent_result.verification["failed_closed"] is False
    assert [c["claim_id"] for c in ok_res.agent_result.verification["claims"]] == [
        "CLM-LAW-001",
        "CLM-OPT-001",
    ]

    # Fail closed both when failed_closed=True and when status is UNSUPPORTED directly.
    for blocked_gv2 in (
        GuardrailV2Result(
            status=VerificationStatus.UNSUPPORTED,
            claims=(
                TypedClaimVerification(
                    claim_id="CLM-BAD",
                    kind=ClaimKind.APPLICATION,
                    status=VerificationStatus.UNSUPPORTED,
                    reason_codes=(GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED,),
                ),
            ),
            released_claims=(
                TypedClaim(
                    claim_id="CLM-STALE",
                    kind=ClaimKind.LEGAL,
                    text="Không được phép trả.",
                    provenance_refs=(law_ref,),
                ),
            ),
            safe_narrative_vi="INSUFFICIENT_VERIFIED_EVIDENCE",
            failed_closed=True,
        ),
        GuardrailV2Result(
            status=VerificationStatus.UNSUPPORTED,
            released_claims=(
                TypedClaim(
                    claim_id="CLM-STALE",
                    kind=ClaimKind.LEGAL,
                    text="Không được phép trả.",
                    provenance_refs=(law_ref,),
                ),
            ),
            safe_narrative_vi="Thông điệp không an toàn nếu lọt.",
            failed_closed=False,
        ),
    ):
        bad_res = await AssistantService(
            ModeRouter(RequestMode.CASE_ANALYSIS),
            direct,
            _Gv2Runner(blocked_gv2, "GUARDRAIL_V2_BLOCKED"),
            refusal_verification,
        ).run("Kiểm tra case blocked.")
        assert bad_res.agent_result.status is WorkflowStatus.INSUFFICIENT_CONTEXT
        assert bad_res.agent_result.answer == "INSUFFICIENT_VERIFIED_EVIDENCE"
        assert bad_res.agent_result.citations == []
