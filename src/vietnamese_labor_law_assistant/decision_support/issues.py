"""Preliminary case-issue allowlist and Week-4 refined-issue contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictIssueModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IssueCode(StrEnum):
    """Stable labels for possibly relevant issues, never legal conclusions."""

    CONTRACT_TERM = "CONTRACT_TERM"
    EMPLOYEE_UNILATERAL_TERMINATION = "EMPLOYEE_UNILATERAL_TERMINATION"


class RefinedIssueStatus(StrEnum):
    """Post-intake classification after deterministic fact-sufficiency checks."""

    ACTIVE = "ACTIVE"
    POSSIBLE = "POSSIBLE"
    RESOLVED_OUT = "RESOLVED_OUT"
    UNSUPPORTED_SCOPE = "UNSUPPORTED_SCOPE"


class RefinedIssue(_StrictIssueModel):
    """Typed status of one candidate issue backed by explicit facts or missing-key reasons."""

    issue_code: IssueCode
    status: RefinedIssueStatus
    supporting_fact_ids: tuple[str, ...] = ()
    missing_fact_keys: tuple[str, ...] = ()
    rationale_code: str = Field(min_length=1, max_length=80)


class PlannedEvidenceItem(_StrictIssueModel):
    """Legal provision reference queued for retrieval in v1.2 (not executed in v1.1)."""

    evidence_id: str = Field(min_length=1)
    issue_code: IssueCode
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    canonical_chunk_ids: tuple[str, ...] = Field(min_length=1)
    required: bool = True
    description_vi: str = Field(min_length=1)


class PlannedCalculatorItem(_StrictIssueModel):
    """Calculator dependency queued for execution in v1.2 (not executed in v1.1)."""

    issue_code: IssueCode
    tool_name: Literal["calculate_notice_period", "calculate_contract_duration"]
    required_fact_keys: tuple[str, ...] = Field(min_length=1)
    optional_fact_keys: tuple[str, ...] = ()


class EvidenceRequestSkeleton(_StrictIssueModel):
    """Week-4 non-conclusive output listing verified preconditions and deferred evidence targets."""

    active_issue_codes: tuple[IssueCode, ...] = ()
    evidence_items: tuple[PlannedEvidenceItem, ...] = ()
    calculator_items: tuple[PlannedCalculatorItem, ...] = ()
    scope_caveats: tuple[str, ...] = ()
    execution_deferred_reason: str = "EVIDENCE_RETRIEVAL_PENDING_V1_2"
