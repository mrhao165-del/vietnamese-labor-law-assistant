"""v2.0 Temporal query context, validity predicate, and version-aware indexed chunk contracts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.ingestion.document_registry import (
    CanonicalDocumentRegistry,
    LegalVersionStatus,
)
from vietnamese_labor_law_assistant.ingestion.provision_registry import CanonicalProvisionRegistry

from .models import RetrievedChunk

_EPOCH_DATE = date(1970, 1, 1)
_SECONDS_PER_DAY = 86_400


def date_to_utc_ts(value: date) -> int:
    """Convert a calendar date deterministically to UTC midnight integer seconds."""
    return (value - _EPOCH_DATE).days * _SECONDS_PER_DAY


def coerce_date_value(value: object) -> date | None:
    """Parse an ISO calendar date string or return a date value directly (excluding datetime)."""
    if isinstance(value, date):
        return date(value.year, value.month, value.day)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def _read_field(record: Mapping[str, Any] | Any, name: str, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(name, default)
    return getattr(record, name, default)


class LegalQueryContext(BaseModel):
    """Typed temporal & source-scoping query contract per v2.0 Week 14 spec."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: str | None = None
    document_version_id: str | None = None
    as_of_date: date | None = None
    jurisdiction: str = "VN"
    preferred_document_types: tuple[str, ...] = ("CODE", "LAW", "DECREE", "CIRCULAR")

    @field_validator("document_id", "document_version_id")
    @classmethod
    def _normalize_optional_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("identifier must not be blank")
        return stripped

    @field_validator("jurisdiction")
    @classmethod
    def _normalize_jurisdiction(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("jurisdiction must not be blank")
        return stripped


class TemporalIndexedChunk(BaseModel):
    """Unified chunk projection combining v2 canonical identity and temporal payload fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_id: str = Field(min_length=1, max_length=120)
    legacy_chunk_id: str | None = Field(default=None, max_length=120)
    document_id: str = Field(min_length=1, max_length=80)
    document_name: str = Field(min_length=1, max_length=500)
    document_number: str | None = Field(default=None, max_length=80)
    document_type: str = Field(min_length=1, max_length=40)
    jurisdiction: str = Field(default="VN", min_length=1, max_length=40)
    document_version_id: str = Field(min_length=3, max_length=120)
    provision_id: str = Field(min_length=1, max_length=120)
    provision_version_id: str = Field(min_length=1, max_length=160)
    effective_from: date | None = None
    effective_to: date | None = None
    effective_from_ts: int | None = None
    effective_to_ts: int | None = None
    is_open_ended: bool = True
    status: Literal["EFFECTIVE", "SUPERSEDED", "DRAFT", "PARTIALLY_AMENDED"] = "EFFECTIVE"
    chapter_number: str | None = None
    chapter_title: str | None = None
    section_number: str | None = None
    section_title: str | None = None
    article_number: int = Field(gt=0)
    article_title: str | None = None
    clause_number: int | None = Field(default=None, gt=0)
    point_label: str | None = None
    point_labels: tuple[str, ...] = ()
    segment_index: int = Field(default=0, ge=0)
    chunk_type: str = "clause"
    content: str = Field(min_length=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_file: str = Field(min_length=1, max_length=400)
    source_url: str | None = None
    source_block_start: int = Field(ge=0)
    source_block_end: int = Field(ge=0)
    data_snapshot_date: date

    @model_validator(mode="after")
    def _sync_temporal_fields(self) -> TemporalIndexedChunk:
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_to <= self.effective_from
        ):
            raise ValueError("effective_to must be strictly after effective_from")
        expected_from_ts = (
            date_to_utc_ts(self.effective_from) if self.effective_from is not None else None
        )
        expected_to_ts = (
            date_to_utc_ts(self.effective_to) if self.effective_to is not None else None
        )
        expected_open = self.effective_to is None
        if (
            self.effective_from_ts != expected_from_ts
            or self.effective_to_ts != expected_to_ts
            or self.is_open_ended != expected_open
        ):
            object.__setattr__(self, "effective_from_ts", expected_from_ts)
            object.__setattr__(self, "effective_to_ts", expected_to_ts)
            object.__setattr__(self, "is_open_ended", expected_open)
        return self

    def to_qdrant_payload(self, input_sha256: str) -> dict[str, Any]:
        """Build the JSON payload persisted to Qdrant dense points with integer range indexes."""
        payload = self.model_dump(mode="json")
        payload.update(
            {
                "point_labels": list(self.point_labels),
                "embedding_text_version": "v2",
                "input_jsonl_sha256": input_sha256,
            }
        )
        return payload

    def to_retrieved_chunk(
        self,
        *,
        rank: int = 1,
        score: float = 1.0,
        retrieval_source: str = "retrieval",
    ) -> RetrievedChunk:
        """Map this versioned chunk onto the public RetrievedChunk contract."""
        return RetrievedChunk.model_validate(
            {
                "rank": rank,
                "score": score,
                "chunk_id": self.chunk_id,
                "document_id": self.document_id,
                "document_name": self.document_name,
                "document_version_id": self.document_version_id,
                "provision_id": self.provision_id,
                "provision_version_id": self.provision_version_id,
                "effective_from": self.effective_from,
                "effective_to": self.effective_to,
                "version_status": self.status,
                "document_type": self.document_type,
                "jurisdiction": self.jurisdiction,
                "chapter_number": self.chapter_number,
                "chapter_title": self.chapter_title,
                "section_number": self.section_number,
                "section_title": self.section_title,
                "article_number": self.article_number,
                "article_title": self.article_title,
                "clause_number": self.clause_number,
                "point_label": self.point_label,
                "point_labels": list(self.point_labels),
                "content": self.content,
                "source_file": self.source_file,
                "source_url": self.source_url,
                "source_block_start": self.source_block_start,
                "source_block_end": self.source_block_end,
                "content_sha256": self.content_sha256,
                "retrieval_source": retrieval_source,
            }
        )


def build_temporal_indexed_chunks(
    doc_registry: CanonicalDocumentRegistry,
    prov_registry: CanonicalProvisionRegistry,
) -> list[TemporalIndexedChunk]:
    """Project canonical v2 document/provision registries into temporal retrieval chunks."""
    projected: list[TemporalIndexedChunk] = []
    for chunk in prov_registry.list_chunks():
        doc = doc_registry.get_document(chunk.document_id)
        doc_ver = doc_registry.get_version(chunk.document_version_id)
        pv = prov_registry.get_provision_version(chunk.provision_version_id)
        if doc is None or doc_ver is None or pv is None:
            raise ValueError(
                f"Incomplete canonical v2 lineage for chunk {chunk.chunk_id!r} "
                f"(document_version_id={chunk.document_version_id!r})"
            )
        eff_from = pv.valid_from if pv.valid_from is not None else doc_ver.effective_from
        eff_to = pv.valid_to if pv.valid_to is not None else doc_ver.effective_to
        if doc_ver.status is LegalVersionStatus.DRAFT:
            chunk_status: Literal["EFFECTIVE", "SUPERSEDED", "DRAFT", "PARTIALLY_AMENDED"] = "DRAFT"
        elif doc_ver.status is LegalVersionStatus.SUPERSEDED:
            chunk_status = "SUPERSEDED"
        elif doc_ver.status is LegalVersionStatus.PARTIALLY_AMENDED:
            chunk_status = (
                "SUPERSEDED" if (pv.valid_to is not None or pv.amended_by) else "EFFECTIVE"
            )
        else:
            chunk_status = (
                "SUPERSEDED" if (pv.valid_to is not None and pv.amended_by) else "EFFECTIVE"
            )

        projected.append(
            TemporalIndexedChunk(
                chunk_id=chunk.chunk_id,
                legacy_chunk_id=chunk.legacy_chunk_id,
                document_id=doc.document_id,
                document_name=doc.title,
                document_number=doc.document_number,
                document_type=doc.document_type.value,
                jurisdiction=doc.jurisdiction,
                document_version_id=doc_ver.document_version_id,
                provision_id=chunk.provision_id,
                provision_version_id=chunk.provision_version_id,
                effective_from=eff_from,
                effective_to=eff_to,
                effective_from_ts=date_to_utc_ts(eff_from) if eff_from is not None else None,
                effective_to_ts=date_to_utc_ts(eff_to) if eff_to is not None else None,
                is_open_ended=eff_to is None,
                status=chunk_status,
                chapter_number=chunk.chapter_number,
                chapter_title=chunk.chapter_title,
                section_number=chunk.section_number,
                section_title=chunk.section_title,
                article_number=chunk.article_number,
                article_title=chunk.article_title,
                clause_number=chunk.clause_number,
                point_label=chunk.point_label,
                point_labels=tuple(chunk.point_labels),
                segment_index=chunk.segment_index,
                chunk_type=chunk.chunk_type,
                content=chunk.content,
                content_sha256=chunk.content_sha256,
                source_file=chunk.source_file,
                source_url=doc_ver.source_url,
                source_block_start=chunk.source_block_start,
                source_block_end=chunk.source_block_end,
                data_snapshot_date=doc_ver.data_snapshot_date,
            )
        )
    return projected


def matches_temporal_validity(
    record: Mapping[str, Any] | Any,
    *,
    as_of_date: date | None = None,
    document_id: str | None = None,
    document_version_id: str | None = None,
    provision_version_id: str | None = None,
    jurisdiction: str | None = None,
) -> bool:
    """Enforce the unified v2.0 temporal predicate identically across stores and lookup."""
    raw_status = _read_field(record, "status")
    if raw_status is None:
        raw_status = _read_field(record, "version_status")
    if raw_status == "DRAFT":
        return False

    if document_id is not None and _read_field(record, "document_id") != document_id:
        return False
    if (
        document_version_id is not None
        and _read_field(record, "document_version_id") != document_version_id
    ):
        return False
    if (
        provision_version_id is not None
        and _read_field(record, "provision_version_id") != provision_version_id
    ):
        return False
    if jurisdiction is not None and _read_field(record, "jurisdiction") != jurisdiction:
        return False

    if as_of_date is not None:
        eff_from = coerce_date_value(_read_field(record, "effective_from"))
        if eff_from is None or eff_from > as_of_date:
            return False
        eff_to = coerce_date_value(_read_field(record, "effective_to"))
        if eff_to is not None and eff_to <= as_of_date:
            return False
    return True


def detect_stale_version_mixing(
    chunks: Sequence[Mapping[str, Any] | Any],
    *,
    as_of_date: date | None = None,
) -> tuple[str, ...]:
    """Detect DRAFT leakage, out-of-window chunks, or SUPERSEDED+EFFECTIVE version mixing."""
    violations: list[str] = []
    statuses_seen: set[str] = set()
    versions_by_doc: dict[str, set[str]] = {}
    outside_window = False

    for item in chunks:
        raw_status = _read_field(item, "status")
        if raw_status is None:
            raw_status = _read_field(item, "version_status")
        status_str = str(raw_status) if raw_status is not None else None
        if status_str == "DRAFT":
            violations.append("DRAFT_CHUNK_PRESENT")
        if as_of_date is not None and not matches_temporal_validity(item, as_of_date=as_of_date):
            outside_window = True
            violations.append("CHUNK_OUTSIDE_AS_OF_WINDOW")
        if status_str is not None:
            statuses_seen.add(status_str)
        doc_id = _read_field(item, "document_id")
        doc_ver_id = _read_field(item, "document_version_id")
        if isinstance(doc_id, str) and doc_id and isinstance(doc_ver_id, str) and doc_ver_id:
            versions_by_doc.setdefault(doc_id, set()).add(doc_ver_id)

    has_mixed_statuses = "SUPERSEDED" in statuses_seen and bool(
        statuses_seen & {"EFFECTIVE", "PARTIALLY_AMENDED"}
    )
    if has_mixed_statuses and (as_of_date is None or outside_window):
        violations.append("SUPERSEDED_EFFECTIVE_MIXED")
    if any(len(versions) > 1 for versions in versions_by_doc.values()):
        violations.append("MULTIPLE_VERSIONS_SAME_DOCUMENT_MIXED")
    return tuple(dict.fromkeys(violations))
