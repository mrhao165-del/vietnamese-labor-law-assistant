"""Conservative mapping from completed Agent results to browser-safe data."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisResult
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.decision_support.timeline import extract_calculator_date
from vietnamese_labor_law_assistant.guardrails.decision_support import DEFAULT_CASE_DISCLAIMER_VI
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

from .chat_models import (
    CalculatorResultSummaryResponse,
    CaseFactSummaryResponse,
    CaseSummaryResponse,
    CaseTelemetrySummaryResponse,
    CitationResponse,
    DecisionOptionSummaryResponse,
    GuardrailClaimSummaryResponse,
    GuardrailV2SummaryResponse,
    LegalApplicationSummaryResponse,
    MissingFactSummaryResponse,
    PlannedEvidenceSummaryResponse,
    RefinedIssueSummaryResponse,
    TemporalConflictSummaryResponse,
    TimelineEventSummaryResponse,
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
    "GUARDRAIL_V2_BLOCKED": _INSUFFICIENT_USER_MESSAGE,
    "GUARDRAIL_V2_ERROR": _INSUFFICIENT_USER_MESSAGE,
    "RULE_APPLICATION_ERROR": _INSUFFICIENT_USER_MESSAGE,
    "EVIDENCE_EXECUTION_ERROR": _INSUFFICIENT_USER_MESSAGE,
    "EVIDENCE_EXECUTION_TIMEOUT": (
        "Quá trình thu thập chứng cứ vượt quá thời gian cho phép; hệ thống dừng an toàn."
    ),
    "EVIDENCE_EXECUTION_INVALID_STATE": _INSUFFICIENT_USER_MESSAGE,
}
_FAIL_CLOSED_CASE_REASONS = frozenset(
    {
        "EVIDENCE_EXECUTION_ERROR",
        "EVIDENCE_EXECUTION_TIMEOUT",
        "EVIDENCE_EXECUTION_INVALID_STATE",
        "RULE_APPLICATION_ERROR",
        "GUARDRAIL_V2_ERROR",
        "GUARDRAIL_V2_BLOCKED",
    }
)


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
    checks: list[dict[str, Any]] = []
    for item in claims:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "label": str(item.get("claim_id", "claim")),
            "passed": item.get("status") in {"SUPPORTED", "PARTIALLY_SUPPORTED"},
        }
        if isinstance(item.get("kind"), str):
            entry["kind"] = item["kind"]
        if isinstance(item.get("status"), str):
            entry["status"] = item["status"]
        if isinstance(item.get("reason_codes"), list):
            entry["reason_codes"] = [str(rc)[:80] for rc in item["reason_codes"][:8]]
        checks.append(entry)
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

    gv2 = case_result.guardrail_v2_result
    blocked_or_failed = case_result.reason_code in _FAIL_CLOSED_CASE_REASONS or (
        gv2 is not None
        and (
            gv2.failed_closed
            or gv2.unsupported_application_claim_released > 0
            or gv2.status.value == "UNSUPPORTED"
        )
    )

    calculator_results: list[CalculatorResultSummaryResponse] = []
    if case_result.evidence_bundle is not None and not blocked_or_failed:
        safe_calc_keys = (
            "rule_id",
            "limit_status",
            "support_status",
            "notice_required",
            "notice_days",
            "unit",
            "elapsed_days",
        )
        for item in case_result.evidence_bundle.items:
            if item.kind.value != "CALCULATOR":
                continue
            raw_data = item.response.get("data")
            calc_values: dict[str, Any] = {}
            calc_rule_id: str | None = None
            basis_chunks: list[str] = []
            if isinstance(raw_data, Mapping):
                if isinstance(raw_data.get("rule_id"), str):
                    calc_rule_id = raw_data["rule_id"][:80]
                for key in safe_calc_keys:
                    if key in raw_data and raw_data[key] is not None:
                        calc_values[key] = _safe_value(raw_data[key])
                raw_basis = raw_data.get("legal_basis")
                if isinstance(raw_basis, Sequence) and not isinstance(raw_basis, (str, bytes)):
                    for basis in raw_basis:
                        if isinstance(basis, Mapping) and isinstance(
                            basis.get("source_chunk_id"), str
                        ):
                            basis_chunks.append(basis["source_chunk_id"][:120])
            calculator_results.append(
                CalculatorResultSummaryResponse(
                    call_id=item.item_id[:80],
                    tool_name=item.tool_name.value,
                    status="ok" if item.ok else "error",
                    rule_id=calc_rule_id,
                    values=calc_values,
                    legal_basis_chunk_ids=list(dict.fromkeys(basis_chunks)),
                    error_code=item.error_code[:80] if item.error_code else None,
                )
            )

    released_app_ids: set[str] | None = None
    released_option_ids: set[str] | None = None
    if gv2 is not None:
        released_app_ids = set()
        released_option_ids = set()
        if not blocked_or_failed:
            for rel in gv2.released_claims:
                if rel.option_id is not None:
                    released_option_ids.add(rel.option_id)
                for ref in rel.provenance_refs:
                    if ref.ref_type == "decision_rule":
                        released_app_ids.add(ref.application_id)

    legal_applications: list[LegalApplicationSummaryResponse] = []
    if not blocked_or_failed:
        for app in case_result.legal_applications:
            if released_app_ids is not None and app.rule_id is not None:
                if app.application_id not in released_app_ids:
                    continue
            legal_applications.append(
                LegalApplicationSummaryResponse(
                    application_id=app.application_id,
                    issue_code=app.issue_code.value,
                    rule_id=app.rule_id,
                    rule_version=app.rule_version,
                    outcome_code=app.outcome_code[:80],
                    outcome_summary_vi=app.outcome_summary_vi[:600],
                    conclusion_strength=app.conclusion_strength.value,
                    assumptions=[a[:300] for a in app.assumptions[:8]],
                    caveats=[c[:300] for c in app.caveats[:8]],
                    facts_used=list(app.facts_used),
                    evidence_chunk_ids=list(app.evidence_chunk_ids),
                    calculator_call_ids=list(app.calculator_call_ids),
                )
            )

    decision_options = (
        []
        if blocked_or_failed
        else [
            DecisionOptionSummaryResponse(
                option_id=opt.option_id,
                application_id=opt.application_id,
                issue_code=opt.issue_code.value,
                condition_vi=opt.condition_vi[:400],
                possible_action_vi=opt.possible_action_vi[:400],
                expected_effect_vi=opt.expected_effect_vi[:400],
                risks_vi=[r[:300] for r in opt.risks_vi[:8]],
                assumptions_vi=[a[:300] for a in opt.assumptions_vi[:8]],
                next_checks_vi=[nc[:300] for nc in opt.next_checks_vi[:8]],
                recommended_action_category=opt.recommended_action_category,
            )
            for opt in case_result.decision_options
            if released_option_ids is None or opt.option_id in released_option_ids
        ]
    )

    guardrail_claims: list[GuardrailClaimSummaryResponse] = []
    guardrail_summary: GuardrailV2SummaryResponse | None = None
    if gv2 is not None:
        guardrail_claims = [
            GuardrailClaimSummaryResponse(
                claim_id=c.claim_id,
                kind=c.kind.value,
                status=c.status.value,
                reason_codes=[rc.value for rc in c.reason_codes],
                valid_ref_count=c.valid_ref_count,
                total_ref_count=c.total_ref_count,
            )
            for c in gv2.claims
        ]
        guardrail_summary = GuardrailV2SummaryResponse(
            status=gv2.status.value,
            provenance_integrity_rate=gv2.provenance_integrity_rate,
            released_provenance_integrity_rate=gv2.released_provenance_integrity_rate,
            unsupported_application_claim_released=gv2.unsupported_application_claim_released,
            released_claim_count=len(gv2.released_claims),
            blocked_claim_count=len(gv2.blocked_claim_ids),
            warnings=[w[:120] for w in gv2.warnings[:12]],
            failed_closed=gv2.failed_closed,
        )

    timeline_events = (
        [
            TimelineEventSummaryResponse(
                event_id=ev.event_id,
                event_type=ev.event_type.value,
                date_value=ev.date_value[:200],
                date_precision=ev.date_precision.value,
                raw_expression=ev.raw_expression[:200] if ev.raw_expression else None,
                assertion_mode=ev.assertion_mode.value,
                verification_status=ev.verification_status.value,
                source_type=ev.source_type.value,
                source_ref=ev.source_ref[:140],
                conflict_group_id=ev.conflict_group_id,
                calculator_eligible=extract_calculator_date(ev) is not None,
            )
            for ev in case_result.timeline.events
        ]
        if case_result.timeline is not None
        else []
    )
    temporal_conflicts = (
        [
            TemporalConflictSummaryResponse(
                conflict_group_id=c.conflict_group_id,
                conflict_kind=c.conflict_kind.value,
                event_ids=list(c.event_ids),
                event_types=[et.value for et in c.event_types],
                reason_vi=c.reason_vi[:400],
                blocks_calculator=c.blocks_calculator,
            )
            for c in case_result.timeline.conflicts
        ]
        if case_result.timeline is not None
        else []
    )

    telemetry_summary = (
        CaseTelemetrySummaryResponse(
            tool_count=case_result.telemetry.tool_count,
            retrieval_call_count=case_result.telemetry.retrieval_call_count,
            calculator_call_count=case_result.telemetry.calculator_call_count,
            llm_call_count=case_result.telemetry.llm_call_count,
            context_chars_used=case_result.telemetry.context_chars_used,
        )
        if case_result.telemetry is not None
        else None
    )
    disclaimer_vi = (
        DEFAULT_CASE_DISCLAIMER_VI
        if gv2 is not None or legal_applications or decision_options
        else None
    )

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
        calculator_results=calculator_results,
        legal_applications=legal_applications,
        decision_options=decision_options,
        guardrail_claims=guardrail_claims,
        guardrail_summary=guardrail_summary,
        timeline_events=timeline_events,
        temporal_conflicts=temporal_conflicts,
        telemetry=telemetry_summary,
        disclaimer_vi=disclaimer_vi,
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
