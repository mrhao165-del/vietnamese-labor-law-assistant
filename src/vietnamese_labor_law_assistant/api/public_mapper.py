"""Conservative mapping from completed Agent results to browser-safe data."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisResult
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

from .chat_models import (
    CaseFactSummaryResponse,
    CaseSummaryResponse,
    CitationResponse,
    MissingFactSummaryResponse,
    PlannedEvidenceSummaryResponse,
    RefinedIssueSummaryResponse,
    ToolTraceResponse,
    VerificationResponse,
)

_INTERNAL_INSUFFICIENT_CODE = "INSUFFICIENT_VERIFIED_EVIDENCE"
_INSUFFICIENT_USER_MESSAGE = "Chưa đủ căn cứ pháp lý đã kiểm chứng để trả lời an toàn."
_CASE_INTAKE_UNAVAILABLE_MESSAGE = (
    "Không thể trích xuất dữ kiện tình huống một cách an toàn lúc này; "
    "vui lòng thử lại hoặc đặt câu hỏi theo Điều/Khoản cụ thể."
)
_SAFE_FAILURE_MESSAGES = {
    "CLARIFICATION_REQUIRED": ("Cần thêm thông tin cụ thể trước khi có thể trả lời chính xác."),
    "ARTICLE_NOT_FOUND": "Không tìm thấy điều luật được yêu cầu trong bộ dữ liệu hiện tại.",
    "INSUFFICIENT_CONTEXT": _INSUFFICIENT_USER_MESSAGE,
    "UNSUPPORTED": "Câu trả lời chưa có đủ bằng chứng để xác minh.",
    "OUT_OF_SCOPE": "Yêu cầu nằm ngoài phạm vi Bộ luật Lao động được hệ thống hỗ trợ.",
    "OUTPUT_INVALID": "Không thể hoàn tất yêu cầu một cách an toàn.",
    "CASE_ANALYSIS_NOT_READY": (
        "Chức năng phân tích vụ việc chưa được kích hoạt; hệ thống không đưa ra kết luận pháp lý."
    ),
    "CASE_INTAKE_PROVIDER_UNAVAILABLE": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_TIMEOUT": (
        "Quá trình phân tích dữ kiện vượt quá thời gian cho phép; hệ thống dừng an toàn."
    ),
    "CASE_INTAKE_SCHEMA_INVALID": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_SOURCE_INVALID": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_EMPTY_OUTPUT": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_PROVIDER_ERROR": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_UNEXPECTED_ERROR": _CASE_INTAKE_UNAVAILABLE_MESSAGE,
    "CASE_INTAKE_INVALID_INPUT": "Nội dung đầu vào chưa hợp lệ để trích xuất tình huống.",
}


def public_answer(
    answer: str,
    verification: dict[str, Any] | None,
    workflow_status: str | None = None,
) -> str:
    """Never expose an internal fail-closed sentinel as browser answer text."""
    if answer == _INTERNAL_INSUFFICIENT_CODE:
        code = verification_code(verification) or workflow_status or "INSUFFICIENT_CONTEXT"
        return _SAFE_FAILURE_MESSAGES.get(code, _INSUFFICIENT_USER_MESSAGE)
    return answer


def verification_code(verification: dict[str, Any] | None) -> str | None:
    if not isinstance(verification, dict):
        return None
    reason = verification.get("reason")
    if isinstance(reason, str) and reason:
        return reason
    for claim in verification.get("claims", []):
        if isinstance(claim, dict):
            reasons = claim.get("reason_codes", [])
            if isinstance(reasons, list) and reasons and isinstance(reasons[0], str):
                return reasons[0]
    status = verification.get("status")
    return str(status) if status else None


_SENSITIVE_KEYS = {
    "api_key",
    "authorization",
    "token",
    "prompt",
    "system_prompt",
    "question",
    "environment",
    "exception",
    "content",
}


def _safe_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _safe_value(item)
            for key, item in value.items()
            if str(key).lower() not in _SENSITIVE_KEYS
        }
    if isinstance(value, list):
        return [_safe_value(item) for item in value[:10]]
    if isinstance(value, str):
        return value[:300]
    return value if value is None or isinstance(value, (bool, int, float)) else str(value)[:300]


def citations_for(result: AgentResult, registry: CanonicalSourceRegistry) -> list[CitationResponse]:
    mapped: list[CitationResponse] = []
    seen_chunk_ids: set[str] = set()
    for index, citation in enumerate(result.citations, 1):
        chunk_id = citation.get("chunk_id") if isinstance(citation, dict) else None
        if not isinstance(chunk_id, str) or chunk_id in seen_chunk_ids:
            continue
        seen_chunk_ids.add(chunk_id)
        chunk = registry.get(chunk_id)
        if chunk is None:
            continue
        mapped.append(
            CitationResponse(
                index=index,
                chunk_id=chunk.chunk_id,
                article_number=chunk.article_number,
                clause_number=chunk.clause_number,
                point_label=chunk.point_label,
                excerpt=chunk.content[:1500],
                document_name=chunk.document_name,
                source_file=chunk.source_file,
            )
        )
    return mapped


def tool_trace_for(result: AgentResult) -> list[ToolTraceResponse]:
    return [
        ToolTraceResponse(
            sequence=item.sequence,
            call_id=item.call_id,
            tool_name=item.tool_name.value,
            status=item.status,
            duration_ms=item.latency_ms,
            parameters=_safe_value(item.sanitized_arguments),
            result_summary="Completed" if item.status == "ok" else None,
            error_code=item.error_code,
        )
        for item in result.tool_trace
    ]


def verification_for(result: AgentResult) -> VerificationResponse | None:
    raw = result.verification
    if not isinstance(raw, dict):
        return None
    claims = raw.get("claims", [])
    checks = [
        {
            "label": str(item.get("claim_id", "claim")),
            "passed": item.get("status") in {"SUPPORTED", "PARTIALLY_SUPPORTED"},
        }
        for item in claims
        if isinstance(item, dict)
    ]
    return VerificationResponse(
        status=str(raw.get("status", "INSUFFICIENT_CONTEXT")),
        warnings=[str(item)[:300] for item in raw.get("warnings", []) if isinstance(item, str)],
        checks=checks,
    )


def public_message_content(content: str, metadata: dict[str, Any] | None = None) -> str:
    """Normalize legacy persisted sentinel answers at the HTTP boundary."""
    safe_metadata = metadata or {}
    return public_answer(
        content,
        safe_metadata.get("verification"),
        safe_metadata.get("final_status"),
    )


def case_summary_for(case_result: CaseAnalysisResult | None) -> CaseSummaryResponse | None:
    """Convert an internal CaseAnalysisResult into a sanitized browser summary."""
    if case_result is None:
        return None

    known_facts = [
        CaseFactSummaryResponse(
            fact_id=fact.fact_id,
            fact_key=fact.fact_key,
            fact_type=fact.fact_type,
            raw_value=fact.raw_value[:300],
            normalized_value=(
                fact.normalized_value[:300]
                if isinstance(fact.normalized_value, str)
                else fact.normalized_value
            ),
            assertion_mode=fact.assertion_mode.value,
            verification_status=fact.verification_status.value,
        )
        for fact in case_result.facts
    ]
    candidate_issues = [item.issue_code.value for item in case_result.candidate_issues]
    missing_facts = [
        MissingFactSummaryResponse(
            issue_code=item.issue_code.value,
            fact_key=item.fact_key,
            criticality=item.criticality.value,
            reason=item.reason.value,
        )
        for item in case_result.missing_facts
    ]
    refined_issues = [
        RefinedIssueSummaryResponse(
            issue_code=item.issue_code.value,
            status=item.status.value,
            supporting_fact_ids=list(item.supporting_fact_ids),
            missing_fact_keys=list(item.missing_fact_keys),
            rationale_code=item.rationale_code[:80],
        )
        for item in case_result.refined_issues
    ]
    plan = case_result.clarification_plan
    fields_needed = list(plan.fields_needed) if plan is not None else []
    clarification_questions = (
        [question.question_vi[:300] for question in plan.questions] if plan is not None else []
    )
    skeleton = case_result.evidence_skeleton
    planned_evidence = (
        [
            PlannedEvidenceSummaryResponse(
                evidence_id=ev.evidence_id,
                issue_code=ev.issue_code.value,
                article_number=ev.article_number,
                clause_number=ev.clause_number,
                required=ev.required,
                description_vi=ev.description_vi[:300],
            )
            for ev in skeleton.evidence_items
        ]
        if skeleton is not None
        else []
    )
    planned_calculators = (
        [calc.tool_name for calc in skeleton.calculator_items] if skeleton is not None else []
    )
    scope_caveats = [c[:300] for c in skeleton.scope_caveats] if skeleton is not None else []

    return CaseSummaryResponse(
        status=case_result.status.value,
        reason_code=case_result.reason_code[:80],
        known_facts=known_facts,
        candidate_issues=candidate_issues,
        missing_facts=missing_facts,
        refined_issues=refined_issues,
        fields_needed=fields_needed,
        clarification_questions=clarification_questions,
        planned_evidence=planned_evidence,
        planned_calculators=planned_calculators,
        scope_caveats=scope_caveats,
    )


def previously_asked_fact_keys_from_messages(
    messages: Sequence[Mapping[str, Any]],
) -> frozenset[str]:
    """Collect fact keys asked in the trailing consecutive case-clarification turns."""
    asked: set[str] = set()
    for row in reversed(messages):
        if row.get("role") != "assistant":
            continue
        metadata = row.get("metadata")
        if not isinstance(metadata, Mapping):
            break
        if (
            metadata.get("route") != "CASE_ANALYSIS"
            or metadata.get("final_status") != "CLARIFICATION_REQUIRED"
        ):
            break
        summary = metadata.get("case_summary")
        if isinstance(summary, Mapping):
            raw_fields = summary.get("fields_needed", [])
            if isinstance(raw_fields, Sequence) and not isinstance(raw_fields, (str, bytes)):
                for item in raw_fields:
                    if isinstance(item, str) and item.strip():
                        asked.add(item.strip())
    return frozenset(asked)
