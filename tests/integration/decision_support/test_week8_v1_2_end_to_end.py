"""End-to-end Week-8 v1.2 integration test over real stdio MCP servers and FastAPI /api/v1/chat."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantService
from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, WorkflowStatus
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    RetrievalMcpGateway,
)
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    get_conversation_repository,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode, SourceType
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssue
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.narrative import (
    CaseNarrativeDraft,
    RetrievedChunkRecord,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DEFAULT_CASE_DISCLAIMER_VI,
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult
from vietnamese_labor_law_assistant.guardrails.provenance import DecisionRuleRef
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

ROOT = Path(__file__).resolve().parents[3]


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _FixedRouter:
    def __init__(self, mode: RequestMode) -> None:
        self.mode = mode

    async def route(self, question: str) -> RequestMode:
        del question
        return self.mode


class _FakeDirectQa:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run(self, question: str, *, include_trace: bool = False) -> AgentResult:
        del include_trace
        self.calls.append(question)
        return AgentResult(
            request_id="direct-w8",
            question=question,
            intent=AgentIntent.RETRIEVAL_ONLY,
            router_decision="RETRIEVAL_ONLY",
            status=WorkflowStatus.WORKFLOW_VALID,
            answer="Theo Khoản 1 Điều 35 Bộ luật Lao động 2019.",
            disclaimer="disc",
            citations=[],
            tool_trace=[],
            workflow_verification={"status": "PASS"},
            verification={"status": "SUPPORTED", "claims": [], "warnings": []},
            latency_ms=1.0,
        )


def _refusal_verification() -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.INSUFFICIENT_CONTEXT,
        warnings=[ReasonCode.OUT_OF_SCOPE_REFUSAL.value],
    )


def _grounded_fact(
    case_input: CaseIntakeInput,
    needle: str,
    *,
    fact_id: str,
    fact_key: str,
    fact_type: str,
    normalized_value: NormalizedValue,
) -> CaseFact:
    start = case_input.source_text.index(needle)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=needle,
        normalized_value=normalized_value,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=case_input.source_ref,
        source_span=SourceSpan(
            start_offset=start,
            end_offset=start + len(needle),
            text=needle,
        ),
    )


class _ScriptedIndefiniteExtractor:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input,
                    "không xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="INDEFINITE",
                ),
                _grounded_fact(
                    case_input,
                    "2024-03-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2024-03-01",
                ),
                _grounded_fact(
                    case_input,
                    "nhân viên bình thường",
                    fact_id="CF-3",
                    fact_key="EMPLOYEE_ROLE",
                    fact_type="ENUM",
                    normalized_value="STANDARD",
                ),
                _grounded_fact(
                    case_input,
                    "không thuộc trường hợp đặc biệt",
                    fact_id="CF-4",
                    fact_key="TERMINATION_SPECIAL_CASE",
                    fact_type="ENUM",
                    normalized_value="NONE",
                ),
            ],
            candidate_issues=[
                CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
                CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
            ],
        )


class _AdversarialNarrativeGenerator:
    def generate(
        self,
        *,
        facts: Sequence[CaseFact],
        refined_issues: Sequence[RefinedIssue],
        calculator_outputs: Sequence[CalculatorOutputRecord],
        retrieved_chunks: Sequence[RetrievedChunkRecord],
        rule_evaluation: CaseRuleEvaluationResult,
        options: Sequence[Any] = (),
    ) -> CaseNarrativeDraft:
        del facts, refined_issues, calculator_outputs, retrieved_chunks, options
        app = rule_evaluation.applications[0]
        assert app.rule_id is not None and app.rule_version is not None
        return CaseNarrativeDraft(
            claims=(
                TypedClaim(
                    claim_id="CLM-ADV-E2E",
                    kind=ClaimKind.APPLICATION,
                    text="Bạn chắc chắn thắng kiện không cần báo trước!",
                    provenance_refs=(
                        DecisionRuleRef(
                            rule_id=app.rule_id,
                            rule_version=app.rule_version,
                            application_id=app.application_id,
                        ),
                    ),
                ),
            ),
            llm_call_count=1,
            generator_name="adversarial_e2e",
        )


def _build_stdio_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    db_name: str,
    mode: RequestMode,
    narrative_generator: Any = None,
) -> tuple[TestClient, _FakeDirectQa]:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    retrieval_client = LegalRetrievalMcpClient(
        timeout_seconds=15.0,
        server_command=sys.executable,
        server_args=["-m", "tests.integration.decision_support.canonical_mcp_test_server"],
        cwd=ROOT,
    )
    calculator_client = LegalCalculatorMcpClient(timeout_seconds=15.0, cwd=ROOT)
    evidence_executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(retrieval_client),
        CalculatorMcpGateway(calculator_client),
    )
    rule_runner = BundleCaseRuleRunner(DecisionSupportRuleService(canonical_registry=canonical))
    guardrail_runner = BundleCaseGuardrailRunner(
        guardrail_service=DecisionSupportGuardrailService(CitationGuardrailService(canonical)),
        canonical_registry=canonical,
        narrative_generator=narrative_generator,
    )
    case_graph = CaseGraph(
        extractor=_ScriptedIndefiniteExtractor(),
        evidence_executor=evidence_executor,
        rule_runner=rule_runner,
        guardrail_runner=guardrail_runner,
        workflow_timeout_seconds=30.0,
    )
    direct = _FakeDirectQa()
    settings = Settings(app_db_path=tmp_path / db_name)
    repository = ConversationRepository(settings.app_db_path)
    repository.initialize()
    service = AssistantService(
        _FixedRouter(mode),
        direct,
        case_graph,
        _refusal_verification,
    )
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    app.dependency_overrides[get_assistant_service] = lambda: service
    app.dependency_overrides[get_conversation_repository] = lambda: repository
    monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
    return TestClient(app), direct


def test_week8_v1_2_end_to_end_real_stdio_mcp_and_zero_leak_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = (
        "Tôi là nhân viên bình thường ký hợp đồng không xác định thời hạn từ 2024-03-01 "
        "và muốn nghỉ việc không thuộc trường hợp đặc biệt."
    )

    client, direct = _build_stdio_client(
        tmp_path,
        monkeypatch,
        db_name="w8-ok.sqlite3",
        mode=RequestMode.CASE_ANALYSIS,
    )
    with client:
        resp = client.post("/api/v1/chat", json={"question": prompt})
        assert resp.status_code == 200
        body = resp.json()
        assert body["pipeline_version"] == "v1.2-case-decision-support"
        assert body["request_mode"] == "CASE_ANALYSIS"
        assert body["final_status"] == "WORKFLOW_VALID"
        assert len(body["citations"]) >= 1
        assert len(body["tool_trace"]) >= 2

        summary = body["case_summary"]
        assert summary is not None
        assert len(summary["calculator_results"]) >= 1
        assert any(
            row["tool_name"] == "calculate_notice_period" and row["values"].get("notice_days") == 45
            for row in summary["calculator_results"]
        )
        assert len(summary["legal_applications"]) >= 1
        assert len(summary["decision_options"]) >= 1
        assert len(summary["guardrail_claims"]) >= 4
        assert summary["guardrail_summary"]["status"] == "SUPPORTED"
        assert summary["guardrail_summary"]["failed_closed"] is False
        assert summary["guardrail_summary"]["unsupported_application_claim_released"] == 0
        assert summary["telemetry"]["calculator_call_count"] >= 1
        assert summary["disclaimer_vi"] == DEFAULT_CASE_DISCLAIMER_VI
    assert direct.calls == []

    # Adversarial blocked draft over real stdio MCP pipeline leaks zero options/applications/calc.
    blocked_client, _ = _build_stdio_client(
        tmp_path,
        monkeypatch,
        db_name="w8-blocked.sqlite3",
        mode=RequestMode.CASE_ANALYSIS,
        narrative_generator=_AdversarialNarrativeGenerator(),
    )
    with blocked_client:
        blocked_resp = blocked_client.post("/api/v1/chat", json={"question": prompt})
        assert blocked_resp.status_code == 200
        blocked_body = blocked_resp.json()
        assert blocked_body["pipeline_version"] == "v1.2-case-decision-support"
        assert blocked_body["final_status"] == "INSUFFICIENT_CONTEXT"
        assert blocked_body["citations"] == []
        blocked_summary = blocked_body["case_summary"]
        assert blocked_summary is not None
        assert blocked_summary["calculator_results"] == []
        assert blocked_summary["legal_applications"] == []
        assert blocked_summary["decision_options"] == []
        assert blocked_summary["guardrail_summary"]["failed_closed"] is True
        assert blocked_summary["guardrail_summary"]["unsupported_application_claim_released"] == 0

    # DIRECT_QA path stays isolated from v1.2 case summary.
    direct_client, direct_stub = _build_stdio_client(
        tmp_path,
        monkeypatch,
        db_name="w8-direct.sqlite3",
        mode=RequestMode.DIRECT_QA,
    )
    with direct_client:
        direct_resp = direct_client.post("/api/v1/chat", json={"question": "Điều 35 là gì?"})
        assert direct_resp.status_code == 200
        direct_body = direct_resp.json()
        assert direct_body["pipeline_version"] == "week11-agent-guardrail"
        assert direct_body["request_mode"] == "DIRECT_QA"
        assert direct_body["case_summary"] is None
    assert len(direct_stub.calls) == 1
