"""Version-tracked LegalProvision, LegalProvisionVersion, and VersionedLegalChunk registry."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .identifiers import (
    build_provision_id,
    build_provision_version_id,
    build_versioned_chunk_id,
    calculate_content_sha256,
)
from .models import LegalChunk
from .writers import read_jsonl, write_jsonl

PROVISIONS_FILENAME = "provisions.jsonl"
PROVISION_VERSIONS_FILENAME = "provision_versions.jsonl"
CHUNKS_V2_FILENAME = "chunks.jsonl"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class _StrictProvisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ProvisionRegistryError(ValueError):
    """Fail-closed error raised on provision lineage conflict or chunk_id collision."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class LegalProvision(_StrictProvisionModel):
    """Stable provision identity invariant across all document revisions."""

    provision_id: str = Field(pattern=r"^llp_[0-9a-f]{24}$")
    document_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = Field(default=None, min_length=1, max_length=16)

    @model_validator(mode="after")
    def verify_provision_id(self) -> LegalProvision:
        expected = build_provision_id(
            self.document_id, self.article_number, self.clause_number, self.point_label
        )
        if self.provision_id != expected:
            raise ValueError(f"provision_id {self.provision_id!r} does not match {expected!r}")
        return self


class LegalProvisionVersion(_StrictProvisionModel):
    """Immutable snapshot of one provision inside one document version."""

    provision_version_id: str = Field(pattern=r"^llpv_[0-9a-f]{32}$")
    provision_id: str = Field(pattern=r"^llp_[0-9a-f]{24}$")
    document_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")
    document_version_id: str = Field(min_length=3, max_length=120)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = Field(default=None, min_length=1, max_length=16)
    valid_from: date | None = None
    valid_to: date | None = None
    content_sha256: str = Field(pattern=_SHA256_PATTERN)
    amended_by: tuple[str, ...] = ()
    supersedes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def verify_version_identity(self) -> LegalProvisionVersion:
        expected = build_provision_version_id(self.document_version_id, self.provision_id)
        if self.provision_version_id != expected:
            raise ValueError(f"provision_version_id {self.provision_version_id!r} != {expected!r}")
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be strictly after valid_from")
        return self


class VersionedLegalChunk(_StrictProvisionModel):
    """Version-scoped retrieval unit eliminating multi-version chunk_id overwrite."""

    chunk_id: str = Field(pattern=r"^llv2_[0-9a-f]{32}$")
    legacy_chunk_id: str | None = Field(default=None, pattern=r"^ll_[0-9a-f]{32}$")
    document_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")
    document_version_id: str = Field(min_length=3, max_length=120)
    provision_id: str = Field(pattern=r"^llp_[0-9a-f]{24}$")
    provision_version_id: str = Field(pattern=r"^llpv_[0-9a-f]{32}$")
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = Field(default=None, min_length=1, max_length=16)
    point_labels: tuple[str, ...] = ()
    chapter_number: str | None = None
    chapter_title: str | None = None
    section_number: str | None = None
    section_title: str | None = None
    article_title: str | None = None
    segment_index: int = Field(default=0, ge=0)
    chunk_type: Literal["article", "clause", "point", "table"] = "clause"
    content: str = Field(min_length=1)
    content_sha256: str = Field(pattern=_SHA256_PATTERN)
    source_file: str = Field(min_length=1, max_length=400)
    source_block_start: int = Field(ge=0)
    source_block_end: int = Field(ge=0)
    source_paragraph_indexes: tuple[int, ...] = ()

    @model_validator(mode="after")
    def verify_chunk_identity(self) -> VersionedLegalChunk:
        expected_prov = build_provision_id(
            self.document_id, self.article_number, self.clause_number, self.point_label
        )
        if self.provision_id != expected_prov:
            raise ValueError(f"provision_id {self.provision_id!r} != {expected_prov!r}")
        expected_pv = build_provision_version_id(self.document_version_id, self.provision_id)
        if self.provision_version_id != expected_pv:
            raise ValueError(
                f"provision_version_id {self.provision_version_id!r} != {expected_pv!r}"
            )
        expected_chunk = build_versioned_chunk_id(
            self.document_version_id, self.provision_version_id, self.segment_index, self.chunk_type
        )
        if self.chunk_id != expected_chunk:
            raise ValueError(f"chunk_id {self.chunk_id!r} != {expected_chunk!r}")
        if self.source_block_end < self.source_block_start:
            raise ValueError("source_block_end must be >= source_block_start")
        return self


