"""Strict Pydantic HTTP and persistence boundary contracts for Case Memory."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseFactRevision,
    CaseStatus,
    FactConflictGroup,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.models import NormalizedValue, SourceSpan
from vietnamese_labor_law_assistant.document_analysis.contract_extractor import (
    ExtractedContractClause,
)
from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentEvidence,
    DocumentFactPolicy,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import DEFAULT_CASE_DISCLAIMER_VI
from vietnamese_labor_law_assistant.guardrails.provenance import CanonicalLawRef, UserDocumentRef

_UUID_STORED_FILENAME_PATTERN = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.[a-z0-9]{1,10}$"
)
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class _StrictCaseApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseCreateRequest(_StrictCaseApiModel):
    """Create a persistent case optionally linked to an existing conversation."""

    title: str = Field(min_length=1, max_length=120)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("title")
    @classmethod
    def reject_blank_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("case title must not be blank")
        return stripped


class CaseResponse(_StrictCaseApiModel):
    """Public metadata for one Case Memory record."""

    id: str
    owner_id: str | None = None
    title: str
    status: CaseStatus
    created_at: str
    updated_at: str
    conversation_ids: list[str] = Field(default_factory=list)


class CaseFactRevisionResponse(_StrictCaseApiModel):
    """Serialized immutable revision from ``case_fact_revisions``."""

    revision_id: str
    case_id: str
    fact_id: str
    revision_number: int = Field(ge=1)
    fact_key: str
    fact_type: str
    raw_value: str
    normalized_value: NormalizedValue
    assertion_mode: AssertionMode
    verification_status: FactRevisionVerificationStatus
    source_type: FactRevisionSourceType
    source_ref: str
    source_span: SourceSpan
    supersedes_revision_id: str | None = None
    conflict_group_id: str | None = None
    created_at: str

    @classmethod
    def from_domain(cls, rev: CaseFactRevision) -> CaseFactRevisionResponse:
        return cls(
            revision_id=rev.revision_id,
            case_id=rev.case_id,
            fact_id=rev.fact_id,
            revision_number=rev.revision_number,
            fact_key=rev.fact_key,
            fact_type=rev.fact_type,
            raw_value=rev.raw_value,
            normalized_value=rev.normalized_value,
            assertion_mode=rev.assertion_mode,
            verification_status=rev.verification_status,
            source_type=rev.source_type,
            source_ref=rev.source_ref,
            source_span=rev.source_span,
            supersedes_revision_id=rev.supersedes_revision_id,
            conflict_group_id=rev.conflict_group_id,
            created_at=rev.created_at,
        )


class FactConflictGroupResponse(_StrictCaseApiModel):
    """Disputed fact group summary exposed over Case Memory APIs."""

    conflict_group_id: str
    fact_key: str
    revisions: list[CaseFactRevisionResponse]
    distinct_values: list[NormalizedValue]
    resolved: bool
    resolved_by_revision_id: str | None = None

    @classmethod
    def from_domain(cls, group: FactConflictGroup) -> FactConflictGroupResponse:
        return cls(
            conflict_group_id=group.conflict_group_id,
            fact_key=group.fact_key,
            revisions=[CaseFactRevisionResponse.from_domain(r) for r in group.revisions],
            distinct_values=list(group.distinct_values),
            resolved=group.resolved,
            resolved_by_revision_id=group.resolved_by_revision_id,
        )


class CaseFactCorrectionRequest(_StrictCaseApiModel):
    """Explicit user correction resolving a conflict or superseding an active revision."""

    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    raw_value: str = Field(min_length=1, max_length=2000)
    normalized_value: NormalizedValue
    fact_type: str = Field(default="TEXT", pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT
    source_text: str | None = Field(default=None, min_length=1, max_length=16000)
    source_ref: str | None = Field(default=None, pattern=r"^user_message:[A-Za-z0-9_-]{1,80}$")
    supersedes_revision_id: str | None = Field(default=None, min_length=1, max_length=80)
    conflict_group_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("raw_value")
    @classmethod
    def reject_blank_raw(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("raw_value must not be blank")
        return value

    @field_validator("normalized_value")
    @classmethod
    def validate_normalized(cls, value: NormalizedValue) -> NormalizedValue:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("normalized_value float must be finite")
        if isinstance(value, str) and not value.strip():
            raise ValueError("normalized_value string must not be blank")
        return value


class CaseFactCorrectionResponse(_StrictCaseApiModel):
    """Result after appending an explicit correction revision."""

    case_id: str
    appended_revisions: list[CaseFactRevisionResponse]
    active_revisions: list[CaseFactRevisionResponse]
    open_conflicts: list[FactConflictGroupResponse]


class CaseIssueSnapshotResponse(_StrictCaseApiModel):
    """Serialized issue snapshot from ``case_issue_snapshots``."""

    id: str
    case_id: str
    run_id: str
    issue_code: str
    status: Literal["CANDIDATE", "ACTIVE", "POSSIBLE", "RESOLVED_OUT", "UNSUPPORTED_SCOPE"]
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class CaseAnalysisRunResponse(_StrictCaseApiModel):
    """Serialized analysis run audit entry from ``case_analysis_runs``."""

    id: str
    case_id: str
    request_id: str
    status: str
    asked_fact_keys: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class CaseEventRecord(_StrictCaseApiModel):
    """Validated record stored in ``case_events`` (Timeline Week 10 ready)."""

    id: str = Field(min_length=1, max_length=80)
    case_id: str = Field(min_length=1, max_length=80)
    event_type: str = Field(min_length=1, max_length=80)
    date_value: str = Field(min_length=1, max_length=200)
    date_precision: Literal["EXACT", "MONTH", "YEAR", "RELATIVE", "UNKNOWN"]
    source_ref: str = Field(min_length=1, max_length=140)
    assertion_mode: AssertionMode
    verification_status: FactRevisionVerificationStatus
    conflict_group_id: str | None = Field(default=None, min_length=1, max_length=120)
    created_at: str = Field(min_length=1, max_length=64)


class CaseDocumentRecord(_StrictCaseApiModel):
    """Validated attachment metadata row in ``case_documents`` (Week 11 upload ready)."""

    id: str = Field(min_length=1, max_length=80)
    case_id: str = Field(min_length=1, max_length=80)
    owner_id: str | None = Field(default=None, min_length=1, max_length=120)
    stored_filename: str = Field(pattern=_UUID_STORED_FILENAME_PATTERN)
    display_name_sanitized: str = Field(min_length=1, max_length=255)
    media_type: str = Field(min_length=1, max_length=120)
    compressed_size_bytes: int = Field(ge=0)
    expanded_size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=_SHA256_PATTERN)
    extraction_quality: str = Field(min_length=1, max_length=64)
    retention_expires_at: str | None = Field(default=None, max_length=64)
    created_at: str = Field(min_length=1, max_length=64)

    @field_validator("display_name_sanitized")
    @classmethod
    def reject_path_separators(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or "/" in stripped or "\\" in stripped or ".." in stripped:
            raise ValueError("display_name_sanitized must not contain path traversal segments")
        return stripped


class CaseDeleteResult(_StrictCaseApiModel):
    """Cascade delete outcome including post-commit attachment cleanup status."""

    case_id: str
    deleted: bool
    cleaned_document_ids: list[str] = Field(default_factory=list)
    failed_document_ids: list[str] = Field(default_factory=list)


class CaseDetailResponse(_StrictCaseApiModel):
    """Aggregated Case Memory state returned by ``GET /api/v1/cases/{case_id}``."""

    case: CaseResponse
    active_facts: list[CaseFactRevisionResponse]
    revision_history: list[CaseFactRevisionResponse]
    open_conflicts: list[FactConflictGroupResponse]
    latest_issue_snapshots: list[CaseIssueSnapshotResponse]
    recent_runs: list[CaseAnalysisRunResponse]
    documents: list[CaseDocumentRecord]
    events: list[CaseEventRecord]


class TemporalConflictResponse(_StrictCaseApiModel):
    """Explicit temporal conflict returned by persistent timeline inspection."""

    conflict_group_id: str
    conflict_kind: str
    event_ids: list[str]
    event_types: list[str]
    reason_vi: str
    affected_fact_keys: list[str] = Field(default_factory=list)
    blocks_calculator: bool = True


class CaseTimelineResponse(_StrictCaseApiModel):
    """Persistent Legal Timeline with precision grades, calculator gates, and conflicts."""

    case_id: str
    events: list[CaseEventRecord]
    conflicts: list[TemporalConflictResponse]
    calculator_ready_dates: dict[str, str] = Field(default_factory=dict)
    blocked_event_types: list[str] = Field(default_factory=list)


class AttachmentCleanupHook(Protocol):
    """Post-commit storage hook deleting physical attachment files when a case is deleted."""

    def delete_attachments(self, documents: Sequence[CaseDocumentRecord]) -> tuple[str, ...]: ...


class DocumentDeleteResult(_StrictCaseApiModel):
    """Delete outcome for a single case document including physical file cleanup status."""

    case_id: str
    document_id: str
    deleted: bool
    attachment_cleaned: bool = False


class DocumentUploadResponse(_StrictCaseApiModel):
    """Structured Week-11 response returned after secure document upload and analysis."""

    document: CaseDocumentRecord
    fact_policy: DocumentFactPolicy
    page_count: int | None = None
    scan_only_pages: list[int] = Field(default_factory=list)
    ocr_attempted: Literal[False] = False
    evidences: list[DocumentEvidence] = Field(default_factory=list)
    user_document_refs: list[UserDocumentRef] = Field(default_factory=list)
    prompt_injection_signals: list[str] = Field(default_factory=list)
    warnings_vi: list[str] = Field(default_factory=list)
    parse_latency_ms: float


class ContractComparisonFindingResponse(_StrictCaseApiModel):
    """Disjoint USER_DOCUMENT vs CANONICAL_LAW comparison finding returned over HTTP."""

    finding_id: str
    topic: str
    status: str
    contract_clause_summary_vi: str
    statutory_rule_summary_vi: str
    comparison_summary_vi: str
    contract_refs: list[UserDocumentRef] = Field(default_factory=list)
    law_refs: list[CanonicalLawRef] = Field(default_factory=list)
    calculator_tool: str | None = None
    calculator_rule_id: str | None = None
    calculator_values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    caveats_vi: list[str] = Field(default_factory=list)


class DocumentAnalysisDetailResponse(_StrictCaseApiModel):
    """Week-12 inspection response separating USER_DOCUMENT clauses from CANONICAL_LAW."""

    document: CaseDocumentRecord
    fact_policy: DocumentFactPolicy
    page_count: int | None = None
    scan_only_pages: list[int] = Field(default_factory=list)
    ocr_attempted: Literal[False] = False
    evidences: list[DocumentEvidence] = Field(default_factory=list)
    user_document_refs: list[UserDocumentRef] = Field(default_factory=list)
    extracted_clauses: list[ExtractedContractClause] = Field(default_factory=list)
    comparison_allowed: bool = False
    contract_comparisons: list[ContractComparisonFindingResponse] = Field(default_factory=list)
    conflation_count: int = Field(default=0, ge=0)
    guardrail_status: str | None = None
    prompt_injection_signals: list[str] = Field(default_factory=list)
    warnings_vi: list[str] = Field(default_factory=list)
    disclaimer_vi: str = DEFAULT_CASE_DISCLAIMER_VI
