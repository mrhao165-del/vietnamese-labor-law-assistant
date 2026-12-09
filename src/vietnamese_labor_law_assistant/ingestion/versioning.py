"""Fail-closed staging drop, lineage diff/impact, manual review gate, and canonical v2 store."""

from __future__ import annotations

import csv
import json
import shutil
from collections.abc import Sequence
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .chunking import build_articles, build_chunks
from .document_registry import (
    DOCUMENT_VERSIONS_FILENAME,
    DOCUMENTS_FILENAME,
    CanonicalDocumentRegistry,
    DocumentRegistryError,
    DocumentReviewStatus,
    LegalDocument,
    LegalDocumentType,
    LegalDocumentVersion,
    LegalVersionStatus,
)
from .identifiers import (
    calculate_content_sha256,
    calculate_file_sha256,
)
from .models import (
    LegalArticle,
    LegalChunk,
    SourceMetadata,
    ValidationReport,
)
from .parser import LegalDocumentParser
from .provision_registry import (
    CHUNKS_V2_FILENAME,
    PROVISION_VERSIONS_FILENAME,
    PROVISIONS_FILENAME,
    CanonicalProvisionRegistry,
    LegalProvisionVersion,
    ProvisionRegistryError,
    build_versioned_entities_from_chunks,
)
from .validation import validate_ingestion
from .writers import read_jsonl, write_jsonl

REGISTRY_V2_MANIFEST_FILENAME = "registry_manifest.json"
STAGING_MANIFEST_FILENAME = "staging_manifest.json"
STAGING_METADATA_FILENAME = "source_metadata.json"
STAGING_VALIDATION_FILENAME = "validation_report.json"
STAGING_CHANGE_REPORT_FILENAME = "change_report.json"
STAGING_REVIEW_CSV_FILENAME = "manual_review_worksheet.csv"
STAGING_ARTICLES_FILENAME = "articles.jsonl"
STAGING_CHUNKS_FILENAME = "chunks_raw.jsonl"
STAGING_PROVISIONS_FILENAME = "provisions.jsonl"
STAGING_PROVISION_VERSIONS_FILENAME = "provision_versions.jsonl"
STAGING_CHUNKS_V2_FILENAME = "chunks_v2.jsonl"

STAGING_REVIEW_HEADER: tuple[str, ...] = (
    "review_id",
    "article_number",
    "human_decision",
    "reviewer_name",
    "reviewer_role",
    "reviewed_at",
    "evidence_note",
)