def build_versioned_entities_from_chunks(
    chunks: Sequence[LegalChunk],
    *,
    document_version_id: str,
    valid_from: date | None,
    valid_to: date | None = None,
    preserve_legacy_chunk_ids: bool = False,
) -> tuple[list[LegalProvision], list[LegalProvisionVersion], list[VersionedLegalChunk]]:
    """Transform parsed LegalChunk records into collision-free v2 identity entities."""
    if not chunks:
        return [], [], []

    root_doc_id = chunks[0].document_id
    grouped: dict[str, list[LegalChunk]] = {}
    for chunk in chunks:
        if chunk.document_id != root_doc_id:
            raise ProvisionRegistryError(
                "PROVISION_CONFLICT",
                f"mixed document_ids in single import: {root_doc_id!r} vs {chunk.document_id!r}",
            )
        prov_id = build_provision_id(
            chunk.document_id,
            chunk.article_number,
            chunk.clause_number,
            chunk.point_label,
        )
        grouped.setdefault(prov_id, []).append(chunk)

    provisions: list[LegalProvision] = []
    provision_versions: list[LegalProvisionVersion] = []
    versioned_chunks: list[VersionedLegalChunk] = []

    for prov_id, group_chunks in grouped.items():
        ordered = sorted(group_chunks, key=lambda c: (c.segment_index, c.chunk_type))
        head = ordered[0]
        prov = LegalProvision(
            provision_id=prov_id,
            document_id=head.document_id,
            article_number=head.article_number,
            clause_number=head.clause_number,
            point_label=head.point_label,
        )
        pv_id = build_provision_version_id(document_version_id, prov_id)
        pv_sha256 = (
            ordered[0].content_sha256
            if len(ordered) == 1
            else calculate_content_sha256("\n".join(c.content for c in ordered))
        )
        pv = LegalProvisionVersion(
            provision_version_id=pv_id,
            provision_id=prov_id,
            document_id=head.document_id,
            document_version_id=document_version_id,
            article_number=head.article_number,
            clause_number=head.clause_number,
            point_label=head.point_label,
            valid_from=valid_from,
            valid_to=valid_to,
            content_sha256=pv_sha256,
        )
        provisions.append(prov)
        provision_versions.append(pv)

        for seg in ordered:
            v2_id = build_versioned_chunk_id(
                document_version_id, pv_id, seg.segment_index, seg.chunk_type
            )
            versioned_chunks.append(
                VersionedLegalChunk(
                    chunk_id=v2_id,
                    legacy_chunk_id=seg.chunk_id if preserve_legacy_chunk_ids else None,
                    document_id=seg.document_id,
                    document_version_id=document_version_id,
                    provision_id=prov_id,
                    provision_version_id=pv_id,
                    article_number=seg.article_number,
                    clause_number=seg.clause_number,
                    point_label=seg.point_label,
                    point_labels=tuple(seg.point_labels),
                    chapter_number=seg.chapter_number,
                    chapter_title=seg.chapter_title,
                    section_number=seg.section_number,
                    section_title=seg.section_title,
                    article_title=seg.article_title,
                    segment_index=seg.segment_index,
                    chunk_type=seg.chunk_type,
                    content=seg.content,
                    content_sha256=seg.content_sha256,
                    source_file=seg.source_file,
                    source_block_start=seg.source_block_start,
                    source_block_end=seg.source_block_end,
                    source_paragraph_indexes=tuple(seg.source_paragraph_indexes),
                )
            )

    return provisions, provision_versions, versioned_chunks


