from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from docx import Document
from qdrant_client import QdrantClient, models

from vietnamese_labor_law_assistant.calculator.rules import NOTICE_RULES, PROBATION_DURATION_RULES
from vietnamese_labor_law_assistant.decision_support.rules import DEFAULT_DECISION_RULES
from vietnamese_labor_law_assistant.ingestion.document_registry import (
    LegalDocumentType,
    LegalVersionStatus,
    is_current_law_resolution_eligible,
)
from vietnamese_labor_law_assistant.ingestion.versioning import (
    STAGING_CHANGE_REPORT_FILENAME,
    STAGING_REVIEW_CSV_FILENAME,
    STAGING_REVIEW_HEADER,
    CanonicalRegistryV2Store,
    RuleChecksumBinding,
    StagingSourceMetadata,
    bootstrap_v1_0_snapshot_into_v2_registry,
    promote_staged_import,
    stage_legal_document_import,
)
from vietnamese_labor_law_assistant.ingestion.writers import read_chunks_jsonl
from vietnamese_labor_law_assistant.retrieval.qdrant_store import VECTOR_NAME, build_qdrant_point_id


def _build_real_bindings(document_id: str) -> tuple[RuleChecksumBinding, ...]:
    bindings: list[RuleChecksumBinding] = []
    for calc_rule in (*NOTICE_RULES, *PROBATION_DURATION_RULES):
        for b in calc_rule.legal_basis:
            if b.content_sha256 is None:
                continue
            bindings.append(
                RuleChecksumBinding(
                    rule_id=calc_rule.rule_id,
                    rule_version=b.rule_version,
                    rule_scope="calculator",
                    document_id=document_id,
                    article_number=b.article,
                    clause_number=b.clause,
                    point_label=b.point,
                    source_chunk_id=b.source_chunk_id,
                    content_sha256=b.content_sha256,
                )
            )
    for ds_rule in DEFAULT_DECISION_RULES:
        for b in ds_rule.legal_basis:
            bindings.append(
                RuleChecksumBinding(
                    rule_id=ds_rule.rule_id,
                    rule_version=ds_rule.rule_version,
                    rule_scope="decision_support",
                    document_id=document_id,
                    article_number=b.article,
                    clause_number=b.clause,
                    point_label=b.point,
                    source_chunk_id=b.source_chunk_id,
                    content_sha256=b.content_sha256,
                )
            )
    return tuple(bindings)


def _write_docx(path: Path, paragraphs: list[str]) -> Path:
    doc = Document()
    doc.add_paragraph("Chương III")
    doc.add_paragraph("HỢP ĐỒNG LAO ĐỘNG")
    for text in paragraphs:
        for line in text.splitlines():
            doc.add_paragraph(line)
    doc.save(str(path))
    return path


def _approve_staging_csv(staging_dir: Path, prefix: str) -> None:
    with (staging_dir / STAGING_REVIEW_CSV_FILENAME).open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(STAGING_REVIEW_HEADER), lineterminator="\n")
        writer.writeheader()
        for seq, art in enumerate((20, 35), start=1):
            writer.writerow(
                {
                    "review_id": f"{prefix}-{seq:02d}",
                    "article_number": str(art),
                    "human_decision": "PASS",
                    "reviewer_name": "Lê Quốc Việt",
                    "reviewer_role": "Chuyên viên pháp chế",
                    "reviewed_at": "2026-12-07T16:00:00+07:00",
                    "evidence_note": "Checked against reviewed DOCX fixture.",
                }
            )


