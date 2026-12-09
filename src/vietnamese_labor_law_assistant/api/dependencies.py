"""Lazy process-level factory for the Week 6 Retrieval Engine."""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, cast

from fastapi import Depends, HTTPException, Request

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantService
from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    RetrievalMcpGateway,
)
from vietnamese_labor_law_assistant.agent.mode_routing import (
    OpenAIStructuredRequestModeRouter,
    OuterRequestModeRouter,
)
from vietnamese_labor_law_assistant.agent.service import AgentService
from vietnamese_labor_law_assistant.common.settings import get_settings
from vietnamese_labor_law_assistant.decision_support.intake import (
    OpenAIStructuredCaseIntakeExtractor,
)
from vietnamese_labor_law_assistant.decision_support.policies import CaseAnalysisPolicy
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.document_analysis.models import DocumentSecurityPolicy
from vietnamese_labor_law_assistant.document_analysis.security import (
    DocumentSecurityError,
    LocalSafeDocumentStorage,
)
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService
from vietnamese_labor_law_assistant.generation.llm import OpenAICompatibleLegalAnswerGenerator
from vietnamese_labor_law_assistant.generation.service import RagService
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.judge import OpenAIStructuredClaimJudge
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.similarity import GuardrailSemanticScorer
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient
from vietnamese_labor_law_assistant.retrieval import factory as retrieval_factory
from vietnamese_labor_law_assistant.retrieval.embeddings import BgeM3EmbeddingProvider

from .case_models import CaseDocumentRecord
from .case_repository import CaseRepository, CaseRepositoryError
from .conversation_repository import ConversationRepository
from .db_schema import (
    HEAD_DATABASE_REVISION,
    DatabaseMigrationError,
    current_database_revision,
)


class LocalAttachmentCleanupHook:
    """Post-commit cleanup hook unlinking persisted case documents inside safe storage."""

    def __init__(self, storage_root: Path) -> None:
        self.storage = LocalSafeDocumentStorage(storage_root)

    def delete_attachments(self, documents: Sequence[CaseDocumentRecord]) -> tuple[str, ...]:
        failed: list[str] = []
        for doc in documents:
            try:
                if not self.storage.delete_stored_filename(doc.stored_filename):
                    failed.append(doc.id)
            except (DocumentSecurityError, OSError):
                failed.append(doc.id)
        return tuple(failed)


PRODUCTION_RETRIEVAL_MODES = retrieval_factory.PRODUCTION_RETRIEVAL_MODES
ensure_supported_production_retrieval_mode = (
    retrieval_factory.ensure_supported_production_retrieval_mode
)
get_store = retrieval_factory.get_store
get_dense_retriever = retrieval_factory.get_dense_retriever
get_sparse_retriever = retrieval_factory.get_sparse_retriever
get_reranker = retrieval_factory.get_reranker
get_retriever = retrieval_factory.get_retriever
get_legal_retriever = retrieval_factory.get_legal_retriever
readiness = retrieval_factory.readiness


@lru_cache(maxsize=1)
def get_rag_service() -> RagService:
    settings = get_settings()
    return RagService(
        get_legal_retriever(),
        OpenAICompatibleLegalAnswerGenerator(settings),
        settings,
        guardrail_service=get_guardrail_service(),
    )


@lru_cache(maxsize=1)
def get_guardrail_semantic_scorer() -> GuardrailSemanticScorer:
    settings = get_settings()
    return GuardrailSemanticScorer(
        BgeM3EmbeddingProvider(settings),
        max_claims=settings.guardrail_max_claims,
        max_contexts=settings.guardrail_semantic_max_contexts,
        max_text_characters=settings.guardrail_semantic_max_text_characters,
        batch_size=settings.guardrail_semantic_batch_size,
    )


@lru_cache(maxsize=1)
def get_guardrail_service() -> CitationGuardrailService:
    settings = get_settings()
    return CitationGuardrailService(
        CanonicalSourceRegistry(settings.guardrail_canonical_source_path),
        get_guardrail_semantic_scorer(),
        judge=OpenAIStructuredClaimJudge(settings)
        if settings.guardrail_llm_judge_enabled
        else None,
        lower_threshold=settings.guardrail_semantic_lower_threshold,
        high_threshold=settings.guardrail_semantic_high_threshold,
    )


@lru_cache(maxsize=1)
def get_agent_service() -> AgentService:
    return AgentService.from_settings(get_settings(), guardrail_service=get_guardrail_service())


