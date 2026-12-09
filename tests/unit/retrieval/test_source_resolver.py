from __future__ import annotations

from datetime import date

import pytest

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
from vietnamese_labor_law_assistant.retrieval.errors import (
    AmbiguousDocumentError,
    ArticleNotFoundError,
    TemporalResolutionError,
)
from vietnamese_labor_law_assistant.retrieval.service import LegalRetriever
from vietnamese_labor_law_assistant.retrieval.source_resolver import SourceResolver
from vietnamese_labor_law_assistant.retrieval.temporal import LegalQueryContext


def _chunk(doc_id: str, doc_name: str, article: int, clause: int, text: str) -> LegalChunk:
    return LegalChunk(
        chunk_id=build_chunk_id(doc_id, article, clause, None, 0, "clause"),
        document_id=doc_id,
        document_name=doc_name,
        article_number=article,
        article_title=f"Điều {article}",
        clause_number=clause,
        content=text,
        source_file=f"{doc_id}.docx",
        data_snapshot_date=date(2026, 7, 10),
        source_block_start=0,
        source_block_end=0,
        content_sha256=calculate_content_sha256(text),
        chunk_type="clause",
    )


def _build_resolver() -> SourceResolver:
    doc_reg = CanonicalDocumentRegistry()
    prov_reg = CanonicalProvisionRegistry()

    bll = LegalDocument(
        document_id="vn_bll_2019",
        document_number="45/2019/QH14",
        title="Bộ luật Lao động 2019",
        authority="Quốc hội",
        document_type=LegalDocumentType.CODE,
        aliases=("BLLĐ 2019",),
    )
    doc_reg.register_document(bll)
    bll_v1 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2021-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2021, 1, 1),
        status=LegalVersionStatus.PARTIALLY_AMENDED,
        source_file="bll_v1.docx",
        source_file_sha256="a" * 64,
        content_sha256="b" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="c" * 64,
    )
    doc_reg.register_version(bll_v1)
    p20, pv20, c20 = build_versioned_entities_from_chunks(
        [_chunk("vn_bll_2019", bll.title, 20, 1, "Điều 20 bản gốc.")],
        document_version_id=bll_v1.document_version_id,
        valid_from=date(2021, 1, 1),
    )
    p35_1, pv35_1, c35_1 = build_versioned_entities_from_chunks(
        [_chunk("vn_bll_2019", bll.title, 35, 1, "Điều 35 bản 2021.")],
        document_version_id=bll_v1.document_version_id,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
    )
    prov_reg.register_version_entities([*p20, *p35_1], [*pv20, *pv35_1], [*c20, *c35_1])

    bll_v2 = LegalDocumentVersion(
        document_version_id="vn_bll_2019@2027-01-01",
        document_id="vn_bll_2019",
        effective_from=date(2027, 1, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="bll_v2.docx",
        source_file_sha256="d" * 64,
        content_sha256="e" * 64,
        data_snapshot_date=date(2026, 12, 7),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="f" * 64,
        supersedes_version_id=bll_v1.document_version_id,
    )
    doc_reg.register_version(bll_v2)
    p35_2, pv35_2, c35_2 = build_versioned_entities_from_chunks(
        [_chunk("vn_bll_2019", bll.title, 35, 1, "Điều 35 bản sửa đổi 2027.")],
        document_version_id=bll_v2.document_version_id,
        valid_from=date(2027, 1, 1),
    )
    prov_reg.register_version_entities(p35_2, pv35_2, c35_2)
    prov_reg.link_supersession(
        prior_provision_version_id=pv35_1[0].provision_version_id,
        new_provision_version_id=pv35_2[0].provision_version_id,
        valid_to=date(2027, 1, 1),
    )

    nd145 = LegalDocument(
        document_id="vn_nd145_2020",
        document_number="145/2020/NĐ-CP",
        title="Nghị định 145/2020/NĐ-CP",
        authority="Chính phủ",
        document_type=LegalDocumentType.DECREE,
        aliases=("Nghị định 145",),
    )
    doc_reg.register_document(nd145)
    nd145_v1 = LegalDocumentVersion(
        document_version_id="vn_nd145_2020@2021-02-01",
        document_id="vn_nd145_2020",
        effective_from=date(2021, 2, 1),
        status=LegalVersionStatus.EFFECTIVE,
        source_file="nd145.docx",
        source_file_sha256="1" * 64,
        content_sha256="2" * 64,
        data_snapshot_date=date(2026, 7, 10),
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256="3" * 64,
    )
    doc_reg.register_version(nd145_v1)
    prov_reg.register_version_entities(
        *build_versioned_entities_from_chunks(
            [_chunk("vn_nd145_2020", nd145.title, 35, 1, "Điều 35 Nghị định 145.")],
            document_version_id=nd145_v1.document_version_id,
            valid_from=date(2021, 2, 1),
        )
    )
    return SourceResolver(doc_reg, prov_reg)


def test_source_resolver_disambiguation_partial_amendment_and_boundaries() -> None:
    resolver = _build_resolver()

    # Alias without diacritics resolves Decree 145 cleanly
    res_nd = resolver.resolve_article(
        35,
        query_context=LegalQueryContext(as_of_date=date(2023, 6, 1)),
        query_text="Theo nghi dinh 145 Dieu 35 thi sao?",
    )
    assert res_nd.document.document_id == "vn_nd145_2020"
    assert res_nd.resolution_method == "QUERY_ALIAS_OR_TITLE"

    # Ambiguous coordinate raises AmbiguousDocumentError instead of mixing two docs
    with pytest.raises(AmbiguousDocumentError) as exc_info:
        resolver.resolve_article(
            35,
            query_context=LegalQueryContext(as_of_date=date(2023, 6, 1)),
            query_text="Điều 35 quy định gì?",
        )
    assert len(exc_info.value.candidate_documents) == 2

    # Partial amendment keeps Art 20 on 2021 ancestor while Art 35 switches to 2027 version
    res_art20 = resolver.resolve_clause(
        20,
        1,
        query_context=LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2027, 6, 1)),
    )
    assert res_art20.document_version.document_version_id == "vn_bll_2019@2021-01-01"

    res_art35 = resolver.resolve_clause(
        35,
        1,
        query_context=LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2027, 6, 1)),
    )
    assert res_art35.document_version.document_version_id == "vn_bll_2019@2027-01-01"

    with pytest.raises(TemporalResolutionError):
        resolver.resolve_article(
            35,
            query_context=LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2020, 1, 1)),
        )
    with pytest.raises(ArticleNotFoundError):
        resolver.resolve_article(
            999,
            query_context=LegalQueryContext(document_id="vn_bll_2019", as_of_date=date(2027, 6, 1)),
        )


def test_legal_retriever_uses_source_resolver_when_configured() -> None:
    resolver = _build_resolver()
    retriever = LegalRetriever(Settings(), source_resolver=resolver)

    article = retriever.get_article(
        35,
        query_context=LegalQueryContext(as_of_date=date(2027, 6, 1)),
        query_text="Theo 45/2019/QH14 Điều 35",
    )
    assert article.document_id == "vn_bll_2019"
    assert article.document_version_id == "vn_bll_2019@2027-01-01"
    assert article.clauses[0].document_version_id == "vn_bll_2019@2027-01-01"

    with pytest.raises(AmbiguousDocumentError):
        retriever.get_clause(35, 1, query_context=LegalQueryContext(as_of_date=date(2023, 6, 1)))
