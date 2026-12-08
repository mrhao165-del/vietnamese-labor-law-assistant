"""Typed inputs and outputs for the fail-closed guardrail."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .enums import ReasonCode, VerificationStatus


class LegalReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    article: int = Field(gt=0)
    clause: int | None = Field(default=None, gt=0)
    point: str | None = Field(default=None, min_length=1, max_length=8)


class EvidenceContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(min_length=1)
    content: str = Field(min_length=1)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = None
    point_labels: list[str] = Field(default_factory=list)
    document_id: str | None = None
    document_version_id: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    version_status: Literal["EFFECTIVE", "SUPERSEDED", "DRAFT", "PARTIALLY_AMENDED"] | None = None
    source_kind: str = "retrieval"
    origin_call_ids: list[str] = Field(default_factory=list)
    origin_tool_names: list[str] = Field(default_factory=list)
    target_article_numbers: list[int] = Field(default_factory=list)


class AtomicClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1200)
    cited_context_ids: list[str] = Field(default_factory=list, max_length=20)
    legal_references: list[LegalReference] = Field(default_factory=list, max_length=20)
    parse_inline_references: bool = True
    target_article_number: int | None = Field(default=None, gt=0)


class ClaimVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str
    status: VerificationStatus
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    score: float | None = Field(default=None, ge=0, le=1)


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: VerificationStatus
    claims: list[ClaimVerification] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
