from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient, models

from vietnamese_labor_law_assistant.common.settings import Settings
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
    calculate_content_sha256,
)
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk
from vietnamese_labor_law_assistant.ingestion.provision_registry import (
    CanonicalProvisionRegistry,
    build_versioned_entities_from_chunks,
)
from vietnamese_labor_law_assistant.retrieval.bm25_store import Bm25Store
from vietnamese_labor_law_assistant.retrieval.dense import DenseRetriever
from vietnamese_labor_law_assistant.retrieval.filters import matches_filters
from vietnamese_labor_law_assistant.retrieval.hybrid import HybridRetriever
from vietnamese_labor_law_assistant.retrieval.lexical_tokenizers import WhitespaceTokenizer
from vietnamese_labor_law_assistant.retrieval.models import LegalSearchFilters
from vietnamese_labor_law_assistant.retrieval.qdrant_store import VECTOR_NAME, QdrantStore
from vietnamese_labor_law_assistant.retrieval.sparse import SparseRetriever
from vietnamese_labor_law_assistant.retrieval.temporal import (
    LegalQueryContext,
    TemporalIndexedChunk,
    build_temporal_indexed_chunks,
    date_to_utc_ts,
    detect_stale_version_mixing,
    matches_temporal_validity,
)


class _DummyEmbeddings:
    dimension = 2

    def embed_documents(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        del text
        return [1.0, 0.0]

    def ensure_available(self) -> None:
        return None


def _chunk(doc_id: str, article: int, clause: int, text: str, snap: date) -> LegalChunk:
    return LegalChunk(
        chunk_id=build_chunk_id(doc_id, article, clause, None, 0, "clause"),
        document_id=doc_id,
        document_name="Bộ luật Lao động 2019",
        article_number=article,
        article_title=f"Điều {article}",
        clause_number=clause,
        content=text,
        source_file="bll.docx",
        data_snapshot_date=snap,
        source_block_start=0,
        source_block_end=0,
        content_sha256=calculate_content_sha256(text),
        chunk_type="clause",
    )


def test_query_context_validation_and_utc_timestamp() -> None:
    ctx = LegalQueryContext(document_id="  vn_bll_2019  ", as_of_date=date(2027, 1, 1))
    assert ctx.document_id == "vn_bll_2019"
    assert ctx.jurisdiction == "VN"
    assert date_to_utc_ts(date(1970, 1, 1)) == 0
    assert date_to_utc_ts(date(2027, 1, 1)) > date_to_utc_ts(date(2026, 12, 31))
    with pytest.raises(ValidationError):
        LegalQueryContext(document_id="   ")
    with pytest.raises(ValidationError):
        LegalQueryContext(jurisdiction="   ")


def test_matches_temporal_validity_and_stale_mixing_detection() -> None:
    doc_reg = CanonicalDocumentRegistry()
    prov_reg = CanonicalProvisionRegistry()
    doc_reg.register_document(
        LegalDocument(
            document_id="vn_bll_2019",
            document_number="45/2019/QH14",
            title="Bộ luật Lao động 2019",
            authority="Quốc hội",
            document_type=LegalDocumentType.CODE,
        )
    )
    v1 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2021-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2021, 1, 1),
        effective_to=date(2027, 1, 1),
        status=LegalVersionStatus.SUPERSEDED,
        source_file="v1.docx",
        source_file_sha256="a" * 64,
        content_sha256="b" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="c" * 64,
    )
    v2 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2027-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2027, 1, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="v2.docx",
        source_file_sha256="d" * 64,
        content_sha256="e" * 64,
        data_snapshot_date=date(2026, 12, 7),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="f" * 64,
        supersedes_version_id=v1.document_version_id,
    )
    doc_reg.register_version(v1)
    doc_reg.register_version(v2)
    prov_reg.register_version_entities(
        *build_versioned_entities_from_chunks(
            [_chunk("vn_bll_2019", 35, 1, "Báo trước 45 ngày lao động.", date(2026, 7, 10))],
            document_version_id=v1.document_version_id,
            valid_from=date(2021, 1, 1),
            valid_to=date(2027, 1, 1),
        )
    )
    prov_reg.register_version_entities(
        *build_versioned_entities_from_chunks(
            [_chunk("vn_bll_2019", 35, 1, "Báo trước 60 ngày lao động.", date(2026, 12, 7))],
            document_version_id=v2.document_version_id,
            valid_from=date(2027, 1, 1),
        )
    )

    chunks = build_temporal_indexed_chunks(doc_reg, prov_reg)
    c_v1 = next(c for c in chunks if c.document_version_id == v1.document_version_id)
    c_v2 = next(c for c in chunks if c.document_version_id == v2.document_version_id)

    assert matches_temporal_validity(c_v1, as_of_date=date(2026, 12, 31))
    assert not matches_temporal_validity(c_v1, as_of_date=date(2027, 1, 1))
    assert not matches_temporal_validity(c_v2, as_of_date=date(2026, 12, 31))
    assert matches_temporal_validity(c_v2, as_of_date=date(2027, 1, 1))

    mixing = detect_stale_version_mixing([c_v1, c_v2])
    assert "SUPERSEDED_EFFECTIVE_MIXED" in mixing
    assert "MULTIPLE_VERSIONS_SAME_DOCUMENT_MIXED" in mixing
    assert detect_stale_version_mixing([c_v1], as_of_date=date(2023, 6, 1)) == ()

    conflicting = matches_filters(
        c_v2,
        LegalSearchFilters(document_id="vn_bll_2019", as_of_date=date(2023, 6, 1)),
        query_context=LegalQueryContext(document_id="other_doc"),
    )
    assert conflicting is False


