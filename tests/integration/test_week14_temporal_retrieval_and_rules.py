"""Week 14 offline tests: Temporal Retrieval, SourceResolver, RuleResolver & Guardrail v2."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus, CaseGraph
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, ToolName, WorkflowStatus
from vietnamese_labor_law_assistant.agent.models import (
    AgentAnswerDraft,
    PlannedToolCall,
    RouterOutput,
)
from vietnamese_labor_law_assistant.agent.policies import AgentPolicy
from vietnamese_labor_law_assistant.agent.service import AgentService
from vietnamese_labor_law_assistant.calculator.enums import ContractType, ProbationJobLevel
from vietnamese_labor_law_assistant.calculator.errors import RuleVersionUnavailableError
from vietnamese_labor_law_assistant.calculator.models import NoticePeriodInput, ProbationTermsInput
from vietnamese_labor_law_assistant.calculator.rule_resolver import (
    CalculatorProvisionSnapshot,
    CalculatorRuleResolver,
)
from vietnamese_labor_law_assistant.calculator.rules import (
    SOURCE_CHUNK_ARTICLE_25_2,
    SOURCE_CHUNK_ARTICLE_26,
    SOURCE_CHUNK_ARTICLE_35_NOTICE,
)
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode, SourceType
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.provenance import ProvisionVersionSnapshot
from vietnamese_labor_law_assistant.decision_support.rule_resolver import DecisionRuleResolver
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    SHA256_ARTICLE_35_CLAUSE_1,
    SHA256_ARTICLE_35_CLAUSE_2,
    SHA256_ARTICLE_97_CLAUSE_4,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.provenance import CanonicalLawRef
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import GuardrailV2Context
from vietnamese_labor_law_assistant.ingestion.document_registry import (
    CanonicalDocumentRegistry,
    DocumentReviewStatus,
    LegalDocument,
    LegalDocumentType,
    LegalDocumentVersion,
    LegalVersionStatus,
)
from vietnamese_labor_law_assistant.ingestion.identifiers import (
    build_chunk_id,
    build_provision_id,
    build_provision_version_id,
    build_versioned_chunk_id,
    calculate_content_sha256,
)
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk
from vietnamese_labor_law_assistant.ingestion.provision_registry import (
    CanonicalProvisionRegistry,
    build_versioned_entities_from_chunks,
)
from vietnamese_labor_law_assistant.mcp_servers.legal_retrieval.tools import (
    LegalRetrievalToolAdapter,
)
from vietnamese_labor_law_assistant.retrieval.bm25_store import Bm25Store
from vietnamese_labor_law_assistant.retrieval.dense import DenseRetriever
from vietnamese_labor_law_assistant.retrieval.hybrid import HybridRetriever
from vietnamese_labor_law_assistant.retrieval.lexical_tokenizers import WhitespaceTokenizer
from vietnamese_labor_law_assistant.retrieval.metadata import DocumentMetadata
from vietnamese_labor_law_assistant.retrieval.qdrant_store import QdrantStore
from vietnamese_labor_law_assistant.retrieval.service import LegalRetriever
from vietnamese_labor_law_assistant.retrieval.source_resolver import SourceResolver
from vietnamese_labor_law_assistant.retrieval.sparse import SparseRetriever
from vietnamese_labor_law_assistant.retrieval.temporal import (
    LegalQueryContext,
    TemporalIndexedChunk,
    build_temporal_indexed_chunks,
)


class _DeterministicEmbeddings:
    dimension = 4

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        del text
        return [1.0, 0.0, 0.0, 0.0]

    def ensure_available(self) -> None:
        return None


class _HighScoreScorer:
    def score(self, claim: str, evidence: str) -> float:
        del claim, evidence
        return 0.92


class _TestSourceRegistry(CanonicalSourceRegistry):
    def __init__(self, source_path: Path, chunks: Sequence[LegalChunk]) -> None:
        super().__init__(source_path)
        self._extra = {chunk.chunk_id: chunk for chunk in chunks}

    def get(self, chunk_id: str) -> LegalChunk | None:
        return self._extra.get(chunk_id) or super().get(chunk_id)


def _chunk(
    *,
    document_id: str,
    document_name: str,
    article: int,
    clause: int | None,
    content: str,
    snapshot_date: date,
) -> LegalChunk:
    return LegalChunk(
        chunk_id=build_chunk_id(document_id, article, clause, None, 0, "clause"),
        document_id=document_id,
        document_name=document_name,
        chapter_number="III",
        chapter_title="HỢP ĐỒNG LAO ĐỘNG",
        article_number=article,
        article_title=f"Điều {article}",
        clause_number=clause,
        content=content,
        source_file=f"{document_id}.docx",
        data_snapshot_date=snapshot_date,
        source_block_start=0,
        source_block_end=0,
        content_sha256=calculate_content_sha256(content),
        chunk_type="clause",
    )


def _build_temporal_stack(tmp_path: Path) -> dict[str, Any]:
    doc_registry = CanonicalDocumentRegistry()
    prov_registry = CanonicalProvisionRegistry()

    bll = LegalDocument(
        document_id="vn_bll_2019",
        document_number="45/2019/QH14",
        title="Bộ luật Lao động 2019",
        authority="Quốc hội",
        document_type=LegalDocumentType.CODE,
        aliases=("BLLĐ 2019", "Bộ luật Lao động"),
    )
    doc_registry.register_document(bll)
    bll_v1 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2021-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2021, 1, 1),
        effective_to=date(2027, 1, 1),
        status=LegalVersionStatus.SUPERSEDED,
        source_file="bll_2019.docx",
        source_file_sha256="a" * 64,
        content_sha256="b" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="c" * 64,
    )
    doc_registry.register_version(bll_v1)
    bll_v1_art35_text = (
        "1. Người lao động đơn phương chấm dứt hợp đồng lao động báo trước ít nhất 45 ngày."
    )
    prov_registry.register_version_entities(
        *build_versioned_entities_from_chunks(
            [
                _chunk(
                    document_id="vn_bll_2019",
                    document_name=bll.title,
                    article=35,
                    clause=1,
                    content=bll_v1_art35_text,
                    snapshot_date=date(2026, 7, 10),
                )
            ],
            document_version_id=bll_v1.document_version_id,
            valid_from=date(2021, 1, 1),
            valid_to=date(2027, 1, 1),
        )
    )

    bll_v2 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2027-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2027, 1, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="bll_2027.docx",
        source_file_sha256="d" * 64,
        content_sha256="e" * 64,
        data_snapshot_date=date(2026, 12, 7),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="f" * 64,
        supersedes_version_id=bll_v1.document_version_id,
    )
    doc_registry.register_version(bll_v2)
    bll_v2_art35_text = (
        "1. Người lao động đơn phương chấm dứt hợp đồng lao động báo trước ít nhất 60 ngày "
        "theo sửa đổi năm 2027."
    )
    prov_registry.register_version_entities(
        *build_versioned_entities_from_chunks(
            [
                _chunk(
                    document_id="vn_bll_2019",
                    document_name=bll.title,
                    article=35,
                    clause=1,
                    content=bll_v2_art35_text,
                    snapshot_date=date(2026, 12, 7),
                )
            ],
            document_version_id=bll_v2.document_version_id,
            valid_from=date(2027, 1, 1),
        )
    )

    # Second active document also carrying Article 35 -> triggers AMBIGUOUS_DOCUMENT
    partial_doc = LegalDocument(
        document_id="vn_bll_partial",
        document_number="99/2026/QH15",
        title="Luật sửa đổi thử nghiệm Điều 35",
        authority="Quốc hội",
        document_type=LegalDocumentType.LAW,
        aliases=("Luật sửa đổi 99",),
    )
    doc_registry.register_document(partial_doc)
    partial_v1 = LegalDocumentVersion(
        document_version_id="vn_bll_partial@2022-01-01",
        document_id="vn_bll_partial",
        effective_from=date(2022, 1, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="partial_99.docx",
        source_file_sha256="1" * 64,
        content_sha256="2" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="3" * 64,
    )
    doc_registry.register_version(partial_v1)
    prov_registry.register_version_entities(
        *build_versioned_entities_from_chunks(
            [
                _chunk(
                    document_id="vn_bll_partial",
                    document_name=partial_doc.title,
                    article=35,
                    clause=1,
                    content="1. Quy định riêng tại Luật 99 Điều 35 đơn phương chấm dứt.",
                    snapshot_date=date(2026, 7, 10),
                )
            ],
            document_version_id=partial_v1.document_version_id,
            valid_from=date(2022, 1, 1),
        )
    )

    nd145 = LegalDocument(
        document_id="vn_nd145_2020",
        document_number="145/2020/NĐ-CP",
        title="Nghị định 145/2020/NĐ-CP",
        authority="Chính phủ",
        document_type=LegalDocumentType.DECREE,
        aliases=("Nghị định 145",),
    )
    doc_registry.register_document(nd145)
    nd145_v1 = LegalDocumentVersion(
        document_version_id="vn_nd145_2020@2021-02-01",
        document_id="vn_nd145_2020",
        effective_from=date(2021, 2, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="nd145.docx",
        source_file_sha256="4" * 64,
        content_sha256="5" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="6" * 64,
    )
    doc_registry.register_version(nd145_v1)
    prov_registry.register_version_entities(
        *build_versioned_entities_from_chunks(
            [
                _chunk(
                    document_id="vn_nd145_2020",
                    document_name=nd145.title,
                    article=7,
                    clause=1,
                    content="1. Nghề, công việc đặc thù báo trước 120 ngày.",
                    snapshot_date=date(2026, 7, 10),
                )
            ],
            document_version_id=nd145_v1.document_version_id,
            valid_from=date(2021, 2, 1),
        )
    )

    temporal_chunks = build_temporal_indexed_chunks(doc_registry, prov_registry)
    draft_prov = build_provision_id("vn_bll_2019", 35, 1, None)
    draft_ver = "vn_bll_2019@draft-2028"
    draft_pv = build_provision_version_id(draft_ver, draft_prov)
    draft_chunk = TemporalIndexedChunk(
        chunk_id=build_versioned_chunk_id(draft_ver, draft_pv, 0, "clause"),
        document_id="vn_bll_2019",
        document_name=bll.title,
        document_number=bll.document_number,
        document_type="CODE",
        jurisdiction="VN",
        document_version_id=draft_ver,
        provision_id=draft_prov,
        provision_version_id=draft_pv,
        effective_from=date(2028, 1, 1),
        effective_to=None,
        status="DRAFT",
        article_number=35,
        article_title="Điều 35 (Dự thảo 2028)",
        clause_number=1,
        content="Dự thảo chưa ban hành đơn phương chấm dứt năm 2028.",
        content_sha256=calculate_content_sha256(
            "Dự thảo chưa ban hành đơn phương chấm dứt năm 2028."
        ),
        source_file="bll_draft_2028.docx",
        source_block_start=0,
        source_block_end=0,
        data_snapshot_date=date(2026, 12, 7),
    )
    all_chunks = [*temporal_chunks, draft_chunk]

    settings = Settings(qdrant_collection="week14_int_parity")
    qdrant = QdrantStore(settings, client=QdrantClient(":memory:"))
    qdrant.ensure_collection(4)
    qdrant.create_payload_indexes()
    qdrant.upsert_temporal_chunks(all_chunks, [[1.0, 0.0, 0.0, 0.0] for _ in all_chunks], "a" * 64)

    bm25 = Bm25Store(tmp_path / "bm25_int", WhitespaceTokenizer(), chunks=all_chunks)
    bm25.build()
    dense = DenseRetriever(_DeterministicEmbeddings(), qdrant, settings)
    sparse = SparseRetriever(bm25, settings)
    hybrid = HybridRetriever(dense, sparse)
    resolver = SourceResolver(doc_registry, prov_registry)
    retriever = LegalRetriever(
        settings=settings,
        dense=dense,
        sparse=sparse,
        source_resolver=resolver,
    )
    doc_meta = DocumentMetadata(
        document_id=bll.document_id,
        document_name=bll.title,
        data_snapshot_date="2026-12-07",
        article_count=1,
        clause_count=2,
        chunk_count=len(all_chunks),
    )
    adapter = LegalRetrievalToolAdapter(
        retriever_provider=lambda: retriever,
        metadata_provider=lambda: doc_meta,
    )
    return {
        "temporal_chunks": temporal_chunks,
        "draft_chunk": draft_chunk,
        "dense": dense,
        "sparse": sparse,
        "hybrid": hybrid,
        "retriever": retriever,
        "adapter": adapter,
        "bll_v1_text": bll_v1_art35_text,
        "bll_v2_text": bll_v2_art35_text,
    }


def _make_fact(
    text: str,
    literal: str,
    *,
    fact_id: str,
    fact_key: str,
    fact_type: str,
    normalized_value: str,
    source_ref: str,
) -> CaseFact:
    start = text.index(literal)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=literal,
        normalized_value=normalized_value,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=source_ref,
        source_span=SourceSpan(
            start_offset=start,
            end_offset=start + len(literal),
            text=literal,
        ),
    )


@pytest.mark.asyncio
async def test_week14_end_to_end_temporal_retrieval_rules_guardrail_and_agents(
    tmp_path: Path,
) -> None:
    stack = _build_temporal_stack(tmp_path)
    dense: DenseRetriever = stack["dense"]
    sparse: SparseRetriever = stack["sparse"]
    hybrid: HybridRetriever = stack["hybrid"]
    adapter: LegalRetrievalToolAdapter = stack["adapter"]
    temporal_chunks: list[TemporalIndexedChunk] = stack["temporal_chunks"]
    draft_chunk: TemporalIndexedChunk = stack["draft_chunk"]

    bll_v1_chunk = next(
        c for c in temporal_chunks if c.document_version_id == "vn_bll_2019@2021-01-01"
    )
    bll_v2_chunk = next(
        c for c in temporal_chunks if c.document_version_id == "vn_bll_2019@2027-01-01"
    )

    # (a) Dense/Sparse/Hybrid temporal pre-filtering parity & half-open [from, to) boundary
    ctx_2026 = LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2026, 12, 31))
    ctx_2027 = LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2027, 1, 1))
    ctx_2029 = LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2029, 1, 1))

    d_2026 = [
        hit.chunk_id for hit in dense.search("đơn phương", top_k=5, query_context=ctx_2026).results
    ]
    s_2026 = [
        hit.chunk_id for hit in sparse.search("đơn phương", top_k=5, query_context=ctx_2026).results
    ]
    h_2026 = [
        hit.chunk_id for hit in hybrid.search("đơn phương", top_k=5, query_context=ctx_2026).results
    ]
    assert set(d_2026) == set(s_2026) == set(h_2026) == {bll_v1_chunk.chunk_id}

    d_2027 = [
        hit.chunk_id for hit in dense.search("đơn phương", top_k=5, query_context=ctx_2027).results
    ]
    s_2027 = [
        hit.chunk_id for hit in sparse.search("đơn phương", top_k=5, query_context=ctx_2027).results
    ]
    assert set(d_2027) == set(s_2027) == {bll_v2_chunk.chunk_id}

    # DRAFT (2028) is strictly excluded even when querying in 2029
    d_2029 = [
        hit.chunk_id for hit in dense.search("đơn phương", top_k=5, query_context=ctx_2029).results
    ]
    s_2029 = [
        hit.chunk_id for hit in sparse.search("đơn phương", top_k=5, query_context=ctx_2029).results
    ]
    assert set(d_2029) == set(s_2029) == set(d_2027)
    assert draft_chunk.chunk_id not in d_2029

    # (b) SourceResolver + LegalRetrievalToolAdapter temporal version switch + AMBIGUOUS_DOCUMENT
    v1_resp = adapter.get_article(
        article_number=35,
        document_id="vn_bll_2019",
        as_of_date="2023-06-01",
    )
    assert v1_resp.ok is True and v1_resp.data is not None
    assert v1_resp.data.document_version_id == "vn_bll_2019@2021-01-01"
    assert "45 ngày" in v1_resp.data.clauses[0].content

    v2_resp = adapter.get_article(
        article_number=35,
        document_id="vn_bll_2019",
        as_of_date="2027-01-01",
    )
    assert v2_resp.ok is True and v2_resp.data is not None
    assert v2_resp.data.document_version_id == "vn_bll_2019@2027-01-01"
    assert "60 ngày" in v2_resp.data.clauses[0].content

    amb_resp = adapter.get_article(article_number=35, as_of_date="2023-06-01")
    assert amb_resp.ok is False and amb_resp.error is not None
    assert amb_resp.error.code == "AMBIGUOUS_DOCUMENT"
    cand_summary = amb_resp.error.details["candidate_documents_summary"]
    assert isinstance(cand_summary, str)
    assert "45/2019/QH14" in cand_summary
    assert "99/2026/QH15" in cand_summary

    # (c) DecisionRuleResolver + CalculatorRuleResolver SHA-256 sync & Guardrail v2 anti-mixing
    dec_resolver = DecisionRuleResolver(default_decision_rule_registry())
    snap_art35_1 = ProvisionVersionSnapshot(
        provision_version_id="pv-art35-1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=35,
        clause_number=1,
        point_labels=("a", "b", "c", "d"),
        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_NOTICE,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )
    snap_art35_2 = ProvisionVersionSnapshot(
        provision_version_id="pv-art35-2",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=35,
        clause_number=2,
        point_labels=("a", "b", "c", "d", "đ", "e", "g"),
        source_chunk_id="ll_610e9077fc973dabc980978eb3f3da54",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_2,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )
    snap_art97_4 = ProvisionVersionSnapshot(
        provision_version_id="pv-art97-4",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=97,
        clause_number=4,
        point_labels=(),
        source_chunk_id="ll_637097a07e629f3154a38864853c6790",
        content_sha256=SHA256_ARTICLE_97_CLAUSE_4,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )
    resolved_rules = dec_resolver.resolve_for_issue(
        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        as_of_date=date(2026, 7, 10),
        active_provisions=(snap_art35_1, snap_art35_2, snap_art97_4),
    )
    assert resolved_rules.resolved is True
    assert len(resolved_rules.compatible_rules) >= 1

    # Mutated statute SHA-256 fails closed with RULE_VERSION_UNAVAILABLE
    drifted_snap = snap_art35_1.model_copy(
        update={
            "provision_version_id": "pv-art35-1-v2",
            "document_version_id": "vn_bll_2019@2027-01-01",
            "content_sha256": "f" * 64,
            "valid_from": date(2027, 1, 1),
            "valid_to": None,
        }
    )
    _, single_verdict = dec_resolver.resolve_single_rule(
        "DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        as_of_date=date(2027, 1, 1),
        active_provisions=(drifted_snap,),
    )
    assert single_verdict.compatible is False
    assert single_verdict.error_code == "RULE_VERSION_UNAVAILABLE"

    calc_resolver = CalculatorRuleResolver()
    calc_snap_v1 = CalculatorProvisionSnapshot(
        provision_version_id="pv-calc-35",
        document_id="labor_law",
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=35,
        clause_number=1,
        point_labels=("a",),
        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_NOTICE,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )
    notice_rule = calc_resolver.resolve_notice_rule(
        NoticePeriodInput(contract_type=ContractType.INDEFINITE),
        as_of_date=date(2024, 1, 1),
        active_provisions=(calc_snap_v1,),
    )
    assert notice_rule.rule_id == "NOTICE_ART35_1_A_INDEFINITE"

    with pytest.raises(RuleVersionUnavailableError) as calc_drift_exc:
        calc_resolver.resolve_probation_rules(
            ProbationTermsInput(
                job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
                probation_wage_percent=90.0,
            ),
            as_of_date=date(2027, 1, 1),
            active_provisions=(
                CalculatorProvisionSnapshot(
                    provision_version_id="pv-calc-25-2-v2",
                    document_id="labor_law",
                    document_version_id="vn_bll_2019@2027-01-01",
                    article_number=25,
                    clause_number=2,
                    source_chunk_id=SOURCE_CHUNK_ARTICLE_25_2,
                    content_sha256="0" * 64,
                    valid_from=date(2027, 1, 1),
                    status="EFFECTIVE",
                ),
                CalculatorProvisionSnapshot(
                    provision_version_id="pv-calc-26-v2",
                    document_id="labor_law",
                    document_version_id="vn_bll_2019@2027-01-01",
                    article_number=26,
                    source_chunk_id=SOURCE_CHUNK_ARTICLE_26,
                    content_sha256="0" * 64,
                    valid_from=date(2027, 1, 1),
                    status="EFFECTIVE",
                ),
            ),
        )
    assert calc_drift_exc.value.code == "RULE_VERSION_UNAVAILABLE"

    # Guardrail v2 blocks SUPERSEDED + EFFECTIVE mixing across claims and DRAFT versions
    legal_chunks_for_registry = [
        LegalChunk(
            chunk_id=c.chunk_id,
            document_id=c.document_id,
            document_name=c.document_name,
            chapter_number=c.chapter_number,
            chapter_title=c.chapter_title,
            article_number=c.article_number,
            article_title=c.article_title,
            clause_number=c.clause_number,
            content=c.content,
            source_file=c.source_file,
            data_snapshot_date=c.data_snapshot_date,
            source_block_start=c.source_block_start,
            source_block_end=c.source_block_end,
            content_sha256=c.content_sha256,
            chunk_type="clause",
        )
        for c in [*temporal_chunks, draft_chunk]
    ]
    registry = _TestSourceRegistry(
        Path("data/processed/labor_law_clauses.jsonl"), legal_chunks_for_registry
    )
    guardrail_v2 = DecisionSupportGuardrailService(
        CitationGuardrailService(registry, scorer=_HighScoreScorer())  # type: ignore[arg-type]
    )
    bll_v1_chunk = next(
        c for c in temporal_chunks if c.document_version_id == "vn_bll_2019@2021-01-01"
    )
    bll_v2_chunk = next(
        c for c in temporal_chunks if c.document_version_id == "vn_bll_2019@2027-01-01"
    )
    mix_res = guardrail_v2.verify_claims(
        [
            TypedClaim(
                claim_id="CLM-MIX-1",
                kind=ClaimKind.LEGAL,
                text=bll_v1_chunk.content,
                provenance_refs=(
                    CanonicalLawRef(
                        chunk_id=bll_v1_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=bll_v1_chunk.content_sha256,
                        document_version_id=bll_v1_chunk.document_version_id,
                        version_status="SUPERSEDED",
                    ),
                ),
            ),
            TypedClaim(
                claim_id="CLM-MIX-2",
                kind=ClaimKind.LEGAL,
                text=bll_v2_chunk.content,
                provenance_refs=(
                    CanonicalLawRef(
                        chunk_id=bll_v2_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=bll_v2_chunk.content_sha256,
                        document_version_id=bll_v2_chunk.document_version_id,
                        version_status="EFFECTIVE",
                    ),
                ),
            ),
        ],
        GuardrailV2Context(
            evidence_contexts=(
                EvidenceContext(
                    chunk_id=bll_v1_chunk.chunk_id,
                    content=bll_v1_chunk.content,
                    article_number=35,
                    clause_number=1,
                    document_id="vn_bll_2019",
                    document_version_id=bll_v1_chunk.document_version_id,
                    effective_from=bll_v1_chunk.effective_from,
                    effective_to=bll_v1_chunk.effective_to,
                    version_status="SUPERSEDED",
                ),
                EvidenceContext(
                    chunk_id=bll_v2_chunk.chunk_id,
                    content=bll_v2_chunk.content,
                    article_number=35,
                    clause_number=1,
                    document_id="vn_bll_2019",
                    document_version_id=bll_v2_chunk.document_version_id,
                    effective_from=bll_v2_chunk.effective_from,
                    effective_to=bll_v2_chunk.effective_to,
                    version_status="EFFECTIVE",
                ),
            )
        ),
    )
    assert mix_res.failed_closed is True
    assert mix_res.superseded_effective_mixing_released == 0
    assert "STALE_VERSION_MIXING" in mix_res.warnings

    # DRAFT evidence citation must fail closed with DRAFT_VERSION_REJECTED
    draft_res = guardrail_v2.verify_claims(
        [
            TypedClaim(
                claim_id="CLM-DRAFT",
                kind=ClaimKind.LEGAL,
                text=draft_chunk.content,
                provenance_refs=(
                    CanonicalLawRef(
                        chunk_id=draft_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=draft_chunk.content_sha256,
                        document_version_id=draft_chunk.document_version_id,
                        version_status="DRAFT",
                    ),
                ),
            )
        ],
        GuardrailV2Context(
            evidence_contexts=(
                EvidenceContext(
                    chunk_id=draft_chunk.chunk_id,
                    content=draft_chunk.content,
                    article_number=35,
                    clause_number=1,
                    document_id="vn_bll_2019",
                    document_version_id=draft_chunk.document_version_id,
                    effective_from=draft_chunk.effective_from,
                    effective_to=draft_chunk.effective_to,
                    version_status="DRAFT",
                ),
            ),
            as_of_date=date(2028, 6, 1),
        ),
    )
    assert draft_res.failed_closed is True
    assert GuardrailV2ReasonCode.DRAFT_VERSION_REJECTED in draft_res.claims[0].reason_codes

    # (d) Real AgentService & CaseGraph (CaseEvidenceExecutor) -> AMBIGUOUS_DOCUMENT clarification
    class _RetrievalGateway:
        async def execute(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
            if tool_name == ToolName.GET_ARTICLE.value:
                return adapter.get_article(**dict(arguments)).model_dump(mode="json")
            if tool_name == ToolName.GET_CLAUSE.value:
                return adapter.get_clause(**dict(arguments)).model_dump(mode="json")
            return adapter.search_labor_law(**dict(arguments)).model_dump(mode="json")

    class _CalcGateway:
        async def execute(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
            del arguments
            return {
                "ok": True,
                "data": {"required_notice_days": 45, "summary_vi": "Báo trước 45 ngày."},
                "error": None,
                "meta": {"tool": tool_name, "schema_version": "1.0", "request_id": "calc-int"},
            }

    class _ScriptedRouter:
        async def classify(self, question: str) -> RouterOutput:
            del question
            return RouterOutput(
                intent=AgentIntent.RETRIEVAL_ONLY,
                confidence=1.0,
                rationale_code="ARTICLE_35_AMBIGUOUS",
                requested_operation="get_article",
                tool_plan=[
                    PlannedToolCall(
                        call_id="amb-art-35",
                        tool_name=ToolName.GET_ARTICLE,
                        arguments={"article_number": 35, "as_of_date": "2023-06-01"},
                        sequence=1,
                        purpose="lookup article 35",
                    )
                ],
            )

    class _FailIfCalledGenerator:
        async def generate(
            self,
            question: str,
            retrieval_result: dict[str, Any] | None,
            calculator_result: dict[str, Any] | None,
        ) -> AgentAnswerDraft:
            del question, retrieval_result, calculator_result
            raise AssertionError("Answer generator must not run when document is ambiguous")

    retrieval_gateway = _RetrievalGateway()
    calc_gateway = _CalcGateway()
    agent_service = AgentService(
        router=_ScriptedRouter(),
        answer_generator=_FailIfCalledGenerator(),
        retrieval_gateway=retrieval_gateway,  # type: ignore[arg-type]
        calculator_gateway=calc_gateway,  # type: ignore[arg-type]
        policy=AgentPolicy(),
    )
    agent_res = await agent_service.run("Điều 35 quy định gì?")
    assert agent_res.status is WorkflowStatus.CLARIFICATION_REQUIRED
    assert "45/2019/QH14" in (agent_res.clarification_question or "")
    assert "99/2026/QH15" in (agent_res.clarification_question or "")

    class _IntakeExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            text = case_input.source_text
            ref = case_input.source_ref
            return CaseIntakeResult(
                facts=[
                    _make_fact(
                        text,
                        "không xác định thời hạn",
                        fact_id="CF-1",
                        fact_key="CONTRACT_TYPE",
                        fact_type="TEXT",
                        normalized_value="INDEFINITE",
                        source_ref=ref,
                    ),
                    _make_fact(
                        text,
                        "không thuộc trường hợp đặc biệt",
                        fact_id="CF-2",
                        fact_key="TERMINATION_SPECIAL_CASE",
                        fact_type="TEXT",
                        normalized_value="NONE",
                        source_ref=ref,
                    ),
                    _make_fact(
                        text,
                        "vị trí thông thường",
                        fact_id="CF-3",
                        fact_key="EMPLOYEE_ROLE",
                        fact_type="TEXT",
                        normalized_value="STANDARD",
                        source_ref=ref,
                    ),
                ],
                candidate_issues=[
                    CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
                ],
            )

    case_executor = CaseEvidenceExecutor(
        retrieval_gateway=retrieval_gateway,  # type: ignore[arg-type]
        calculator_gateway=calc_gateway,  # type: ignore[arg-type]
    )
    case_graph = CaseGraph(
        extractor=_IntakeExtractor(),
        evidence_executor=case_executor,
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
    )
    case_res = await case_graph.run(
        "Tôi làm hợp đồng không xác định thời hạn ở vị trí thông thường, "
        "không thuộc trường hợp đặc biệt, muốn đơn phương chấm dứt."
    )
    assert case_res.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert case_res.reason_code == "AMBIGUOUS_DOCUMENT"
    assert "45/2019/QH14" in case_res.message
    assert case_res.legal_applications == ()
    assert case_res.guardrail_v2_result is None
