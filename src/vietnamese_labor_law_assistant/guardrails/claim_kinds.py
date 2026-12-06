"""Closed ClaimKind and TypedClaim schemas for Week-7 Guardrail v2."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .provenance import ProvenanceRef


class _StrictClaimModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClaimKind(StrEnum):
    """Closed taxonomy of verifiable claims in Decision Support answers."""

    FACT = "FACT"
    LEGAL = "LEGAL"
    CALCULATION = "CALCULATION"
    APPLICATION = "APPLICATION"
    OPTION = "OPTION"
    RECOMMENDATION = "RECOMMENDATION"


class ClaimConclusionStrength(StrEnum):
    """Mirrored conclusion-strength ladder preserving conditional uncertainty semantics."""

    CONDITIONAL_SUPPORTED = "CONDITIONAL_SUPPORTED"
    QUALIFIED_EXCEPTION = "QUALIFIED_EXCEPTION"
    INSUFFICIENT_FACTS = "INSUFFICIENT_FACTS"
    EXTERNAL_REGULATION_REQUIRED = "EXTERNAL_REGULATION_REQUIRED"


class GuardrailV2ReasonCode(StrEnum):
    """Stable diagnostic reason codes emitted by Guardrail v2 verifiers and aggregator."""

    MISSING_PROVENANCE = "MISSING_PROVENANCE"
    INVALID_PROVENANCE_DOMAIN = "INVALID_PROVENANCE_DOMAIN"
    CROSS_DOMAIN_PROVENANCE_CONFLATION = "CROSS_DOMAIN_PROVENANCE_CONFLATION"
    DUPLICATE_PROVENANCE_REF = "DUPLICATE_PROVENANCE_REF"
    FACT_NOT_FOUND = "FACT_NOT_FOUND"
    FACT_SPAN_MISMATCH = "FACT_SPAN_MISMATCH"
    FACT_SOURCE_TEXT_MISMATCH = "FACT_SOURCE_TEXT_MISMATCH"
    DOCUMENT_EVIDENCE_NOT_FOUND = "DOCUMENT_EVIDENCE_NOT_FOUND"
    DOCUMENT_LOW_QUALITY = "DOCUMENT_LOW_QUALITY"
    DOCUMENT_QUOTE_MISMATCH = "DOCUMENT_QUOTE_MISMATCH"
    CANONICAL_CHUNK_NOT_FOUND = "CANONICAL_CHUNK_NOT_FOUND"
    CANONICAL_SHA256_MISMATCH = "CANONICAL_SHA256_MISMATCH"
    CANONICAL_COORDINATE_MISMATCH = "CANONICAL_COORDINATE_MISMATCH"
    CANONICAL_NOT_IN_RETRIEVED_CONTEXT = "CANONICAL_NOT_IN_RETRIEVED_CONTEXT"
    CALCULATOR_CALL_NOT_FOUND = "CALCULATOR_CALL_NOT_FOUND"
    CALCULATOR_CALL_FAILED = "CALCULATOR_CALL_FAILED"
    CALCULATOR_TOOL_MISMATCH = "CALCULATOR_TOOL_MISMATCH"
    CALCULATOR_RULE_MISMATCH = "CALCULATOR_RULE_MISMATCH"
    CALCULATOR_FIELD_MISSING = "CALCULATOR_FIELD_MISSING"
    APPLICATION_NOT_FOUND = "APPLICATION_NOT_FOUND"
    APPLICATION_RULE_MISMATCH = "APPLICATION_RULE_MISMATCH"
    APPLICATION_MISSING_REQUIRED_FACTS = "APPLICATION_MISSING_REQUIRED_FACTS"
    APPLICATION_MISSING_REQUIRED_LAW_REFS = "APPLICATION_MISSING_REQUIRED_LAW_REFS"
    APPLICATION_MISSING_CALCULATOR_REF = "APPLICATION_MISSING_CALCULATOR_REF"
    UNVERIFIED_FACT_CLAIMED_VERIFIED = "UNVERIFIED_FACT_CLAIMED_VERIFIED"
    FACT_VALUE_MISMATCH = "FACT_VALUE_MISMATCH"
    CALCULATION_NUMERIC_MISMATCH = "CALCULATION_NUMERIC_MISMATCH"
    STRENGTH_OVERCLAIM = "STRENGTH_OVERCLAIM"
    CAVEAT_CONTRADICTION = "CAVEAT_CONTRADICTION"
    MISSING_OPTION_CONDITION = "MISSING_OPTION_CONDITION"
    MISSING_OPTION_RISKS = "MISSING_OPTION_RISKS"
    MISSING_OPTION_ASSUMPTIONS = "MISSING_OPTION_ASSUMPTIONS"
    OPTION_NOT_FOUND = "OPTION_NOT_FOUND"
    OPTION_CERTAINTY_OVERCLAIM = "OPTION_CERTAINTY_OVERCLAIM"
    UNBOUNDED_RECOMMENDATION_ACTION = "UNBOUNDED_RECOMMENDATION_ACTION"
    HEDGING_POLICY_VIOLATION = "HEDGING_POLICY_VIOLATION"
    UNAUTHORIZED_LEGAL_CITATION = "UNAUTHORIZED_LEGAL_CITATION"
    LEGAL_CITATION_CHECK_FAILED = "LEGAL_CITATION_CHECK_FAILED"
    EMPTY_CLAIMS = "EMPTY_CLAIMS"
    DUPLICATE_CLAIM_ID = "DUPLICATE_CLAIM_ID"
    UNREGISTERED_CLAIM_KIND = "UNREGISTERED_CLAIM_KIND"
    INTERNAL_VERIFIER_ERROR = "INTERNAL_VERIFIER_ERROR"
    APPLICATION_CLAIM_BLOCKED = "APPLICATION_CLAIM_BLOCKED"
    LOWERED_THRESHOLD_REJECTED = "LOWERED_THRESHOLD_REJECTED"


class TypedClaim(_StrictClaimModel):
    """Single structured output claim submitted to DecisionSupportGuardrailService."""

    claim_id: str = Field(min_length=1, max_length=80)
    kind: ClaimKind
    text: str = Field(min_length=1, max_length=1200)
    provenance_refs: tuple[ProvenanceRef, ...] = Field(default=(), max_length=25)
    claimed_strength: ClaimConclusionStrength | None = None
    option_id: str | None = Field(default=None, min_length=1, max_length=80)
    action_category: str | None = Field(default=None, min_length=1, max_length=80)
    has_condition: bool | None = None
    has_risks: bool | None = None
    has_assumptions: bool | None = None
    parse_inline_references: bool = True
    target_article_number: int | None = Field(default=None, gt=0)

    @field_validator("claim_id", "text")
    @classmethod
    def require_non_blank_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("claim_id and text must not be blank")
        return value
