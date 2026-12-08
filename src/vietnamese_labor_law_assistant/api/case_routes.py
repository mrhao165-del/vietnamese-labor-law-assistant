"""Thin FastAPI router exposing persistent Week-9 Case Memory endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseStatus,
    FactRevisionSourceType,
    IncomingCaseFact,
)
from vietnamese_labor_law_assistant.decision_support.models import SourceSpan

from .case_models import (
    CaseCreateRequest,
    CaseDetailResponse,
    CaseFactCorrectionRequest,
    CaseFactCorrectionResponse,
    CaseFactRevisionResponse,
    CaseResponse,
    CaseTimelineResponse,
    FactConflictGroupResponse,
)
from .case_repository import (
    CaseNotFoundError,
    CaseOwnershipError,
    CaseRepository,
    CaseRepositoryError,
    CaseValidationError,
)
from .dependencies import resolve_case_repository
from .security import resolve_request_owner


def _map_case_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CaseNotFoundError):
        code = "CONVERSATION_NOT_FOUND" if "conversation" in str(exc).lower() else "CASE_NOT_FOUND"
        return HTTPException(status_code=404, detail=code)
    if isinstance(exc, CaseOwnershipError):
        return HTTPException(status_code=403, detail="CASE_OWNERSHIP_FORBIDDEN")
    if isinstance(exc, CaseValidationError):
        return HTTPException(status_code=422, detail="INVALID_CASE_PAYLOAD")
    return HTTPException(status_code=503, detail="CASE_MEMORY_UNAVAILABLE")


def _correction_to_incoming_fact(payload: CaseFactCorrectionRequest) -> IncomingCaseFact:
    source_ref = payload.source_ref or f"user_message:correction_{uuid.uuid4().hex[:12]}"
    if payload.source_text is not None:
        start = payload.source_text.find(payload.raw_value)
        if start == -1:
            raise CaseValidationError("raw_value must occur literally inside source_text")
        span = SourceSpan(
            start_offset=start,
            end_offset=start + len(payload.raw_value),
            text=payload.raw_value,
        )
    else:
        span = SourceSpan(start_offset=0, end_offset=len(payload.raw_value), text=payload.raw_value)
    try:
        return IncomingCaseFact(
            fact_id=f"CF-CORR-{uuid.uuid4().hex[:8]}",
            fact_key=payload.fact_key,
            fact_type=payload.fact_type,
            raw_value=payload.raw_value,
            normalized_value=payload.normalized_value,
            assertion_mode=payload.assertion_mode,
            source_type=FactRevisionSourceType.USER_MESSAGE,
            source_ref=source_ref,
            source_span=span,
        )
    except ValueError as exc:
        raise CaseValidationError(str(exc)) from exc


def create_case_router() -> APIRouter:
    """Build thin HTTP routes delegating all Case Memory rules to repository/domain layers."""
    router = APIRouter(prefix="/api/v1/cases", tags=["cases"])

    @router.post("", response_model=CaseResponse, status_code=201)
    def create_case(
        request: Request,
        payload: CaseCreateRequest,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> CaseResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.create_case(
                payload.title,
                owner_id=effective_owner,
                conversation_id=payload.conversation_id,
            )
        except (
            CaseNotFoundError,
            CaseOwnershipError,
            CaseValidationError,
            CaseRepositoryError,
        ) as exc:
            raise _map_case_error(exc) from exc

    @router.get("", response_model=list[CaseResponse])
    def list_cases(
        request: Request,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        status: Annotated[CaseStatus | None, Query()] = None,
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> list[CaseResponse]:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.list_cases(limit=limit, status=status, owner_id=effective_owner)
        except (CaseOwnershipError, CaseValidationError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc

    @router.get("/{case_id}", response_model=CaseDetailResponse)
    def get_case(
        request: Request,
        case_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> CaseDetailResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.get_case_detail(case_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc

    @router.get("/{case_id}/timeline", response_model=CaseTimelineResponse)
    def get_case_timeline(
        request: Request,
        case_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> CaseTimelineResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.get_case_timeline(case_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc

    @router.get("/{case_id}/facts", response_model=list[CaseFactRevisionResponse])
    def get_case_facts(
        request: Request,
        case_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        active_only: Annotated[bool, Query()] = False,
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> list[CaseFactRevisionResponse]:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            revs = case_repo.list_fact_revisions(
                case_id, active_only=active_only, owner_id=effective_owner
            )
            return [CaseFactRevisionResponse.from_domain(item) for item in revs]
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc

    @router.post("/{case_id}/facts/correct", response_model=CaseFactCorrectionResponse)
    def correct_case_fact(
        request: Request,
        case_id: str,
        payload: CaseFactCorrectionRequest,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> CaseFactCorrectionResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            incoming = _correction_to_incoming_fact(payload)
            merged = case_repo.append_fact_revisions(
                case_id,
                [incoming],
                explicit_correction=True,
                target_supersedes_revision_id=payload.supersedes_revision_id,
                target_conflict_group_id=payload.conflict_group_id,
                owner_id=effective_owner,
            )
            return CaseFactCorrectionResponse(
                case_id=case_id,
                appended_revisions=[
                    CaseFactRevisionResponse.from_domain(item) for item in merged.new_revisions
                ],
                active_revisions=[
                    CaseFactRevisionResponse.from_domain(item) for item in merged.active_revisions
                ],
                open_conflicts=[
                    FactConflictGroupResponse.from_domain(item) for item in merged.open_conflicts
                ],
            )
        except (
            CaseNotFoundError,
            CaseOwnershipError,
            CaseValidationError,
            CaseRepositoryError,
        ) as exc:
            raise _map_case_error(exc) from exc

    @router.post("/{case_id}/conversations/{conversation_id}", status_code=204)
    def link_case_conversation(
        request: Request,
        case_id: str,
        conversation_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> None:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            case_repo.link_conversation(case_id, conversation_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc

    @router.delete("/{case_id}", status_code=204)
    def delete_case(
        request: Request,
        case_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> None:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            deleted: Any = case_repo.delete_case(case_id, owner_id=effective_owner)
        except (CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_case_error(exc) from exc
        if not deleted.deleted:
            raise HTTPException(status_code=404, detail="CASE_NOT_FOUND")

    return router
