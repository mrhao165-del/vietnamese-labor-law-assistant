"""Public HTTP contracts for the Week 11 browser client."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .case_models import ContractComparisonFindingResponse


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)
    case_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("question")
    @classmethod
    def reject_blank_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value


class CitationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1)
    chunk_id: str
    article_number: int
    clause_number: int | None = None
    point_label: str | None = None
    excerpt: str
    document_name: str | None = None
    source_file: str | None = None


class ToolTraceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(ge=1)
    call_id: str | None = None
    tool_name: str
    status: str
    duration_ms: float = Field(ge=0)
    parameters: dict[str, Any]
    result_summary: str | None = None
    error_code: str | None = None


class VerificationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    warnings: list[str] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)


class CaseFactSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_id: str
    fact_key: str
    fact_type: str
    raw_value: str
    normalized_value: str | int | float | bool
    assertion_mode: str
    verification_status: str


class MissingFactSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_code: str
    fact_key: str
    criticality: str
    reason: str


class RefinedIssueSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_code: str
    status: str
    supporting_fact_ids: list[str] = Field(default_factory=list)
    missing_fact_keys: list[str] = Field(default_factory=list)
    rationale_code: str


class PlannedEvidenceSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    issue_code: str
    article_number: int
    clause_number: int | None = None
    required: bool = True
    description_vi: str


class CalculatorResultSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str
    tool_name: str
    status: str
    rule_id: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    legal_basis_chunk_ids: list[str] = Field(default_factory=list)
    error_code: str | None = None


class LegalApplicationSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: str
    issue_code: str
    rule_id: str | None = None
    rule_version: str | None = None
    outcome_code: str
    outcome_summary_vi: str
    conclusion_strength: str
    assumptions: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    facts_used: list[str] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    calculator_call_ids: list[str] = Field(default_factory=list)


class DecisionOptionSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: str
    application_id: str
    issue_code: str
    condition_vi: str
    possible_action_vi: str
    expected_effect_vi: str
    risks_vi: list[str] = Field(default_factory=list)
    assumptions_vi: list[str] = Field(default_factory=list)
    next_checks_vi: list[str] = Field(default_factory=list)
    recommended_action_category: str


class GuardrailClaimSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    kind: str
    status: str
    reason_codes: list[str] = Field(default_factory=list)
    valid_ref_count: int = Field(default=0, ge=0)
    total_ref_count: int = Field(default=0, ge=0)


class GuardrailV2SummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    provenance_integrity_rate: float | None = None
    released_provenance_integrity_rate: float | None = None
    unsupported_application_claim_released: int = Field(default=0, ge=0)
    released_claim_count: int = Field(default=0, ge=0)
    blocked_claim_count: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)
    failed_closed: bool = False


class TimelineEventSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    event_type: str
    date_value: str
    date_precision: str
    raw_expression: str | None = None
    assertion_mode: str
    verification_status: str
    source_type: str
    source_ref: str
    conflict_group_id: str | None = None
    calculator_eligible: bool = False


class TemporalConflictSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conflict_group_id: str
    conflict_kind: str
    event_ids: list[str] = Field(default_factory=list)
    event_types: list[str] = Field(default_factory=list)
    reason_vi: str
    blocks_calculator: bool = True


class CaseTelemetrySummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_count: int = Field(default=0, ge=0)
    retrieval_call_count: int = Field(default=0, ge=0)
    calculator_call_count: int = Field(default=0, ge=0)
    llm_call_count: int = Field(default=0, ge=0)
    context_chars_used: int = Field(default=0, ge=0)


class AttachedDocumentSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    display_name_sanitized: str
    extraction_quality: str
    comparison_allowed: bool = False
    clause_count: int = Field(default=0, ge=0)


class CaseSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    reason_code: str
    known_facts: list[CaseFactSummaryResponse] = Field(default_factory=list)
    candidate_issues: list[str] = Field(default_factory=list)
    missing_facts: list[MissingFactSummaryResponse] = Field(default_factory=list)
    refined_issues: list[RefinedIssueSummaryResponse] = Field(default_factory=list)
    fields_needed: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    planned_evidence: list[PlannedEvidenceSummaryResponse] = Field(default_factory=list)
    planned_calculators: list[str] = Field(default_factory=list)
    scope_caveats: list[str] = Field(default_factory=list)
    calculator_results: list[CalculatorResultSummaryResponse] = Field(default_factory=list)
    legal_applications: list[LegalApplicationSummaryResponse] = Field(default_factory=list)
    decision_options: list[DecisionOptionSummaryResponse] = Field(default_factory=list)
    guardrail_claims: list[GuardrailClaimSummaryResponse] = Field(default_factory=list)
    guardrail_summary: GuardrailV2SummaryResponse | None = None
    timeline_events: list[TimelineEventSummaryResponse] = Field(default_factory=list)
    temporal_conflicts: list[TemporalConflictSummaryResponse] = Field(default_factory=list)
    attached_documents: list[AttachedDocumentSummaryResponse] = Field(default_factory=list)
    contract_comparisons: list[ContractComparisonFindingResponse] = Field(default_factory=list)
    telemetry: CaseTelemetrySummaryResponse | None = None
    disclaimer_vi: str | None = None


class ChatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    conversation_id: str
    case_id: str | None = None
    user_message_id: str
    assistant_message_id: str
    answer: str
    answer_text: str
    verification_code: str | None = None
    user_facing_message: str | None = None
    router_decision: str | None = None
    planned_tools: list[str] = Field(default_factory=list)
    route: str | None = None
    request_mode: Literal["DIRECT_QA", "CASE_ANALYSIS", "OUT_OF_SCOPE"] | None = None
    case_summary: CaseSummaryResponse | None = None
    final_status: str
    citations: list[CitationResponse] = Field(default_factory=list)
    tool_trace: list[ToolTraceResponse] = Field(default_factory=list)
    verification: VerificationResponse | None = None
    warnings: list[str] = Field(default_factory=list)
    latency_ms: float = Field(ge=0)
    pipeline_version: str = "week11-agent-guardrail"
    created_at: str


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def reject_blank_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title must not be blank")
        return value


class ConversationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    created_at: str
    updated_at: str


class MessageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    conversation_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    feedback: Literal["up", "down"] | None = None


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Literal["up", "down"]
    note: str | None = Field(default=None, max_length=1000)
