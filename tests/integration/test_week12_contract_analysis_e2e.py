"""Offline end-to-end integration test for Week-12 Contract Analysis + InputContext."""

from __future__ import annotations

import io
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantResult, AssistantService
from vietnamese_labor_law_assistant.agent.case_graph import (
    CaseAnalysisResult,
    CaseAnalysisStatus,
    CaseExecutionTelemetry,
)
from vietnamese_labor_law_assistant.agent.enums import WorkflowStatus
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.api.db_schema import upgrade_database
from vietnamese_labor_law_assistant.api.dependencies import get_assistant_service
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    SourceSpan,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import DocumentSourceRecord


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _RecordingAssistant:
    def __init__(self) -> None:
        self.received_documents: list[DocumentSourceRecord] = []

    async def run(self, question: str, **kwargs):
        docs = kwargs.get("documents") or ()
        self.received_documents = list(docs)
        from vietnamese_labor_law_assistant.agent.models import AgentResult

        fact = CaseFact(
            fact_id="CF-001",
            fact_key="CONTRACT_TYPE",
            fact_type="ENUM",
            raw_value="hợp đồng xác định thời hạn",
            normalized_value="FIXED_TERM",
            assertion_mode=AssertionMode.EXPLICIT,
            verification_status=VerificationStatus.UNVERIFIED,
            source_type=SourceType.USER_MESSAGE,
            source_ref="user_message:req-w12",
            source_span=SourceSpan(start_offset=0, end_offset=len(question), text=question),
        )
        case_result = CaseAnalysisResult(
            request_id="req-w12",
            status=CaseAnalysisStatus.CLARIFICATION_REQUIRED,
            reason_code="MISSING_CRITICAL_FACTS",
            message="Cần bổ sung thông tin cụ thể hơn.",
            facts=(fact,),
            turn_facts=(fact,),
            candidate_issues=(CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),),
            telemetry=CaseExecutionTelemetry(),
        )
        agent_result = AgentResult(
            request_id="req-w12",
            question=question,
            router_decision="MISSING_CRITICAL_FACTS",
            status=WorkflowStatus.CLARIFICATION_REQUIRED,
            answer="Cần bổ sung thông tin cụ thể hơn.",
            disclaimer="Nội dung tham khảo, không thay thế tư vấn pháp lý.",
            citations=[],
            errors=[],
            tool_trace=[],
            workflow_verification={"status": "PASS"},
            verification={
                "status": "CLARIFICATION_REQUIRED",
                "reason": "MISSING_CRITICAL_FACTS",
                "claims": [],
            },
            latency_ms=5.0,
        )
        return AssistantResult(
            request_mode=RequestMode.CASE_ANALYSIS,
            agent_result=agent_result,
            case_analysis=case_result,
        )


def _contract_docx_bytes() -> bytes:
    doc = Document()
    doc.add_paragraph("Hợp đồng lao động xác định thời hạn 48 tháng.")
    doc.add_paragraph("Công việc yêu cầu trình độ đại học; thử việc 90 ngày, lương thử việc 75%.")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_week12_uploaded_contract_flows_into_case_chat_and_delete_cascade(tmp_path: Path) -> None:
    db_path = tmp_path / "week12_e2e.sqlite3"
    uploads_root = tmp_path / "uploads"
    upgrade_database(db_path)

    settings = Settings(app_db_path=db_path, document_storage_root=uploads_root)
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    recorder = _RecordingAssistant()
    app.dependency_overrides[get_assistant_service] = lambda: recorder  # type: ignore[assignment]
    _ = AssistantService  # keep import validated against signature pattern

    with TestClient(app) as client:
        case_id = client.post("/api/v1/cases", json={"title": "Case E2E W12"}).json()["id"]
        up = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={
                "file": (
                    "hop_dong_e2e.docx",
                    _contract_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up.status_code == 201
        doc_id = up.json()["document"]["id"]

        analysis = client.get(f"/api/v1/cases/{case_id}/documents/{doc_id}/analysis")
        assert analysis.status_code == 200
        assert analysis.json()["conflation_count"] == 0
        assert any(
            item["topic"] == "CONTRACT_DURATION" and item["status"] == "CONFLICT_WITH_LAW"
            for item in analysis.json()["contract_comparisons"]
        )

        chat_res = client.post(
            "/api/v1/chat",
            json={
                "case_id": case_id,
                "question": "Kiểm tra hợp đồng xác định thời hạn đính kèm giúp tôi.",
            },
        )
        assert chat_res.status_code == 200
        chat_body = chat_res.json()
        assert chat_body["request_mode"] == "CASE_ANALYSIS"
        assert chat_body["case_id"] == case_id
        assert len(recorder.received_documents) >= 1
        summary = chat_body["case_summary"]
        assert len(summary["attached_documents"]) == 1
        assert summary["attached_documents"][0]["document_id"] == doc_id
        assert any(
            item["topic"] == "CONTRACT_DURATION" and item["status"] == "CONFLICT_WITH_LAW"
            for item in summary["contract_comparisons"]
        )

        assert client.delete(f"/api/v1/cases/{case_id}").status_code == 204
        assert list(uploads_root.iterdir()) == []