def test_week13_e2e_v1_bootstrap_amending_version_and_qdrant_non_overwrite(
    tmp_path: Path,
) -> None:
    root = Path(__file__).resolve().parents[2]
    store = CanonicalRegistryV2Store(tmp_path / "canonical_v2")
    boot = bootstrap_v1_0_snapshot_into_v2_registry(
        raw_docx_path=root / "data/raw/labor_law.docx",
        source_metadata_path=root / "data/raw/source_metadata.json",
        clauses_jsonl_path=root / "data/processed/labor_law_clauses.jsonl",
        validation_report_path=root / "data/processed/validation_report.json",
        canonical_store=store,
    )
    assert boot.chunk_count == 682
    assert boot.document_version_id == "labor_law@snapshot-2026-07-10"

    v1_chunks = read_chunks_jsonl(root / "data/processed/labor_law_clauses.jsonl")
    art20_text = next(
        c.content for c in v1_chunks if c.article_number == 20 and c.clause_number == 1
    )
    art35_1_text = next(
        c.content for c in v1_chunks if c.article_number == 35 and c.clause_number == 1
    )

    bindings = _build_real_bindings("vn_bll_2019")
    staging_root = tmp_path / "staging"

    v1_docx = _write_docx(
        tmp_path / "bll_2021.docx",
        [
            "Điều 20. Loại hợp đồng lao động",
            art20_text,
            "Điều 35. Quyền đơn phương chấm dứt hợp đồng lao động của người lao động",
            art35_1_text,
        ],
    )
    meta_v1 = StagingSourceMetadata(
        import_id="imp_bll_2021",
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2021-01-01",
        document_number="45/2019/QH14",
        title="Bộ luật Lao động 2019",
        authority="Quốc hội",
        document_type=LegalDocumentType.CODE,
        effective_from=date(2021, 1, 1),
        data_snapshot_date=date(2026, 7, 10),
    )
    manifest_v1 = stage_legal_document_import(
        input_docx_path=v1_docx,
        metadata=meta_v1,
        staging_root=staging_root,
        canonical_store=store,
        rule_bindings=bindings,
    )
    assert manifest_v1.collision_count == 0
    _approve_staging_csv(staging_root / "imp_bll_2021", "W13-E2E-V1")
    promote_staged_import(
        staging_dir=staging_root / "imp_bll_2021",
        canonical_store=store,
        minimum_reviewed_articles=2,
    )

    amended_docx = _write_docx(
        tmp_path / "bll_2027.docx",
        [
            "Điều 20. Loại hợp đồng lao động",
            art20_text,
            "Điều 35. Quyền đơn phương chấm dứt hợp đồng (sửa đổi)",
            "1. Báo trước ít nhất 60 ngày đối với hợp đồng không xác định thời hạn.",
        ],
    )
    meta_v2 = StagingSourceMetadata(
        import_id="imp_bll_2027",
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2027-01-01",
        document_number="45/2019/QH14",
        title="Bộ luật Lao động 2019",
        authority="Quốc hội",
        document_type=LegalDocumentType.CODE,
        effective_from=date(2027, 1, 1),
        data_snapshot_date=date(2026, 12, 7),
        supersedes_version_id="vn_bll_2019@2021-01-01",
    )
    manifest = stage_legal_document_import(
        input_docx_path=amended_docx,
        metadata=meta_v2,
        staging_root=staging_root,
        canonical_store=store,
        rule_bindings=bindings,
    )
    assert manifest.collision_count == 0
    stg_dir = staging_root / "imp_bll_2027"
    change_report = json.loads(
        (stg_dir / STAGING_CHANGE_REPORT_FILENAME).read_text(encoding="utf-8")
    )
    impacted_ids = {item["rule_id"] for item in change_report["impacted_rules"]}
    assert "DS_ART35_1_A_INDEFINITE_NOTICE_45D" in impacted_ids
    assert "NOTICE_ART35_1_A_INDEFINITE" in impacted_ids
    assert "DS_ART20_1_B_FIXED_WITHIN_LIMIT" not in impacted_ids

    _approve_staging_csv(stg_dir, "W13-E2E-V2")

    promoted = promote_staged_import(
        staging_dir=stg_dir,
        canonical_store=store,
        minimum_reviewed_articles=2,
    )
    assert promoted.linked_supersession_count == 2

    doc_reg, prov_reg = store.load()
    v1_ver = doc_reg.get_version("vn_bll_2019@2021-01-01")
    v2_ver = doc_reg.get_version("vn_bll_2019@2027-01-01")
    doc_rec = doc_reg.get_document("vn_bll_2019")
    assert v1_ver is not None and v1_ver.status is LegalVersionStatus.SUPERSEDED
    assert v2_ver is not None and doc_rec is not None
    assert is_current_law_resolution_eligible(doc_rec, v2_ver)

    # Confirm Qdrant UUIDv5 points never overwrite across versions (682 + 2 + 2 = 686)
    all_chunks = prov_reg.list_chunks()
    assert len(all_chunks) == 686
    client = QdrantClient(":memory:")
    client.create_collection(
        collection_name="corpus_v2",
        vectors_config={
            VECTOR_NAME: models.VectorParams(size=4, distance=models.Distance.COSINE),
        },
    )
    client.upsert(
        collection_name="corpus_v2",
        points=[
            models.PointStruct(
                id=build_qdrant_point_id(c.chunk_id),
                vector={VECTOR_NAME: [0.1, 0.2, 0.3, 0.4]},
                payload={"chunk_id": c.chunk_id, "document_version_id": c.document_version_id},
            )
            for c in all_chunks
        ],
        wait=True,
    )
    assert client.count(collection_name="corpus_v2", exact=True).count == 686
