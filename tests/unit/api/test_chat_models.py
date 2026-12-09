from typing import Literal, cast

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.api.chat_models import (
    CaseSummaryResponse,
    ChatRequest,
    ChatResponse,
    ConversationCreateRequest,
    FeedbackRequest,
)


@pytest.mark.parametrize("question", ["", "   "])
def test_chat_request_rejects_blank_question(question: str) -> None:
    with pytest.raises(ValidationError):
        ChatRequest(question=question)


def test_chat_request_bounds_question_and_conversation_id() -> None:
    assert ChatRequest(question="q" * 4000).question
    with pytest.raises(ValidationError):
        ChatRequest(question="q" * 4001)
    with pytest.raises(ValidationError):
        ChatRequest(question="ok", conversation_id="")


@pytest.mark.parametrize("title", ["", " ", "x" * 121])
def test_conversation_title_validation(title: str) -> None:
    with pytest.raises(ValidationError):
        ConversationCreateRequest(title=title)


@pytest.mark.parametrize("value", ["up", "down"])
def test_feedback_allowlist(value: str) -> None:
    typed_value = cast(Literal["up", "down"], value)
    assert FeedbackRequest(value=typed_value).value == value


def test_feedback_rejects_invalid_value_and_long_note() -> None:
    with pytest.raises(ValidationError):
        FeedbackRequest(value=cast(Literal["up", "down"], "maybe"))
    with pytest.raises(ValidationError):
        FeedbackRequest(value="up", note="x" * 1001)


def test_chat_response_additive_week4_fields_preserve_v1_0_compat() -> None:
    v1_0_response = ChatResponse(
        request_id="req-1",
        conversation_id="conv-1",
        user_message_id="u-1",
        assistant_message_id="a-1",
        answer="Theo Điều 35...",
        answer_text="Theo Điều 35...",
        final_status="WORKFLOW_VALID",
        latency_ms=12.0,
        created_at="2026-12-06T00:00:00Z",
    )
    assert v1_0_response.request_mode is None
    assert v1_0_response.case_summary is None

    summary = CaseSummaryResponse(
        status="CLARIFICATION_REQUIRED",
        reason_code="MISSING_CRITICAL_FACTS",
        fields_needed=["CONTRACT_TYPE"],
    )
    v1_1_response = v1_0_response.model_copy(
        update={"request_mode": "CASE_ANALYSIS", "case_summary": summary}
    )
    assert v1_1_response.request_mode == "CASE_ANALYSIS"
    assert v1_1_response.case_summary is not None
    assert v1_1_response.case_summary.fields_needed == ["CONTRACT_TYPE"]

    # Legacy v1.1 persisted JSON still deserializes cleanly without v1.2 fields.
    legacy_summary = CaseSummaryResponse.model_validate(
        {
            "status": "EVIDENCE_SKELETON_READY",
            "reason_code": "EVIDENCE_SKELETON_READY",
            "candidate_issues": ["CONTRACT_TERM"],
        }
    )
    assert legacy_summary.calculator_results == []
    assert legacy_summary.legal_applications == []
    assert legacy_summary.decision_options == []
    assert legacy_summary.guardrail_claims == []
    assert legacy_summary.guardrail_summary is None
    assert legacy_summary.telemetry is None
    assert legacy_summary.disclaimer_vi is None

    # Week-8 v1.2 full additive summary fields validate cleanly.
    v1_2_summary = CaseSummaryResponse.model_validate(
        {
            "status": "EVIDENCE_SKELETON_READY",
            "reason_code": "GUARDRAIL_V2_VERIFIED",
            "calculator_results": [
                {
                    "call_id": "EVI-001",
                    "tool_name": "calculate_notice_period",
                    "status": "ok",
                    "rule_id": "NOTICE_ART35_1_A_INDEFINITE",
                    "values": {"notice_days": 45},
                    "legal_basis_chunk_ids": ["ll_6af59ba448952c1c927978713d34d984"],
                }
            ],
            "legal_applications": [
                {
                    "application_id": "APP-001",
                    "issue_code": "EMPLOYEE_UNILATERAL_TERMINATION",
                    "rule_id": "DS_ART35_1_A_INDEFINITE_NOTICE_45D",
                    "rule_version": "1.0.0",
                    "outcome_code": "NOTICE_REQUIRED_45_CALENDAR_DAYS",
                    "outcome_summary_vi": "Báo trước ít nhất 45 ngày.",
                    "conclusion_strength": "CONDITIONAL_SUPPORTED",
                }
            ],
            "decision_options": [
                {
                    "option_id": "OPT-001",
                    "application_id": "APP-001",
                    "issue_code": "EMPLOYEE_UNILATERAL_TERMINATION",
                    "condition_vi": "Nếu hợp đồng không xác định thời hạn",
                    "possible_action_vi": "Gửi thông báo trước ít nhất 45 ngày.",
                    "expected_effect_vi": "Tuân thủ thời hạn báo trước.",
                    "risks_vi": ["Cần bằng chứng đã gửi thông báo."],
                    "assumptions_vi": ["Tình tiết chưa được xác minh."],
                    "next_checks_vi": ["Kiểm tra hợp đồng gốc."],
                    "recommended_action_category": "PREPARE_NOTICE",
                }
            ],
            "guardrail_claims": [
                {
                    "claim_id": "CLM-OPT-001",
                    "kind": "OPTION",
                    "status": "SUPPORTED",
                    "reason_codes": [],
                    "valid_ref_count": 2,
                    "total_ref_count": 2,
                }
            ],
            "guardrail_summary": {
                "status": "SUPPORTED",
                "provenance_integrity_rate": 1.0,
                "released_provenance_integrity_rate": 1.0,
                "unsupported_application_claim_released": 0,
                "released_claim_count": 1,
                "blocked_claim_count": 0,
                "warnings": [],
                "failed_closed": False,
            },
            "telemetry": {
                "tool_count": 2,
                "retrieval_call_count": 1,
                "calculator_call_count": 1,
                "llm_call_count": 1,
                "context_chars_used": 320,
            },
            "disclaimer_vi": "Không phải tư vấn pháp lý chính thức.",
        }
    )
    assert v1_2_summary.decision_options[0].option_id == "OPT-001"
    assert v1_2_summary.guardrail_summary is not None
    assert v1_2_summary.guardrail_summary.failed_closed is False
