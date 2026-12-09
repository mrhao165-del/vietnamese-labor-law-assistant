from __future__ import annotations

import io
from pathlib import Path

from docx import Document

from vietnamese_labor_law_assistant.decision_support.contract_comparison import (
    ContractComparisonStatus,
    compare_contract_with_labor_law,
    detect_provenance_conflations,
)
from vietnamese_labor_law_assistant.document_analysis.contract_extractor import (
    extract_contract_clauses,
)
from vietnamese_labor_law_assistant.document_analysis.models import ExtractionQuality
from vietnamese_labor_law_assistant.document_analysis.security import LocalSafeDocumentStorage
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DocumentExtractionQuality,
    UserDocumentRef,
)


def _ingest(tmp_path: Path, lines: list[str]):
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    svc = DocumentAnalysisService(storage=LocalSafeDocumentStorage(tmp_path / "uploads"))
    parsed = svc.ingest_and_parse(
        case_id="case_cmp",
        filename="contract.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        raw_bytes=buf.getvalue(),
    )
    return parsed, extract_contract_clauses(parsed)


def test_compare_contract_separates_user_doc_and_canonical_law_with_guardrail_pass(
    tmp_path: Path,
) -> None:
    parsed, extraction = _ingest(
        tmp_path,
        [
            "Hợp đồng lao động xác định thời hạn 48 tháng.",
            "Công việc yêu cầu trình độ cao đẳng.",
            "Thời gian thử việc 90 ngày; lương thử việc 75% mức lương chính thức.",
            "Khi chấm dứt hợp đồng phải báo trước ít nhất 60 ngày.",
        ],
    )
    res = compare_contract_with_labor_law(parsed, extraction)
    assert res.comparison_allowed is True
    assert res.conflation_issues == ()
    assert res.guardrail_result is not None
    assert res.guardrail_result.status is VerificationStatus.SUPPORTED
    assert res.guardrail_result.failed_closed is False
    assert res.guardrail_result.unsupported_application_claim_released == 0

    by_topic = {item.topic: item for item in res.findings}
    assert by_topic["CONTRACT_DURATION"].status is ContractComparisonStatus.CONFLICT_WITH_LAW
    assert by_topic["PROBATION_DURATION"].status is ContractComparisonStatus.CONFLICT_WITH_LAW
    assert by_topic["PROBATION_WAGE"].status is ContractComparisonStatus.CONFLICT_WITH_LAW
    assert by_topic["NOTICE_PERIOD"].status is ContractComparisonStatus.CONFLICT_WITH_LAW
    notice_summary = by_topic["NOTICE_PERIOD"].comparison_summary_vi
    assert "Điều 35.1" in notice_summary
    assert "Điều 35.1.d" in notice_summary
    assert "Điều 36.2" in notice_summary

    for item in res.findings:
        assert item.contract_refs and all(
            isinstance(ref, UserDocumentRef) for ref in item.contract_refs
        )
        assert item.law_refs and all(isinstance(ref, CanonicalLawRef) for ref in item.law_refs)


def test_compare_blocks_low_quality_document_without_promotion(tmp_path: Path) -> None:
    doc = Document()
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).merge(tbl.cell(0, 1))
    tbl.cell(0, 0).text = "Thời hạn hợp đồng 48 tháng"
    tbl.cell(1, 0).text = "Lương thử việc"
    tbl.cell(1, 1).text = "70%"
    buf = io.BytesIO()
    doc.save(buf)
    svc = DocumentAnalysisService(storage=LocalSafeDocumentStorage(tmp_path / "uploads"))
    parsed = svc.ingest_and_parse(
        case_id="case_low",
        filename="low.docx",
        content_type="application/octet-stream",
        raw_bytes=buf.getvalue(),
    )
    extraction = extract_contract_clauses(parsed)
    res = compare_contract_with_labor_law(parsed, extraction)
    assert res.extraction_quality is ExtractionQuality.LOW_CONFIDENCE_LAYOUT
    assert res.comparison_allowed is False
    assert res.typed_claims == ()
    assert len(res.findings) == 1
    assert res.findings[0].status is ContractComparisonStatus.LOW_QUALITY_BLOCKED
    assert res.conflation_issues == ()


def test_conflation_detector_catches_synthetic_domain_leaks() -> None:
    doc_ref = UserDocumentRef(
        document_id="doc_fake_1",
        evidence_id="DE-P0000",
        page_or_block="paragraph:0",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        quote="Thời hạn hợp đồng là 60 tháng.",
    )
    law_ref = CanonicalLawRef(
        chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        article_number=20,
        clause_number=1,
        point_label="b",
        content_sha256="f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647",
    )
    low_doc_ref = UserDocumentRef(
        document_id="doc_fake_1",
        evidence_id="DE-P0001",
        page_or_block="paragraph:1",
        extraction_quality=DocumentExtractionQuality.NEEDS_OCR,
        quote="60 tháng",
    )
    bad_claims = (
        TypedClaim(
            claim_id="CLM-BAD-1",
            kind=ClaimKind.LEGAL,
            text="Theo Bộ luật Lao động, hợp đồng cho phép 60 tháng.",
            provenance_refs=(doc_ref,),
        ),
        TypedClaim(
            claim_id="CLM-BAD-2",
            kind=ClaimKind.FACT,
            text="Theo Bộ luật Lao động 2019: Thời hạn 60 tháng.",
            provenance_refs=(doc_ref,),
        ),
        TypedClaim(
            claim_id="CLM-BAD-3",
            kind=ClaimKind.FACT,
            text="Mục 20",
            provenance_refs=(law_ref,),
        ),
        TypedClaim(
            claim_id="CLM-BAD-4",
            kind=ClaimKind.APPLICATION,
            text="Quét OCR cho thấy 60 tháng.",
            provenance_refs=(low_doc_ref, law_ref),
        ),
    )
    issues = detect_provenance_conflations(
        bad_claims,
        canonical_chunk_ids={"ll_d0c5f537983c0aad635529f412e426f5"},
    )
    codes = {i.code for i in issues}
    assert "LEGAL_RULE_HAS_DOC_REF" in codes
    assert "USER_DOC_LABELED_AS_LAW" in codes
    assert "CASE_FACT_HAS_LAW_REF" in codes
    assert "LOW_QUALITY_PROMOTED" in codes