class CanonicalProvisionRegistry:
    """Append-only canonical registry tracking LegalProvision, versions, and v2 chunks."""

    def __init__(self) -> None:
        self._provisions: dict[str, LegalProvision] = {}
        self._provision_versions: dict[str, LegalProvisionVersion] = {}
        self._chunks: dict[str, VersionedLegalChunk] = {}
        self._legacy_to_v2: dict[str, str] = {}

    def detect_chunk_id_collisions(
        self, candidate_chunks: Sequence[VersionedLegalChunk]
    ) -> list[str]:
        """Return any v2 chunk_id or legacy_chunk_id collisions within or against registry."""
        collisions: list[str] = []
        seen_v2: set[str] = set()
        seen_legacy: set[str] = set()
        for chunk in candidate_chunks:
            if chunk.chunk_id in self._chunks or chunk.chunk_id in seen_v2:
                collisions.append(f"chunk_id:{chunk.chunk_id}")
            seen_v2.add(chunk.chunk_id)
            if chunk.legacy_chunk_id is not None:
                if (
                    chunk.legacy_chunk_id in self._legacy_to_v2
                    or chunk.legacy_chunk_id in seen_legacy
                ):
                    collisions.append(f"legacy_chunk_id:{chunk.legacy_chunk_id}")
                seen_legacy.add(chunk.legacy_chunk_id)
        return collisions

    def register_version_entities(
        self,
        provisions: Sequence[LegalProvision],
        provision_versions: Sequence[LegalProvisionVersion],
        chunks: Sequence[VersionedLegalChunk],
    ) -> None:
        """Atomically validate and register one document version's provisions and chunks."""
        seen_pvs: set[str] = set()
        for prov in provisions:
            existing = self._provisions.get(prov.provision_id)
            if existing is not None and existing != prov:
                raise ProvisionRegistryError(
                    "PROVISION_CONFLICT",
                    f"provision_id {prov.provision_id!r} conflicts with existing definition",
                )
        for pv in provision_versions:
            if (
                pv.provision_version_id in self._provision_versions
                or pv.provision_version_id in seen_pvs
            ):
                raise ProvisionRegistryError(
                    "DUPLICATE_PROVISION_VERSION",
                    f"provision_version_id {pv.provision_version_id!r} already exists",
                )
            seen_pvs.add(pv.provision_version_id)

        collisions = self.detect_chunk_id_collisions(chunks)
        if collisions:
            code = (
                "LEGACY_CHUNK_ID_COLLISION"
                if any(item.startswith("legacy_chunk_id:") for item in collisions)
                else "CHUNK_ID_COLLISION"
            )
            raise ProvisionRegistryError(code, f"detected chunk collisions: {collisions[:5]}")

        known_pv_ids = seen_pvs | set(self._provision_versions)
        for chunk in chunks:
            if chunk.provision_version_id not in known_pv_ids:
                raise ProvisionRegistryError(
                    "UNKNOWN_PROVISION_VERSION",
                    f"chunk {chunk.chunk_id!r} references missing provision_version_id "
                    f"{chunk.provision_version_id!r}",
                )

        for prov in provisions:
            self._provisions.setdefault(prov.provision_id, prov)
        for pv in provision_versions:
            self._provision_versions[pv.provision_version_id] = pv
        for chunk in chunks:
            self._chunks[chunk.chunk_id] = chunk
            if chunk.legacy_chunk_id is not None:
                self._legacy_to_v2[chunk.legacy_chunk_id] = chunk.chunk_id

    def link_supersession(
        self,
        *,
        prior_provision_version_id: str,
        new_provision_version_id: str,
        valid_to: date | None = None,
    ) -> None:
        """Record bidirectional amended_by / supersedes relation across two versions."""
        prior = self._provision_versions.get(prior_provision_version_id)
        new = self._provision_versions.get(new_provision_version_id)
        if prior is None:
            raise ProvisionRegistryError(
                "UNKNOWN_PROVISION_VERSION",
                f"prior provision_version_id {prior_provision_version_id!r} not found",
            )
        if new is None:
            raise ProvisionRegistryError(
                "UNKNOWN_PROVISION_VERSION",
                f"new provision_version_id {new_provision_version_id!r} not found",
            )
        amended = (
            prior.amended_by
            if new_provision_version_id in prior.amended_by
            else (*prior.amended_by, new_provision_version_id)
        )
        next_valid_to = valid_to if valid_to is not None else prior.valid_to
        if (
            prior.valid_from is not None
            and next_valid_to is not None
            and next_valid_to <= prior.valid_from
        ):
            next_valid_to = prior.valid_to
        self._provision_versions[prior_provision_version_id] = prior.model_copy(
            update={"amended_by": amended, "valid_to": next_valid_to}
        )
        supersedes = (
            new.supersedes
            if prior_provision_version_id in new.supersedes
            else (*new.supersedes, prior_provision_version_id)
        )
        self._provision_versions[new_provision_version_id] = new.model_copy(
            update={"supersedes": supersedes}
        )

    def get_provision(self, provision_id: str) -> LegalProvision | None:
        return self._provisions.get(provision_id)

    def get_provision_version(self, provision_version_id: str) -> LegalProvisionVersion | None:
        return self._provision_versions.get(provision_version_id)

    def get_provision_lineage(self, provision_id: str) -> list[LegalProvisionVersion]:
        """Return all versions for a stable provision_id in registration order."""
        return [pv for pv in self._provision_versions.values() if pv.provision_id == provision_id]

    def get_provision_versions_for_document_version(
        self, document_version_id: str
    ) -> list[LegalProvisionVersion]:
        return [
            pv
            for pv in self._provision_versions.values()
            if pv.document_version_id == document_version_id
        ]

    def get_chunk(self, chunk_id: str) -> VersionedLegalChunk | None:
        return self._chunks.get(chunk_id)

    def get_chunks_for_version(self, document_version_id: str) -> list[VersionedLegalChunk]:
        return [c for c in self._chunks.values() if c.document_version_id == document_version_id]

    def resolve_legacy_chunk_id(self, legacy_chunk_id: str) -> VersionedLegalChunk | None:
        v2_id = self._legacy_to_v2.get(legacy_chunk_id)
        return self._chunks.get(v2_id) if v2_id is not None else None

    def list_provisions(self) -> list[LegalProvision]:
        return list(self._provisions.values())

    def list_provision_versions(self) -> list[LegalProvisionVersion]:
        return list(self._provision_versions.values())

    def list_chunks(self) -> list[VersionedLegalChunk]:
        return list(self._chunks.values())

    def save(self, directory: Path) -> None:
        """Persist provisions, provision versions, and v2 chunks as deterministic JSONL."""
        directory.mkdir(parents=True, exist_ok=True)
        write_jsonl(directory / PROVISIONS_FILENAME, self.list_provisions())
        write_jsonl(directory / PROVISION_VERSIONS_FILENAME, self.list_provision_versions())
        write_jsonl(directory / CHUNKS_V2_FILENAME, self.list_chunks())

    @classmethod
    def load(cls, directory: Path) -> CanonicalProvisionRegistry:
        """Load persisted provisions, versions, and v2 chunks if present."""
        registry = cls()
        prov_path = directory / PROVISIONS_FILENAME
        pv_path = directory / PROVISION_VERSIONS_FILENAME
        chunks_path = directory / CHUNKS_V2_FILENAME
        provisions = read_jsonl(prov_path, LegalProvision) if prov_path.is_file() else []
        pvs = read_jsonl(pv_path, LegalProvisionVersion) if pv_path.is_file() else []
        chunks = read_jsonl(chunks_path, VersionedLegalChunk) if chunks_path.is_file() else []
        if provisions or pvs or chunks:
            registry.register_version_entities(provisions, pvs, chunks)
        return registry
