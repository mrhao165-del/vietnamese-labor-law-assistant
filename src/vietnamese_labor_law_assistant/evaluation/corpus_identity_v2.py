"""Deterministic offline Week-13 evaluator for Legal Corpus Identity v2 (Blocker #1)."""

from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from docx import Document
from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import QdrantClient, models

from vietnamese_labor_law_assistant.calculator.rules import (
    DURATION_RULES,
    NOTICE_RULES,
    PROBATION_DURATION_RULES,
    PROBATION_WAGE_RULE,
)
from vietnamese_labor_law_assistant.decision_support.rules import DEFAULT_DECISION_RULES
from vietnamese_labor_law_assistant.ingestion.document_registry import (
    LegalDocumentType,
    LegalVersionStatus,
    current_law_ineligibility_reasons,
    is_current_law_resolution_eligible,
)
from vietnamese_labor_law_assistant.ingestion.identifiers import (
    build_chunk_id,
    build_provision_id,
    build_provision_version_id,
    build_versioned_chunk_id,
    calculate_file_sha256,
)
from vietnamese_labor_law_assistant.ingestion.versioning import (
    STAGING_REVIEW_CSV_FILENAME,
    STAGING_REVIEW_HEADER,
    STAGING_VALIDATION_FILENAME,
    CanonicalRegistryV2Store,
    RuleChecksumBinding,
    StagingPromotionError,
    StagingSourceMetadata,
    bootstrap_v1_0_snapshot_into_v2_registry,
    promote_staged_import,
    stage_legal_document_import,
)
from vietnamese_labor_law_assistant.ingestion.writers import read_chunks_jsonl
from vietnamese_labor_law_assistant.retrieval.qdrant_store import VECTOR_NAME, build_qdrant_point_id


class _StrictEvalV2Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Week13Category(StrEnum):
    V1_0_SNAPSHOT_INTEGRITY = "V1_0_SNAPSHOT_INTEGRITY"
    VERSION_COLLISION_PREVENTION = "VERSION_COLLISION_PREVENTION"
    REVIEW_AND_GOVERNANCE_GATE = "REVIEW_AND_GOVERNANCE_GATE"
    LINEAGE_AND_RULE_IMPACT = "LINEAGE_AND_RULE_IMPACT"


Week13ProbeKind = Literal[
    "V1_RAW_AND_PROCESSED_BYTES",
    "V1_BOOTSTRAP_682_ALIASES",
    "V1_LEGACY_CURRENT_LAW_DISABLED",
    "V1_BUILD_CHUNK_ID_COMPAT",
    "TWO_VERSIONS_ART35_QDRANT",
    "THREE_VERSIONS_ART20_QDRANT",
    "MULTI_DOCUMENT_SAME_ARTICLE",
    "DUPLICATE_VERSION_ID_BLOCKED",
    "MULTI_SEGMENT_PROVISION_DISTINCT_IDS",
    "GATE_MISSING_REVIEW_CSV",
    "GATE_BLANK_REVIEW_CSV",
    "GATE_REJECTED_DECISION",
    "GATE_AI_REVIEWER_BLOCKED",
    "GATE_FAIL_VALIDATION_BLOCKED",
    "GATE_CHECKSUM_TAMPER_BLOCKED",
    "LINEAGE_ADDED_AMENDED_REPEALED_UNCHANGED",
    "RULE_IMPACT_DECISION_AND_CALCULATOR",
    "PRIOR_VERSION_SUPERSEDED_AND_LINKS",
    "CURRENT_LAW_ELIGIBILITY_FULL_METADATA",
    "INCOMPLETE_CURRENT_LAW_METADATA_BLOCKED",
]


class Week13EvalCase(_StrictEvalV2Model):
    case_id: str = Field(min_length=1, max_length=64)
    category: Week13Category
    probe_kind: Week13ProbeKind
    frozen_final: bool = False
    description_vi: str = Field(min_length=1, max_length=600)


class Week13CaseOutcome(_StrictEvalV2Model):
    case_id: str
    category: Week13Category
    probe_kind: Week13ProbeKind
    passed: bool
    v1_snapshot_intact: bool = True
    collision_count: int = Field(default=0, ge=0)
    unreviewed_leaks: int = Field(default=0, ge=0)
    detail: str = ""


