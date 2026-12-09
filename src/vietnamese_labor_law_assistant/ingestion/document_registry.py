"""Append-only canonical registry for legal documents and immutable versions (v2.0)."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .writers import read_jsonl, write_jsonl

DOCUMENTS_FILENAME = "documents.jsonl"
DOCUMENT_VERSIONS_FILENAME = "document_versions.jsonl"
_DOCUMENT_ID_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,79}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class _StrictRegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class LegalDocumentType(StrEnum):
    """Supported canonical Vietnamese legal instrument categories."""

    CODE = "CODE"
    LAW = "LAW"
    DECREE = "DECREE"
    CIRCULAR = "CIRCULAR"
    CONSOLIDATED = "CONSOLIDATED"


class LegalVersionStatus(StrEnum):
    """Lifecycle state of one immutable legal document version."""

    EFFECTIVE = "EFFECTIVE"
    SUPERSEDED = "SUPERSEDED"
    DRAFT = "DRAFT"
    PARTIALLY_AMENDED = "PARTIALLY_AMENDED"


class DocumentReviewStatus(StrEnum):
    """Mandatory manual review approval state before entering canonical v2."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DocumentRegistryError(ValueError):
    """Fail-closed domain error raised on invalid canonical document/version operations."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class LegalDocument(_StrictRegistryModel):
    """Version-independent canonical identity of one legal instrument."""

    document_id: str = Field(pattern=_DOCUMENT_ID_PATTERN)
    document_number: str | None = Field(default=None, min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    authority: str | None = Field(default=None, min_length=1, max_length=200)
    document_type: LegalDocumentType
    jurisdiction: str = Field(default="VN", min_length=1, max_length=40)
    aliases: tuple[str, ...] = ()


class LegalDocumentVersion(_StrictRegistryModel):
    """Immutable metadata record for a specific promulgated/consolidated snapshot."""

    document_version_id: str = Field(min_length=3, max_length=120)
    document_id: str = Field(pattern=_DOCUMENT_ID_PATTERN)
    promulgated_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    consolidated_at: date | None = None
    status: LegalVersionStatus
    source_url: str | None = Field(default=None, min_length=1, max_length=500)
    source_file: str = Field(min_length=1, max_length=400)
    source_file_sha256: str = Field(pattern=_SHA256_PATTERN)
    content_sha256: str = Field(pattern=_SHA256_PATTERN)
    data_snapshot_date: date
    review_status: DocumentReviewStatus
    manual_review_evidence_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    legacy_snapshot: bool = False
    supersedes_version_id: str | None = Field(default=None, min_length=3, max_length=120)

    @model_validator(mode="after")
    def validate_version_invariants(self) -> LegalDocumentVersion:
        """Enforce temporal range, review provenance, and non-self-superseding invariants."""
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_to <= self.effective_from
        ):
            raise ValueError("effective_to must be strictly after effective_from")
        if (
            self.review_status is DocumentReviewStatus.APPROVED
            and self.manual_review_evidence_sha256 is None
        ):
            raise ValueError("APPROVED version requires manual_review_evidence_sha256")
        if (
            self.supersedes_version_id is not None
            and self.supersedes_version_id == self.document_version_id
        ):
            raise ValueError("supersedes_version_id must differ from document_version_id")
        return self


def current_law_ineligibility_reasons(
    document: LegalDocument, version: LegalDocumentVersion
) -> tuple[str, ...]:
    """Return all missing/disqualifying reasons preventing 'current law' mode usage."""
    reasons: list[str] = []
    if not document.document_number:
        reasons.append("MISSING_DOCUMENT_NUMBER")
    if not document.authority:
        reasons.append("MISSING_AUTHORITY")
    if version.effective_from is None:
        reasons.append("MISSING_EFFECTIVE_FROM")
    if version.review_status is not DocumentReviewStatus.APPROVED:
        reasons.append("REVIEW_NOT_APPROVED")
    if version.status not in {LegalVersionStatus.EFFECTIVE, LegalVersionStatus.PARTIALLY_AMENDED}:
        reasons.append(f"STATUS_{version.status.value}")
    return tuple(reasons)


def is_current_law_resolution_eligible(
    document: LegalDocument, version: LegalDocumentVersion
) -> bool:
    """Return True only when complete official provenance and APPROVED active status exist."""
    return len(current_law_ineligibility_reasons(document, version)) == 0


class CanonicalDocumentRegistry:
    """In-memory and JSONL-backed append-only registry of LegalDocument and versions."""

    def __init__(self) -> None:
        self._documents: dict[str, LegalDocument] = {}
        self._versions: dict[str, LegalDocumentVersion] = {}

    def register_document(self, document: LegalDocument) -> None:
        """Register a legal instrument lineage idempotently, rejecting conflicting metadata."""
        existing = self._documents.get(document.document_id)
        if existing is not None:
            if existing != document:
                raise DocumentRegistryError(
                    "DOCUMENT_METADATA_CONFLICT",
                    f"document_id {document.document_id!r} conflicts with existing metadata",
                )
            return
        self._documents[document.document_id] = document

    def register_version(self, version: LegalDocumentVersion) -> None:
        """Append an APPROVED version for a known document without overwriting prior versions."""
        if version.document_id not in self._documents:
            raise DocumentRegistryError(
                "UNKNOWN_DOCUMENT_ID",
                f"document_id {version.document_id!r} must be registered before adding versions",
            )
        if version.review_status is not DocumentReviewStatus.APPROVED:
            raise DocumentRegistryError(
                "UNREVIEWED_VERSION_REJECTED",
                f"version {version.document_version_id!r} has review_status="
                f"{version.review_status.value}, cannot enter canonical registry",
            )
        if version.document_version_id in self._versions:
            raise DocumentRegistryError(
                "DUPLICATE_DOCUMENT_VERSION",
                f"document_version_id {version.document_version_id!r} already exists",
            )
        if (
            version.supersedes_version_id is not None
            and version.supersedes_version_id not in self._versions
        ):
            raise DocumentRegistryError(
                "UNKNOWN_DOCUMENT_VERSION",
                f"supersedes_version_id {version.supersedes_version_id!r} not registered",
            )
        self._versions[version.document_version_id] = version

    def mark_version_superseded(
        self,
        document_version_id: str,
        *,
        effective_to: date | None = None,
        new_status: LegalVersionStatus = LegalVersionStatus.SUPERSEDED,
    ) -> LegalDocumentVersion:
        """Update only lifecycle status/effective_to on an existing version (chunks preserved)."""
        existing = self._versions.get(document_version_id)
        if existing is None:
            raise DocumentRegistryError(
                "UNKNOWN_DOCUMENT_VERSION",
                f"document_version_id {document_version_id!r} not found",
            )
        if new_status not in {
            LegalVersionStatus.SUPERSEDED,
            LegalVersionStatus.PARTIALLY_AMENDED,
        }:
            raise DocumentRegistryError(
                "INVALID_LIFECYCLE_TRANSITION",
                f"cannot transition prior version {document_version_id!r} to {new_status.value}",
            )
        next_effective_to = effective_to if effective_to is not None else existing.effective_to
        if (
            existing.effective_from is not None
            and next_effective_to is not None
            and next_effective_to <= existing.effective_from
        ):
            raise DocumentRegistryError(
                "INVALID_LIFECYCLE_TRANSITION",
                "superseded effective_to must be strictly after effective_from",
            )
        updated = existing.model_copy(
            update={"status": new_status, "effective_to": next_effective_to}
        )
        self._versions[document_version_id] = updated
        return updated

    def get_document(self, document_id: str) -> LegalDocument | None:
        return self._documents.get(document_id)

    def get_version(self, document_version_id: str) -> LegalDocumentVersion | None:
        return self._versions.get(document_version_id)

    def list_documents(self) -> list[LegalDocument]:
        return list(self._documents.values())

    def list_versions(self, document_id: str | None = None) -> list[LegalDocumentVersion]:
        if document_id is None:
            return list(self._versions.values())
        return [v for v in self._versions.values() if v.document_id == document_id]

    def current_law_eligible_versions(self) -> list[LegalDocumentVersion]:
        """Return only APPROVED active versions carrying complete official metadata."""
        eligible: list[LegalDocumentVersion] = []
        for version in self._versions.values():
            doc = self._documents.get(version.document_id)
            if doc is not None and is_current_law_resolution_eligible(doc, version):
                eligible.append(version)
        return eligible

    def save(self, directory: Path) -> None:
        """Persist canonical documents and versions as deterministic UTF-8 JSONL."""
        directory.mkdir(parents=True, exist_ok=True)
        write_jsonl(directory / DOCUMENTS_FILENAME, self.list_documents())
        write_jsonl(directory / DOCUMENT_VERSIONS_FILENAME, self.list_versions())

    @classmethod
    def load(cls, directory: Path) -> CanonicalDocumentRegistry:
        """Load persisted canonical documents and versions (empty if files absent)."""
        registry = cls()
        docs_path = directory / DOCUMENTS_FILENAME
        versions_path = directory / DOCUMENT_VERSIONS_FILENAME
        if docs_path.is_file():
            for doc in read_jsonl(docs_path, LegalDocument):
                registry.register_document(doc)
        if versions_path.is_file():
            for version in read_jsonl(versions_path, LegalDocumentVersion):
                registry.register_version(version)
        return registry
