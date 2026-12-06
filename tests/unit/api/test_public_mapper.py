from typing import Any, cast

import pytest

from vietnamese_labor_law_assistant.agent.case_graph import (
    CaseAnalysisResult,
    CaseAnalysisStatus,
)
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, ToolName, WorkflowStatus
from vietnamese_labor_law_assistant.agent.models import AgentResult, ToolTrace
from vietnamese_labor_law_assistant.api.public_mapper import (
    case_summary_for,
    citations_for,
    previously_asked_fact_keys_from_messages,
    public_answer,
    public_message_content,
    tool_trace_for,
    verification_code,
    verification_for,
)
from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    ClarificationQuestion,
    ClarificationReasonCode,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import FactCriticality
from vietnamese_labor_law_assistant.decision_support.issues import (
    EvidenceRequestSkeleton,
    IssueCode,
    PlannedEvidenceItem,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactItem,
    MissingFactReason,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    SourceSpan,
)
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry


class Chunk:
    chunk_id = "chunk-1"
    article_number = 35
    clause_number = 1
    point_label = "a"
    content = "Nguồn luật"
    document_name = "Bộ luật Lao động"
    source_file = "law.docx"


class Registry:
    def get(self, chunk_id: str) -> Chunk | None:
        return Chunk() if chunk_id == "chunk-1" else None


def result(
    intent: AgentIntent | None = AgentIntent.RETRIEVAL_ONLY,
    verification: dict[str, Any] | None = None,
) -> AgentResult:
    return AgentResult(
        request_id="request",
        question="question",
        intent=intent,
        status=WorkflowStatus.WORKFLOW_VALID,
        answer="safe answer",
        disclaimer="d",
        citations=[{"chunk_id": "chunk-1"}, {"chunk_id": "chunk-1"}, {"chunk_id": "missing"}],
        tool_trace=[
            ToolTrace(
                request_id="request",
                sequence=1,
                server="legal-retrieval",
                tool_name=ToolName.SEARCH_LABOR_LAW,
                sanitized_arguments={
                    "query": "secret",
                    "api_key": "no",
                    "nested": {"token": "no", "limit": 5},
                },
                started_at="x",
                completed_at="y",
                latency_ms=1,
                status="ok",
                retry_count=0,
            )
        ],
        workflow_verification={"status": "PASS"},
        verification=verification,
        latency_ms=1,
    )


@pytest.mark.parametrize("intent", list(AgentIntent))
def test_mapper_handles_all_routes_without_fabricating_trace(intent: AgentIntent) -> None:
    item = result(intent)
    traces = tool_trace_for(item)
    assert traces[0].tool_name == "search_labor_law"
    assert "api_key" not in traces[0].parameters and "token" not in traces[0].parameters["nested"]
    if intent is AgentIntent.OUT_OF_SCOPE:
        item.tool_trace = []
        assert tool_trace_for(item) == []


@pytest.mark.parametrize(
    "status", ["SUPPORTED", "PARTIALLY_SUPPORTED", "UNSUPPORTED", "INSUFFICIENT_CONTEXT"]
)
def test_verification_statuses_and_canonical_citations(status: str) -> None:
    item = result(
        verification={
            "status": status,
            "warnings": ["safe"],
            "claims": [{"claim_id": "c", "status": status}],
        }
    )
    citations = citations_for(item, cast(CanonicalSourceRegistry, Registry()))
    assert len(citations) == 1 and citations[0].article_number == 35
    verification = verification_for(item)
    assert verification is not None and verification.status == status
    assert verification.checks[0]["passed"] is (status in {"SUPPORTED", "PARTIALLY_SUPPORTED"})


def test_mapper_handles_optional_fields_and_does_not_expose_raw_values() -> None:
    item = result(verification=None)
    assert verification_for(item) is None
    parameters = tool_trace_for(item)[0].parameters
    assert "question" not in parameters and parameters["query"] == "secret"


def test_public_mapper_hides_internal_fail_closed_answer() -> None:
    verification = {"status": "INSUFFICIENT_CONTEXT", "reason": "NO_EVIDENCE"}
    assert public_answer("INSUFFICIENT_VERIFIED_EVIDENCE", verification) == (
        "Chưa đủ căn cứ pháp lý đã kiểm chứng để trả lời an toàn."
    )
    assert verification_code(verification) == "NO_EVIDENCE"
    content = public_message_content(
        "INSUFFICIENT_VERIFIED_EVIDENCE", {"verification": verification}
    )
    assert content != "INSUFFICIENT_VERIFIED_EVIDENCE"