def test_qdrant_and_bm25_temporal_filter_parity(tmp_path: Path) -> None:
    c_old = TemporalIndexedChunk(
        chunk_id="llv2_" + ("1" * 32),
        document_id="vn_bll_2019",
        document_name="BLLĐ 2019",
        document_type="CODE",
        document_version_id="vn_bll_2019@2021-01-01",
        provision_id="llp_" + ("1" * 24),
        provision_version_id="llpv_" + ("1" * 32),
        effective_from=date(2021, 1, 1),
        effective_to=date(2027, 1, 1),
        status="SUPERSEDED",
        article_number=35,
        clause_number=1,
        point_label="a",
        point_labels=("a",),
        content="Lao động báo trước 45 ngày theo bản 2021.",
        content_sha256=calculate_content_sha256("Lao động báo trước 45 ngày theo bản 2021."),
        source_file="v1.docx",
        source_block_start=0,
        source_block_end=0,
        data_snapshot_date=date(2026, 7, 10),
    )
    c_new = TemporalIndexedChunk(
        chunk_id="llv2_" + ("2" * 32),
        document_id="vn_bll_2019",
        document_name="BLLĐ 2019",
        document_type="CODE",
        document_version_id="vn_bll_2019@2027-01-01",
        provision_id="llp_" + ("1" * 24),
        provision_version_id="llpv_" + ("2" * 32),
        effective_from=date(2027, 1, 1),
        effective_to=None,
        status="EFFECTIVE",
        article_number=35,
        clause_number=1,
        point_label="a",
        point_labels=("a",),
        content="Lao động báo trước 60 ngày theo bản 2027.",
        content_sha256=calculate_content_sha256("Lao động báo trước 60 ngày theo bản 2027."),
        source_file="v2.docx",
        source_block_start=0,
        source_block_end=0,
        data_snapshot_date=date(2026, 12, 7),
    )
    c_draft = c_new.model_copy(
        update={
            "chunk_id": "llv2_" + ("3" * 32),
            "document_version_id": "vn_bll_2019@draft-2028",
            "provision_version_id": "llpv_" + ("3" * 32),
            "status": "DRAFT",
        }
    )

    chunks = [c_old, c_new, c_draft]
    settings = Settings(qdrant_collection="parity_unit")
    client = QdrantClient(":memory:")
    client.create_collection(
        collection_name="parity_unit",
        vectors_config={VECTOR_NAME: models.VectorParams(size=2, distance=models.Distance.COSINE)},
    )
    qstore = QdrantStore(settings, client=client)
    qstore.upsert_temporal_chunks(chunks, [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]], "f" * 64)

    bm25 = Bm25Store(tmp_path / "bm25", WhitespaceTokenizer(), chunks=chunks)
    bm25.build()
    dense = DenseRetriever(_DummyEmbeddings(), qstore, settings)
    sparse = SparseRetriever(bm25, settings)
    hybrid = HybridRetriever(dense, sparse)

    for probe_date, expected_id in [
        (date(2023, 6, 1), c_old.chunk_id),
        (date(2026, 12, 31), c_old.chunk_id),
        (date(2027, 1, 1), c_new.chunk_id),
    ]:
        ctx = LegalQueryContext(as_of_date=probe_date)
        d_ids = {r.chunk_id for r in dense.search("lao động", top_k=10, query_context=ctx).results}
        s_ids = {r.chunk_id for r in sparse.search("lao động", top_k=10, query_context=ctx).results}
        h_ids = {r.chunk_id for r in hybrid.search("lao động", top_k=10, query_context=ctx).results}
        assert d_ids == s_ids == h_ids == {expected_id}
