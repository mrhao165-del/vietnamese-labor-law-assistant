"""Integration tests for Week-4 CaseGraph, AssistantService, and Chat API persistence."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantService
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, WorkflowStatus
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
from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode, SourceType
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.intake import CaseIntakeError
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult


class _FixedModeRouter:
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
            request_id="direct-qa-1",
            question=question,
            intent=AgentIntent.RETRIEVAL_ONLY,
            router_decision="RETRIEVAL_ONLY",
            status=WorkflowStatus.WORKFLOW_VALID,
            answer="Theo Điều 35 Bộ luật Lao động 2019...",
            disclaimer="disclaimer",
            citations=[],
            tool_trace=[],
            workflow_verification={"status": "PASS"},
            verification={"status": "SUPPORTED", "claims": [], "warnings": []},
            latency_ms=1,
        )


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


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


@pytest.fixture
def chat_client_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    counter = 0

    def build(
        mode: RequestMode, extractor: Any
    ) -> tuple[TestClient, ConversationRepository, _FakeDirectQa]:
        nonlocal counter
        counter += 1
        settings = Settings(app_db_path=tmp_path / f"w4-{counter}.sqlite3")
        repository = ConversationRepository(settings.app_db_path)
        repository.initialize()
        direct = _FakeDirectQa()
        service = AssistantService(
            _FixedModeRouter(mode),
            direct,
            CaseGraph(extractor=extractor, workflow_timeout_seconds=0.2),
            _refusal_verification,
        )
        app = create_app(settings, semantic_scorer=_ReadyScorer())
        app.dependency_overrides[get_assistant_service] = lambda: service
        app.dependency_overrides[get_conversation_repository] = lambda: repository
        monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
        return TestClient(app), repository, direct

    return build


def test_case_analysis_two_turn_clarification_dedup_and_sqlite_reload(
    chat_client_builder: Any,
) -> None:
    class _Extractor:
        def __init__(self) -> None:
            self.turn = 0

        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            self.turn += 1
            facts = [
                _grounded_fact(
                    case_input,
                    "nợ lương",
                    fact_id="CF-wage",
                    fact_key="TERMINATION_SPECIAL_CASE",
                    fact_type="ENUM",
                    normalized_value="UNPAID_OR_LATE_WAGES",
                )
            ]
            issues = [CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)]
            if self.turn >= 3:
                issues.append(CandidateIssue(issue_code=IssueCode.CONTRACT_TERM))
            return CaseIntakeResult(facts=facts, candidate_issues=issues)

    client, _, direct = chat_client_builder(RequestMode.CASE_ANALYSIS, _Extractor())
    with client:
        turn1 = client.post(
            "/api/v1/chat",
            json={"question": "Công ty nợ lương nên tôi muốn nghỉ việc."},
        )
        assert turn1.status_code == 200
        body1 = turn1.json()
        assert body1["route"] == "CASE_ANALYSIS"
        assert body1["request_mode"] == "CASE_ANALYSIS"
        assert body1["final_status"] == "CLARIFICATION_REQUIRED"
        assert body1["pipeline_version"] == "v1.1-case-intake-clarification"
        assert body1["citations"] == [] and body1["tool_trace"] == []
        assert contains_premature_conclusion(body1["answer"]) is False
        assert set(body1["case_summary"]["fields_needed"]) == {
            "FORCE_MAJEURE_WAGE_DELAY",
            "EMPLOYEE_ROLE",
        }
        assert len(body1["case_summary"]["clarification_questions"]) == 2
        assert body1["case_summary"]["known_facts"][0]["verification_status"] == "UNVERIFIED"

        # Turn 2 with no newly missing fields asks zero duplicate questions (neutral reminder).
        turn2 = client.post(
            "/api/v1/chat",
            json={
                "conversation_id": body1["conversation_id"],
                "question": "Tôi vẫn chưa rõ về việc nợ lương.",
            },
        )
        assert turn2.status_code == 200
        body2 = turn2.json()
        assert body2["case_summary"]["clarification_questions"] == []
        assert "FORCE_MAJEURE_WAGE_DELAY" in body2["case_summary"]["fields_needed"]

        # Turn 3 adds CONTRACT_TERM -> asks only new missing keys, not Turn-1 keys.
        turn3 = client.post(
            "/api/v1/chat",
            json={
                "conversation_id": body1["conversation_id"],
                "question": "Hợp đồng của tôi do công ty giữ khi đang nợ lương.",
            },
        )
        assert turn3.status_code == 200
        body3 = turn3.json()
        assert body3["case_summary"]["clarification_questions"]
        assert "FORCE_MAJEURE_WAGE_DELAY" not in body3["case_summary"]["fields_needed"]
        assert "EMPLOYEE_ROLE" not in body3["case_summary"]["fields_needed"]
        assert "CONTRACT_TYPE" in body3["case_summary"]["fields_needed"]

        history = client.get(f"/api/v1/conversations/{body1['conversation_id']}/messages")
        assert history.status_code == 200
        rows = history.json()
        assert len(rows) == 6
        assert rows[1]["metadata"]["request_mode"] == "CASE_ANALYSIS"
        assert rows[1]["metadata"]["case_summary"]["status"] == "CLARIFICATION_REQUIRED"

    assert direct.calls == []


def test_case_analysis_active_reaches_evidence_skeleton_with_zero_tools(
    chat_client_builder: Any,
) -> None:
    class _ActiveExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            return CaseIntakeResult(
                facts=[
                    _grounded_fact(
                        case_input,
                        "không xác định thời hạn",
                        fact_id="CF-type",
                        fact_key="CONTRACT_TYPE",
                        fact_type="TEXT",
                        normalized_value="INDEFINITE",
                    ),
                    _grounded_fact(
                        case_input,
                        "2024-03-01",
                        fact_id="CF-start",
                        fact_key="CONTRACT_START_DATE",
                        fact_type="DATE",
                        normalized_value="2024-03-01",
                    ),
                ],
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
            )

    client, _, direct = chat_client_builder(RequestMode.CASE_ANALYSIS, _ActiveExtractor())
    with client:
        resp = client.post(
            "/api/v1/chat",
            json={"question": "Tôi làm hợp đồng không xác định thời hạn từ 2024-03-01."},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["request_mode"] == "CASE_ANALYSIS"
    assert body["route"] == "CASE_ANALYSIS"
    assert body["final_status"] == "WORKFLOW_VALID"
    assert body["verification"]["status"] == "INSUFFICIENT_CONTEXT"
    assert body["verification_code"] == "EVIDENCE_RETRIEVAL_PENDING_V1_2"
    assert body["citations"] == [] and body["tool_trace"] == []
    assert body["case_summary"]["refined_issues"][0]["status"] == "ACTIVE"
    assert body["case_summary"]["planned_evidence"][0]["article_number"] == 20
    assert contains_premature_conclusion(body["answer"]) is False
    assert direct.calls == []


def test_case_analysis_timeout_and_intake_error_fail_closed_without_leak(
    chat_client_builder: Any,
) -> None:
    class _TimeoutExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            del case_input
            await asyncio.sleep(0.5)
            return CaseIntakeResult()

    client_timeout, _, _ = chat_client_builder(RequestMode.CASE_ANALYSIS, _TimeoutExtractor())
    with client_timeout:
        resp = client_timeout.post("/api/v1/chat", json={"question": "Hỏi tình huống chậm."})
    assert resp.status_code == 200
    body = resp.json()
    assert body["final_status"] == "INSUFFICIENT_CONTEXT"
    assert body["verification_code"] == "CASE_INTAKE_TIMEOUT"
    assert body["answer"] != "INSUFFICIENT_VERIFIED_EVIDENCE"

    class _ErrorExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            del case_input
            raise CaseIntakeError("CASE_INTAKE_SCHEMA_INVALID")

    client_err, _, _ = chat_client_builder(RequestMode.CASE_ANALYSIS, _ErrorExtractor())
    with client_err:
        resp_err = client_err.post("/api/v1/chat", json={"question": "Hỏi tình huống lỗi."})
    assert resp_err.status_code == 200
    assert resp_err.json()["verification_code"] == "CASE_INTAKE_SCHEMA_INVALID"


def test_direct_qa_keeps_v1_0_response_shape_and_null_case_summary(
    chat_client_builder: Any,
) -> None:
    class _UnusedExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            raise AssertionError(
                f"CaseIntakeExtractor should not be called for DIRECT_QA: {case_input}"
            )

    client, _, direct = chat_client_builder(RequestMode.DIRECT_QA, _UnusedExtractor())
    with client:
        resp = client.post("/api/v1/chat", json={"question": "Điều 35 quy định gì?"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["route"] == "RETRIEVAL_ONLY"
    assert body["request_mode"] == "DIRECT_QA"
    assert body["case_summary"] is None
    assert body["pipeline_version"] == "week11-agent-guardrail"
    assert direct.calls == ["Điều 35 quy định gì?"]