class Week13Metrics(_StrictEvalV2Model):
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    v1_0_snapshot_682_chunks_unchanged: float | None = None
    version_chunk_id_collision_count: int = Field(ge=0)
    unreviewed_source_in_canonical_count: int = Field(ge=0)


class Week13EvaluationReport(_StrictEvalV2Model):
    metrics: Week13Metrics
    outcomes: tuple[Week13CaseOutcome, ...]
    failures: tuple[str, ...]


def load_week13_cases(path: Path) -> tuple[Week13EvalCase, ...]:
    """Load and validate Week 13 draft JSONL cases with duplicate-ID guard."""
    items: list[Week13EvalCase] = []
    seen: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        case = Week13EvalCase.model_validate_json(stripped)
        if case.case_id in seen:
            raise ValueError(f"duplicate case_id in Week 13 dataset: {case.case_id}")
        seen.add(case.case_id)
        items.append(case)
    return tuple(items)


def _write_statute_docx(path: Path, articles: Sequence[tuple[int, str, Sequence[str]]]) -> Path:
    doc = Document()
    doc.add_paragraph("Chương III")
    doc.add_paragraph("HỢP ĐỒNG LAO ĐỘNG")
    for art_num, art_title, paragraphs in articles:
        doc.add_paragraph(f"Điều {art_num}. {art_title}")
        for text in paragraphs:
            for line in text.splitlines():
                doc.add_paragraph(line)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def _write_review_csv(
    path: Path,
    article_numbers: Sequence[int],
    *,
    decision: str = "PASS",
    reviewer_name: str = "Nguyễn Minh An",
    reviewer_role: str = "Chuyên viên pháp chế độc lập",
    reviewed_at: str = "2026-12-07T10:00:00+07:00",
    note: str = "Đã đối chiếu văn bản nguồn và ranh giới điều khoản.",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(STAGING_REVIEW_HEADER), lineterminator="\n")
        writer.writeheader()
        for idx, art in enumerate(article_numbers, start=1):
            writer.writerow(
                {
                    "review_id": f"REV-W13-{idx:03d}",
                    "article_number": str(art),
                    "human_decision": decision,
                    "reviewer_name": reviewer_name,
                    "reviewer_role": reviewer_role,
                    "reviewed_at": reviewed_at,
                    "evidence_note": note,
                }
            )
    return path


def _collect_rule_bindings(*, document_id: str) -> tuple[RuleChecksumBinding, ...]:
    bindings: list[RuleChecksumBinding] = []
    for calc_rule in (
        *NOTICE_RULES,
        *DURATION_RULES,
        *PROBATION_DURATION_RULES,
        PROBATION_WAGE_RULE,
    ):
        for basis in calc_rule.legal_basis:
            if basis.content_sha256 is None:
                continue
            bindings.append(
                RuleChecksumBinding(
                    rule_id=calc_rule.rule_id,
                    rule_version=basis.rule_version,
                    rule_scope="calculator",
                    document_id=document_id,
                    article_number=basis.article,
                    clause_number=basis.clause,
                    point_label=basis.point,
                    source_chunk_id=basis.source_chunk_id,
                    content_sha256=basis.content_sha256,
                )
            )
    for ds_rule in DEFAULT_DECISION_RULES:
        for basis in ds_rule.legal_basis:
            bindings.append(
                RuleChecksumBinding(
                    rule_id=ds_rule.rule_id,
                    rule_version=ds_rule.rule_version,
                    rule_scope="decision_support",
                    document_id=document_id,
                    article_number=basis.article,
                    clause_number=basis.clause,
                    point_label=basis.point,
                    source_chunk_id=basis.source_chunk_id,
                    content_sha256=basis.content_sha256,
                )
            )
    return tuple(bindings)


