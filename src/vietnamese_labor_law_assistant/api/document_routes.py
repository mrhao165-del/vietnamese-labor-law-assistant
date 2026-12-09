"""Thin FastAPI router exposing untrusted Week-11 case document upload and management."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from typing import Annotated

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile

from vietnamese_labor_law_assistant.decision_support.contract_comparison import (
    compare_contract_with_labor_law,
)
from vietnamese_labor_law_assistant.document_analysis.models import UploadRejectionCode
from vietnamese_labor_law_assistant.document_analysis.provenance import (
    build_guardrail_document_artifacts,
)
from vietnamese_labor_law_assistant.document_analysis.security import DocumentSecurityError
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService

from .case_models import (
    CaseDocumentRecord,
    ContractComparisonFindingResponse,
    DocumentAnalysisDetailResponse,
    DocumentUploadResponse,
)
from .case_repository import (
    CaseNotFoundError,
    CaseOwnershipError,
    CaseRepository,
    CaseRepositoryError,
    CaseValidationError,
)
from .dependencies import resolve_case_repository, resolve_document_analysis_service
from .rate_limit import AsyncConcurrencyGuard
from .security import resolve_request_owner

_STREAM_READ_BYTES = 65536

_REJECTION_HTTP_STATUS: dict[UploadRejectionCode, int] = {
    UploadRejectionCode.PATH_TRAVERSAL_REJECTED: 400,
    UploadRejectionCode.INVALID_STORAGE_PATH: 400,
    UploadRejectionCode.PUBLIC_UPLOAD_DISABLED: 403,
    UploadRejectionCode.FILE_TOO_LARGE: 413,
    UploadRejectionCode.ARCHIVE_EXPANSION_LIMIT_EXCEEDED: 413,
    UploadRejectionCode.UNSUPPORTED_FILE_TYPE: 415,
    UploadRejectionCode.FILE_SIGNATURE_MISMATCH: 415,
    UploadRejectionCode.MALFORMED_DOCUMENT: 422,
    UploadRejectionCode.ENCRYPTED_DOCUMENT: 422,
    UploadRejectionCode.EMPTY_DOCUMENT: 422,
    UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT: 504,
}


def _map_document_repo_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CaseNotFoundError):
        code = "DOCUMENT_NOT_FOUND" if "document" in str(exc).lower() else "CASE_NOT_FOUND"
        return HTTPException(status_code=404, detail=code)
    if isinstance(exc, CaseOwnershipError):
        return HTTPException(status_code=403, detail="CASE_OWNERSHIP_FORBIDDEN")
    if isinstance(exc, CaseValidationError):
        return HTTPException(status_code=422, detail="INVALID_CASE_PAYLOAD")
    return HTTPException(status_code=503, detail="CASE_MEMORY_UNAVAILABLE")


def _map_security_error(exc: DocumentSecurityError) -> HTTPException:
    status_code = _REJECTION_HTTP_STATUS.get(exc.code, 400)
    return HTTPException(status_code=status_code, detail=exc.code.value)


async def _read_bounded_upload_bytes(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await upload.read(_STREAM_READ_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=UploadRejectionCode.FILE_TOO_LARGE.value,
                )
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        await upload.close()


def create_document_router() -> APIRouter:
    """Build thin HTTP routes delegating upload controls to document_analysis and persistence."""
    router = APIRouter(prefix="/api/v1/cases/{case_id}/documents", tags=["documents"])

    @router.post("", response_model=DocumentUploadResponse, status_code=201)
    async def upload_case_document(
        request: Request,
        case_id: str,
        file: Annotated[UploadFile, File()],
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        doc_service: Annotated[DocumentAnalysisService, Depends(resolve_document_analysis_service)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> DocumentUploadResponse:
        public_upload_allowed = bool(
            getattr(request.app.state, "document_public_upload_enabled", False)
        )
        if case_repo.deployment_profile == "public" and not public_upload_allowed:
            await file.close()
            raise HTTPException(
                status_code=403,
                detail=UploadRejectionCode.PUBLIC_UPLOAD_DISABLED.value,
            )
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            case_repo.get_case(case_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            await file.close()
            raise _map_document_repo_error(exc) from exc

        raw_bytes = await _read_bounded_upload_bytes(file, doc_service.policy.max_compressed_bytes)

        guard = getattr(request.app.state, "concurrency_guard", None)
        async with AsyncExitStack() as stack:
            if isinstance(guard, AsyncConcurrencyGuard):
                await stack.enter_async_context(guard.acquire())
            try:
                parsed = await asyncio.to_thread(
                    doc_service.ingest_and_parse,
                    case_id=case_id,
                    filename=file.filename,
                    content_type=file.content_type,
                    raw_bytes=raw_bytes,
                    owner_id=effective_owner,
                )
            except DocumentSecurityError as exc:
                raise _map_security_error(exc) from exc

        try:
            record = CaseDocumentRecord(
                id=parsed.document_id,
                case_id=case_id,
                owner_id=effective_owner,
                stored_filename=parsed.stored_filename,
                display_name_sanitized=parsed.display_name_sanitized,
                media_type=parsed.media_type,
                compressed_size_bytes=parsed.compressed_size_bytes,
                expanded_size_bytes=parsed.expanded_size_bytes,
                sha256=parsed.sha256,
                extraction_quality=parsed.extraction_quality.value,
                retention_expires_at=parsed.retention_expires_at,
                created_at=parsed.created_at,
            )
            stored_record = case_repo.register_document(case_id, record, owner_id=effective_owner)
            user_refs, _ = build_guardrail_document_artifacts(parsed)
            return DocumentUploadResponse(
                document=stored_record,
                fact_policy=parsed.fact_policy,
                page_count=parsed.page_count,
                scan_only_pages=list(parsed.scan_only_pages),
                ocr_attempted=parsed.ocr_attempted,
                evidences=list(parsed.evidences),
                user_document_refs=list(user_refs),
                prompt_injection_signals=list(parsed.prompt_injection_signals),
                warnings_vi=list(parsed.warnings_vi),
                parse_latency_ms=parsed.parse_latency_ms,
            )
        except (
            CaseNotFoundError,
            CaseOwnershipError,
            CaseValidationError,
            CaseRepositoryError,
        ) as exc:
            doc_service.delete_stored_artifact(parsed.stored_filename)
            raise _map_document_repo_error(exc) from exc
        except Exception:
            doc_service.delete_stored_artifact(parsed.stored_filename)
            raise

    @router.get("", response_model=list[CaseDocumentRecord])
    def list_case_documents(
        request: Request,
        case_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> list[CaseDocumentRecord]:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.list_documents(case_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_document_repo_error(exc) from exc

    @router.get("/{document_id}", response_model=CaseDocumentRecord)
    def get_case_document(
        request: Request,
        case_id: str,
        document_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> CaseDocumentRecord:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return case_repo.get_document(case_id, document_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_document_repo_error(exc) from exc

    @router.get("/{document_id}/analysis", response_model=DocumentAnalysisDetailResponse)
    async def get_case_document_analysis(
        request: Request,
        case_id: str,
        document_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        doc_service: Annotated[DocumentAnalysisService, Depends(resolve_document_analysis_service)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> DocumentAnalysisDetailResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            doc_rec = case_repo.get_document(case_id, document_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_document_repo_error(exc) from exc

        try:
            parsed = await asyncio.to_thread(
                doc_service.reparse_stored_document,
                document_id=doc_rec.id,
                case_id=doc_rec.case_id,
                stored_filename=doc_rec.stored_filename,
                display_name_sanitized=doc_rec.display_name_sanitized,
                media_type=doc_rec.media_type,
                compressed_size_bytes=doc_rec.compressed_size_bytes,
                expanded_size_bytes=doc_rec.expanded_size_bytes,
                sha256=doc_rec.sha256,
                created_at=doc_rec.created_at,
                retention_expires_at=doc_rec.retention_expires_at,
                owner_id=doc_rec.owner_id,
            )
        except DocumentSecurityError as exc:
            raise _map_security_error(exc) from exc

        extraction = doc_service.extract_contract_clauses(parsed)
        comparison = compare_contract_with_labor_law(parsed, extraction)
        user_refs, _ = build_guardrail_document_artifacts(parsed)
        return DocumentAnalysisDetailResponse(
            document=doc_rec,
            fact_policy=parsed.fact_policy,
            page_count=parsed.page_count,
            scan_only_pages=list(parsed.scan_only_pages),
            ocr_attempted=parsed.ocr_attempted,
            evidences=list(parsed.evidences),
            user_document_refs=list(user_refs),
            extracted_clauses=list(extraction.clauses),
            comparison_allowed=comparison.comparison_allowed,
            contract_comparisons=[
                ContractComparisonFindingResponse(
                    finding_id=item.finding_id,
                    topic=item.topic,
                    status=item.status.value,
                    contract_clause_summary_vi=item.contract_clause_summary_vi,
                    statutory_rule_summary_vi=item.statutory_rule_summary_vi,
                    comparison_summary_vi=item.comparison_summary_vi,
                    contract_refs=list(item.contract_refs),
                    law_refs=list(item.law_refs),
                    calculator_tool=item.calculator_tool,
                    calculator_rule_id=item.calculator_rule_id,
                    calculator_values=dict(item.calculator_values),
                    caveats_vi=list(item.caveats_vi),
                )
                for item in comparison.findings
            ],
            conflation_count=len(comparison.conflation_issues),
            guardrail_status=(
                comparison.guardrail_result.status.value
                if comparison.guardrail_result is not None
                else None
            ),
            prompt_injection_signals=list(parsed.prompt_injection_signals),
            warnings_vi=list(comparison.warnings_vi),
            disclaimer_vi=comparison.disclaimer_vi,
        )

    @router.delete("/{document_id}", status_code=204)
    def delete_case_document(
        request: Request,
        case_id: str,
        document_id: str,
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> None:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            deleted = case_repo.delete_document(case_id, document_id, owner_id=effective_owner)
        except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError) as exc:
            raise _map_document_repo_error(exc) from exc
        if not deleted.deleted:
            raise HTTPException(status_code=404, detail="DOCUMENT_NOT_FOUND")

    return router
