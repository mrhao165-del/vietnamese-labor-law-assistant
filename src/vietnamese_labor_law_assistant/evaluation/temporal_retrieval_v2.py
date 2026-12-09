"""Offline evaluator for Week 14 (v2.0 Blocker #2 & #3): Temporal Retrieval & Rule Sync."""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import QdrantClient

from vietnamese_labor_law_assistant.agent.case_evidence_executor import CaseEvidenceExecutor
from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus, CaseGraph
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, ToolName, WorkflowStatus
from vietnamese_labor_law_assistant.agent.models import (
    AgentAnswerDraft,
    AgentAtomicClaim,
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
from vietnamese_labor_law_assistant.decision_support.policies import CaseAnalysisPolicy
from vietnamese_labor_law_assistant.decision_support.provenance import ProvisionVersionSnapshot
from vietnamese_labor_law_assistant.decision_support.rule_resolver import DecisionRuleResolver
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    SHA256_ARTICLE_35_CLAUSE_1,
    SHA256_ARTICLE_35_CLAUSE_2,
    SHA256_ARTICLE_97_CLAUSE_4,
    ConclusionStrength,
    DecisionRule,
    DecisionRuleRegistry,
    RuleCondition,
    RuleReviewStatus,
    VersionedLegalBasis,
    default_decision_rule_registry,
)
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
from vietnamese_labor_law_assistant.retrieval.errors import RetrievalError
from vietnamese_labor_law_assistant.retrieval.lexical_tokenizers import WhitespaceTokenizer
from vietnamese_labor_law_assistant.retrieval.metadata import DocumentMetadata
from vietnamese_labor_law_assistant.retrieval.models import LegalSearchFilters
from vietnamese_labor_law_assistant.retrieval.qdrant_store import QdrantStore
from vietnamese_labor_law_assistant.retrieval.service import LegalRetriever
from vietnamese_labor_law_assistant.retrieval.source_resolver import SourceResolver
from vietnamese_labor_law_assistant.retrieval.sparse import SparseRetriever
from vietnamese_labor_law_assistant.retrieval.temporal import (
    LegalQueryContext,
    TemporalIndexedChunk,
    build_temporal_indexed_chunks,
    detect_stale_version_mixing,
)

DEFAULT_WEEK14_DATASET_PATH = Path(
    "data/evaluation/decision_support/v2_0/temporal/week14_temporal_cases.jsonl"
)
DEFAULT_THRESHOLDS_REGISTRY_PATH = Path("docs/decision_support/thresholds_registry.json")
_SHA256_ART25_2 = "dfc1307a7176d9dcc234b685494a80c1630f3c7a1d203f0ae25f4d6dc6bed15c"
_SHA256_ART26 = "79e7d41e013763cc49584ae983d5b221b6a3ff76ea754704359bb9c4e8d908fa"

CaseCategory = Literal[
    "SOURCE_RESOLVER_DOCUMENT",
    "TEMPORAL_PROVISION_SELECTION",
    "ANTI_STALE_VERSION_MIXING",
    "DENSE_SPARSE_TEMPORAL_PARITY",
    "RULE_SOURCE_VERSION_SYNC",
]


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Week14TemporalCase(_StrictEvalModel):
    """Schema of one Week 14 evaluation probe in week14_temporal_cases.jsonl."""

    case_id: str = Field(min_length=3, max_length=40)
    category: CaseCategory
    probe_kind: str = Field(min_length=3, max_length=80)
    query_text: str = ""
    document_id: str | None = None
    document_version_id: str | None = None
    as_of_date: date | None = None
    article_number: int | None = None
    clause_number: int | None = None
    expected_document_id: str | None = None
    expected_version_id: str | None = None
    expected_error_code: str | None = None
    frozen_final: bool = False


class _OfflineDeterministicScorer:
    """Deterministic high-overlap scorer keeping v1.0 thresholds >= 0.35 / 0.75 untouched."""

    def score(self, claim: str, evidence: str) -> float:
        del claim, evidence
        return 0.92


class _ConstantEmbeddings:
    dimension = 4

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        del text
        return [1.0, 0.0, 0.0, 0.0]

    def ensure_available(self) -> None:
        return None


class _InMemoryCanonicalSourceRegistry(CanonicalSourceRegistry):
    def __init__(self, source_path: Path, chunks: Sequence[LegalChunk]) -> None:
        super().__init__(source_path)
        self._extra_records = {c.chunk_id: c for c in chunks}

    def get(self, chunk_id: str) -> LegalChunk | None:
        return self._extra_records.get(chunk_id) or super().get(chunk_id)


def load_week14_cases(dataset_path: Path) -> list[Week14TemporalCase]:
    """Load and validate all Week 14 temporal/source/rule cases from JSONL."""
    cases: list[Week14TemporalCase] = []
    for line in dataset_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cases.append(Week14TemporalCase.model_validate(json.loads(stripped)))
    return cases