@lru_cache(maxsize=1)
def get_assistant_service() -> AssistantService:
    settings = get_settings()
    guardrail_service = get_guardrail_service()
    case_policy = CaseAnalysisPolicy(
        max_input_length=settings.agent_max_input_length,
        tool_timeout_seconds=settings.agent_tool_timeout_seconds,
        workflow_timeout_seconds=settings.agent_workflow_timeout_seconds,
    )
    evidence_executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(
            LegalRetrievalMcpClient(timeout_seconds=case_policy.tool_timeout_seconds)
        ),
        CalculatorMcpGateway(
            LegalCalculatorMcpClient(timeout_seconds=case_policy.tool_timeout_seconds)
        ),
        policy=case_policy,
    )
    rule_runner = BundleCaseRuleRunner(
        DecisionSupportRuleService(canonical_registry=guardrail_service.registry)
    )
    guardrail_runner = BundleCaseGuardrailRunner(
        guardrail_service=DecisionSupportGuardrailService(guardrail_service),
        canonical_registry=guardrail_service.registry,
    )
    return AssistantService(
        OuterRequestModeRouter(OpenAIStructuredRequestModeRouter(settings)),
        get_agent_service(),
        CaseGraph(
            extractor=OpenAIStructuredCaseIntakeExtractor(settings),
            policy=case_policy,
            evidence_executor=evidence_executor,
            rule_runner=rule_runner,
            guardrail_runner=guardrail_runner,
            workflow_timeout_seconds=settings.agent_workflow_timeout_seconds,
            max_input_length=settings.agent_max_input_length,
        ),
        lambda: guardrail_service.verify([], [], out_of_scope_refusal=True),
    )


@lru_cache(maxsize=1)
def get_conversation_repository() -> ConversationRepository:
    repository = ConversationRepository(get_settings().app_db_path)
    repository.initialize()
    return repository


@lru_cache(maxsize=1)
def get_case_repository() -> CaseRepository:
    settings = get_settings()
    repository = CaseRepository(
        settings.app_db_path,
        deployment_profile=settings.deployment_profile,
        attachment_cleanup_hook=LocalAttachmentCleanupHook(settings.document_storage_root),
    )
    repository.initialize()
    return repository


def resolve_conversation_repository(request: Request) -> ConversationRepository:
    """Resolve ConversationRepository honoring test overrides, app DB path, and profile."""
    override = request.app.dependency_overrides.get(get_conversation_repository)
    if override is not None:
        return cast(ConversationRepository, override())
    active_settings = getattr(request.app.state, "settings", None)
    settings = active_settings if active_settings is not None else get_settings()
    profile: Literal["local", "public"] = getattr(
        request.app.state, "deployment_profile", settings.deployment_profile
    )
    repository = ConversationRepository(settings.app_db_path, deployment_profile=profile)
    try:
        if current_database_revision(settings.app_db_path) != HEAD_DATABASE_REVISION:
            repository.initialize()
    except DatabaseMigrationError as exc:
        raise HTTPException(status_code=503, detail="CONVERSATION_STORE_UNAVAILABLE") from exc
    return repository


def resolve_case_repository(
    request: Request,
    repository: Annotated[ConversationRepository, Depends(resolve_conversation_repository)],
) -> CaseRepository:
    """Resolve CaseRepository honoring test overrides and per-app database paths."""
    override = request.app.dependency_overrides.get(get_case_repository)
    if override is not None:
        return cast(CaseRepository, override())
    settings = get_settings()
    profile: Literal["local", "public"] = getattr(
        request.app.state, "deployment_profile", settings.deployment_profile
    )
    storage_root = Path(
        getattr(request.app.state, "document_storage_root", settings.document_storage_root)
    )
    try:
        case_repo = CaseRepository(
            repository.database_path,
            deployment_profile=profile,
            attachment_cleanup_hook=LocalAttachmentCleanupHook(storage_root),
        )
        if current_database_revision(repository.database_path) != HEAD_DATABASE_REVISION:
            case_repo.initialize()
        return case_repo
    except (DatabaseMigrationError, CaseRepositoryError) as exc:
        raise HTTPException(status_code=503, detail="CASE_MEMORY_UNAVAILABLE") from exc


@lru_cache(maxsize=1)
def get_document_analysis_service() -> DocumentAnalysisService:
    settings = get_settings()
    return DocumentAnalysisService(
        storage=LocalSafeDocumentStorage(settings.document_storage_root),
        policy=DocumentSecurityPolicy.from_settings(settings),
    )


def resolve_document_analysis_service(request: Request) -> DocumentAnalysisService:
    """Resolve DocumentAnalysisService honoring test overrides and app-state storage paths."""
    override = request.app.dependency_overrides.get(get_document_analysis_service)
    if override is not None:
        return cast(DocumentAnalysisService, override())
    settings = get_settings()
    storage_root = Path(
        getattr(request.app.state, "document_storage_root", settings.document_storage_root)
    )
    policy = getattr(request.app.state, "document_security_policy", None)
    if not isinstance(policy, DocumentSecurityPolicy):
        policy = DocumentSecurityPolicy.from_settings(settings)
    return DocumentAnalysisService(
        storage=LocalSafeDocumentStorage(storage_root),
        policy=policy,
    )