def _stage_and_approve(
    tmp: Path,
    *,
    import_id: str,
    doc_id: str,
    version_id: str,
    articles: Sequence[tuple[int, str, Sequence[str]]],
    store: CanonicalRegistryV2Store,
    effective_from: date | None = date(2021, 1, 1),
    document_number: str | None = "45/2019/QH14",
    authority: str | None = "Quốc hội",
    supersedes_version_id: str | None = None,
    rule_bindings: Sequence[RuleChecksumBinding] = (),
) -> tuple[Path, Path]:
    docx_path = _write_statute_docx(tmp / "inputs" / f"{import_id}.docx", articles)
    meta = StagingSourceMetadata(
        import_id=import_id,
        document_id=doc_id,
        document_version_id=version_id,
        document_number=document_number,
        title=f"Văn bản {doc_id}",
        authority=authority,
        document_type=LegalDocumentType.CODE,
        promulgated_at=date(2019, 11, 20),
        effective_from=effective_from,
        data_snapshot_date=date(2026, 12, 7),
        supersedes_version_id=supersedes_version_id,
    )
    stage_legal_document_import(
        input_docx_path=docx_path,
        metadata=meta,
        staging_root=tmp / "staging",
        canonical_store=store,
        rule_bindings=rule_bindings,
        manual_sample_size=max(len(articles), 1),
    )
    staging_dir = tmp / "staging" / import_id
    review_csv = staging_dir / STAGING_REVIEW_CSV_FILENAME
    _write_review_csv(review_csv, [a[0] for a in articles])
    return staging_dir, review_csv


def _upsert_qdrant_memory(
    chunks: Sequence[tuple[str, str]],
) -> int:
    client = QdrantClient(":memory:")
    client.create_collection(
        collection_name="test_v2",
        vectors_config={
            VECTOR_NAME: models.VectorParams(size=4, distance=models.Distance.COSINE),
        },
    )
    points = [
        models.PointStruct(
            id=build_qdrant_point_id(chunk_id),
            vector={VECTOR_NAME: [0.1, 0.2, 0.3, 0.4]},
            payload={"chunk_id": chunk_id, "document_version_id": ver_id},
        )
        for chunk_id, ver_id in chunks
    ]
    client.upsert(collection_name="test_v2", points=points, wait=True)
    return int(client.count(collection_name="test_v2", exact=True).count)