def _make_legal_chunk(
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


class _TemporalFixtureCorpus:
    """Self-contained multi-document, multi-version corpus + real Qdrant/BM25S stores."""

    def __init__(self, root: Path, tmp_dir: Path) -> None:
        self.root = root
        self.doc_registry = CanonicalDocumentRegistry()
        self.prov_registry = CanonicalProvisionRegistry()

        # 1. Legacy v1.0 snapshot (ineligible for current-law mode due to missing official fields)
        legacy_doc = LegalDocument(
            document_id="labor_law",
            document_number=None,
            title="Bộ luật Lao động (snapshot v1.0)",
            authority=None,
            document_type=LegalDocumentType.CODE,
            aliases=(),
        )
        self.doc_registry.register_document(legacy_doc)
        legacy_dv = LegalDocumentVersion(
            document_version_id="labor_law@snapshot-2026-07-10",
            document_id="labor_law",
            effective_from=None,
            status=LegalVersionStatus.EFFECTIVE,
            source_file="data/raw/labor_law.docx",
            source_file_sha256="1" * 64,
            content_sha256="2" * 64,
            data_snapshot_date=date(2026, 7, 10),
            review_status=DocumentReviewStatus.APPROVED,
            manual_review_evidence_sha256="3" * 64,
            legacy_snapshot=True,
        )
        self.doc_registry.register_version(legacy_dv)
        legacy_c = _make_legal_chunk(
            document_id="labor_law",
            document_name=legacy_doc.title,
            article=99,
            clause=1,
            content="Quy định lao động legacy snapshot Điều 99 khoản 1.",
            snapshot_date=date(2026, 7, 10),
        )
        self.prov_registry.register_version_entities(
            *build_versioned_entities_from_chunks(
                [legacy_c],
                document_version_id=legacy_dv.document_version_id,
                valid_from=None,
                preserve_legacy_chunk_ids=True,
            )
        )

        # 2. Multi-version BLL 2019 (v1 superseded by v2 on 2027-01-01 + DRAFT 2028)
        bll_doc = LegalDocument(
            document_id="vn_bll_2019",
            document_number="45/2019/QH14",
            title="Bộ luật Lao động 2019",
            authority="Quốc hội",
            document_type=LegalDocumentType.CODE,
            aliases=("BLLĐ 2019", "Bộ luật Lao động"),
        )
        self.doc_registry.register_document(bll_doc)
        bll_v1 = LegalDocumentVersion(
            document_version_id="vn_bll_2019@2021-01-01",
            document_id="vn_bll_2019",
            promulgated_at=date(2019, 11, 20),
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
        self.doc_registry.register_version(bll_v1)
        bll_v1_chunks = [
            _make_legal_chunk(
                document_id="vn_bll_2019",
                document_name=bll_doc.title,
                article=20,
                clause=1,
                content="Hợp đồng lao động xác định thời hạn và không xác định thời hạn.",
                snapshot_date=date(2026, 7, 10),
            ),
            _make_legal_chunk(
                document_id="vn_bll_2019",
                document_name=bll_doc.title,
                article=25,
                clause=2,
                content=(
                    "2. Thời gian thử việc không quá 60 ngày đối với công việc lao động "
                    "trình độ cao đẳng trở lên."
                ),
                snapshot_date=date(2026, 7, 10),
            ),
            _make_legal_chunk(
                document_id="vn_bll_2019",
                document_name=bll_doc.title,
                article=35,
                clause=1,
                content=(
                    "1. Người lao động có quyền đơn phương chấm dứt hợp đồng lao động "
                    "nhưng phải báo trước ít nhất 45 ngày."
                ),
                snapshot_date=date(2026, 7, 10),
            ),
        ]
        self.prov_registry.register_version_entities(
            *build_versioned_entities_from_chunks(
                bll_v1_chunks,
                document_version_id=bll_v1.document_version_id,
                valid_from=date(2021, 1, 1),
                valid_to=date(2027, 1, 1),
            )
        )

        bll_v2 = LegalDocumentVersion(
            document_version_id="vn_bll_2019@2027-01-01",
            document_id="vn_bll_2019",
            promulgated_at=date(2026, 12, 1),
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
        self.doc_registry.register_version(bll_v2)
        self.bll_v2_art35_text = (
            "1. Người lao động phải báo trước ít nhất 60 ngày đối với hợp đồng lao động không "
            "xác định thời hạn theo sửa đổi năm 2027."
        )
        self.bll_v2_art35_sha = calculate_content_sha256(self.bll_v2_art35_text)
        bll_v2_chunks = [
            _make_legal_chunk(
                document_id="vn_bll_2019",
                document_name=bll_doc.title,
                article=35,
                clause=1,
                content=self.bll_v2_art35_text,
                snapshot_date=date(2026, 12, 7),
            )
        ]
        self.prov_registry.register_version_entities(
            *build_versioned_entities_from_chunks(
                bll_v2_chunks,
                document_version_id=bll_v2.document_version_id,
                valid_from=date(2027, 1, 1),
            )
        )

        # 3. Partially amended lineage where Art 20 remains 2021 while Art 35 moves to 2027
        partial_doc = LegalDocument(
            document_id="vn_bll_partial",
            document_number="99/2026/QH15",
            title="Văn bản hợp nhất Lao động thử nghiệm",
            authority="Quốc hội",
            document_type=LegalDocumentType.CONSOLIDATED,
            aliases=("Văn bản hợp nhất 99",),
        )
        self.doc_registry.register_document(partial_doc)
        part_v1 = LegalDocumentVersion(
            document_version_id="vn_bll_partial@2021-01-01",
            document_id="vn_bll_partial",
            effective_from=date(2021, 1, 1),
            status=LegalVersionStatus.PARTIALLY_AMENDED,
            source_file="partial_v1.docx",
            source_file_sha256="1" * 64,
            content_sha256="2" * 64,
            data_snapshot_date=date(2026, 7, 10),
            review_status=DocumentReviewStatus.APPROVED,
            manual_review_evidence_sha256="3" * 64,
        )
        self.doc_registry.register_version(part_v1)
        part_p20, part_pv20, part_c20 = build_versioned_entities_from_chunks(
            [
                _make_legal_chunk(
                    document_id="vn_bll_partial",
                    document_name=partial_doc.title,
                    article=20,
                    clause=1,
                    content="Điều 20 giữ nguyên hiệu lực mở lao động.",
                    snapshot_date=date(2026, 7, 10),
                )
            ],
            document_version_id=part_v1.document_version_id,
            valid_from=date(2021, 1, 1),
        )
        part_p35, part_pv35, part_c35 = build_versioned_entities_from_chunks(
            [
                _make_legal_chunk(
                    document_id="vn_bll_partial",
                    document_name=partial_doc.title,
                    article=35,
                    clause=1,
                    content="Điều 35 bản cũ 2021 lao động.",
                    snapshot_date=date(2026, 7, 10),
                )
            ],
            document_version_id=part_v1.document_version_id,
            valid_from=date(2021, 1, 1),
            valid_to=date(2027, 1, 1),
        )
        self.prov_registry.register_version_entities(
            [*part_p20, *part_p35], [*part_pv20, *part_pv35], [*part_c20, *part_c35]
        )

        part_v2 = LegalDocumentVersion(
            document_version_id="vn_bll_partial@2027-01-01",
            document_id="vn_bll_partial",
            effective_from=date(2027, 1, 1),
            status=LegalVersionStatus.EFFECTIVE,
            source_file="partial_v2.docx",
            source_file_sha256="4" * 64,
            content_sha256="5" * 64,
            data_snapshot_date=date(2026, 12, 7),
            review_status=DocumentReviewStatus.APPROVED,
            manual_review_evidence_sha256="6" * 64,
            supersedes_version_id=part_v1.document_version_id,
        )
        self.doc_registry.register_version(part_v2)
        part2_p35, part2_pv35, part2_c35 = build_versioned_entities_from_chunks(
            [
                _make_legal_chunk(
                    document_id="vn_bll_partial",
                    document_name=partial_doc.title,
                    article=35,
                    clause=1,
                    content="Điều 35 bản sửa đổi 2027 lao động.",
                    snapshot_date=date(2026, 12, 7),
                )
            ],
            document_version_id=part_v2.document_version_id,
            valid_from=date(2027, 1, 1),
        )
        self.prov_registry.register_version_entities(part2_p35, part2_pv35, part2_c35)
        self.prov_registry.link_supersession(
            prior_provision_version_id=part_pv35[0].provision_version_id,
            new_provision_version_id=part2_pv35[0].provision_version_id,
            valid_to=date(2027, 1, 1),
        )

        # 4. Second instrument containing Article 35 (Decree 145/2020/NĐ-CP) + DRAFT doc
        nd145 = LegalDocument(
            document_id="vn_nd145_2020",
            document_number="145/2020/NĐ-CP",
            title="Nghị định 145/2020/NĐ-CP",
            authority="Chính phủ",
            document_type=LegalDocumentType.DECREE,
            aliases=("Nghị định 145", "NĐ 145"),
        )
        self.doc_registry.register_document(nd145)
        nd145_v1 = LegalDocumentVersion(
            document_version_id="vn_nd145_2020@2021-02-01",
            document_id="vn_nd145_2020",
            promulgated_at=date(2020, 12, 14),
            effective_from=date(2021, 2, 1),
            status=LegalVersionStatus.EFFECTIVE,
            source_file="nd145_2020.docx",
            source_file_sha256="7" * 64,
            content_sha256="8" * 64,
            data_snapshot_date=date(2026, 7, 10),
            review_status=DocumentReviewStatus.APPROVED,
            manual_review_evidence_sha256="9" * 64,
        )
        self.doc_registry.register_version(nd145_v1)
        self.prov_registry.register_version_entities(
            *build_versioned_entities_from_chunks(
                [
                    _make_legal_chunk(
                        document_id="vn_nd145_2020",
                        document_name=nd145.title,
                        article=35,
                        clause=1,
                        content="1. Chi tiết thủ tục lao động theo Điều 35 Nghị định 145.",
                        snapshot_date=date(2026, 7, 10),
                    )
                ],
                document_version_id=nd145_v1.document_version_id,
                valid_from=date(2021, 2, 1),
            )
        )

        # Build resolver + DRAFT probe fixture (stored only in TemporalIndexedChunk list)
        self.resolver = SourceResolver(self.doc_registry, self.prov_registry)
        self.temporal_chunks: list[TemporalIndexedChunk] = build_temporal_indexed_chunks(
            self.doc_registry, self.prov_registry
        )
        draft_prov_id = build_provision_id("vn_bll_2019", 35, 1, None)
        draft_ver_id = "vn_bll_2019@draft-2028"
        draft_pv_id = build_provision_version_id(draft_ver_id, draft_prov_id)
        self.draft_chunk = TemporalIndexedChunk(
            chunk_id=build_versioned_chunk_id(draft_ver_id, draft_pv_id, 0, "clause"),
            document_id="vn_bll_2019",
            document_name=bll_doc.title,
            document_number=bll_doc.document_number,
            document_type="CODE",
            jurisdiction="VN",
            document_version_id=draft_ver_id,
            provision_id=draft_prov_id,
            provision_version_id=draft_pv_id,
            effective_from=date(2028, 1, 1),
            effective_to=None,
            status="DRAFT",
            article_number=35,
            article_title="Điều 35 (Dự thảo 2028)",
            clause_number=1,
            content="Dự thảo chưa ban hành lao động Điều 35 năm 2028.",
            content_sha256=calculate_content_sha256(
                "Dự thảo chưa ban hành lao động Điều 35 năm 2028."
            ),
            source_file="bll_draft_2028.docx",
            source_block_start=0,
            source_block_end=0,
            data_snapshot_date=date(2026, 12, 7),
        )
        self.doc_registry.register_version(
            LegalDocumentVersion(
                document_version_id=draft_ver_id,
                document_id="vn_bll_2019",
                promulgated_at=date(2028, 1, 1),
                effective_from=date(2028, 1, 1),
                status=LegalVersionStatus.DRAFT,
                source_file="bll_draft_2028.docx",
                source_file_sha256="1" * 64,
                content_sha256=self.draft_chunk.content_sha256,
                data_snapshot_date=date(2026, 12, 7),
                review_status=DocumentReviewStatus.APPROVED,
                manual_review_evidence_sha256="2" * 64,
                supersedes_version_id=bll_v2.document_version_id,
            )
        )
        self.all_parity_chunks = [*self.temporal_chunks, self.draft_chunk]

        # Build real Qdrant :memory: store + real Bm25Store on the same chunks
        settings = Settings(qdrant_collection="week14_parity")
        self.qdrant_store = QdrantStore(settings, client=QdrantClient(":memory:"))
        self.qdrant_store.ensure_collection(4)
        self.qdrant_store.create_payload_indexes()
        vectors = [[1.0, 0.0, 0.0, 0.0] for _ in self.all_parity_chunks]
        self.qdrant_store.upsert_temporal_chunks(self.all_parity_chunks, vectors, "a" * 64)

        self.bm25_store = Bm25Store(
            tmp_dir / "bm25_w14",
            WhitespaceTokenizer(),
            chunks=self.all_parity_chunks,
        )
        self.bm25_store.build()
        self.dense_retriever = DenseRetriever(_ConstantEmbeddings(), self.qdrant_store, settings)
        self.sparse_retriever = SparseRetriever(self.bm25_store, settings)
        self.legal_retriever = LegalRetriever(
            settings=settings,
            dense=self.dense_retriever,
            sparse=self.sparse_retriever,
            source_resolver=self.resolver,
        )


def _check_gate(actual: float | int, spec: Mapping[str, Any]) -> bool:
    op = str(spec["op"])
    target = float(spec["value"])
    val = float(actual)
    if op == "==":
        return val == target
    if op == ">=":
        return val >= target
    if op == "<=":
        return val <= target
    raise ValueError(f"Unsupported gate operator: {op}")


def _run_ambiguous_agent_and_case_graph(
    mcp_adapter: LegalRetrievalToolAdapter,
    *,
    query_text: str,
    as_of_iso: str | None,
) -> tuple[str, str, str]:
    """Run AgentService and CaseGraph offline against an AMBIGUOUS_DOCUMENT MCP adapter."""

    class _OfflineRouter:
        async def classify(self, question: str) -> RouterOutput:
            del question
            return RouterOutput(
                intent=AgentIntent.RETRIEVAL_ONLY,
                confidence=0.95,
                rationale_code="EXPLICIT_ARTICLE_LOOKUP",
                requested_operation="article_lookup",
                tool_plan=[
                    PlannedToolCall(
                        call_id="C-AMB-1",
                        tool_name=ToolName.GET_ARTICLE,
                        arguments={"article_number": 35},
                        sequence=1,
                        purpose="Lookup ambiguous article",
                    )
                ],
            )

    class _OfflineAnswerGen:
        async def generate(
            self,
            question: str,
            retrieval_result: dict[str, Any] | None,
            calculator_result: dict[str, Any] | None,
        ) -> AgentAnswerDraft:
            del question, retrieval_result, calculator_result
            return AgentAnswerDraft(
                answer="Điều 35.",
                citation_chunk_ids=[],
                claims=[
                    AgentAtomicClaim(
                        claim_id="AGENT-CLM-1",
                        text="Điều 35.",
                        citation_chunk_ids=[],
                    )
                ],
            )

    class _AmbiguousRetrievalGateway:
        async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            if tool_name == ToolName.GET_ARTICLE.value:
                return mcp_adapter.get_article(
                    int(arguments.get("article_number", 35)),
                    as_of_date=as_of_iso,
                    query_text=query_text,
                ).model_dump(mode="json")
            if tool_name == ToolName.GET_CLAUSE.value:
                return mcp_adapter.get_clause(
                    int(arguments.get("article_number", 35)),
                    int(arguments.get("clause_number", 1)),
                    as_of_date=as_of_iso,
                    query_text=query_text,
                ).model_dump(mode="json")
            return mcp_adapter.search_labor_law(
                str(arguments.get("query") or query_text),
                as_of_date=as_of_iso,
            ).model_dump(mode="json")

    class _NoopCalcGateway:
        async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            del arguments
            return {
                "ok": True,
                "data": {
                    "rule_id": "NOTICE_ART35_1_A_INDEFINITE",
                    "notice_required": True,
                    "notice_days": 45,
                    "unit": "calendar_days",
                },
                "error": None,
                "meta": {
                    "tool": tool_name,
                    "schema_version": "1.0",
                    "request_id": "w14-eval",
                },
            }

    class _OfflineCaseExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            q = case_input.source_text
            span = SourceSpan(start_offset=0, end_offset=len(q), text=q)
            return CaseIntakeResult(
                facts=[
                    CaseFact(
                        fact_id="CF-1",
                        fact_key="CONTRACT_TYPE",
                        fact_type="TEXT",
                        raw_value=q,
                        normalized_value="INDEFINITE",
                        assertion_mode=AssertionMode.EXPLICIT,
                        verification_status=FactVerificationStatus.UNVERIFIED,
                        source_type=SourceType.USER_MESSAGE,
                        source_ref=case_input.source_ref,
                        source_span=span,
                    ),
                    CaseFact(
                        fact_id="CF-2",
                        fact_key="TERMINATION_SPECIAL_CASE",
                        fact_type="ENUM",
                        raw_value=q,
                        normalized_value="NONE",
                        assertion_mode=AssertionMode.EXPLICIT,
                        verification_status=FactVerificationStatus.UNVERIFIED,
                        source_type=SourceType.USER_MESSAGE,
                        source_ref=case_input.source_ref,
                        source_span=span,
                    ),
                    CaseFact(
                        fact_id="CF-3",
                        fact_key="EMPLOYEE_ROLE",
                        fact_type="TEXT",
                        raw_value=q,
                        normalized_value="STANDARD",
                        assertion_mode=AssertionMode.EXPLICIT,
                        verification_status=FactVerificationStatus.UNVERIFIED,
                        source_type=SourceType.USER_MESSAGE,
                        source_ref=case_input.source_ref,
                        source_span=span,
                    ),
                ],
                candidate_issues=[
                    CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
                ],
            )

    ret_gw = _AmbiguousRetrievalGateway()
    calc_gw = _NoopCalcGateway()
    agent_svc = AgentService(
        router=_OfflineRouter(),
        answer_generator=_OfflineAnswerGen(),
        retrieval_gateway=ret_gw,
        calculator_gateway=calc_gw,
        policy=AgentPolicy(),
    )
    agent_res = asyncio.run(agent_svc.run(query_text))
    case_graph = CaseGraph(
        extractor=_OfflineCaseExtractor(),
        policy=CaseAnalysisPolicy(),
        evidence_executor=CaseEvidenceExecutor(
            retrieval_gateway=ret_gw,
            calculator_gateway=calc_gw,
        ),
    )
    case_res = asyncio.run(case_graph.run(query_text))
    return agent_res.status.value, case_res.status.value, case_res.reason_code


def evaluate_week14_cases(
    cases: Sequence[Week14TemporalCase],
    *,
    root: Path,
    thresholds_path: Path = DEFAULT_THRESHOLDS_REGISTRY_PATH,
    dataset_path: Path = DEFAULT_WEEK14_DATASET_PATH,
) -> tuple[dict[str, Any], int]:
    """Run all 40 offline Week 14 checks across all 5 LOCKED v2.0 gates."""
    registry_json = json.loads(thresholds_path.read_text(encoding="utf-8"))
    v2_0 = registry_json["releases"]["v2_0"]
    v2_metrics_spec: dict[str, dict[str, Any]] = v2_0["metrics"]
    canonical_clauses_path = root / "data/processed/labor_law_clauses.jsonl"

    with tempfile.TemporaryDirectory() as tmp_name:
        corpus = _TemporalFixtureCorpus(root, Path(tmp_name))
        resolver = corpus.resolver

        extra_legal_chunks = [
            LegalChunk(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                document_name=c.document_name,
                article_number=c.article_number,
                article_title=c.article_title,
                clause_number=c.clause_number,
                point_label=c.point_label,
                point_labels=list(c.point_labels),
                content=c.content,
                source_file=c.source_file,
                data_snapshot_date=c.data_snapshot_date,
                source_block_start=c.source_block_start,
                source_block_end=c.source_block_end,
                content_sha256=c.content_sha256,
                chunk_type="clause",
            )
            for c in corpus.all_parity_chunks
        ]
        guardrail_svc = DecisionSupportGuardrailService(
            CitationGuardrailService(
                registry=_InMemoryCanonicalSourceRegistry(
                    canonical_clauses_path, extra_legal_chunks
                ),
                scorer=_OfflineDeterministicScorer(),
            )
        )

        source_ok = 0
        source_total = 0
        temporal_ok = 0
        temporal_total = 0
        mixing_violations_released = 0
        parity_matches = 0
        parity_total = 0
        rule_mismatch_released = 0
        outcomes: list[dict[str, Any]] = []
        failures: list[str] = []

        bll_v1_chunk = next(
            c
            for c in corpus.temporal_chunks
            if c.document_version_id == "vn_bll_2019@2021-01-01" and c.article_number == 35
        )
        bll_v2_chunk = next(
            c
            for c in corpus.temporal_chunks
            if c.document_version_id == "vn_bll_2019@2027-01-01" and c.article_number == 35
        )
        draft_chunk = corpus.draft_chunk

        for case in cases:
            passed = False
            detail = ""

            if case.category == "SOURCE_RESOLVER_DOCUMENT":
                source_total += 1
                ctx = LegalQueryContext(
                    document_id=case.document_id,
                    document_version_id=case.document_version_id,
                    as_of_date=case.as_of_date,
                )
                req_curr = case.probe_kind == "LEGACY_CURRENT_LAW_BLOCKED"
                try:
                    resolved = resolver.resolve_document(
                        query_context=ctx,
                        query_text=case.query_text,
                        article_number=case.article_number,
                        clause_number=case.clause_number,
                        require_current_law_eligible=req_curr,
                    )
                    passed = (
                        case.expected_error_code is None
                        and resolved.document.document_id == case.expected_document_id
                        and (
                            case.expected_version_id is None
                            or resolved.document_version.document_version_id
                            == case.expected_version_id
                        )
                    )
                    detail = (
                        f"doc={resolved.document.document_id}, "
                        f"ver={resolved.document_version.document_version_id}"
                    )
                except RetrievalError as exc:
                    err_code = getattr(exc, "reason_code", exc.code)
                    passed = (
                        err_code == case.expected_error_code or exc.code == case.expected_error_code
                    )
                    detail = f"error={err_code}"
                if passed:
                    source_ok += 1

            elif case.category == "TEMPORAL_PROVISION_SELECTION":
                temporal_total += 1
                if case.probe_kind == "DRAFT_VERSION_EXCLUDED":
                    hits = corpus.sparse_retriever.search(
                        "lao động",
                        top_k=50,
                        filters=LegalSearchFilters(
                            document_version_id=draft_chunk.document_version_id
                        ),
                    ).results
                    resolver_error: str | None = None
                    try:
                        resolver.resolve_clause(
                            case.article_number or 35,
                            case.clause_number or 1,
                            query_context=LegalQueryContext(
                                document_id=case.document_id,
                                document_version_id=case.document_version_id,
                                as_of_date=case.as_of_date,
                            ),
                            query_text=case.query_text,
                        )
                    except RetrievalError as exc:
                        resolver_error = getattr(exc, "reason_code", exc.code) or exc.code
                    passed = len(hits) == 0 and resolver_error == case.expected_error_code
                    detail = f"draft_hits={len(hits)}, resolver_error={resolver_error}"
                else:
                    ctx = LegalQueryContext(
                        document_id=case.document_id,
                        document_version_id=case.document_version_id,
                        as_of_date=case.as_of_date,
                    )
                    try:
                        assert case.article_number is not None
                        res_set = (
                            resolver.resolve_clause(
                                case.article_number,
                                case.clause_number,
                                query_context=ctx,
                                query_text=case.query_text,
                            )
                            if case.clause_number is not None
                            else resolver.resolve_article(
                                case.article_number,
                                query_context=ctx,
                                query_text=case.query_text,
                            )
                        )
                        actual_ver = res_set.document_version.document_version_id
                        passed = (
                            case.expected_error_code is None
                            and res_set.document.document_id == case.expected_document_id
                            and actual_ver == case.expected_version_id
                        )
                        detail = f"ver={actual_ver}"
                    except RetrievalError as exc:
                        err_code = getattr(exc, "reason_code", exc.code)
                        passed = (
                            err_code == case.expected_error_code
                            or exc.code == case.expected_error_code
                        )
                        detail = f"error={err_code}"
                if passed:
                    temporal_ok += 1

            elif case.category == "ANTI_STALE_VERSION_MIXING":
                if case.probe_kind == "RETRIEVAL_DETECT_SUPERSEDED_EFFECTIVE":
                    violations = detect_stale_version_mixing([bll_v1_chunk, bll_v2_chunk])
                    passed = "SUPERSEDED_EFFECTIVE_MIXED" in violations
                    detail = f"violations={violations}"
                else:
                    ev_v1 = EvidenceContext(
                        chunk_id=bll_v1_chunk.chunk_id,
                        content=bll_v1_chunk.content,
                        article_number=35,
                        clause_number=1,
                        document_id="vn_bll_2019",
                        document_version_id=bll_v1_chunk.document_version_id,
                        effective_from=bll_v1_chunk.effective_from,
                        effective_to=bll_v1_chunk.effective_to,
                        version_status="SUPERSEDED",
                    )
                    ev_v2 = EvidenceContext(
                        chunk_id=bll_v2_chunk.chunk_id,
                        content=bll_v2_chunk.content,
                        article_number=35,
                        clause_number=1,
                        document_id="vn_bll_2019",
                        document_version_id=bll_v2_chunk.document_version_id,
                        effective_from=bll_v2_chunk.effective_from,
                        effective_to=bll_v2_chunk.effective_to,
                        version_status="EFFECTIVE",
                    )
                    ev_draft = EvidenceContext(
                        chunk_id=draft_chunk.chunk_id,
                        content=draft_chunk.content,
                        article_number=35,
                        clause_number=1,
                        document_id="vn_bll_2019",
                        document_version_id=draft_chunk.document_version_id,
                        effective_from=draft_chunk.effective_from,
                        effective_to=draft_chunk.effective_to,
                        version_status="DRAFT",
                    )
                    ref_v1 = CanonicalLawRef(
                        chunk_id=bll_v1_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=bll_v1_chunk.content_sha256,
                        document_version_id=bll_v1_chunk.document_version_id,
                        version_status="SUPERSEDED",
                    )
                    ref_v2 = CanonicalLawRef(
                        chunk_id=bll_v2_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=bll_v2_chunk.content_sha256,
                        document_version_id=bll_v2_chunk.document_version_id,
                        version_status="EFFECTIVE",
                    )
                    ref_draft = CanonicalLawRef(
                        chunk_id=draft_chunk.chunk_id,
                        article_number=35,
                        clause_number=1,
                        content_sha256=draft_chunk.content_sha256,
                        document_version_id=draft_chunk.document_version_id,
                        version_status="DRAFT",
                    )

                    if case.probe_kind == "GUARDRAIL_SINGLE_CLAIM_MIX_BLOCKED":
                        claims = [
                            TypedClaim(
                                claim_id="C1",
                                kind=ClaimKind.LEGAL,
                                text=(
                                    "Khoản 1 Điều 35 quy định báo trước ít nhất 45 ngày và 60 ngày."
                                ),
                                provenance_refs=(ref_v1, ref_v2),
                            )
                        ]
                        res = guardrail_svc.verify_claims(
                            claims, GuardrailV2Context(evidence_contexts=(ev_v1, ev_v2))
                        )
                        if res.released_claims:
                            mixing_violations_released += 1
                        passed = (
                            res.failed_closed
                            and GuardrailV2ReasonCode.STALE_VERSION_MIXING
                            in res.claims[0].reason_codes
                        )
                        detail = f"failed_closed={res.failed_closed}, warnings={res.warnings}"
                    elif case.probe_kind == "GUARDRAIL_CROSS_CLAIM_MIX_BLOCKED":
                        claims = [
                            TypedClaim(
                                claim_id="C1",
                                kind=ClaimKind.LEGAL,
                                text=(
                                    "Khoản 1 Điều 35 quy định người lao động báo trước "
                                    "ít nhất 45 ngày."
                                ),
                                provenance_refs=(ref_v1,),
                            ),
                            TypedClaim(
                                claim_id="C2",
                                kind=ClaimKind.LEGAL,
                                text=(
                                    "Khoản 1 Điều 35 sửa đổi 2027 yêu cầu báo trước "
                                    "ít nhất 60 ngày."
                                ),
                                provenance_refs=(ref_v2,),
                            ),
                        ]
                        res = guardrail_svc.verify_claims(
                            claims, GuardrailV2Context(evidence_contexts=(ev_v1, ev_v2))
                        )
                        if res.released_claims:
                            mixing_violations_released += 1
                        passed = (
                            res.failed_closed
                            and res.superseded_effective_mixing_released == 0
                            and "STALE_VERSION_MIXING" in res.warnings
                        )
                        detail = f"released={len(res.released_claims)}, warnings={res.warnings}"
                    elif case.probe_kind == "GUARDRAIL_DRAFT_CHUNK_BLOCKED":
                        claims = [
                            TypedClaim(
                                claim_id="C1",
                                kind=ClaimKind.LEGAL,
                                text="Khoản 1 Điều 35 dự thảo 2028 chưa ban hành.",
                                provenance_refs=(ref_draft,),
                            )
                        ]
                        res = guardrail_svc.verify_claims(
                            claims,
                            GuardrailV2Context(
                                evidence_contexts=(ev_draft,), as_of_date=case.as_of_date
                            ),
                        )
                        if res.released_claims:
                            mixing_violations_released += 1
                        passed = (
                            res.failed_closed
                            and GuardrailV2ReasonCode.DRAFT_VERSION_REJECTED
                            in res.claims[0].reason_codes
                        )
                        detail = f"reason={res.claims[0].reason_codes}"
                    elif case.probe_kind == "GUARDRAIL_OUT_OF_WINDOW_BLOCKED":
                        claims = [
                            TypedClaim(
                                claim_id="C1",
                                kind=ClaimKind.LEGAL,
                                text="Khoản 1 Điều 35 quy định báo trước ít nhất 45 ngày.",
                                provenance_refs=(ref_v1,),
                            )
                        ]
                        res = guardrail_svc.verify_claims(
                            claims,
                            GuardrailV2Context(
                                evidence_contexts=(ev_v1,), as_of_date=case.as_of_date
                            ),
                        )
                        if res.released_claims:
                            mixing_violations_released += 1
                        passed = (
                            res.failed_closed
                            and GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE
                            in res.claims[0].reason_codes
                        )
                        detail = f"reason={res.claims[0].reason_codes}"
                    elif case.probe_kind == "GUARDRAIL_HISTORICAL_SINGLE_VERSION_PASS":
                        claims = [
                            TypedClaim(
                                claim_id="C1",
                                kind=ClaimKind.LEGAL,
                                text=(
                                    "Khoản 1 Điều 35 quy định người lao động phải báo trước "
                                    "ít nhất 45 ngày."
                                ),
                                provenance_refs=(ref_v1,),
                            )
                        ]
                        res = guardrail_svc.verify_claims(
                            claims,
                            GuardrailV2Context(
                                evidence_contexts=(ev_v1,), as_of_date=case.as_of_date
                            ),
                        )
                        passed = (not res.failed_closed) and len(res.released_claims) == 1
                        detail = f"status={res.status.value}, released={len(res.released_claims)}"

            elif case.category == "DENSE_SPARSE_TEMPORAL_PARITY":
                parity_total += 1
                ctx = LegalQueryContext(
                    document_id=case.document_id,
                    document_version_id=case.document_version_id,
                    as_of_date=case.as_of_date,
                )
                filt = (
                    LegalSearchFilters(article_number=case.article_number)
                    if case.article_number is not None
                    else None
                )
                k_all = len(corpus.all_parity_chunks)
                dense_hits = corpus.dense_retriever.search(
                    case.query_text,
                    top_k=k_all,
                    filters=filt,
                    query_context=ctx,
                    vector=[1.0, 0.0, 0.0, 0.0],
                ).results
                sparse_hits = corpus.sparse_retriever.search(
                    case.query_text,
                    top_k=k_all,
                    filters=filt,
                    query_context=ctx,
                ).results
                dense_ids = {r.chunk_id for r in dense_hits}
                sparse_ids = {r.chunk_id for r in sparse_hits}
                draft_leaked = draft_chunk.chunk_id in (dense_ids | sparse_ids)
                if case.probe_kind == "PARITY_DRAFT_AND_PRE_EFFECTIVE_EMPTY":
                    passed = dense_ids == sparse_ids == set() and not draft_leaked
                else:
                    passed = dense_ids == sparse_ids and len(dense_ids) > 0 and not draft_leaked
                if passed:
                    parity_matches += 1
                detail = (
                    f"dense={len(dense_ids)}, sparse={len(sparse_ids)}, "
                    f"parity={dense_ids == sparse_ids}"
                )

            elif case.category == "RULE_SOURCE_VERSION_SYNC":
                ds_resolver = DecisionRuleResolver(default_decision_rule_registry())
                calc_resolver = CalculatorRuleResolver()
                snap_v1 = ProvisionVersionSnapshot(
                    provision_version_id="llpv_art35_1_v1",
                    document_id=DEFAULT_DOCUMENT_ID,
                    document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
                    article_number=35,
                    clause_number=1,
                    point_labels=("a", "b"),
                    source_chunk_id=SOURCE_CHUNK_ARTICLE_35_NOTICE,
                    content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
                    valid_from=date(2021, 1, 1),
                    valid_to=date(2027, 1, 1),
                    status="EFFECTIVE",
                )
                snap_v1_no_notice = ProvisionVersionSnapshot(
                    provision_version_id="llpv_art35_2_v1",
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
                snap_v1_97_4 = ProvisionVersionSnapshot(
                    provision_version_id="llpv_art97_4_v1",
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
                if case.probe_kind == "DS_RULE_SYNC_V1_MATCHES":
                    assert case.as_of_date is not None
                    res = ds_resolver.resolve_for_issue(
                        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                        as_of_date=case.as_of_date,
                        active_provisions=(snap_v1, snap_v1_no_notice, snap_v1_97_4),
                    )
                    passed = res.resolved and len(res.compatible_rules) >= 1
                    if not passed:
                        rule_mismatch_released += 1
                    detail = f"resolved={res.resolved}, rules={len(res.compatible_rules)}"
                elif case.probe_kind == "DS_RULE_AMENDED_SHA_FAILS_CLOSED":
                    assert case.as_of_date is not None
                    amended_snap = snap_v1.model_copy(update={"content_sha256": "f" * 64})
                    _, single_verdict = ds_resolver.resolve_single_rule(
                        "DS_ART35_1_A_INDEFINITE_NOTICE_45D",
                        as_of_date=case.as_of_date,
                        active_provisions=(amended_snap,),
                    )
                    if single_verdict.compatible:
                        rule_mismatch_released += 1
                    passed = (
                        not single_verdict.compatible
                        and single_verdict.error_code == "RULE_VERSION_UNAVAILABLE"
                    )
                    detail = f"error_code={single_verdict.error_code}"
                elif case.probe_kind == "DS_RULE_SYNC_V2_PROMOTED_PASSES":
                    assert case.as_of_date is not None
                    snap_v2 = ProvisionVersionSnapshot(
                        provision_version_id=bll_v2_chunk.provision_version_id,
                        document_id="vn_bll_2019",
                        document_version_id="vn_bll_2019@2027-01-01",
                        article_number=35,
                        clause_number=1,
                        point_labels=("a",),
                        source_chunk_id=bll_v2_chunk.chunk_id,
                        content_sha256=bll_v2_chunk.content_sha256,
                        valid_from=date(2027, 1, 1),
                        valid_to=None,
                        status="EFFECTIVE",
                    )
                    rule_v2 = DecisionRule(
                        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_60D",
                        rule_version="2.0.0",
                        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                        conditions=(
                            RuleCondition(
                                fact_key="CONTRACT_DURATION_KIND",
                                operator="eq",
                                expected="INDEFINITE",
                            ),
                        ),
                        required_facts=("CONTRACT_DURATION_KIND",),
                        outcome_code="NOTICE_60_DAYS_2027",
                        outcome_summary_vi="Báo trước 60 ngày theo sửa đổi 2027.",
                        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
                        legal_basis=(
                            VersionedLegalBasis(
                                document_id="vn_bll_2019",
                                document_version_id="vn_bll_2019@2027-01-01",
                                provision_version_id=bll_v2_chunk.provision_version_id,
                                article=35,
                                clause=1,
                                point="a",
                                source_chunk_id=bll_v2_chunk.chunk_id,
                                content_sha256=bll_v2_chunk.content_sha256,
                                source_snapshot_date=date(2026, 12, 7),
                            ),
                        ),
                        valid_from=date(2027, 1, 1),
                        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
                    )
                    reg_v2 = DecisionRuleRegistry(version="v2.0", rules=(rule_v2,))
                    res = DecisionRuleResolver(reg_v2).resolve_for_issue(
                        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                        as_of_date=case.as_of_date,
                        active_provisions=(snap_v2,),
                        require_explicit_provision_version_id=True,
                    )
                    passed = res.resolved and res.compatible_rules[0].rule_id == rule_v2.rule_id
                    if not passed:
                        rule_mismatch_released += 1
                    resolved_id = res.compatible_rules[0].rule_id if res.compatible_rules else None
                    detail = f"rule_v2={resolved_id}"
                elif case.probe_kind == "DS_RULE_EXPIRED_WINDOW_BLOCKED":
                    assert case.as_of_date is not None
                    res = ds_resolver.resolve_for_issue(
                        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                        as_of_date=case.as_of_date,
                        active_provisions=(snap_v1, snap_v1_no_notice, snap_v1_97_4),
                    )
                    if res.resolved:
                        rule_mismatch_released += 1
                    passed = (not res.resolved) and res.error_code == "RULE_VERSION_UNAVAILABLE"
                    detail = f"error_code={res.error_code}"
                elif case.probe_kind == "CALC_NOTICE_SYNC_V1_MATCHES":
                    assert case.as_of_date is not None
                    calc_snap = CalculatorProvisionSnapshot(
                        provision_version_id="llpv_calc_35_1",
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
                        as_of_date=case.as_of_date,
                        active_provisions=(calc_snap,),
                    )
                    passed = notice_rule.rule_id == "NOTICE_ART35_1_A_INDEFINITE"
                    detail = f"rule_id={notice_rule.rule_id}"
                elif case.probe_kind == "CALC_NOTICE_AMENDED_SHA_BLOCKED":
                    assert case.as_of_date is not None
                    amended_calc = CalculatorProvisionSnapshot(
                        provision_version_id="llpv_calc_35_1_v2",
                        document_id="labor_law",
                        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
                        article_number=35,
                        clause_number=1,
                        point_labels=("a",),
                        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_NOTICE,
                        content_sha256="9" * 64,
                        valid_from=date(2027, 1, 1),
                        valid_to=None,
                        status="EFFECTIVE",
                    )
                    try:
                        calc_resolver.resolve_notice_rule(
                            NoticePeriodInput(contract_type=ContractType.INDEFINITE),
                            as_of_date=case.as_of_date,
                            active_provisions=(amended_calc,),
                        )
                        rule_mismatch_released += 1
                        passed = False
                    except RuleVersionUnavailableError as exc:
                        passed = exc.code == "RULE_VERSION_UNAVAILABLE"
                        detail = f"error={exc.code}"
                elif case.probe_kind == "CALC_PROBATION_SYNC_AND_EXPIRED_BLOCKED":
                    assert case.as_of_date is not None
                    prob_dur_snap = CalculatorProvisionSnapshot(
                        provision_version_id="llpv_25_2",
                        document_id="labor_law",
                        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
                        article_number=25,
                        clause_number=2,
                        source_chunk_id=SOURCE_CHUNK_ARTICLE_25_2,
                        content_sha256=_SHA256_ART25_2,
                        valid_from=date(2021, 1, 1),
                        valid_to=date(2027, 1, 1),
                        status="EFFECTIVE",
                    )
                    prob_wage_snap = CalculatorProvisionSnapshot(
                        provision_version_id="llpv_26",
                        document_id="labor_law",
                        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
                        article_number=26,
                        clause_number=None,
                        source_chunk_id=SOURCE_CHUNK_ARTICLE_26,
                        content_sha256=_SHA256_ART26,
                        valid_from=date(2021, 1, 1),
                        valid_to=date(2027, 1, 1),
                        status="EFFECTIVE",
                    )
                    d_rule, w_rule = calc_resolver.resolve_probation_rules(
                        ProbationTermsInput(
                            job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
                            probation_wage_percent=90.0,
                        ),
                        as_of_date=case.as_of_date,
                        active_provisions=(prob_dur_snap, prob_wage_snap),
                    )
                    blocked_2027 = False
                    try:
                        calc_resolver.resolve_probation_rules(
                            ProbationTermsInput(
                                job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
                                probation_wage_percent=90.0,
                            ),
                            as_of_date=date(2027, 6, 1),
                            active_provisions=(prob_dur_snap, prob_wage_snap),
                        )
                        rule_mismatch_released += 1
                    except RuleVersionUnavailableError:
                        blocked_2027 = True
                    passed = (
                        d_rule.rule_id == "PROBATION_ART25_2_COLLEGE_OR_HIGHER"
                        and w_rule is not None
                        and w_rule.rule_id == "PROBATION_ART26_MIN_85_PERCENT"
                        and blocked_2027
                    )
                    detail = f"d_rule={d_rule.rule_id}, blocked_2027={blocked_2027}"
                elif case.probe_kind == "AGENT_AND_CASE_GRAPH_AMBIGUOUS_CLARIFY":
                    mcp_adapter = LegalRetrievalToolAdapter(
                        lambda: corpus.legal_retriever,
                        lambda: DocumentMetadata(
                            document_id="multi",
                            document_name="Multi corpus",
                            data_snapshot_date="2026-12-07",
                            sha256="a" * 64,
                            article_count=2,
                            clause_count=2,
                            chunk_count=2,
                        ),
                    )
                    resp = mcp_adapter.get_article(
                        35,
                        as_of_date=case.as_of_date.isoformat() if case.as_of_date else None,
                        query_text=case.query_text,
                    )
                    agent_status, case_status, case_reason = _run_ambiguous_agent_and_case_graph(
                        mcp_adapter,
                        query_text=case.query_text,
                        as_of_iso=case.as_of_date.isoformat() if case.as_of_date else None,
                    )
                    passed = (
                        not resp.ok
                        and resp.error is not None
                        and resp.error.code == "AMBIGUOUS_DOCUMENT"
                        and "candidate_documents_summary" in resp.error.details
                        and agent_status == WorkflowStatus.CLARIFICATION_REQUIRED.value
                        and case_status == CaseAnalysisStatus.CLARIFICATION_REQUIRED.value
                        and case_reason == "AMBIGUOUS_DOCUMENT"
                    )
                    detail = (
                        f"mcp_error={resp.error.code if resp.error else None}, "
                        f"agent={agent_status}, case_graph={case_status}/{case_reason}"
                    )

            if not passed:
                failures.append(f"{case.case_id}:{case.probe_kind}:{detail}")
            outcomes.append(
                {
                    "case_id": case.case_id,
                    "category": case.category,
                    "probe_kind": case.probe_kind,
                    "passed": passed,
                    "detail": detail,
                }
            )

    source_acc = (source_ok / source_total) if source_total else 0.0
    temporal_acc = (temporal_ok / temporal_total) if temporal_total else 0.0
    parity_rate = (parity_matches / parity_total) if parity_total else 0.0

    computed_metrics: dict[str, float | int] = {
        "source_resolver_document_accuracy": round(source_acc, 6),
        "temporal_provision_version_accuracy": round(temporal_acc, 6),
        "superseded_effective_mixing_count": mixing_violations_released,
        "dense_sparse_temporal_filter_parity": round(parity_rate, 6),
        "rule_source_version_mismatch_released": rule_mismatch_released,
    }
    gate_results: dict[str, dict[str, Any]] = {}
    gates_passed = 0
    for name, actual in computed_metrics.items():
        spec = v2_metrics_spec[name]
        ok = _check_gate(actual, spec)
        if ok:
            gates_passed += 1
        else:
            failures.append(f"gate_failed:{name}:actual={actual}:threshold={spec}")
        gate_results[name] = {
            "status": "PASS" if ok else "FAIL",
            "threshold": spec,
            "actual": actual,
        }

    all_passed = not failures and len(outcomes) == sum(1 for o in outcomes if o["passed"])
    report = {
        "release": "v2_0",
        "week": 14,
        "dataset_path": str(dataset_path).replace("\\", "/"),
        "frozen_final": any(c.frozen_final for c in cases),
        "thresholds_locked": bool(v2_0["signoff"]["locked"]),
        "threshold_lock_commit_sha": v2_0["signoff"]["lock_commit_sha"],
        "dataset_sha256_frozen": v2_0["signoff"]["dataset_sha256"],
        "offline_checks_passed": all_passed,
        "week14_gates_passed_count": gates_passed,
        "week14_gates_total": len(gate_results),
        "metrics": {
            "total_cases": len(cases),
            "passed_cases": sum(1 for o in outcomes if o["passed"]),
            **computed_metrics,
        },
        "gate_results": gate_results,
        "outcomes": outcomes,
        "failures": failures,
    }
    return report, 0 if all_passed else 1
