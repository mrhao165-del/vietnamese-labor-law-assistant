"""FastAPI application factory and production-safe exception responses."""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol, cast

import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantService
from vietnamese_labor_law_assistant.common.logging import (
    configure_logging,
    hash_text_sha256,
    question_preview,
)
from vietnamese_labor_law_assistant.common.settings import Settings, get_settings
from vietnamese_labor_law_assistant.common.telemetry import RequestTelemetryEvent
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseStatus,
    project_active_intake_result,
)
from vietnamese_labor_law_assistant.decision_support.contract_comparison import (
    build_document_source_records_for_case,
    compare_contract_with_labor_law,
)
from vietnamese_labor_law_assistant.decision_support.models import CandidateIssue, CaseFact
from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentSecurityPolicy,
    ParsedUserDocument,
)
from vietnamese_labor_law_assistant.document_analysis.security import DocumentSecurityError
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService
from vietnamese_labor_law_assistant.generation.models import (
    ErrorResponse,
    QueryRequest,
    QueryResponse,
)
from vietnamese_labor_law_assistant.generation.service import RagService
from vietnamese_labor_law_assistant.guardrails.source_registry import (
    CanonicalSourceRegistry,
    SourceRegistryError,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import DocumentSourceRecord
from vietnamese_labor_law_assistant.retrieval.errors import RetrievalError
from vietnamese_labor_law_assistant.retrieval.models import SearchRequest
from vietnamese_labor_law_assistant.retrieval.service import LegalRetriever

from .case_models import CaseResponse, ContractComparisonFindingResponse
from .case_repository import (
    CaseNotFoundError,
    CaseOwnershipError,
    CaseRepository,
    CaseRepositoryError,
    CaseValidationError,
)
from .case_routes import create_case_router
from .chat_models import (
    AttachedDocumentSummaryResponse,
    ChatRequest,
    ChatResponse,
    ConversationCreateRequest,
    ConversationResponse,
    FeedbackRequest,
    MessageResponse,
)
from .conversation_repository import (
    ConversationOwnershipError,
    ConversationRepository,
    ConversationRepositoryError,
)
from .dependencies import (
    ensure_supported_production_retrieval_mode,
    get_assistant_service,
    get_guardrail_semantic_scorer,
    get_legal_retriever,
    get_rag_service,
    get_store,
    readiness,
    resolve_case_repository,
    resolve_conversation_repository,
    resolve_document_analysis_service,
)
from .document_routes import create_document_router
from .public_mapper import (
    case_summary_for,
    citations_for,
    previously_asked_fact_keys_from_messages,
    public_answer,
    public_message_content,
    tool_trace_for,
    verification_code,
    verification_for,
)
from .rate_limit import (
    AsyncConcurrencyGuard,
    ServerOverloadedError,
    SlidingWindowRateLimiter,
    classify_rate_limit_bucket,
)
from .security import (
    AuthenticationError,
    extract_bearer_token,
    normalize_owner_header,
    resolve_request_owner,
    verify_hs256_jwt,
)


def _error(
    request_id: str,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> ErrorResponse:
    return ErrorResponse(
        request_id=request_id,
        error_code=code,
        message=message,
        retryable=retryable,
        details=details,
        timestamp=datetime.now(UTC).isoformat(),
    )


class SemanticScorerLifecycle(Protocol):
    @property
    def is_ready(self) -> bool: ...

    def warmup(self) -> None: ...


def _http_for_case_repo_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CaseNotFoundError):
        return HTTPException(status_code=404, detail="CASE_NOT_FOUND")
    if isinstance(exc, CaseOwnershipError):
        return HTTPException(status_code=403, detail="CASE_OWNERSHIP_FORBIDDEN")
    if isinstance(exc, CaseValidationError):
        return HTTPException(status_code=422, detail="INVALID_CASE_PAYLOAD")
    return HTTPException(status_code=503, detail="CASE_MEMORY_UNAVAILABLE")


def _load_active_case_context(
    case_repo: CaseRepository,
    *,
    requested_case_id: str | None,
    conversation_id: str | None,
    owner_id: str | None,
) -> tuple[
    CaseResponse | None,
    tuple[CaseFact, ...],
    tuple[CandidateIssue, ...],
    dict[str, str],
    frozenset[str],
]:
    try:
        active_case: CaseResponse | None = None
        if requested_case_id is not None:
            active_case = case_repo.get_case(requested_case_id, owner_id=owner_id)
        elif conversation_id is not None:
            active_case = case_repo.find_case_for_conversation(conversation_id, owner_id=owner_id)
        if active_case is None:
            return None, (), (), {}, frozenset()
        active_revs = case_repo.list_fact_revisions(
            active_case.id, active_only=True, owner_id=owner_id
        )
        prior_issues = case_repo.latest_candidate_issues(active_case.id, owner_id=owner_id)
        prior_intake = project_active_intake_result(active_revs, ())
        source_texts = case_repo.load_source_texts_by_ref(active_case.id, owner_id=owner_id)
        case_asked = case_repo.list_asked_fact_keys(active_case.id, owner_id=owner_id)
        return active_case, tuple(prior_intake.facts), prior_issues, source_texts, case_asked
    except (CaseNotFoundError, CaseOwnershipError, CaseValidationError, CaseRepositoryError) as exc:
        raise _http_for_case_repo_error(exc) from exc


def _load_case_document_context(
    case_repo: CaseRepository,
    doc_service: DocumentAnalysisService,
    *,
    active_case: CaseResponse | None,
    owner_id: str | None,
) -> tuple[
    tuple[DocumentSourceRecord, ...],
    list[AttachedDocumentSummaryResponse],
    list[ContractComparisonFindingResponse],
]:
    if active_case is None:
        return (), [], []
    try:
        doc_rows = case_repo.list_documents(active_case.id, owner_id=owner_id)
    except (CaseNotFoundError, CaseOwnershipError, CaseRepositoryError):
        return (), [], []
    if not doc_rows:
        return (), [], []

    parsed_docs: list[ParsedUserDocument] = []
    summaries: list[AttachedDocumentSummaryResponse] = []
    comparisons: list[ContractComparisonFindingResponse] = []
    for doc_rec in doc_rows:
        try:
            parsed = doc_service.reparse_stored_document(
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
        except DocumentSecurityError:
            summaries.append(
                AttachedDocumentSummaryResponse(
                    document_id=doc_rec.id,
                    display_name_sanitized=doc_rec.display_name_sanitized,
                    extraction_quality=doc_rec.extraction_quality,
                    comparison_allowed=False,
                    clause_count=0,
                )
            )
            continue
        parsed_docs.append(parsed)
        extraction = doc_service.extract_contract_clauses(parsed)
        comparison = compare_contract_with_labor_law(parsed, extraction)
        summaries.append(
            AttachedDocumentSummaryResponse(
                document_id=doc_rec.id,
                display_name_sanitized=doc_rec.display_name_sanitized,
                extraction_quality=parsed.extraction_quality.value,
                comparison_allowed=comparison.comparison_allowed,
                clause_count=len(extraction.clauses),
            )
        )
        for item in comparison.findings:
            comparisons.append(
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
            )
    doc_records = build_document_source_records_for_case(parsed_docs)
    return doc_records, summaries, comparisons


def _build_assistant_run_kwargs(
    service: AssistantService,
    *,
    previously_asked: frozenset[str],
    prior_facts: Sequence[CaseFact],
    prior_candidate_issues: Sequence[CandidateIssue],
    source_texts_by_ref: Mapping[str, str],
    documents: Sequence[DocumentSourceRecord] = (),
) -> dict[str, Any]:
    run_sig = inspect.signature(service.run)
    has_varkw = any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in run_sig.parameters.values()
    )
    kwargs: dict[str, Any] = {"include_trace": True}
    optional_args: dict[str, Any] = {
        "previously_asked_fact_keys": previously_asked,
        "prior_facts": prior_facts,
        "prior_candidate_issues": prior_candidate_issues,
        "source_texts_by_ref": source_texts_by_ref,
        "documents": documents,
    }
    for name, value in optional_args.items():
        if value and (has_varkw or name in run_sig.parameters):
            kwargs[name] = value
    return kwargs


def _persist_case_turn(
    case_repo: CaseRepository,
    *,
    active_case: CaseResponse | None,
    conversation_id: str,
    question: str,
    request_id: str,
    final_status: str,
    case_analysis: Any,
    case_summary: Any,
    had_prior_context: bool,
    owner_id: str | None,
) -> str:
    try:
        if active_case is None:
            resolved_case = case_repo.create_case(
                question[:120],
                owner_id=owner_id,
                conversation_id=conversation_id,
            )
        else:
            case_repo.link_conversation(active_case.id, conversation_id, owner_id=owner_id)
            resolved_case = active_case

        facts_to_append = (
            case_analysis.turn_facts
            if (had_prior_context or case_analysis.turn_facts)
            else case_analysis.facts
        )
        if facts_to_append:
            case_repo.append_fact_revisions(resolved_case.id, facts_to_append, owner_id=owner_id)
        if case_analysis.timeline is not None and case_analysis.timeline.events:
            case_repo.sync_case_events(
                resolved_case.id, case_analysis.timeline.events, owner_id=owner_id
            )

        if case_analysis.status.value == "CLARIFICATION_REQUIRED":
            case_status = CaseStatus.CLARIFYING
        elif (
            case_analysis.guardrail_v2_result is not None
            or case_analysis.status.value == "EVIDENCE_SKELETON_READY"
        ):
            case_status = CaseStatus.ANALYZED
        else:
            case_status = CaseStatus.OPEN

        issue_snapshots: list[dict[str, Any]] = []
        if case_analysis.refined_issues:
            for item in case_analysis.refined_issues:
                issue_snapshots.append(
                    {
                        "issue_code": item.issue_code.value,
                        "status": item.status.value,
                        "payload": item.model_dump(mode="json"),
                    }
                )
        else:
            for candidate in case_analysis.candidate_issues:
                issue_snapshots.append(
                    {
                        "issue_code": candidate.issue_code.value,
                        "status": "CANDIDATE",
                        "payload": {},
                    }
                )

        asked_keys = (
            list(case_summary.fields_needed)
            if (case_summary is not None and final_status == "CLARIFICATION_REQUIRED")
            else []
        )
        case_repo.record_analysis_run(
            resolved_case.id,
            request_id=request_id,
            status=case_analysis.status.value,
            asked_fact_keys=asked_keys,
            summary=case_summary.model_dump(mode="json") if case_summary is not None else {},
            issue_snapshots=issue_snapshots,
            case_status=case_status,
            owner_id=owner_id,
        )
        return resolved_case.id
    except (CaseNotFoundError, CaseOwnershipError, CaseValidationError, CaseRepositoryError) as exc:
        raise _http_for_case_repo_error(exc) from exc


def create_app(
    settings: Settings | None = None,
    *,
    semantic_scorer: SemanticScorerLifecycle | None = None,
) -> FastAPI:
    """Create an override-friendly FastAPI MVP without loading BGE-M3 at import time."""
    active_settings = settings or get_settings()
    active_scorer = semantic_scorer or get_guardrail_semantic_scorer()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        configure_logging(active_settings)
        ConversationRepository(active_settings.app_db_path).initialize()
        if active_settings.guardrail_enabled:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(active_scorer.warmup),
                    timeout=active_settings.guardrail_semantic_timeout_seconds,
                )
            except (TimeoutError, RuntimeError, ValueError):
                # Keep liveness available for diagnostics; readiness and chat fail closed.
                pass
        yield

    app = FastAPI(title="Vietnamese Labor Law AI Assistant", version="0.2.0", lifespan=lifespan)
    rate_limiter = SlidingWindowRateLimiter(
        chat_limit=active_settings.public_rate_limit_chat_per_minute,
        upload_limit=active_settings.public_rate_limit_upload_per_minute,
        general_limit=active_settings.public_rate_limit_general_per_minute,
    )
    concurrency_guard = AsyncConcurrencyGuard(
        max_concurrent=active_settings.api_max_concurrent_heavy_requests,
        acquire_timeout_seconds=active_settings.api_overload_acquire_timeout_seconds,
    )
    app.state.settings = active_settings
    app.state.deployment_profile = active_settings.deployment_profile
    app.state.document_public_upload_enabled = active_settings.document_public_upload_enabled
    app.state.document_storage_root = active_settings.document_storage_root
    app.state.document_security_policy = DocumentSecurityPolicy.from_settings(active_settings)
    app.state.rate_limiter = rate_limiter
    app.state.concurrency_guard = concurrency_guard
    ensure_supported_production_retrieval_mode(active_settings)
    origins = [
        item.strip() for item in active_settings.cors_allowed_origins.split(",") if item.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Request-ID", "Authorization", "X-Owner-ID"],
    )

    @app.exception_handler(AuthenticationError)
    async def auth_error(request: Request, exc: AuthenticationError) -> JSONResponse:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        return JSONResponse(
            status_code=401,
            content=_error(
                request_id, exc.code, "Xác thực không hợp lệ hoặc đã hết hạn."
            ).model_dump(mode="json"),
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(ServerOverloadedError)
    async def overload_error(request: Request, exc: ServerOverloadedError) -> JSONResponse:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        return JSONResponse(
            status_code=503,
            content=_error(
                request_id,
                exc.code,
                "Hệ thống đang quá tải xử lý, vui lòng thử lại sau.",
                retryable=True,
                details={"retry_after_seconds": exc.retry_after_seconds},
            ).model_dump(mode="json"),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        code = str(exc.detail) if isinstance(exc.detail, str) else "HTTP_ERROR"
        return JSONResponse(
            status_code=exc.status_code,
            content=_error(request_id, code, "Yêu cầu không thể được xử lý.").model_dump(
                mode="json"
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        return JSONResponse(
            status_code=422,
            content=_error(
                request_id,
                "INVALID_QUERY",
                "Dữ liệu yêu cầu không hợp lệ.",
                details={"errors": jsonable_encoder(exc.errors())},
            ).model_dump(mode="json"),
        )

    @app.middleware("http")
    async def security_and_rate_limit(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/v1/"):
            return await call_next(request)

        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        if (
            active_settings.deployment_profile == "public"
            and active_settings.public_jwt_signing_key is not None
        ):
            try:
                token = extract_bearer_token(request.headers.get("Authorization"))
                principal = verify_hs256_jwt(
                    token,
                    secret=active_settings.public_jwt_signing_key.get_secret_value(),
                    issuer=active_settings.public_auth_issuer,
                    audience=active_settings.public_auth_audience,
                    clock_skew_seconds=active_settings.public_auth_clock_skew_seconds,
                )
                request.state.authenticated_owner_id = principal.sub
            except AuthenticationError as exc:
                return JSONResponse(
                    status_code=401,
                    content=_error(
                        request_id, exc.code, "Xác thực không hợp lệ hoặc đã hết hạn."
                    ).model_dump(mode="json"),
                    headers={"WWW-Authenticate": "Bearer"},
                )

        if active_settings.public_rate_limit_enabled:
            subject_key = (
                getattr(request.state, "authenticated_owner_id", None)
                or normalize_owner_header(request.headers.get("X-Owner-ID"))
                or (request.client.host if request.client is not None else "anonymous")
            )
            bucket = classify_rate_limit_bucket(request.method, path)
            decision = rate_limiter.check(bucket=bucket, key=str(subject_key))
            if not decision.allowed:
                return JSONResponse(
                    status_code=429,
                    content=_error(
                        request_id,
                        "RATE_LIMIT_EXCEEDED",
                        "Vượt quá giới hạn tần suất yêu cầu.",
                        retryable=True,
                        details={
                            "bucket": decision.bucket,
                            "limit": decision.limit,
                            "retry_after_seconds": decision.retry_after_seconds,
                        },
                    ).model_dump(mode="json"),
                    headers={"Retry-After": str(decision.retry_after_seconds)},
                )

        return await call_next(request)

    @app.middleware("http")
    async def request_logging(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        started = time.perf_counter()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        try:
            response = await call_next(request)
        except Exception as exc:
            structlog.get_logger(__name__).error(
                "api_request_failed",
                request_id=request_id,
                exception_type=type(exc).__name__,
            )
            response = JSONResponse(
                status_code=500,
                content=_error(request_id, "INTERNAL_ERROR", "Lỗi nội bộ máy chủ.").model_dump(
                    mode="json"
                ),
            )
        response.headers["X-Request-ID"] = request_id
        structlog.get_logger(__name__).info(
            "api_request_completed",
            request_id=request_id,
            path=request.url.path,
            latency_ms=(time.perf_counter() - started) * 1000,
            status=response.status_code,
        )
        structlog.contextvars.clear_contextvars()
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        checks = readiness(active_settings)
        checks["guardrail_semantic"] = (
            active_scorer.is_ready if active_settings.guardrail_enabled else True
        )
        try:
            ConversationRepository(active_settings.app_db_path).initialize()
            checks["runtime_database"] = True
        except ConversationRepositoryError:
            checks["runtime_database"] = False
        if active_settings.deployment_profile == "public":
            checks["public_auth_configured"] = active_settings.public_jwt_signing_key is not None
        ready_state = all(checks.values())
        return JSONResponse(
            status_code=200 if ready_state else 503,
            content={"ready": ready_state, "checks": checks},
        )

    app.include_router(create_case_router())
    app.include_router(create_document_router())

    @app.post(
        "/api/v1/chat", response_model=ChatResponse, responses={503: {"model": ErrorResponse}}
    )
    async def chat(
        request: Request,
        payload: ChatRequest,
        service: Annotated[AssistantService, Depends(get_assistant_service)],
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        case_repo: Annotated[CaseRepository, Depends(resolve_case_repository)],
        doc_service: Annotated[DocumentAnalysisService, Depends(resolve_document_analysis_service)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> ChatResponse:
        question = " ".join(payload.question.split())
        if not question:
            raise HTTPException(status_code=422, detail="INVALID_QUERY")
        effective_owner_id = resolve_request_owner(request, owner_id)
        if payload.conversation_id is not None:
            try:
                conversation = repository.ensure_conversation(
                    payload.conversation_id, question[:120], owner_id=effective_owner_id
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="CONVERSATION_NOT_FOUND") from exc
            except ConversationOwnershipError as exc:
                raise HTTPException(
                    status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN"
                ) from exc
        else:
            conversation = None
        active_case, prior_facts, prior_issues, source_texts_by_ref, case_asked = (
            _load_active_case_context(
                case_repo,
                requested_case_id=payload.case_id,
                conversation_id=conversation["id"] if conversation is not None else None,
                owner_id=effective_owner_id,
            )
        )
        doc_records, doc_summaries, doc_comparisons = await asyncio.to_thread(
            _load_case_document_context,
            case_repo,
            doc_service,
            active_case=active_case,
            owner_id=effective_owner_id,
        )
        # AssistantService selects the outer mode; direct QA stays owned by AgentService.
        try:
            conv_messages = (
                repository.messages(conversation["id"], owner_id=effective_owner_id)
                if conversation is not None
                else []
            )
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        previously_asked = previously_asked_fact_keys_from_messages(conv_messages) | case_asked
        run_kwargs = _build_assistant_run_kwargs(
            service,
            previously_asked=previously_asked,
            prior_facts=prior_facts,
            prior_candidate_issues=prior_issues,
            source_texts_by_ref=source_texts_by_ref,
            documents=doc_records,
        )
        async with concurrency_guard.acquire():
            assistant_result = await service.run(question, **run_kwargs)
        result = assistant_result.agent_result
        if result.workflow_verification.get("status") != "PASS":
            raise HTTPException(status_code=503, detail="AGENT_WORKFLOW_UNAVAILABLE")
        if (
            assistant_result.request_mode is not None
            and assistant_result.request_mode.value == "CASE_ANALYSIS"
            and active_settings.deployment_profile == "public"
            and not effective_owner_id
        ):
            raise HTTPException(status_code=403, detail="CASE_OWNERSHIP_FORBIDDEN")
        if conversation is None:
            try:
                conversation = repository.create_conversation(
                    question[:120], owner_id=effective_owner_id
                )
            except ConversationOwnershipError as exc:
                raise HTTPException(
                    status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN"
                ) from exc
        try:
            registry = CanonicalSourceRegistry(active_settings.guardrail_canonical_source_path)
            citations = citations_for(result, registry)
        except SourceRegistryError:
            citations = []
        verification = verification_for(result)
        warnings = list(verification.warnings) if verification else []
        answer_text = public_answer(result.answer, result.verification, result.status.value)
        machine_code = verification_code(result.verification)
        user_facing_message = answer_text if answer_text != result.answer else None
        public_route = (
            result.intent.value
            if result.intent
            else assistant_result.request_mode.value
            if assistant_result.request_mode
            else None
        )
        request_mode_literal = cast(
            Literal["DIRECT_QA", "CASE_ANALYSIS", "OUT_OF_SCOPE"] | None,
            assistant_result.request_mode.value
            if assistant_result.request_mode is not None
            else None,
        )
        request_mode_value = request_mode_literal
        case_summary = case_summary_for(assistant_result.case_analysis)
        if case_summary is not None and (doc_summaries or doc_comparisons):
            case_summary.attached_documents = doc_summaries
            case_summary.contract_comparisons = doc_comparisons
        if (
            assistant_result.case_analysis is not None
            and assistant_result.case_analysis.guardrail_v2_result is not None
        ):
            pipeline_version = "v1.2-case-decision-support"
        elif request_mode_value == "CASE_ANALYSIS":
            pipeline_version = "v1.1-case-intake-clarification"
        else:
            pipeline_version = "week11-agent-guardrail"
        user_metadata = (
            {"source_ref": f"user_message:{result.request_id}"}
            if request_mode_value == "CASE_ANALYSIS"
            else {}
        )
        try:
            user = repository.add_message(
                conversation["id"], "user", question, user_metadata, owner_id=effective_owner_id
            )
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        persisted_case_id: str | None = None
        if request_mode_value == "CASE_ANALYSIS" and assistant_result.case_analysis is not None:
            persisted_case_id = _persist_case_turn(
                case_repo,
                active_case=active_case,
                conversation_id=conversation["id"],
                question=question,
                request_id=result.request_id,
                final_status=result.status.value,
                case_analysis=assistant_result.case_analysis,
                case_summary=case_summary,
                had_prior_context=bool(prior_facts or prior_issues),
                owner_id=effective_owner_id,
            )
        metadata = {
            "router_decision": result.router_decision,
            "planned_tools": [item.value for item in result.planned_tools],
            "route": public_route,
            "request_mode": request_mode_value,
            "case_id": persisted_case_id,
            "case_summary": case_summary.model_dump(mode="json") if case_summary else None,
            "final_status": result.status.value,
            "citations": [item.model_dump(mode="json") for item in citations],
            "tool_trace": [item.model_dump(mode="json") for item in tool_trace_for(result)],
            "verification": verification.model_dump(mode="json") if verification else None,
            "warnings": warnings,
            "answer_text": answer_text,
            "verification_code": machine_code,
            "user_facing_message": user_facing_message,
            "request_id": result.request_id,
            "latency_ms": result.latency_ms,
            "pipeline_version": pipeline_version,
        }
        assistant = repository.add_message(
            conversation["id"], "assistant", answer_text, metadata, owner_id=effective_owner_id
        )
        case_analysis = assistant_result.case_analysis
        node_durations = (
            {str(k): round(float(v), 3) for k, v in case_analysis.telemetry.node_timings_ms.items()}
            if case_analysis is not None and case_analysis.telemetry is not None
            else {}
        )
        tool_durations: dict[str, float] = {}
        for trace in result.tool_trace:
            key = trace.tool_name.value
            tool_durations[key] = round(tool_durations.get(key, 0.0) + float(trace.latency_ms), 3)
        if not tool_durations and case_analysis is not None and case_analysis.telemetry is not None:
            tool_durations = {
                str(k): round(float(v), 3)
                for k, v in case_analysis.telemetry.tool_timings_ms.items()
            }
        telemetry_event = RequestTelemetryEvent(
            timestamp=datetime.now(UTC).isoformat(),
            request_id=result.request_id,
            case_id=persisted_case_id,
            request_mode=request_mode_value,
            route=public_route,
            intent=result.intent.value if result.intent else None,
            http_status=200,
            total_latency_ms=round(float(result.latency_ms), 3),
            node_durations_ms=node_durations,
            model_durations_ms={},
            tool_durations_ms=tool_durations,
            tool_count=len(result.tool_trace),
            tool_names=tuple(trace.tool_name.value for trace in result.tool_trace),
            tool_error_codes=tuple(
                trace.error_code for trace in result.tool_trace if trace.error_code
            ),
            llm_call_count=(
                case_analysis.telemetry.llm_call_count
                if case_analysis is not None and case_analysis.telemetry is not None
                else (1 if result.intent is not None else 0)
            ),
            structured_retry_count=0,
            clarification_count=1 if result.status.value == "CLARIFICATION_REQUIRED" else 0,
            guardrail_status=verification.status if verification is not None else machine_code,
            failure_code=(
                machine_code if machine_code and result.status.value != "WORKFLOW_VALID" else None
            ),
            question_sha256=hash_text_sha256(question, length=16),
        )
        telemetry_payload = telemetry_event.model_dump(mode="json")
        telemetry_name = str(telemetry_payload.pop("event"))
        telemetry_payload.pop("level", None)
        structlog.get_logger(__name__).info(telemetry_name, **telemetry_payload)
        return ChatResponse(
            request_id=result.request_id,
            conversation_id=conversation["id"],
            case_id=persisted_case_id,
            user_message_id=user["id"],
            assistant_message_id=assistant["id"],
            answer=answer_text,
            answer_text=answer_text,
            verification_code=machine_code,
            user_facing_message=user_facing_message,
            router_decision=result.router_decision,
            planned_tools=metadata["planned_tools"],
            route=metadata["route"],
            request_mode=request_mode_literal,
            case_summary=case_summary,
            final_status=result.status.value,
            citations=citations,
            tool_trace=tool_trace_for(result),
            verification=verification,
            warnings=warnings,
            latency_ms=result.latency_ms,
            pipeline_version=pipeline_version,
            created_at=assistant["created_at"],
        )

    @app.get("/api/v1/conversations", response_model=list[ConversationResponse])
    def conversations(
        request: Request,
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> list[ConversationResponse]:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            rows = repository.list_conversations(limit, owner_id=effective_owner)
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        return [ConversationResponse.model_validate(row) for row in rows]

    @app.post("/api/v1/conversations", response_model=ConversationResponse)
    def create_conversation(
        request: Request,
        payload: ConversationCreateRequest,
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> ConversationResponse:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            row = repository.create_conversation(payload.title.strip(), owner_id=effective_owner)
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        return ConversationResponse.model_validate(row)

    @app.get(
        "/api/v1/conversations/{conversation_id}/messages", response_model=list[MessageResponse]
    )
    def conversation_messages(
        request: Request,
        conversation_id: str,
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> list[MessageResponse]:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            return [
                MessageResponse.model_validate(
                    {
                        **{key: value for key, value in row.items() if key != "metadata_json"},
                        "content": public_message_content(row["content"], row.get("metadata", {})),
                    }
                )
                for row in repository.messages(conversation_id, owner_id=effective_owner)
            ]
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="CONVERSATION_NOT_FOUND") from exc
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc

    @app.delete("/api/v1/conversations/{conversation_id}", status_code=204)
    def delete_conversation(
        request: Request,
        conversation_id: str,
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> None:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            deleted = repository.delete_conversation(conversation_id, owner_id=effective_owner)
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="CONVERSATION_NOT_FOUND")

    @app.put("/api/v1/messages/{message_id}/feedback", status_code=204)
    def feedback(
        request: Request,
        message_id: str,
        payload: FeedbackRequest,
        repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
        owner_id: Annotated[str | None, Header(alias="X-Owner-ID")] = None,
    ) -> None:
        effective_owner = resolve_request_owner(request, owner_id)
        try:
            saved = repository.set_feedback(
                message_id,
                payload.value,
                payload.note.strip() if payload.note else None,
                owner_id=effective_owner,
            )
        except ConversationOwnershipError as exc:
            raise HTTPException(status_code=403, detail="CONVERSATION_OWNERSHIP_FORBIDDEN") from exc
        if not saved:
            raise HTTPException(status_code=404, detail="MESSAGE_NOT_FOUND")

    @app.post(
        "/api/v1/query", response_model=QueryResponse, responses={503: {"model": ErrorResponse}}
    )
    def query(
        payload: QueryRequest, service: Annotated[RagService, Depends(get_rag_service)]
    ) -> QueryResponse:
        if not active_settings.llm_configured:
            raise HTTPException(status_code=503, detail="LLM_NOT_CONFIGURED")
        logger = structlog.get_logger(__name__)
        logger.info(
            "api_request_started",
            question_preview=question_preview(payload.question),
            top_k=payload.top_k,
        )
        try:
            return service.query(payload.question, payload.top_k, payload.include_contexts)
        except RuntimeError as exc:
            code = str(exc)
            if code in {"LLM_NOT_CONFIGURED", "LLM_RESPONSE_INVALID"}:
                raise HTTPException(status_code=503, detail=code) from exc
            raise HTTPException(status_code=503, detail="QDRANT_UNAVAILABLE") from exc
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/rag/query", response_model=QueryResponse)
    def rag_query(
        payload: QueryRequest, service: Annotated[RagService, Depends(get_rag_service)]
    ) -> QueryResponse:
        """Backward-compatible explicit alias for the established RAG endpoint."""
        if not active_settings.llm_configured:
            raise HTTPException(status_code=503, detail="LLM_NOT_CONFIGURED")
        try:
            return service.query(payload.question, payload.top_k, payload.include_contexts)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="RETRIEVAL_OR_LLM_UNAVAILABLE") from exc

    @app.post("/api/v1/search")
    def search(
        payload: SearchRequest, retriever: Annotated[LegalRetriever, Depends(get_legal_retriever)]
    ) -> dict[str, Any]:
        """Direct legal retrieval without a language-model call."""
        request_id = str(uuid.uuid4())
        try:
            response = retriever.search(
                payload.query,
                top_k=payload.top_k,
                mode=payload.mode,
                candidate_k=payload.candidate_k,
                filters=payload.filters,
                include_content=payload.include_content,
                include_scores=payload.include_scores,
                request_id=request_id,
            )
        except RetrievalError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc
        body = response.model_dump(mode="json")
        for row in body["results"]:
            if not payload.include_content:
                row.pop("content", None)
            if not payload.include_scores:
                for field in (
                    "score",
                    "dense_score",
                    "sparse_score",
                    "rrf_score",
                    "reranker_score",
                ):
                    row.pop(field, None)
        return body

    @app.get("/api/v1/articles/{article_number}")
    def article(
        article_number: int, retriever: Annotated[LegalRetriever, Depends(get_legal_retriever)]
    ) -> dict[str, Any]:
        try:
            return retriever.get_article(article_number).model_dump(mode="json")
        except RetrievalError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc

    @app.get("/api/v1/articles/{article_number}/clauses/{clause_number}")
    def clause(
        article_number: int,
        clause_number: int,
        retriever: Annotated[LegalRetriever, Depends(get_legal_retriever)],
    ) -> dict[str, Any]:
        try:
            return retriever.get_clause(article_number, clause_number).model_dump(mode="json")
        except RetrievalError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc

    @app.get("/api/v1/sources/{chunk_id}")
    def source(chunk_id: str, store: Annotated[Any, Depends(get_store)]) -> dict[str, Any]:
        payload = store.get_by_chunk_id(chunk_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
        return payload

    return app


app = create_app()
