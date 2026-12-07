"""Offline unit tests for thin Week-11 HTTP document upload/management routes."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pymupdf
from docx import Document
from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.api.case_repository import CaseRepository
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.dependencies import (
    LocalAttachmentCleanupHook,
    get_case_repository,
    get_conversation_repository,
    get_document_analysis_service,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentSecurityPolicy,
    ExtractionQuality,
    RawParseOutput,
)
from vietnamese_labor_law_assistant.document_analysis.security import LocalSafeDocumentStorage
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


def _build_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_scan_pdf_bytes() -> bytes:
    pm = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pm.clear_with(210)
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_image(pymupdf.Rect(40, 40, 200, 200), stream=bytes(pm.tobytes("png")))
    raw = bytes(pdf.tobytes())
    pdf.close()
    return raw


def _build_test_app(
    tmp_path: Path,
    *,
    deployment_profile: str = "local",
    policy: DocumentSecurityPolicy | None = None,
    doc_service_override: DocumentAnalysisService | None = None,
):
    db_path = tmp_path / f"{deployment_profile}.sqlite3"
    uploads_dir = tmp_path / "uploads"
    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    case_repo = CaseRepository(
        db_path,
        deployment_profile=deployment_profile,  # type: ignore[arg-type]
        attachment_cleanup_hook=LocalAttachmentCleanupHook(uploads_dir),
    )
    settings = Settings(
        app_db_path=db_path,
        deployment_profile=deployment_profile,  # type: ignore[arg-type]
        document_storage_root=uploads_dir,
    )
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    if policy is not None:
        app.state.document_security_policy = policy
    app.dependency_overrides[get_conversation_repository] = lambda: conv_repo
    app.dependency_overrides[get_case_repository] = lambda: case_repo
    if doc_service_override is not None:
        app.dependency_overrides[get_document_analysis_service] = lambda: doc_service_override
    return TestClient(app), case_repo, uploads_dir


def test_document_routes_upload_list_get_delete_and_case_cascade(tmp_path: Path) -> None:
    client, _repo, uploads_dir = _build_test_app(tmp_path)
    docx_bytes = _build_docx_bytes(["Hợp đồng lao động ký ngày 2025-01-10."])
    scan_pdf = _build_scan_pdf_bytes()

    with client:
        case_res = client.post("/api/v1/cases", json={"title": "Upload Route Case"})
        assert case_res.status_code == 201
        case_id = case_res.json()["id"]

        up1 = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={
                "file": (
                    "hop_dong.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up1.status_code == 201
        body1 = up1.json()
        doc1_id = body1["document"]["id"]
        assert body1["document"]["extraction_quality"] == "OK"
        assert body1["ocr_attempted"] is False
        assert body1["fact_policy"]["rule_critical_eligible"] is True
        assert len(body1["evidences"]) == 1
        assert len(body1["user_document_refs"]) == 1
        assert (uploads_dir / body1["document"]["stored_filename"]).is_file()

        up2 = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("scan.pdf", scan_pdf, "application/pdf")},
        )
        assert up2.status_code == 201
        body2 = up2.json()
        doc2_id = body2["document"]["id"]
        assert body2["document"]["extraction_quality"] == "NEEDS_OCR"
        assert body2["fact_policy"]["fact_extraction_allowed"] is False
        assert body2["ocr_attempted"] is False
        assert body2["evidences"] == []

        listed = client.get(f"/api/v1/cases/{case_id}/documents")
        assert listed.status_code == 200
        assert [d["id"] for d in listed.json()] == [doc1_id, doc2_id]

        fetched = client.get(f"/api/v1/cases/{case_id}/documents/{doc1_id}")
        assert fetched.status_code == 200 and fetched.json()["id"] == doc1_id
        assert client.get(f"/api/v1/cases/{case_id}/documents/missing-doc").status_code == 404

        del_one = client.delete(f"/api/v1/cases/{case_id}/documents/{doc1_id}")
        assert del_one.status_code == 204
        assert not (uploads_dir / body1["document"]["stored_filename"]).exists()
        assert client.delete(f"/api/v1/cases/{case_id}/documents/{doc1_id}").status_code == 404

        del_case = client.delete(f"/api/v1/cases/{case_id}")
        assert del_case.status_code == 204
        assert list(uploads_dir.iterdir()) == []
        assert client.get(f"/api/v1/cases/{case_id}/documents").status_code == 404
        assert client.delete(f"/api/v1/cases/{case_id}/documents/{doc2_id}").status_code == 404


def test_document_routes_reject_security_threats_public_profile_and_rollback_on_db_error(
    tmp_path: Path,
) -> None:
    small_policy = DocumentSecurityPolicy(max_compressed_bytes=4096, max_expanded_bytes=8192)
    client, case_repo, uploads_dir = _build_test_app(tmp_path / "local", policy=small_policy)
    with client:
        case_id = client.post("/api/v1/cases", json={"title": "Security Case"}).json()["id"]

        # 1. Path traversal filename -> 400 PATH_TRAVERSAL_REJECTED
        trav = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("../../etc/passwd.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
        )
        assert trav.status_code == 400
        assert trav.json()["error_code"] == "PATH_TRAVERSAL_REJECTED"

        # 2. Extension & fake MIME -> 415
        bad_ext = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("evil.exe", b"MZ", "application/octet-stream")},
        )
        assert bad_ext.status_code == 415
        assert bad_ext.json()["error_code"] == "UNSUPPORTED_FILE_TYPE"

        bad_mime = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("fake.pdf", b"%PDF-1.4\n%%EOF\n", "image/png")},
        )
        assert bad_mime.status_code == 415
        assert bad_mime.json()["error_code"] == "FILE_SIGNATURE_MISMATCH"

        # 3. Oversized -> 413 FILE_TOO_LARGE
        too_big = client.post(
            f"/api/v1/cases/{case_id}/documents",
            files={"file": ("big.pdf", b"%PDF-1.4\n" + b"X" * 5000, "application/pdf")},
        )
        assert too_big.status_code == 413
        assert too_big.json()["error_code"] == "FILE_TOO_LARGE"

        # 4. Unknown case -> 404 CASE_NOT_FOUND
        missing_case = client.post(
            "/api/v1/cases/missing-case/documents",
            files={"file": ("ok.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
        )
        assert missing_case.status_code == 404
        assert missing_case.json()["error_code"] == "CASE_NOT_FOUND"

        assert not uploads_dir.exists() or list(uploads_dir.iterdir()) == []

    # 5. Parser timeout -> 504 and zero lingering files
    class _SlowDocx:
        def parse(self, file_path: Path, *, deadline: float | None = None) -> RawParseOutput:
            _ = (file_path, deadline)
            time.sleep(0.4)
            return RawParseOutput(extraction_quality=ExtractionQuality.UNSUPPORTED)

    to_dir = tmp_path / "timeout"
    slow_svc = DocumentAnalysisService(
        storage=LocalSafeDocumentStorage(to_dir / "uploads"),
        policy=DocumentSecurityPolicy(parse_timeout_seconds=0.05),
        docx_parser=_SlowDocx(),
    )
    to_client, _r2, to_uploads = _build_test_app(to_dir, doc_service_override=slow_svc)
    with to_client:
        c_id = to_client.post("/api/v1/cases", json={"title": "Timeout Case"}).json()["id"]
        res = to_client.post(
            f"/api/v1/cases/{c_id}/documents",
            files={
                "file": (
                    "slow.docx",
                    _build_docx_bytes(["Chờ timeout"]),
                    "application/octet-stream",
                )
            },
        )
        assert res.status_code == 504
        assert res.json()["error_code"] == "DOCUMENT_PARSE_TIMEOUT"
        assert list(to_uploads.iterdir()) == []

    # 6. Public deployment profile fails closed with 403 PUBLIC_UPLOAD_DISABLED before reading
    pub_client, pub_repo, pub_uploads = _build_test_app(
        tmp_path / "pub", deployment_profile="public"
    )
    pub_case = pub_repo.create_case("Public Case", owner_id="owner-1")
    with pub_client:
        pub_res = pub_client.post(
            f"/api/v1/cases/{pub_case.id}/documents",
            headers={"X-Owner-ID": "owner-1"},
            files={"file": ("doc.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
        )
        assert pub_res.status_code == 403
        assert pub_res.json()["error_code"] == "PUBLIC_UPLOAD_DISABLED"
        assert not pub_uploads.exists() or list(pub_uploads.iterdir()) == []

    # 7. DB failure during register_document unlinks the saved physical file immediately
    def _boom_register(*_args, **_kwargs):
        raise RuntimeError("db failure")

    rb_client, rb_repo, rb_uploads = _build_test_app(tmp_path / "rollback")
    with rb_client:
        c_rb = rb_client.post("/api/v1/cases", json={"title": "Rollback Case"}).json()["id"]
        rb_repo.register_document = _boom_register  # type: ignore[method-assign]
        try:
            rb_res = rb_client.post(
                f"/api/v1/cases/{c_rb}/documents",
                files={
                    "file": ("ok.docx", _build_docx_bytes(["Nội dung"]), "application/octet-stream")
                },
            )
            assert rb_res.status_code == 500
        except Exception:
            pass
        assert list(rb_uploads.iterdir()) == []

    _ = case_repo


def test_document_analysis_detail_route_returns_contract_comparison_and_enforces_ownership(
    tmp_path: Path,
) -> None:
    client, _repo, _uploads = _build_test_app(tmp_path / "analysis")
    contract_bytes = _build_docx_bytes(
        [
            "Hợp đồng lao động xác định thời hạn 48 tháng.",
            "Công việc yêu cầu trình độ đại học.",
            "Thời gian thử việc 90 ngày; lương thử việc 75% mức lương chính thức.",
        ]
    )
    with client:
        case_res = client.post(
            "/api/v1/cases",
            headers={"X-Owner-ID": "owner-a"},
            json={"title": "Contract Analysis Route Case"},
        )
        assert case_res.status_code == 201
        case_id = case_res.json()["id"]

        up = client.post(
            f"/api/v1/cases/{case_id}/documents",
            headers={"X-Owner-ID": "owner-a"},
            files={
                "file": (
                    "hop_dong_48_thang.docx",
                    contract_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up.status_code == 201
        doc_id = up.json()["document"]["id"]

        detail = client.get(
            f"/api/v1/cases/{case_id}/documents/{doc_id}/analysis",
            headers={"X-Owner-ID": "owner-a"},
        )
        assert detail.status_code == 200
        body = detail.json()
        assert body["comparison_allowed"] is True
        assert body["conflation_count"] == 0
        assert body["guardrail_status"] == "SUPPORTED"
        assert len(body["extracted_clauses"]) >= 4
        assert any(c["status"] == "CONFLICT_WITH_LAW" for c in body["contract_comparisons"])

        forbidden = client.get(
            f"/api/v1/cases/{case_id}/documents/{doc_id}/analysis",
            headers={"X-Owner-ID": "owner-b"},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error_code"] == "CASE_OWNERSHIP_FORBIDDEN"

        missing = client.get(
            f"/api/v1/cases/{case_id}/documents/missing-doc/analysis",
            headers={"X-Owner-ID": "owner-a"},
        )
        assert missing.status_code == 404
