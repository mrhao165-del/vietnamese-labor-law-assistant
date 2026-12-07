from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest
from docx import Document

from vietnamese_labor_law_assistant.ingestion.document_registry import (
    DocumentReviewStatus,
    LegalDocumentType,
    LegalVersionStatus,
)
from vietnamese_labor_law_assistant.ingestion.versioning import (
    STAGING_REVIEW_CSV_FILENAME,
    STAGING_REVIEW_HEADER,
    CanonicalRegistryV2Store,
    RuleChecksumBinding,
    StagingPromotionError,
    StagingSourceMetadata,
    promote_staged_import,
    stage_legal_document_import,
    validate_staging_review_csv,
)


def _docx_fixture(path: Path, body_lines: list[str]) -> Path:
    doc = Document()
    for line in body_lines:
        doc.add_paragraph(line)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def _fill_review(
    path: Path,
    articles: list[int],
    *,
    decision: str = "PASS",
    reviewer_name: str = "Trần Minh Khoa",
    reviewer_role: str = "Luật sư thẩm định độc lập",
    reviewed_at: str = "2026-12-07T14:00:00+07:00",
) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(STAGING_REVIEW_HEADER), lineterminator="\n")
        writer.writeheader()
        for idx, art in enumerate(articles, start=1):
            writer.writerow(
                {
                    "review_id": f"REV-{idx:03d}",
                    "article_number": str(art),
                    "human_decision": decision,
                    "reviewer_name": reviewer_name,
                    "reviewer_role": reviewer_role,
                    "reviewed_at": reviewed_at,
                    "evidence_note": "Verified against source text.",
                }
            )


def test_stage_and_promote_gates_block_ai_rejected_and_tampered(tmp_path: Path) -> None:
    store = CanonicalRegistryV2Store(tmp_path / "canonical_v2")
    src = _docx_fixture(
        tmp_path / "src_v1.docx",
        ["Điều 35. Đơn phương chấm dứt", "1. Ít nhất 45 ngày."],
    )
    meta = StagingSourceMetadata(
        import_id="imp_2021",
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2021-01-01",
        document_number="45/2019/QH14",
        title="Bộ luật Lao động 2019",
        authority="Quốc hội",
        document_type=LegalDocumentType.CODE,
        effective_from=date(2021, 1, 1),
        data_snapshot_date=date(2026, 12, 7),
    )
    manifest = stage_legal_document_import(
        input_docx_path=src,
        metadata=meta,
        staging_root=tmp_path / "staging",
        canonical_store=store,
    )
    assert manifest.review_status is DocumentReviewStatus.PENDING
    assert manifest.collision_count == 0
    stg_dir = tmp_path / "staging/imp_2021"
    review_path = stg_dir / STAGING_REVIEW_CSV_FILENAME

    # Blank worksheet fails closed
    with pytest.raises(StagingPromotionError) as blank_exc:
        promote_staged_import(staging_dir=stg_dir, canonical_store=store)
    assert blank_exc.value.code == "REVIEW_INVALID"

    # AI reviewer fails closed
    _fill_review(review_path, [35], reviewer_name="ChatGPT Reviewer")
    with pytest.raises(StagingPromotionError) as ai_exc:
        promote_staged_import(staging_dir=stg_dir, canonical_store=store)
    assert ai_exc.value.code == "AI_REVIEWER_PROHIBITED"

    # Non-independent project-author role fails closed
    _fill_review(review_path, [35], reviewer_role="Project author - verifier")
    with pytest.raises(StagingPromotionError) as author_exc:
        promote_staged_import(staging_dir=stg_dir, canonical_store=store)
    assert author_exc.value.code == "AI_REVIEWER_PROHIBITED"

    # REJECTED fails closed
    _fill_review(review_path, [35], decision="REJECTED")
    with pytest.raises(StagingPromotionError) as rej_exc:
        promote_staged_import(staging_dir=stg_dir, canonical_store=store)
    assert rej_exc.value.code == "REVIEW_NOT_APPROVED"

    # Canonical store remains completely empty
    doc_reg, prov_reg = store.load()
    assert doc_reg.list_versions() == []
    assert prov_reg.list_chunks() == []

    # Valid independent human approval promotes cleanly
    _fill_review(review_path, [35], decision="PASS")
    promoted = promote_staged_import(staging_dir=stg_dir, canonical_store=store)
    assert promoted.review_status is DocumentReviewStatus.APPROVED
    assert promoted.chunk_count == 1

    # Tampered staged source fails closed on checksum mismatch
    _docx_fixture(
        tmp_path / "src_v2.docx",
        ["Điều 35. Đơn phương chấm dứt (sửa đổi)", "1. Ít nhất 60 ngày."],
    )
    stage_legal_document_import(
        input_docx_path=tmp_path / "src_v2.docx",
        metadata=meta.model_copy(
            update={
                "import_id": "imp_2027",
                "document_version_id": "vn_bll_2019@2027-01-01",
                "effective_from": date(2027, 1, 1),
                "supersedes_version_id": "vn_bll_2019@2021-01-01",
            }
        ),
        staging_root=tmp_path / "staging",
        canonical_store=store,
        rule_bindings=(
            RuleChecksumBinding(
                rule_id="DS_ART35_1_A",
                rule_version="1.0.0",
                rule_scope="decision_support",
                document_id="vn_bll_2019",
                article_number=35,
                clause_number=1,
                point_label="a",
                source_chunk_id="ll_old",
                content_sha256="d" * 64,
            ),
        ),
    )
    stg_v2 = tmp_path / "staging/imp_2027"
    _fill_review(stg_v2 / STAGING_REVIEW_CSV_FILENAME, [35])
    (stg_v2 / "source.docx").write_bytes(b"corrupted")
    with pytest.raises(StagingPromotionError) as tamper_exc:
        promote_staged_import(staging_dir=stg_v2, canonical_store=store)
    assert tamper_exc.value.code == "CHECKSUM_MISMATCH"


def test_review_validator_rejects_naive_timestamp_and_unknown_article(tmp_path: Path) -> None:
    bad_csv = tmp_path / "bad_review.csv"
    _fill_review(bad_csv, [35], reviewed_at="2026-12-07T14:00:00")
    with pytest.raises(StagingPromotionError) as tz_exc:
        validate_staging_review_csv(bad_csv, known_article_numbers={35})
    assert tz_exc.value.code == "REVIEW_INVALID"

    _fill_review(bad_csv, [999], reviewed_at="2026-12-07T14:00:00+07:00")
    with pytest.raises(StagingPromotionError) as art_exc:
        validate_staging_review_csv(bad_csv, known_article_numbers={35})
    assert art_exc.value.code == "REVIEW_INVALID"
    assert LegalVersionStatus.SUPERSEDED.value == "SUPERSEDED"
