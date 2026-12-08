"""Typed provenance references and trust-domain contracts for Week-7 Guardrail v2."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _StrictProvenanceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be blank")
    return value


class ProvenanceTrustDomain(StrEnum):
    """Distinct trust domains preventing conflation of user/doc inputs with statutory law."""

    UNTRUSTED_USER = "UNTRUSTED_USER"
    TRUSTED_CANONICAL_LAW = "TRUSTED_CANONICAL_LAW"
    DETERMINISTIC_TOOL = "DETERMINISTIC_TOOL"
    DETERMINISTIC_RULE = "DETERMINISTIC_RULE"


class DocumentExtractionQuality(StrEnum):
    """Document-extraction reliability levels consumed by v1.3 uploads and Guardrail v2."""

    HIGH_TEXT = "HIGH_TEXT"
    MEDIUM_TEXT = "MEDIUM_TEXT"
    LOW_CONFIDENCE_LAYOUT = "LOW_CONFIDENCE_LAYOUT"
    GARBLED_TEXT = "GARBLED_TEXT"
    NEEDS_OCR = "NEEDS_OCR"


LOW_QUALITY_DOCUMENT_EXTRACTIONS: frozenset[DocumentExtractionQuality] = frozenset(
    {
        DocumentExtractionQuality.LOW_CONFIDENCE_LAYOUT,
        DocumentExtractionQuality.GARBLED_TEXT,
        DocumentExtractionQuality.NEEDS_OCR,
    }
)


class UserMessageRef(_StrictProvenanceModel):
    """Provenance pointing to an untrusted user message span for a single CaseFact."""

    ref_type: Literal["user_message"] = "user_message"
    source_ref: str = Field(pattern=r"^user_message:[A-Za-z0-9_-]{1,80}$")
    fact_id: str = Field(pattern=r"^CF-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=2000)

    @field_validator("quote")
    @classmethod
    def require_non_blank_quote(cls, value: str) -> str:
        return _require_non_blank(value, "quote")

    @model_validator(mode="after")
    def validate_offsets_bound_quote(self) -> UserMessageRef:
        """Ensure code-point span offsets match the exact character length of quote."""
        if self.end_offset - self.start_offset != len(self.quote):
            raise ValueError("user_message span offsets must exactly bound quote length")
        return self


class UserDocumentRef(_StrictProvenanceModel):
    """Provenance pointing to an untrusted user-uploaded document extract (v1.3+ ready)."""

    ref_type: Literal["user_document"] = "user_document"
    document_id: str = Field(min_length=1, max_length=120)
    evidence_id: str = Field(min_length=1, max_length=120)
    page_or_block: str = Field(min_length=1, max_length=120)
    extraction_quality: DocumentExtractionQuality
    quote: str = Field(min_length=1, max_length=2000)

    @field_validator("document_id", "evidence_id", "page_or_block", "quote")
    @classmethod
    def require_non_blank_fields(cls, value: str) -> str:
        return _require_non_blank(value, "document provenance field")


class CanonicalLawRef(_StrictProvenanceModel):
    """Provenance pointing to an immutable canonical statutory chunk pinned by SHA-256."""

    ref_type: Literal["canonical_law"] = "canonical_law"
    chunk_id: str = Field(min_length=1, max_length=120)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = Field(default=None, min_length=1, max_length=8)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_version_id: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    version_status: Literal["EFFECTIVE", "SUPERSEDED", "DRAFT", "PARTIALLY_AMENDED"] | None = None

    @field_validator("chunk_id")
    @classmethod
    def require_non_blank_chunk_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("chunk_id must not be blank")
        return stripped

    @field_validator("point_label")
    @classmethod
    def normalize_point_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("point_label must not be blank when provided")
        return stripped


class CalculatorRef(_StrictProvenanceModel):
    """Provenance pointing to one deterministic MCP Legal Calculator execution output."""

    ref_type: Literal["calculator"] = "calculator"
    call_id: str = Field(min_length=1, max_length=120)
    tool_name: str = Field(min_length=1, max_length=120)
    rule_id: str | None = Field(default=None, min_length=1, max_length=120)
    result_field: str = Field(min_length=1, max_length=120)

    @field_validator("call_id", "tool_name", "result_field")
    @classmethod
    def require_non_blank_calc_fields(cls, value: str) -> str:
        return _require_non_blank(value, "calculator provenance field")

    @field_validator("rule_id")
    @classmethod
    def require_non_blank_rule_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_non_blank(value, "rule_id")


class DecisionRuleRef(_StrictProvenanceModel):
    """Provenance pointing to one deterministic Week-6 DecisionRule evaluation output."""

    ref_type: Literal["decision_rule"] = "decision_rule"
    rule_id: str = Field(pattern=r"^DS_[A-Z0-9_]{2,77}$")
    rule_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    application_id: str = Field(pattern=r"^APP-\d{3}$")


ProvenanceRef = Annotated[
    UserMessageRef | UserDocumentRef | CanonicalLawRef | CalculatorRef | DecisionRuleRef,
    Field(discriminator="ref_type"),
]

_REF_TYPE_TO_DOMAIN: dict[str, ProvenanceTrustDomain] = {
    "user_message": ProvenanceTrustDomain.UNTRUSTED_USER,
    "user_document": ProvenanceTrustDomain.UNTRUSTED_USER,
    "canonical_law": ProvenanceTrustDomain.TRUSTED_CANONICAL_LAW,
    "calculator": ProvenanceTrustDomain.DETERMINISTIC_TOOL,
    "decision_rule": ProvenanceTrustDomain.DETERMINISTIC_RULE,
}


def provenance_trust_domain(ref: ProvenanceRef) -> ProvenanceTrustDomain:
    """Return the trust domain governing one discriminated ProvenanceRef."""
    return _REF_TYPE_TO_DOMAIN[ref.ref_type]


class ProvenanceValidationIssue(_StrictProvenanceModel):
    """Sanitized provenance defect attached to one claim verification outcome."""

    claim_id: str = Field(min_length=1, max_length=80)
    ref_index: int = Field(ge=0)
    ref_type: str = Field(min_length=1, max_length=40)
    reason_code: str = Field(min_length=1, max_length=80)
    detail: str = Field(min_length=1, max_length=300)