@pytest.mark.parametrize(
    ("workflow_status", "reason"),
    [
        (WorkflowStatus.CLARIFICATION_REQUIRED, "CLARIFICATION_REQUIRED"),
        (WorkflowStatus.INSUFFICIENT_CONTEXT, "ARTICLE_NOT_FOUND"),
        (WorkflowStatus.WORKFLOW_VALID, "UNSUPPORTED"),
        (WorkflowStatus.OUTPUT_INVALID, "OUTPUT_INVALID"),
    ],
)
def test_public_failures_have_distinct_safe_messages(
    workflow_status: WorkflowStatus, reason: str
) -> None:
    answer = public_answer(
        "INSUFFICIENT_VERIFIED_EVIDENCE",
        {"status": "UNSUPPORTED", "reason": reason},
        workflow_status,
    )
    assert answer != "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert len(answer) > 20


def test_public_mapping_distinguishes_all_terminal_outcomes() -> None:
    reasons = [
        "CLARIFICATION_REQUIRED",
        "INSUFFICIENT_CONTEXT",
        "ARTICLE_NOT_FOUND",
        "OUT_OF_SCOPE",
        "UNSUPPORTED",
        "OUTPUT_INVALID",
    ]
    messages = {
        reason: public_answer(
            "INSUFFICIENT_VERIFIED_EVIDENCE",
            {"status": reason, "reason": reason},
            reason,
        )
        for reason in reasons
    }
    assert len(set(messages.values())) == len(messages)
    assert all(value != "INSUFFICIENT_VERIFIED_EVIDENCE" for value in messages.values())


def test_case_summary_for_and_previously_asked_accumulation() -> None:
    assert case_summary_for(None) is None

    case_result = CaseAnalysisResult(
        request_id="req-case",
        status=CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
        reason_code="EVIDENCE_RETRIEVAL_PENDING_V1_2",
        message="Tóm tắt v1.1.",
        facts=(
            CaseFact(
                fact_id="CF-1",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                raw_value="không xác định thời hạn",
                normalized_value="INDEFINITE",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:req-case",
                source_span=SourceSpan(
                    start_offset=0, end_offset=23, text="không xác định thời hạn"
                ),
            ),
        ),
        candidate_issues=(CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),),
        missing_facts=(
            MissingFactItem(
                issue_code=IssueCode.CONTRACT_TERM,
                fact_key="CONTRACT_RENEWAL_COUNT",
                criticality=FactCriticality.OPTIONAL,
                reason=MissingFactReason.ABSENT,
                information_value=40,
            ),
        ),
        refined_issues=(
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1",),
                missing_fact_keys=(),
                rationale_code="CRITICAL_FACTS_SATISFIED",
            ),
        ),
        clarification_plan=ClarificationPlan(
            requires_clarification=True,
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            fields_needed=("CONTRACT_START_DATE",),
            questions=(
                ClarificationQuestion(
                    fact_key="CONTRACT_START_DATE",
                    issue_codes=(IssueCode.CONTRACT_TERM,),
                    reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
                    priority=1,
                    question_vi="Ngày bắt đầu là ngày nào?",
                ),
            ),
            formatted_message_vi="Vui lòng cung cấp ngày bắt đầu.",
        ),
        evidence_skeleton=EvidenceRequestSkeleton(
            active_issue_codes=(IssueCode.CONTRACT_TERM,),
            evidence_items=(
                PlannedEvidenceItem(
                    evidence_id="EVR-ART20-1",
                    issue_code=IssueCode.CONTRACT_TERM,
                    article_number=20,
                    clause_number=1,
                    canonical_chunk_ids=("ll_d0c5f537983c0aad635529f412e426f5",),
                    description_vi="Điều 20 Khoản 1.",
                ),
            ),
            scope_caveats=("Lưu ý phạm vi.",),
        ),
    )

    summary = case_summary_for(case_result)
    assert summary is not None
    assert summary.known_facts[0].verification_status == "UNVERIFIED"
    assert summary.refined_issues[0].status == "ACTIVE"
    assert summary.fields_needed == ["CONTRACT_START_DATE"]
    assert summary.planned_evidence[0].article_number == 20

    history = [
        {
            "role": "assistant",
            "metadata": {"route": "RETRIEVAL_ONLY", "final_status": "WORKFLOW_VALID"},
        },
        {"role": "user", "metadata": {}},
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "CLARIFICATION_REQUIRED",
                "case_summary": {"fields_needed": ["CONTRACT_TYPE"]},
            },
        },
        {"role": "user", "metadata": {}},
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "CLARIFICATION_REQUIRED",
                "case_summary": {"fields_needed": ["CONTRACT_START_DATE"]},
            },
        },
    ]
    assert previously_asked_fact_keys_from_messages(history) == frozenset(
        {"CONTRACT_TYPE", "CONTRACT_START_DATE"}
    )

    reset_history = history + [
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "WORKFLOW_VALID",
                "case_summary": {"fields_needed": []},
            },
        }
    ]
    assert previously_asked_fact_keys_from_messages(reset_history) == frozenset()


def test_case_intake_safe_failure_messages() -> None:
    msg = public_answer(
        "INSUFFICIENT_VERIFIED_EVIDENCE",
        {"status": "INSUFFICIENT_CONTEXT", "reason": "CASE_INTAKE_TIMEOUT"},
    )
    assert msg != "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert "thời gian" in msg
