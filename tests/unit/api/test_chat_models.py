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
