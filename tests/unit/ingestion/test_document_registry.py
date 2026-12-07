from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.ingestion.document_registry import (
    CanonicalDocumentRegistry,
    DocumentRegistryError,
    DocumentReviewStatus,
    LegalDocument,
    LegalDocumentType,
    LegalDocumentVersion,
    LegalVersionStatus,
    current_law_ineligibility_reasons,
    is_current_law_resolution_eligible,
)


def _doc(
    *, number: str | None = "45/2019/QH14", authority: str | None = "Quốc hội"
) -> LegalDocument:
    return LegalDocument(
        document_id="vn_bll_2019",
        document_number=number,
        title="Bộ luật Lao động 2019",
        authority=authority,
        document_type=LegalDocumentType.CODE,
        jurisdiction="VN",
        aliases=("BLLĐ 2019",),
    )


def _ver(
    version_id: str = "vn_bll_2019@2021-01-01",
    *,
    effective_from: date | None = date(2021, 1, 1),
    effective_to: date | None = None,
    status: LegalVersionStatus = LegalVersionStatus.EFFECTIVE,
    review_status: DocumentReviewStatus = DocumentReviewStatus.APPROVED,
    supersedes_version_id: str | None = None,
) -> LegalDocumentVersion:
    return LegalDocumentVersion(
        document_version_id=version_id,
        document_id="vn_bll_2019",
        promulgated_at=date(2019, 11, 20),
        effective_from=effective_from,
        effective_to=effective_to,
        status=status,
        source_file="staging/imp/source.docx",
        source_file_sha256="a" * 64,
        content_sha256="b" * 64,
        data_snapshot_date=date(2026, 12, 7),
        review_status=review_status,
        manual_review_evidence_sha256="c" * 64
        if review_status is DocumentReviewStatus.APPROVED
        else None,
        supersedes_version_id=supersedes_version_id,
    )


def test_document_registry_enforces_approval_eligibility_and_roundtrip(tmp_path: Path) -> None:
    reg = CanonicalDocumentRegistry()
    doc = _doc()
    reg.register_document(doc)
    reg.register_document(doc)  # idempotent identical registration

    with pytest.raises(DocumentRegistryError) as conflict:
        reg.register_document(_doc(number="46/2019/QH14"))
    assert conflict.value.code == "DOCUMENT_METADATA_CONFLICT"

    with pytest.raises(DocumentRegistryError) as unapproved:
        reg.register_version(_ver(review_status=DocumentReviewStatus.PENDING))
    assert unapproved.value.code == "UNREVIEWED_VERSION_REJECTED"

    v1 = _ver()
    reg.register_version(v1)
    assert is_current_law_resolution_eligible(doc, v1)

    with pytest.raises(DocumentRegistryError) as dup:
        reg.register_version(v1)
    assert dup.value.code == "DUPLICATE_DOCUMENT_VERSION"

    reg.register_version(
        _ver(
            "vn_bll_2019@2027-01-01",
            effective_from=date(2027, 1, 1),
            supersedes_version_id="vn_bll_2019@2021-01-01",
        )
    )
    updated_v1 = reg.mark_version_superseded(
        "vn_bll_2019@2021-01-01", effective_to=date(2027, 1, 1)
    )
    assert updated_v1.status is LegalVersionStatus.SUPERSEDED
    assert updated_v1.effective_to == date(2027, 1, 1)
    assert len(reg.current_law_eligible_versions()) == 1

    store_dir = tmp_path / "doc_reg"
    reg.save(store_dir)
    reloaded = CanonicalDocumentRegistry.load(store_dir)
    assert [v.document_version_id for v in reloaded.list_versions()] == [
        "vn_bll_2019@2021-01-01",
        "vn_bll_2019@2027-01-01",
    ]


def test_current_law_eligibility_blocks_missing_official_metadata() -> None:
    incomplete_doc = _doc(number=None, authority=None)
    legacy_ver = _ver(effective_from=None)
    reasons = current_law_ineligibility_reasons(incomplete_doc, legacy_ver)
    assert reasons == (
        "MISSING_DOCUMENT_NUMBER",
        "MISSING_AUTHORITY",
        "MISSING_EFFECTIVE_FROM",
    )
    assert not is_current_law_resolution_eligible(incomplete_doc, legacy_ver)
