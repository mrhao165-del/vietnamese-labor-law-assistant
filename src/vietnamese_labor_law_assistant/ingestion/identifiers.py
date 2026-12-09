"""Stable hashing and deterministic identifiers for ingestion records."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .normalize import normalize_legal_text


def calculate_file_sha256(path: Path) -> str:
    """Calculate a SHA-256 digest without loading an entire source file into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def calculate_content_sha256(content: str) -> str:
    """Hash normalized legal text for stable content provenance."""
    return hashlib.sha256(normalize_legal_text(content).encode("utf-8")).hexdigest()


def build_chunk_id(
    document_id: str,
    article_number: int,
    clause_number: int | None,
    point_label: str | None,
    segment_index: int,
    chunk_type: str,
) -> str:
    """Build a deterministic, human-prefixable identifier from structural coordinates."""
    key = "|".join(
        [
            document_id,
            str(article_number),
            "" if clause_number is None else str(clause_number),
            "" if point_label is None else point_label.lower(),
            str(segment_index),
            chunk_type,
        ]
    )
    return f"ll_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}"


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


def build_provision_id(
    document_id: str,
    article_number: int,
    clause_number: int | None = None,
    point_label: str | None = None,
) -> str:
    """Build a version-independent legal provision ID across document revisions."""
    clean_doc = _require_non_empty(document_id, "document_id")
    if article_number <= 0:
        raise ValueError("article_number must be positive")
    if clause_number is not None and clause_number <= 0:
        raise ValueError("clause_number must be positive")
    clean_point = "" if point_label is None else point_label.strip().lower()
    key = "|".join(
        [
            clean_doc,
            str(article_number),
            "" if clause_number is None else str(clause_number),
            clean_point,
        ]
    )
    return f"llp_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}"


def build_provision_version_id(document_version_id: str, provision_id: str) -> str:
    """Build an immutable provision-version ID bound to one document version."""
    clean_version = _require_non_empty(document_version_id, "document_version_id")
    clean_prov = _require_non_empty(provision_id, "provision_id")
    key = f"{clean_version}|{clean_prov}"
    return f"llpv_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}"


def build_versioned_chunk_id(
    document_version_id: str,
    provision_version_id: str,
    segment_index: int,
    chunk_type: str,
) -> str:
    """Build a collision-free v2 chunk ID scoped to document and provision version."""
    clean_doc_ver = _require_non_empty(document_version_id, "document_version_id")
    clean_prov_ver = _require_non_empty(provision_version_id, "provision_version_id")
    clean_type = _require_non_empty(chunk_type, "chunk_type")
    if segment_index < 0:
        raise ValueError("segment_index must be >= 0")
    key = "|".join([clean_doc_ver, clean_prov_ver, str(segment_index), clean_type])
    return f"llv2_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}"