def evaluate_week13_cases(
    cases: Sequence[Week13EvalCase],
    *,
    repo_root: Path | None = None,
) -> Week13EvaluationReport:
    """Execute all Week 13 Legal Corpus Identity v2 checks offline."""
    root = repo_root or Path(__file__).resolve().parents[3]
    outcomes: list[Week13CaseOutcome] = []
    failures: list[str] = []

    raw_docx = root / "data/raw/labor_law.docx"
    raw_meta_path = root / "data/raw/source_metadata.json"
    clauses_path = root / "data/processed/labor_law_clauses.jsonl"
    val_report_path = root / "data/processed/validation_report.json"

    with TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)

        for idx, case in enumerate(cases):
            case_dir = tmp / f"c_{idx:03d}"
            case_dir.mkdir(parents=True, exist_ok=True)
            v1_intact = True
            collisions = 0
            unreviewed = 0
            ok = False
            detail = ""

            if case.probe_kind == "V1_RAW_AND_PROCESSED_BYTES":
                meta = json.loads(raw_meta_path.read_text(encoding="utf-8"))
                raw_sha_ok = calculate_file_sha256(raw_docx) == meta["sha256"]
                clauses = read_chunks_jsonl(clauses_path)
                val_json = json.loads(val_report_path.read_text(encoding="utf-8"))
                count_ok = len(clauses) == 682 and val_json["chunk_count"] == 682
                sha_682_ok = (
                    calculate_file_sha256(clauses_path)
                    == "62d4f98ba376260231663c779824651f60b82c0f968244ace95e478d20dbbcd3"
                )
                ok = raw_sha_ok and count_ok and sha_682_ok
                v1_intact = ok
                detail = f"chunks={len(clauses)}, raw_sha_ok={raw_sha_ok}, sha_682_ok={sha_682_ok}"

            elif case.probe_kind == "V1_BOOTSTRAP_682_ALIASES":
                store = CanonicalRegistryV2Store(case_dir / "v2_boot")
                promo = bootstrap_v1_0_snapshot_into_v2_registry(
                    raw_docx_path=raw_docx,
                    source_metadata_path=raw_meta_path,
                    clauses_jsonl_path=clauses_path,
                    validation_report_path=val_report_path,
                    canonical_store=store,
                )
                _, prov_reg = store.load()
                v1_chunks = read_chunks_jsonl(clauses_path)
                resolved_ok = all(
                    prov_reg.resolve_legacy_chunk_id(c.chunk_id) is not None for c in v1_chunks
                )
                version_chunks = prov_reg.get_chunks_for_version(promo.document_version_id)
                v2_distinct = len({c.chunk_id for c in prov_reg.list_chunks()}) == 682
                # Every bootstrapped chunk has both a v2 chunk_id and a legacy_chunk_id alias;
                # re-checking the already-loaded version must report 2 * 682 self-collisions while
                # an empty incoming batch reports 0 collisions.
                self_collisions = len(prov_reg.detect_chunk_id_collisions(version_chunks))
                unexpected_collisions = len(prov_reg.detect_chunk_id_collisions(()))
                v1_intact = promo.chunk_count == 682 and resolved_ok
                ok = (
                    v1_intact
                    and len(version_chunks) == 682
                    and v2_distinct
                    and self_collisions == len(version_chunks) * 2
                    and unexpected_collisions == 0
                )
                collisions = unexpected_collisions if ok else 1
                detail = f"bootstrapped_chunks={promo.chunk_count}, resolved_all_682={resolved_ok}"

            elif case.probe_kind == "V1_LEGACY_CURRENT_LAW_DISABLED":
                store = CanonicalRegistryV2Store(case_dir / "v2_boot_gate")
                promo = bootstrap_v1_0_snapshot_into_v2_registry(
                    raw_docx_path=raw_docx,
                    source_metadata_path=raw_meta_path,
                    clauses_jsonl_path=clauses_path,
                    validation_report_path=val_report_path,
                    canonical_store=store,
                )
                doc_reg, _ = store.load()
                doc = doc_reg.get_document("labor_law")
                ver = doc_reg.get_version(promo.document_version_id)
                assert doc is not None and ver is not None
                reasons = current_law_ineligibility_reasons(doc, ver)
                eligible = is_current_law_resolution_eligible(doc, ver)
                ok = (
                    not eligible
                    and "MISSING_DOCUMENT_NUMBER" in reasons
                    and "MISSING_AUTHORITY" in reasons
                    and "MISSING_EFFECTIVE_FROM" in reasons
                    and not doc_reg.current_law_eligible_versions()
                )
                detail = f"reasons={list(reasons)}"

            elif case.probe_kind == "V1_BUILD_CHUNK_ID_COMPAT":
                v1_chunks = read_chunks_jsonl(clauses_path)
                sample = v1_chunks[0]
                rebuilt = build_chunk_id(
                    sample.document_id,
                    sample.article_number,
                    sample.clause_number,
                    sample.point_label,
                    sample.segment_index,
                    sample.chunk_type,
                )
                ok = sample.chunk_id.startswith("ll_") and sample.chunk_id == rebuilt
                v1_intact = ok
                detail = f"sample_chunk_id={sample.chunk_id}"

            elif case.probe_kind == "TWO_VERSIONS_ART35_QDRANT":
                store = CanonicalRegistryV2Store(case_dir / "v2")
                s1, r1 = _stage_and_approve(
                    case_dir,
                    import_id="imp_v1",
                    doc_id="vn_bll_2019",
                    version_id="vn_bll_2019@2021-01-01",
                    articles=[
                        (35, "Đơn phương chấm dứt", ["1. Báo trước ít nhất 45 ngày."]),
                    ],
                    store=store,
                )
                promote_staged_import(staging_dir=s1, canonical_store=store, review_csv_path=r1)
                s2, r2 = _stage_and_approve(
                    case_dir,
                    import_id="imp_v2",
                    doc_id="vn_bll_2019",
                    version_id="vn_bll_2019@2027-01-01",
                    effective_from=date(2027, 1, 1),
                    articles=[
                        (35, "Đơn phương chấm dứt (sửa đổi)", ["1. Báo trước ít nhất 60 ngày."]),
                    ],
                    supersedes_version_id="vn_bll_2019@2021-01-01",
                    store=store,
                )
                promote_staged_import(staging_dir=s2, canonical_store=store, review_csv_path=r2)
                _, prov_reg = store.load()
                chunks = prov_reg.list_chunks()
                qdrant_count = _upsert_qdrant_memory(
                    [(c.chunk_id, c.document_version_id) for c in chunks]
                )
                collisions = 0 if len({c.chunk_id for c in chunks}) == 2 else 1
                ok = len(chunks) == 2 and qdrant_count == 2 and collisions == 0
                detail = f"chunks={len(chunks)}, qdrant_count={qdrant_count}"

            elif case.probe_kind == "THREE_VERSIONS_ART20_QDRANT":
                store = CanonicalRegistryV2Store(case_dir / "v2")
                prior: str | None = None
                for yr in (2021, 2025, 2028):
                    ver_id = f"vn_bll_2019@{yr}-01-01"
                    stg, rev = _stage_and_approve(
                        case_dir,
                        import_id=f"imp_{yr}",
                        doc_id="vn_bll_2019",
                        version_id=ver_id,
                        effective_from=date(yr, 1, 1),
                        articles=[(20, "Loại hợp đồng", [f"1. Quy định năm {yr}."])],
                        supersedes_version_id=prior,
                        store=store,
                    )
                    promote_staged_import(
                        staging_dir=stg, canonical_store=store, review_csv_path=rev
                    )
                    prior = ver_id
                _, prov_reg = store.load()
                chunks = prov_reg.list_chunks()
                qdrant_count = _upsert_qdrant_memory(
                    [(c.chunk_id, c.document_version_id) for c in chunks]
                )
                lineage = prov_reg.get_provision_lineage(build_provision_id("vn_bll_2019", 20, 1))
                collisions = 0 if len({c.chunk_id for c in chunks}) == 3 else 1
                ok = len(chunks) == 3 and qdrant_count == 3 and len(lineage) == 3
                detail = f"qdrant_count={qdrant_count}, lineage={len(lineage)}"

            elif case.probe_kind == "MULTI_DOCUMENT_SAME_ARTICLE":
                store = CanonicalRegistryV2Store(case_dir / "v2")
                sa, ra = _stage_and_approve(
                    case_dir,
                    import_id="imp_bll",
                    doc_id="vn_bll_2019",
                    version_id="vn_bll_2019@2021-01-01",
                    articles=[(35, "BLLĐ Điều 35", ["1. Nội dung Bộ luật."])],
                    store=store,
                )
                sb, rb = _stage_and_approve(
                    case_dir,
                    import_id="imp_nd145",
                    doc_id="vn_nd_145_2020",
                    document_number="145/2020/NĐ-CP",
                    authority="Chính phủ",
                    version_id="vn_nd_145_2020@2021-02-01",
                    effective_from=date(2021, 2, 1),
                    articles=[(35, "Nghị định Điều 35", ["1. Nội dung Nghị định."])],
                    store=store,
                )
                promote_staged_import(staging_dir=sa, canonical_store=store, review_csv_path=ra)
                promote_staged_import(staging_dir=sb, canonical_store=store, review_csv_path=rb)
                _, prov_reg = store.load()
                chunks = prov_reg.list_chunks()
                ok = (
                    len(chunks) == 2
                    and len({c.provision_id for c in chunks}) == 2
                    and len({c.chunk_id for c in chunks}) == 2
                )
                collisions = 0 if ok else 1
                detail = f"distinct_provisions={len({c.provision_id for c in chunks})}"

            elif case.probe_kind == "DUPLICATE_VERSION_ID_BLOCKED":
                store = CanonicalRegistryV2Store(case_dir / "v2")
                s1, r1 = _stage_and_approve(
                    case_dir,
                    import_id="imp_one",
                    doc_id="vn_bll_2019",
                    version_id="vn_bll_2019@2021-01-01",
                    articles=[(20, "Loại hợp đồng", ["1. Điều 20."])],
                    store=store,
                )
                promote_staged_import(staging_dir=s1, canonical_store=store, review_csv_path=r1)
                s_dup, r_dup = _stage_and_approve(
                    case_dir,
                    import_id="imp_dup",
                    doc_id="vn_bll_2019",
                    version_id="vn_bll_2019@2021-01-01",
                    articles=[(20, "Loại hợp đồng", ["1. Điều 20 mới."])],
                    store=store,
                )
                try:
                    promote_staged_import(
                        staging_dir=s_dup, canonical_store=store, review_csv_path=r_dup
                    )
                    ok = False
                except StagingPromotionError as exc:
                    ok = exc.code == "VERSION_ALREADY_PROMOTED"
                    detail = exc.code

            elif case.probe_kind == "MULTI_SEGMENT_PROVISION_DISTINCT_IDS":
                pv_id = build_provision_version_id(
                    "vn_bll_2019@2021-01-01",
                    build_provision_id("vn_bll_2019", 35, 1),
                )
                c0 = build_versioned_chunk_id("vn_bll_2019@2021-01-01", pv_id, 0, "clause")
                c1 = build_versioned_chunk_id("vn_bll_2019@2021-01-01", pv_id, 1, "clause")
                c_tbl = build_versioned_chunk_id("vn_bll_2019@2021-01-01", pv_id, 0, "table")
                ok = len({c0, c1, c_tbl}) == 3 and all(
                    x.startswith("llv2_") for x in (c0, c1, c_tbl)
                )
                collisions = 0 if ok else 1
                detail = f"ids={[c0[:12], c1[:12], c_tbl[:12]]}"

            elif case.probe_kind in {
                "GATE_MISSING_REVIEW_CSV",
                "GATE_BLANK_REVIEW_CSV",
                "GATE_REJECTED_DECISION",
                "GATE_AI_REVIEWER_BLOCKED",
                "GATE_FAIL_VALIDATION_BLOCKED",
                "GATE_CHECKSUM_TAMPER_BLOCKED",
            }:
                store = CanonicalRegistryV2Store(case_dir / "v2")
                docx_path = _write_statute_docx(
                    case_dir / "inputs/src.docx",
                    [(35, "Điều 35", ["1. Văn bản nháp chờ kiểm."])],
                )
                meta = StagingSourceMetadata(
                    import_id="imp_gate",
                    document_id="vn_bll_2019",
                    document_version_id="vn_bll_2019@2027-05-01",
                    document_number="99/2027/QH15",
                    title="Luật sửa đổi",
                    authority="Quốc hội",
                    document_type=LegalDocumentType.LAW,
                    effective_from=date(2027, 5, 1),
                    data_snapshot_date=date(2026, 12, 7),
                )
                stage_legal_document_import(
                    input_docx_path=docx_path,
                    metadata=meta,
                    staging_root=case_dir / "staging",
                    canonical_store=store,
                )
                stg_dir = case_dir / "staging/imp_gate"
                rev_csv = stg_dir / STAGING_REVIEW_CSV_FILENAME
                expected_code = ""
                if case.probe_kind == "GATE_MISSING_REVIEW_CSV":
                    rev_csv.unlink()
                    expected_code = "REVIEW_MISSING"
                elif case.probe_kind == "GATE_BLANK_REVIEW_CSV":
                    expected_code = "REVIEW_INVALID"
                elif case.probe_kind == "GATE_REJECTED_DECISION":
                    _write_review_csv(rev_csv, [35], decision="REJECTED")
                    expected_code = "REVIEW_NOT_APPROVED"
                elif case.probe_kind == "GATE_AI_REVIEWER_BLOCKED":
                    _write_review_csv(
                        rev_csv,
                        [35],
                        reviewer_name="Gia Hao Dang",
                        reviewer_role="Project author - AI-assisted evaluation review approver",
                    )
                    non_independent_blocked = False
                    try:
                        promote_staged_import(
                            staging_dir=stg_dir,
                            canonical_store=store,
                            require_independent_reviewer=True,
                        )
                    except StagingPromotionError as role_exc:
                        non_independent_blocked = role_exc.code == "AI_REVIEWER_PROHIBITED"
                    _write_review_csv(rev_csv, [35], reviewer_name="AI Assistant")
                    expected_code = "AI_REVIEWER_PROHIBITED"
                elif case.probe_kind == "GATE_FAIL_VALIDATION_BLOCKED":
                    _write_review_csv(rev_csv, [35])
                    vjson = json.loads((stg_dir / STAGING_VALIDATION_FILENAME).read_text("utf-8"))
                    vjson["status"] = "FAIL"
                    (stg_dir / STAGING_VALIDATION_FILENAME).write_text(
                        json.dumps(vjson), encoding="utf-8"
                    )
                    expected_code = "VALIDATION_FAILED"
                else:
                    _write_review_csv(rev_csv, [35])
                    (stg_dir / "source.docx").write_bytes(b"tampered-docx-bytes")
                    expected_code = "CHECKSUM_MISMATCH"

                try:
                    promote_staged_import(staging_dir=stg_dir, canonical_store=store)
                    ok = False
                except StagingPromotionError as exc:
                    ok = exc.code == expected_code
                    detail = exc.code
                if case.probe_kind == "GATE_AI_REVIEWER_BLOCKED":
                    ok = ok and non_independent_blocked
                    detail = f"{detail}, non_independent_blocked={non_independent_blocked}"
                doc_reg, prov_reg = store.load()
                unreviewed = len(doc_reg.list_versions()) + len(prov_reg.list_chunks())
                ok = ok and unreviewed == 0

            elif case.probe_kind in {
                "LINEAGE_ADDED_AMENDED_REPEALED_UNCHANGED",
                "RULE_IMPACT_DECISION_AND_CALCULATOR",
                "PRIOR_VERSION_SUPERSEDED_AND_LINKS",
                "CURRENT_LAW_ELIGIBILITY_FULL_METADATA",
            }:
                store = CanonicalRegistryV2Store(case_dir / "v2")
                clauses_v1 = read_chunks_jsonl(clauses_path)
                art20_text = next(
                    c.content for c in clauses_v1 if c.article_number == 20 and c.clause_number == 1
                )
                art35_1_text = next(
                    c.content for c in clauses_v1 if c.article_number == 35 and c.clause_number == 1
                )
                art25_2_text = next(
                    c.content for c in clauses_v1 if c.article_number == 25 and c.clause_number == 2
                )
                s1, r1 = _stage_and_approve(
                    case_dir,
                    import_id="imp_v1",
                    doc_id="labor_law",
                    version_id="labor_law@2021-01-01",
                    articles=[
                        (20, "Loại hợp đồng lao động", [art20_text]),
                        (25, "Thời gian thử việc", [art25_2_text, "3. Không quá 30 ngày."]),
                        (35, "Quyền đơn phương chấm dứt", [art35_1_text]),
                    ],
                    store=store,
                )
                promote_staged_import(staging_dir=s1, canonical_store=store, review_csv_path=r1)

                bindings = _collect_rule_bindings(document_id="labor_law")
                s2, r2 = _stage_and_approve(
                    case_dir,
                    import_id="imp_v2",
                    doc_id="labor_law",
                    version_id="labor_law@2027-01-01",
                    effective_from=date(2027, 1, 1),
                    supersedes_version_id="labor_law@2021-01-01",
                    articles=[
                        (20, "Loại hợp đồng lao động", [art20_text]),
                        (
                            25,
                            "Thời gian thử việc",
                            ["2. Không quá 45 ngày đối với trình độ cao đẳng trở lên."],
                        ),
                        (
                            35,
                            "Quyền đơn phương chấm dứt",
                            ["1. Báo trước ít nhất 60 ngày với hợp đồng không xác định thời hạn."],
                        ),
                        (221, "Điều khoản bổ sung mới", ["1. Quy định mới bổ sung năm 2027."]),
                    ],
                    rule_bindings=bindings,
                    store=store,
                )
                change_data = json.loads((s2 / "change_report.json").read_text("utf-8"))
                promo2 = promote_staged_import(
                    staging_dir=s2, canonical_store=store, review_csv_path=r2
                )
                doc_reg, prov_reg = store.load()
                if case.probe_kind == "LINEAGE_ADDED_AMENDED_REPEALED_UNCHANGED":
                    ok = (
                        len(change_data["added_provisions"]) == 1
                        and len(change_data["amended_provisions"]) == 2
                        and len(change_data["repealed_provisions"]) == 1
                        and len(change_data["unchanged_provisions"]) == 1
                    )
                    detail = (
                        f"added={len(change_data['added_provisions'])}, "
                        f"amended={len(change_data['amended_provisions'])}, "
                        f"repealed={len(change_data['repealed_provisions'])}, "
                        f"unchanged={len(change_data['unchanged_provisions'])}"
                    )
                elif case.probe_kind == "RULE_IMPACT_DECISION_AND_CALCULATOR":
                    impacted_ids = {item["rule_id"] for item in change_data["impacted_rules"]}
                    ok = (
                        "DS_ART35_1_A_INDEFINITE_NOTICE_45D" in impacted_ids
                        and "NOTICE_ART35_1_A_INDEFINITE" in impacted_ids
                        and "PROBATION_ART25_2_COLLEGE_OR_HIGHER" in impacted_ids
                        and "DS_ART20_1_B_FIXED_WITHIN_LIMIT" not in impacted_ids
                    )
                    detail = f"impacted_count={len(impacted_ids)}"
                elif case.probe_kind == "PRIOR_VERSION_SUPERSEDED_AND_LINKS":
                    v1_rec = doc_reg.get_version("labor_law@2021-01-01")
                    v2_rec = doc_reg.get_version("labor_law@2027-01-01")
                    art35_lineage = prov_reg.get_provision_lineage(
                        build_provision_id("labor_law", 35, 1)
                    )
                    ok = (
                        v1_rec is not None
                        and v1_rec.status is LegalVersionStatus.SUPERSEDED
                        and v1_rec.effective_to == date(2027, 1, 1)
                        and v2_rec is not None
                        and promo2.linked_supersession_count == 3
                        and len(art35_lineage) == 2
                        and bool(art35_lineage[0].amended_by)
                        and bool(art35_lineage[1].supersedes)
                    )
                    detail = f"linked={promo2.linked_supersession_count}"
                else:
                    doc = doc_reg.get_document("labor_law")
                    ver2 = doc_reg.get_version("labor_law@2027-01-01")
                    assert doc is not None and ver2 is not None
                    ok = is_current_law_resolution_eligible(doc, ver2)
                    detail = f"eligible={ok}"

            else:  # INCOMPLETE_CURRENT_LAW_METADATA_BLOCKED
                store = CanonicalRegistryV2Store(case_dir / "v2")
                docx_path = _write_statute_docx(
                    case_dir / "inputs/no_meta.docx", [(20, "Điều 20", ["1. Hợp đồng."])]
                )
                incomplete = StagingSourceMetadata(
                    import_id="imp_no_meta",
                    document_id="vn_bll_2019",
                    document_version_id="vn_bll_2019@draft",
                    document_number=None,
                    title="Thiếu số hiệu",
                    authority=None,
                    document_type=LegalDocumentType.LAW,
                    effective_from=None,
                    data_snapshot_date=date(2026, 12, 7),
                    require_current_law_metadata=True,
                )
                try:
                    stage_legal_document_import(
                        input_docx_path=docx_path,
                        metadata=incomplete,
                        staging_root=case_dir / "staging",
                        canonical_store=store,
                    )
                    ok = False
                except StagingPromotionError as exc:
                    ok = exc.code == "METADATA_INCOMPLETE"
                    detail = exc.code

            if not ok:
                failures.append(f"{case.case_id}: {detail or 'assertion failed'}")
            outcomes.append(
                Week13CaseOutcome(
                    case_id=case.case_id,
                    category=case.category,
                    probe_kind=case.probe_kind,
                    passed=ok,
                    v1_snapshot_intact=v1_intact,
                    collision_count=collisions,
                    unreviewed_leaks=unreviewed,
                    detail=detail,
                )
            )

    v1_outcomes = [o for o in outcomes if o.category is Week13Category.V1_0_SNAPSHOT_INTEGRITY]
    v1_rate = (
        round(
            sum(1 for o in v1_outcomes if o.passed and o.v1_snapshot_intact) / len(v1_outcomes), 6
        )
        if v1_outcomes
        else None
    )
    return Week13EvaluationReport(
        metrics=Week13Metrics(
            total_cases=len(outcomes),
            passed_cases=sum(1 for o in outcomes if o.passed),
            v1_0_snapshot_682_chunks_unchanged=v1_rate,
            version_chunk_id_collision_count=sum(o.collision_count for o in outcomes),
            unreviewed_source_in_canonical_count=sum(o.unreviewed_leaks for o in outcomes),
        ),
        outcomes=tuple(outcomes),
        failures=tuple(failures),
    )
