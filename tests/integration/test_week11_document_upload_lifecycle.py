"""Offline end-to-end integration test for Week-11 upload lifecycle and Guardrail v2."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from docx import Document
from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.api.case_repository import CaseRepository
from vietnamese_labor_law_assistant.api.db_schema import (
    HEAD_DATABASE_REVISION,
    current_database_revision,
    upgrade_database,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentEvidence,
    DocumentType,
    ExtractionQuality,
)
from vietnamese_labor_law_assistant.document_analysis.provenance import (
    to_document_source_record,
    to_user_document_ref,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    UserDocumentRef,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    FactClaimVerifier,
    GuardrailV2Context,
)


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


def _clean_docx_bytes() -> bytes:
    doc = Document()
    doc.add_paragraph("Hợp đồng lao động xác định thời hạn 24 tháng, lương 20.000.000 VNĐ.")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _merged_low_confidence_docx_bytes() -> bytes:
    doc = Document()
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).merge(tbl.cell(0, 1))
    tbl.cell(0, 0).text = "Lương thỏa thuận 99.000.000 VNĐ"
    tbl.cell(1, 0).text = "Ngày ký"
    tbl.cell(1, 1).text = "2025-05-01"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _scan_only_pdf_bytes() -> bytes:
    pm = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pm.clear_with(240)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(40, 40, 200, 200), stream=bytes(pm.tobytes("png")))
    raw = bytes(doc.tobytes())
    doc.close()
    return raw


def test_week11_document_lifecycle_guardrail_and_delete_cascade(tmp_path: Path) -> None:
    db_path = tmp_path / "week11.sqlite3"
    uploads_root = tmp_path / "uploads"
    assert upgrade_database(db_path) == HEAD_DATABASE_REVISION
    assert current_database_revision(db_path) == HEAD_DATABASE_REVISION

    settings = Settings(app_db_path=db_path, document_storage_root=uploads_root)
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    verifier = FactClaimVerifier()

    with TestClient(app) as client:
        created = client.post("/api/v1/cases", json={"title": "Case Lifecycle W11"})
        assert created.status_code == 201
        case_id = created.json()["id"]

        ok_up = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={
                "file": (
                    "contract_ok.docx",
                    _clean_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert ok_up.status_code == 201
        ok_payload = ok_up.json()
        assert ok_payload["document"]["extraction_quality"] == ExtractionQuality.OK.value
        ok_ev = DocumentEvidence.model_validate(ok_payload["evidences"][0])
        ok_ref = UserDocumentRef.model_validate(ok_payload["user_document_refs"][0])

        low_up = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={
                "file": (
                    "contract_merged.docx",
                    _merged_low_confidence_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert low_up.status_code == 201
        low_payload = low_up.json()
        assert (
            low_payload["document"]["extraction_quality"]
            == ExtractionQuality.LOW_CONFIDENCE_LAYOUT.value
        )
        assert low_payload["fact_policy"]["rule_critical_eligible"] is False
        low_ev = DocumentEvidence.model_validate(low_payload["evidences"][0])
        low_ref = to_user_document_ref(low_ev)

        scan_up = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("scan.pdf", _scan_only_pdf_bytes(), "application/pdf")},
        )
        assert scan_up.status_code == 201
        assert scan_up.json()["document"]["extraction_quality"] == ExtractionQuality.NEEDS_OCR.value
        assert scan_up.json()["ocr_attempted"] is False

        # Verify clean document fact passes Guardrail v2 while low-quality and cross-domain fail.
        ctx = GuardrailV2Context(
            documents=(to_document_source_record(ok_ev), to_document_source_record(low_ev))
        )
        ok_ver = verifier.verify(
            TypedClaim(
                claim_id="F1",
                kind=ClaimKind.FACT,
                text="Hợp đồng nêu lương 20.000.000 VNĐ.",
                provenance_refs=(ok_ref,),
            ),
            ctx,
        )
        assert ok_ver.status is VerificationStatus.SUPPORTED

        low_ver = verifier.verify(
            TypedClaim(
                claim_id="F2",
                kind=ClaimKind.FACT,
                text="Hợp đồng nêu lương 99.000.000 VNĐ.",
                provenance_refs=(low_ref,),
            ),
            ctx,
        )
        assert low_ver.status is VerificationStatus.UNSUPPORTED
        assert GuardrailV2ReasonCode.DOCUMENT_LOW_QUALITY in low_ver.reason_codes

        conflated_ver = verifier.verify(
            TypedClaim(
                claim_id="F3",
                kind=ClaimKind.FACT,
                text="Hợp đồng nêu mức lương.",
                provenance_refs=(
                    CanonicalLawRef(
                        chunk_id="ll_fake",
                        article_number=20,
                        content_sha256="f" * 64,
                    ),
                ),
            ),
            ctx,
        )
        assert conflated_ver.status is VerificationStatus.UNSUPPORTED
        assert GuardrailV2ReasonCode.INVALID_PROVENANCE_DOMAIN in conflated_ver.reason_codes

        detail = client.get(f"/api/v1/cases/{case_id}")
        assert detail.status_code == 200
        assert len(detail.json()["documents"]) == 3
        assert len(list(uploads_root.iterdir())) == 3

        deleted = client.delete(f"/api/v1/cases/{case_id}")
        assert deleted.status_code == 204
        assert list(uploads_root.iterdir()) == []

    repo = CaseRepository(db_path)
    assert repo.count_orphans() == {
        "case_conversations": 0,
        "case_fact_revisions": 0,
        "case_analysis_runs": 0,
        "case_issue_snapshots": 0,
        "case_events": 0,
        "case_documents": 0,
    }
    _ = DocumentType.DOCX