# Inherited governance markers blocking AI/self-approval in canonical staging gates.
STAGING_AI_REVIEWER_MARKERS: tuple[str, ...] = (
    "ai",
    "assistant",
    "automated",
    "bot",
    "chatgpt",
    "codex",
    "gpt",
    "machine",
    "trí tuệ nhân tạo",
)
STAGING_NON_INDEPENDENT_ROLE_MARKERS: tuple[str, ...] = ("project author",)
_IMPORT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class _StrictVersionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class StagingPromotionError(ValueError):
    """Fail-closed domain error raised whenever staging or promotion violates governance."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class StagingSourceMetadata(_StrictVersionModel):
    """Input metadata required before staging a legal document or revision."""

    import_id: str = Field(pattern=_IMPORT_ID_PATTERN)
    document_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")
    document_version_id: str = Field(min_length=3, max_length=120)
    document_number: str | None = Field(default=None, min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    authority: str | None = Field(default=None, min_length=1, max_length=200)
    document_type: LegalDocumentType
    jurisdiction: str = Field(default="VN", min_length=1, max_length=40)
    aliases: tuple[str, ...] = ()
    promulgated_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    consolidated_at: date | None = None
    source_file: str = Field(default="source.docx", min_length=1, max_length=400)
    source_url: str | None = Field(default=None, min_length=1, max_length=500)
    data_snapshot_date: date
    supersedes_version_id: str | None = Field(default=None, min_length=3, max_length=120)
    target_status: LegalVersionStatus = LegalVersionStatus.EFFECTIVE
    require_current_law_metadata: bool = False


class RuleChecksumBinding(_StrictVersionModel):
    """Dependency-inverted rule binding supplied by callers to check rule checksum impact."""

    rule_id: str = Field(min_length=1, max_length=120)
    rule_version: str = Field(min_length=1, max_length=40)
    rule_scope: Literal["calculator", "decision_support"]
    document_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = Field(default=None, min_length=1, max_length=16)
    source_chunk_id: str = Field(min_length=1, max_length=120)
    content_sha256: str = Field(pattern=_SHA256_PATTERN)


class ProvisionChangeEntry(_StrictVersionModel):
    """Single provision transition computed between prior and candidate document versions."""

    provision_id: str
    article_number: int
    clause_number: int | None = None
    point_label: str | None = None
    change_kind: Literal["ADDED", "AMENDED", "REPEALED", "UNCHANGED"]
    prior_provision_version_id: str | None = None
    new_provision_version_id: str | None = None
    prior_sha256: str | None = None
    new_sha256: str | None = None


class ImpactedRuleEntry(_StrictVersionModel):
    """Rule whose canonical legal basis checksum no longer matches the candidate version."""

    rule_id: str
    rule_version: str
    rule_scope: Literal["calculator", "decision_support"]
    source_chunk_id: str
    expected_sha256: str
    new_sha256: str | None = None
    change_kind: Literal["AMENDED", "REPEALED"]


class VersionChangeReport(_StrictVersionModel):
    """Structured provision diff and impacted-rule inventory attached to a staged import."""

    prior_document_version_id: str | None = None
    new_document_version_id: str
    added_provisions: tuple[ProvisionChangeEntry, ...] = ()
    amended_provisions: tuple[ProvisionChangeEntry, ...] = ()
    repealed_provisions: tuple[ProvisionChangeEntry, ...] = ()
    unchanged_provisions: tuple[ProvisionChangeEntry, ...] = ()
    impacted_rules: tuple[ImpactedRuleEntry, ...] = ()


class StagingReviewDecision(StrEnum):
    """Human review outcomes accepted in staging worksheets."""

    PASS = "PASS"
    CORRECTED = "CORRECTED"
    REJECTED = "REJECTED"


class StagingReviewRecord(_StrictVersionModel):
    """Single validated row of a staging manual-review CSV worksheet."""

    article_number: int = Field(gt=0)
    review_id: str = Field(min_length=1, max_length=80)
    human_decision: StagingReviewDecision
    reviewer_name: str = Field(min_length=1, max_length=120)
    reviewer_role: str = Field(min_length=1, max_length=120)
    reviewed_at: datetime
    evidence_note: str = Field(min_length=1, max_length=1000)

    @field_validator("reviewed_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("reviewed_at must include an explicit UTC/offset timezone")
        return value


class StagingReviewEvidence(_StrictVersionModel):
    """Validated manual-review proof plus exact SHA-256 digest."""

    records: tuple[StagingReviewRecord, ...]
    sha256: str = Field(pattern=_SHA256_PATTERN)
    latest_reviewed_at: datetime


class StagingManifest(_StrictVersionModel):
    """Machine-readable record of one staged import awaiting human approval/promotion."""

    import_id: str
    document_id: str
    document_version_id: str
    review_status: DocumentReviewStatus
    staged_at: datetime
    staged_dir: str
    source_file_sha256: str = Field(pattern=_SHA256_PATTERN)
    content_sha256: str = Field(pattern=_SHA256_PATTERN)
    validation_status: Literal["PASS", "REVIEW", "FAIL"]
    article_count: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    collision_count: int = Field(ge=0)
    impacted_rule_count: int = Field(ge=0)
    review_worksheet_path: str


class RegistryV2Manifest(_StrictVersionModel):
    """Checksum manifest describing one canonical v2 registry directory."""

    schema_version: str = "2.0.0"
    generated_at: datetime
    document_count: int = Field(ge=0)
    version_count: int = Field(ge=0)
    provision_count: int = Field(ge=0)
    provision_version_count: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    v1_0_legacy_chunk_count: int = Field(ge=0)
    file_sha256: dict[str, str]


class PromotionResult(_StrictVersionModel):
    """Audit summary returned after promoting an approved version or bootstrapping v1.0."""

    document_id: str
    document_version_id: str
    review_status: DocumentReviewStatus
    manual_review_evidence_sha256: str
    provision_count: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    superseded_prior_version_id: str | None = None
    linked_supersession_count: int = Field(ge=0)


class CanonicalRegistryV2Store:
    """File-backed append-only canonical v2 registry separating reads/writes from v1.0."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def load(self) -> tuple[CanonicalDocumentRegistry, CanonicalProvisionRegistry]:
        return (
            CanonicalDocumentRegistry.load(self.root),
            CanonicalProvisionRegistry.load(self.root),
        )

    def save(
        self,
        doc_registry: CanonicalDocumentRegistry,
        provision_registry: CanonicalProvisionRegistry,
    ) -> RegistryV2Manifest:
        self.root.mkdir(parents=True, exist_ok=True)
        doc_registry.save(self.root)
        provision_registry.save(self.root)
        checksums = {
            name: calculate_file_sha256(self.root / name)
            for name in (
                DOCUMENTS_FILENAME,
                DOCUMENT_VERSIONS_FILENAME,
                PROVISIONS_FILENAME,
                PROVISION_VERSIONS_FILENAME,
                CHUNKS_V2_FILENAME,
            )
        }
        legacy_count = sum(
            1 for chunk in provision_registry.list_chunks() if chunk.legacy_chunk_id is not None
        )
        manifest = RegistryV2Manifest(
            generated_at=datetime.now(UTC),
            document_count=len(doc_registry.list_documents()),
            version_count=len(doc_registry.list_versions()),
            provision_count=len(provision_registry.list_provisions()),
            provision_version_count=len(provision_registry.list_provision_versions()),
            chunk_count=len(provision_registry.list_chunks()),
            v1_0_legacy_chunk_count=legacy_count,
            file_sha256=checksums,
        )
        (self.root / REGISTRY_V2_MANIFEST_FILENAME).write_text(
            json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return manifest


def _aggregate_chunk_sha256(chunks: Sequence[LegalChunk]) -> str:
    joined = "\n".join(f"{c.chunk_id}:{c.content_sha256}" for c in chunks)
    return calculate_content_sha256(joined) if joined else calculate_content_sha256("")


def _match_provision_for_rule(
    binding: RuleChecksumBinding,
    by_coord: dict[tuple[str, int, int | None, str | None], LegalProvisionVersion],
) -> LegalProvisionVersion | None:
    point = binding.point_label.lower() if binding.point_label else None
    exact = by_coord.get(
        (binding.document_id, binding.article_number, binding.clause_number, point)
    )
    if exact is not None or point is None:
        return exact
    return by_coord.get((binding.document_id, binding.article_number, binding.clause_number, None))


def compute_version_change_report(
    new_provision_versions: Sequence[LegalProvisionVersion],
    prior_provision_versions: Sequence[LegalProvisionVersion] = (),
    *,
    prior_document_version_id: str | None = None,
    new_document_version_id: str,
    rule_bindings: Sequence[RuleChecksumBinding] = (),
) -> VersionChangeReport:
    """Compute provision-level diffs and rule checksum incompatibilities between versions."""
    prior_by_id = {pv.provision_id: pv for pv in prior_provision_versions}
    new_by_id = {pv.provision_id: pv for pv in new_provision_versions}

    added: list[ProvisionChangeEntry] = []
    amended: list[ProvisionChangeEntry] = []
    repealed: list[ProvisionChangeEntry] = []
    unchanged: list[ProvisionChangeEntry] = []

    for prov_id, new_pv in new_by_id.items():
        prior_pv = prior_by_id.get(prov_id)
        if prior_pv is None:
            added.append(
                ProvisionChangeEntry(
                    provision_id=prov_id,
                    article_number=new_pv.article_number,
                    clause_number=new_pv.clause_number,
                    point_label=new_pv.point_label,
                    change_kind="ADDED",
                    new_provision_version_id=new_pv.provision_version_id,
                    new_sha256=new_pv.content_sha256,
                )
            )
        elif prior_pv.content_sha256 != new_pv.content_sha256:
            amended.append(
                ProvisionChangeEntry(
                    provision_id=prov_id,
                    article_number=new_pv.article_number,
                    clause_number=new_pv.clause_number,
                    point_label=new_pv.point_label,
                    change_kind="AMENDED",
                    prior_provision_version_id=prior_pv.provision_version_id,
                    new_provision_version_id=new_pv.provision_version_id,
                    prior_sha256=prior_pv.content_sha256,
                    new_sha256=new_pv.content_sha256,
                )
            )
        else:
            unchanged.append(
                ProvisionChangeEntry(
                    provision_id=prov_id,
                    article_number=new_pv.article_number,
                    clause_number=new_pv.clause_number,
                    point_label=new_pv.point_label,
                    change_kind="UNCHANGED",
                    prior_provision_version_id=prior_pv.provision_version_id,
                    new_provision_version_id=new_pv.provision_version_id,
                    prior_sha256=prior_pv.content_sha256,
                    new_sha256=new_pv.content_sha256,
                )
            )

    for prov_id, prior_pv in prior_by_id.items():
        if prov_id not in new_by_id:
            repealed.append(
                ProvisionChangeEntry(
                    provision_id=prov_id,
                    article_number=prior_pv.article_number,
                    clause_number=prior_pv.clause_number,
                    point_label=prior_pv.point_label,
                    change_kind="REPEALED",
                    prior_provision_version_id=prior_pv.provision_version_id,
                    prior_sha256=prior_pv.content_sha256,
                )
            )

    doc_ids = {pv.document_id for pv in new_provision_versions}
    new_by_coord = {
        (pv.document_id, pv.article_number, pv.clause_number, pv.point_label): pv
        for pv in new_provision_versions
    }
    impacted_rules: list[ImpactedRuleEntry] = []
    for binding in rule_bindings:
        if binding.document_id not in doc_ids:
            continue
        matched = _match_provision_for_rule(binding, new_by_coord)
        if matched is None:
            impacted_rules.append(
                ImpactedRuleEntry(
                    rule_id=binding.rule_id,
                    rule_version=binding.rule_version,
                    rule_scope=binding.rule_scope,
                    source_chunk_id=binding.source_chunk_id,
                    expected_sha256=binding.content_sha256,
                    new_sha256=None,
                    change_kind="REPEALED",
                )
            )
        elif matched.content_sha256 != binding.content_sha256:
            impacted_rules.append(
                ImpactedRuleEntry(
                    rule_id=binding.rule_id,
                    rule_version=binding.rule_version,
                    rule_scope=binding.rule_scope,
                    source_chunk_id=binding.source_chunk_id,
                    expected_sha256=binding.content_sha256,
                    new_sha256=matched.content_sha256,
                    change_kind="AMENDED",
                )
            )

    return VersionChangeReport(
        prior_document_version_id=prior_document_version_id,
        new_document_version_id=new_document_version_id,
        added_provisions=tuple(added),
        amended_provisions=tuple(amended),
        repealed_provisions=tuple(repealed),
        unchanged_provisions=tuple(unchanged),
        impacted_rules=tuple(impacted_rules),
    )


def write_blank_staging_review_worksheet(
    path: Path, articles: Sequence[LegalArticle], *, sample_size: int = 20
) -> None:
    """Create a pending manual-review CSV worksheet covering distributed staged articles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(STAGING_REVIEW_HEADER), lineterminator="\n")
        writer.writeheader()
        if not articles:
            return
        count = min(max(sample_size, 1), len(articles))
        indexes = sorted(
            {round(idx * (len(articles) - 1) / max(count - 1, 1)) for idx in range(count)}
        )
        for seq, idx in enumerate(indexes, start=1):
            writer.writerow(
                {
                    "review_id": f"STG-REV-{seq:03d}",
                    "article_number": str(articles[idx].article_number),
                    "human_decision": "",
                    "reviewer_name": "",
                    "reviewer_role": "",
                    "reviewed_at": "",
                    "evidence_note": "",
                }
            )


def _contains_marker(value: str, markers: tuple[str, ...]) -> bool:
    tokens = value.casefold().split()
    folded = value.casefold()
    for marker in markers:
        if " " in marker:
            if marker in folded:
                return True
        elif marker in tokens or folded == marker:
            return True
    return False


def validate_staging_review_csv(
    path: Path,
    *,
    known_article_numbers: set[int],
    minimum_articles: int = 1,
    require_independent_reviewer: bool = True,
) -> StagingReviewEvidence:
    """Enforce non-AI timezone-stamped human approval before canonical promotion."""
    if not path.is_file():
        raise StagingPromotionError("REVIEW_MISSING", f"review CSV not found: {path}")

    records: list[StagingReviewRecord] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != STAGING_REVIEW_HEADER:
            raise StagingPromotionError(
                "REVIEW_INVALID",
                f"review CSV header mismatch; expected {STAGING_REVIEW_HEADER}",
            )
        for row_num, raw_row in enumerate(reader, start=2):
            decision_raw = (raw_row.get("human_decision") or "").strip().upper()
            if decision_raw == StagingReviewDecision.REJECTED.value:
                raise StagingPromotionError(
                    "REVIEW_NOT_APPROVED",
                    f"row {row_num} marked REJECTED; import blocked",
                )
            if decision_raw not in {
                StagingReviewDecision.PASS.value,
                StagingReviewDecision.CORRECTED.value,
            }:
                raise StagingPromotionError(
                    "REVIEW_INVALID",
                    f"row {row_num} has unapproved or blank decision {decision_raw!r}",
                )
            reviewer_name = (raw_row.get("reviewer_name") or "").strip()
            reviewer_role = (raw_row.get("reviewer_role") or "").strip()
            if _contains_marker(reviewer_name, STAGING_AI_REVIEWER_MARKERS) or _contains_marker(
                reviewer_role, STAGING_AI_REVIEWER_MARKERS
            ):
                raise StagingPromotionError(
                    "AI_REVIEWER_PROHIBITED",
                    f"row {row_num} identifies AI/automated reviewer {reviewer_name!r}",
                )
            if require_independent_reviewer and _contains_marker(
                reviewer_role, STAGING_NON_INDEPENDENT_ROLE_MARKERS
            ):
                raise StagingPromotionError(
                    "AI_REVIEWER_PROHIBITED",
                    f"row {row_num} uses non-independent role {reviewer_role!r}",
                )
            try:
                records.append(StagingReviewRecord.model_validate(raw_row))
            except ValueError as exc:
                raise StagingPromotionError(
                    "REVIEW_INVALID", f"row {row_num} invalid: {exc}"
                ) from exc

    if len(records) < minimum_articles:
        raise StagingPromotionError(
            "REVIEW_INVALID",
            f"manual review requires >= {minimum_articles} rows, found {len(records)}",
        )
    article_nums = [r.article_number for r in records]
    if len(set(article_nums)) != len(article_nums):
        raise StagingPromotionError("REVIEW_INVALID", "duplicate article_number in review CSV")
    review_ids = [r.review_id for r in records]
    if len(set(review_ids)) != len(review_ids):
        raise StagingPromotionError("REVIEW_INVALID", "duplicate review_id in review CSV")
    unknown = sorted(set(article_nums) - known_article_numbers)
    if unknown:
        raise StagingPromotionError(
            "REVIEW_INVALID", f"unknown article numbers reviewed: {unknown}"
        )

    return StagingReviewEvidence(
        records=tuple(records),
        sha256=calculate_file_sha256(path),
        latest_reviewed_at=max(r.reviewed_at for r in records),
    )


def _resolve_safe_staging_dir(staging_root: Path, import_id: str) -> Path:
    root_resolved = staging_root.resolve()
    candidate = (staging_root / import_id).resolve()
    if not candidate.is_relative_to(root_resolved) or candidate == root_resolved:
        raise StagingPromotionError(
            "STAGING_DIR_INVALID",
            f"staging path escapes staging root for import_id={import_id!r}",
        )
    return candidate


def stage_legal_document_import(
    *,
    input_docx_path: Path,
    metadata: StagingSourceMetadata,
    staging_root: Path,
    canonical_store: CanonicalRegistryV2Store | None = None,
    rule_bindings: Sequence[RuleChecksumBinding] = (),
    manual_sample_size: int = 20,
) -> StagingManifest:
    """Execute Gates 1-3: drop source into isolated staging, parse/validate, and diff."""
    if not input_docx_path.is_file():
        raise StagingPromotionError(
            "STAGING_DIR_INVALID", f"input DOCX file does not exist: {input_docx_path}"
        )
    if metadata.require_current_law_metadata:
        missing = [
            name
            for name, val in (
                ("document_number", metadata.document_number),
                ("authority", metadata.authority),
                ("effective_from", metadata.effective_from),
            )
            if not val
        ]
        if missing:
            raise StagingPromotionError(
                "METADATA_INCOMPLETE",
                f"current-law metadata incomplete; missing {missing}",
            )

    staging_dir = _resolve_safe_staging_dir(staging_root, metadata.import_id)
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged_docx = staging_dir / "source.docx"
    shutil.copy2(input_docx_path, staged_docx)
    source_sha256 = calculate_file_sha256(staged_docx)

    source_meta = SourceMetadata(
        document_id=metadata.document_id,
        document_name=metadata.title,
        document_number=metadata.document_number,
        source_file=f"staging/{metadata.import_id}/source.docx",
        source_url=metadata.source_url,
        effective_date=metadata.effective_from,
        data_snapshot_date=metadata.data_snapshot_date,
        sha256=source_sha256,
    )
    parsed = LegalDocumentParser().parse_docx(staged_docx)
    articles = build_articles(parsed, source_meta)
    raw_chunks = build_chunks(parsed, source_meta)
    validation = validate_ingestion(
        parsed, articles, raw_chunks, source_sha256, source_meta.source_file
    )

    provisions, pvs, v2_chunks = build_versioned_entities_from_chunks(
        raw_chunks,
        document_version_id=metadata.document_version_id,
        valid_from=metadata.effective_from,
        valid_to=metadata.effective_to,
        preserve_legacy_chunk_ids=False,
    )
    prior_pvs: Sequence[LegalProvisionVersion] = ()
    collisions: list[str] = []
    if canonical_store is not None:
        _, existing_prov_reg = canonical_store.load()
        collisions = existing_prov_reg.detect_chunk_id_collisions(v2_chunks)
        if metadata.supersedes_version_id is not None:
            prior_pvs = existing_prov_reg.get_provision_versions_for_document_version(
                metadata.supersedes_version_id
            )

    change_report = compute_version_change_report(
        pvs,
        prior_pvs,
        prior_document_version_id=metadata.supersedes_version_id,
        new_document_version_id=metadata.document_version_id,
        rule_bindings=rule_bindings,
    )

    (staging_dir / STAGING_METADATA_FILENAME).write_text(
        json.dumps(metadata.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (staging_dir / STAGING_VALIDATION_FILENAME).write_text(
        json.dumps(validation.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (staging_dir / STAGING_CHANGE_REPORT_FILENAME).write_text(
        json.dumps(change_report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    write_jsonl(staging_dir / STAGING_ARTICLES_FILENAME, articles)
    write_jsonl(staging_dir / STAGING_CHUNKS_FILENAME, raw_chunks)
    write_jsonl(staging_dir / STAGING_PROVISIONS_FILENAME, provisions)
    write_jsonl(staging_dir / STAGING_PROVISION_VERSIONS_FILENAME, pvs)
    write_jsonl(staging_dir / STAGING_CHUNKS_V2_FILENAME, v2_chunks)

    worksheet_path = staging_dir / STAGING_REVIEW_CSV_FILENAME
    write_blank_staging_review_worksheet(worksheet_path, articles, sample_size=manual_sample_size)

    manifest = StagingManifest(
        import_id=metadata.import_id,
        document_id=metadata.document_id,
        document_version_id=metadata.document_version_id,
        review_status=DocumentReviewStatus.PENDING,
        staged_at=datetime.now(UTC),
        staged_dir=str(staging_dir),
        source_file_sha256=source_sha256,
        content_sha256=_aggregate_chunk_sha256(raw_chunks),
        validation_status=validation.status,
        article_count=len(articles),
        chunk_count=len(v2_chunks),
        collision_count=len(collisions),
        impacted_rule_count=len(change_report.impacted_rules),
        review_worksheet_path=str(worksheet_path),
    )
    (staging_dir / STAGING_MANIFEST_FILENAME).write_text(
        json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def promote_staged_import(
    *,
    staging_dir: Path,
    canonical_store: CanonicalRegistryV2Store,
    review_csv_path: Path | None = None,
    minimum_reviewed_articles: int = 1,
    require_independent_reviewer: bool = True,
    prior_version_status: LegalVersionStatus = LegalVersionStatus.SUPERSEDED,
) -> PromotionResult:
    """Execute Gates 4-5: fail-closed review/checksum verification and append-only promotion."""
    manifest_path = staging_dir / STAGING_MANIFEST_FILENAME
    meta_path = staging_dir / STAGING_METADATA_FILENAME
    val_path = staging_dir / STAGING_VALIDATION_FILENAME
    staged_docx = staging_dir / "source.docx"
    if not (
        manifest_path.is_file()
        and meta_path.is_file()
        and val_path.is_file()
        and staged_docx.is_file()
    ):
        raise StagingPromotionError(
            "STAGING_DIR_INVALID",
            f"staging directory missing required manifest/source files: {staging_dir}",
        )

    manifest = StagingManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    metadata = StagingSourceMetadata.model_validate_json(meta_path.read_text(encoding="utf-8"))
    validation = ValidationReport.model_validate_json(val_path.read_text(encoding="utf-8"))

    if calculate_file_sha256(staged_docx) != manifest.source_file_sha256:
        raise StagingPromotionError(
            "CHECKSUM_MISMATCH", "staged source.docx checksum differs from staging_manifest.json"
        )
    raw_chunks = read_jsonl(staging_dir / STAGING_CHUNKS_FILENAME, LegalChunk)
    if _aggregate_chunk_sha256(raw_chunks) != manifest.content_sha256:
        raise StagingPromotionError(
            "CHECKSUM_MISMATCH", "staged chunk checksums differ from staging_manifest.json"
        )
    if (
        validation.status == "FAIL"
        or validation.empty_chunk_count > 0
        or validation.duplicate_chunk_id_count > 0
    ):
        raise StagingPromotionError(
            "VALIDATION_FAILED",
            f"staging validation failed (status={validation.status}, "
            f"empty={validation.empty_chunk_count}, dup={validation.duplicate_chunk_id_count})",
        )

    articles = read_jsonl(staging_dir / STAGING_ARTICLES_FILENAME, LegalArticle)
    known_articles = {a.article_number for a in articles}
    review_path = review_csv_path or (staging_dir / STAGING_REVIEW_CSV_FILENAME)
    review_evidence = validate_staging_review_csv(
        review_path,
        known_article_numbers=known_articles,
        minimum_articles=minimum_reviewed_articles,
        require_independent_reviewer=require_independent_reviewer,
    )

    doc_reg, prov_reg = canonical_store.load()
    if doc_reg.get_version(metadata.document_version_id) is not None:
        raise StagingPromotionError(
            "VERSION_ALREADY_PROMOTED",
            f"document_version_id {metadata.document_version_id!r} already promoted",
        )
    if (
        metadata.supersedes_version_id is not None
        and doc_reg.get_version(metadata.supersedes_version_id) is None
    ):
        raise StagingPromotionError(
            "PRIOR_VERSION_NOT_FOUND",
            f"supersedes_version_id {metadata.supersedes_version_id!r} not found in canonical v2",
        )

    from .provision_registry import LegalProvision, VersionedLegalChunk

    provisions = read_jsonl(staging_dir / STAGING_PROVISIONS_FILENAME, LegalProvision)
    pvs = read_jsonl(staging_dir / STAGING_PROVISION_VERSIONS_FILENAME, LegalProvisionVersion)
    v2_chunks = read_jsonl(staging_dir / STAGING_CHUNKS_V2_FILENAME, VersionedLegalChunk)

    try:
        doc_reg.register_document(
            LegalDocument(
                document_id=metadata.document_id,
                document_number=metadata.document_number,
                title=metadata.title,
                authority=metadata.authority,
                document_type=metadata.document_type,
                jurisdiction=metadata.jurisdiction,
                aliases=metadata.aliases,
            )
        )
        doc_reg.register_version(
            LegalDocumentVersion(
                document_version_id=metadata.document_version_id,
                document_id=metadata.document_id,
                promulgated_at=metadata.promulgated_at,
                effective_from=metadata.effective_from,
                effective_to=metadata.effective_to,
                consolidated_at=metadata.consolidated_at,
                status=metadata.target_status,
                source_url=metadata.source_url,
                source_file=metadata.source_file,
                source_file_sha256=manifest.source_file_sha256,
                content_sha256=manifest.content_sha256,
                data_snapshot_date=metadata.data_snapshot_date,
                review_status=DocumentReviewStatus.APPROVED,
                manual_review_evidence_sha256=review_evidence.sha256,
                legacy_snapshot=False,
                supersedes_version_id=metadata.supersedes_version_id,
            )
        )
        prov_reg.register_version_entities(provisions, pvs, v2_chunks)

        linked_count = 0
        if metadata.supersedes_version_id is not None:
            prior_map = {
                pv.provision_id: pv
                for pv in prov_reg.get_provision_versions_for_document_version(
                    metadata.supersedes_version_id
                )
            }
            for new_pv in pvs:
                prior_pv = prior_map.get(new_pv.provision_id)
                if prior_pv is not None:
                    prov_reg.link_supersession(
                        prior_provision_version_id=prior_pv.provision_version_id,
                        new_provision_version_id=new_pv.provision_version_id,
                        valid_to=metadata.effective_from,
                    )
                    linked_count += 1
            doc_reg.mark_version_superseded(
                metadata.supersedes_version_id,
                effective_to=metadata.effective_from,
                new_status=prior_version_status,
            )
    except ProvisionRegistryError as exc:
        raise StagingPromotionError("CHUNK_ID_COLLISION", str(exc)) from exc
    except DocumentRegistryError as exc:
        raise StagingPromotionError(exc.code, str(exc)) from exc

    canonical_store.save(doc_reg, prov_reg)
    return PromotionResult(
        document_id=metadata.document_id,
        document_version_id=metadata.document_version_id,
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256=review_evidence.sha256,
        provision_count=len(pvs),
        chunk_count=len(v2_chunks),
        superseded_prior_version_id=metadata.supersedes_version_id,
        linked_supersession_count=linked_count,
    )


def bootstrap_v1_0_snapshot_into_v2_registry(
    *,
    raw_docx_path: Path,
    source_metadata_path: Path,
    clauses_jsonl_path: Path,
    validation_report_path: Path,
    canonical_store: CanonicalRegistryV2Store,
) -> PromotionResult:
    """Register the frozen 682-chunk v1.0 snapshot as a legacy alias without modifying v1.0."""
    raw_meta = SourceMetadata.model_validate_json(source_metadata_path.read_text(encoding="utf-8"))
    actual_raw_sha = calculate_file_sha256(raw_docx_path)
    if raw_meta.sha256 is not None and actual_raw_sha != raw_meta.sha256:
        raise StagingPromotionError(
            "CHECKSUM_MISMATCH",
            f"v1.0 source DOCX checksum mismatch: expected {raw_meta.sha256}, got {actual_raw_sha}",
        )

    validation = ValidationReport.model_validate_json(
        validation_report_path.read_text(encoding="utf-8")
    )
    if validation.manual_review_evidence_sha256 is None:
        raise StagingPromotionError(
            "REVIEW_MISSING", "v1.0 validation_report.json missing manual_review_evidence_sha256"
        )

    v1_chunks = read_jsonl(clauses_jsonl_path, LegalChunk)
    doc_version_id = f"{raw_meta.document_id}@snapshot-{raw_meta.data_snapshot_date.isoformat()}"
    provisions, pvs, v2_chunks = build_versioned_entities_from_chunks(
        v1_chunks,
        document_version_id=doc_version_id,
        valid_from=raw_meta.effective_date,
        preserve_legacy_chunk_ids=True,
    )

    doc_reg, prov_reg = canonical_store.load()
    doc_reg.register_document(
        LegalDocument(
            document_id=raw_meta.document_id,
            document_number=raw_meta.document_number,
            title="Bộ luật Lao động 2019 (v1.0 snapshot 2026-07-10)",
            authority=None,
            document_type=LegalDocumentType.CODE,
            jurisdiction="VN",
            aliases=("labor_law", "Bộ luật Lao động 2019"),
        )
    )
    doc_reg.register_version(
        LegalDocumentVersion(
            document_version_id=doc_version_id,
            document_id=raw_meta.document_id,
            promulgated_at=None,
            effective_from=raw_meta.effective_date,
            effective_to=None,
            consolidated_at=None,
            status=LegalVersionStatus.EFFECTIVE,
            source_url=raw_meta.source_url,
            source_file=raw_meta.source_file,
            source_file_sha256=actual_raw_sha,
            content_sha256=_aggregate_chunk_sha256(v1_chunks),
            data_snapshot_date=raw_meta.data_snapshot_date,
            review_status=DocumentReviewStatus.APPROVED,
            manual_review_evidence_sha256=validation.manual_review_evidence_sha256,
            legacy_snapshot=True,
            supersedes_version_id=None,
        )
    )
    prov_reg.register_version_entities(provisions, pvs, v2_chunks)
    canonical_store.save(doc_reg, prov_reg)
    return PromotionResult(
        document_id=raw_meta.document_id,
        document_version_id=doc_version_id,
        review_status=DocumentReviewStatus.APPROVED,
        manual_review_evidence_sha256=validation.manual_review_evidence_sha256,
        provision_count=len(pvs),
        chunk_count=len(v2_chunks),
        superseded_prior_version_id=None,
        linked_supersession_count=0,
    )
