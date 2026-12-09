"""Online SQLite WAL backup, attachment checksum backup, and fail-closed restore drill (Week 15)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .db_schema import APPEND_ONLY_TRIGGER_NAME, METADATA, current_database_revision

_ALLOWLISTED_TABLES: tuple[str, ...] = tuple(METADATA.tables.keys())


class BackupRestoreError(RuntimeError):
    """Raised when backup creation, integrity validation, or restore fails safely."""


class _StrictBackupModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BackupFileEntry(_StrictBackupModel):
    """Manifest entry for one backed-up attachment file."""

    relative_path: str = Field(min_length=1, max_length=500)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class BackupManifest(_StrictBackupModel):
    """Self-verifying manifest for a SQLite + uploads + optional index backup snapshot."""

    schema_version: str = "1.0"
    created_at: str = Field(min_length=1, max_length=64)
    database_filename: str = "app.sqlite3"
    database_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    alembic_revision: str = Field(min_length=1, max_length=120)
    append_only_trigger_present: bool
    table_row_counts: dict[str, int]
    uploads: tuple[BackupFileEntry, ...] = ()
    bm25_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    qdrant_snapshot_metadata: dict[str, Any] | None = None


class BackupResult(_StrictBackupModel):
    """Result returned after creating and sealing one online backup snapshot."""

    backup_dir: str
    manifest_path: str
    manifest: BackupManifest


class RestoreVerificationResult(_StrictBackupModel):
    """Post-restore verification checks covering integrity, FKs, revision, rows, and attachments."""

    passed: bool
    restored_db_path: str
    alembic_revision: str | None
    integrity_check_ok: bool
    foreign_key_violations: tuple[str, ...] = ()
    append_only_trigger_verified: bool
    row_counts_matched: bool
    attachments_verified: int = Field(ge=0)
    table_row_counts: dict[str, int] = Field(default_factory=dict)
    errors: tuple[str, ...] = ()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative_child(root: Path, relative_path: str) -> Path:
    rel = Path(relative_path)
    if rel.is_absolute() or ".." in rel.parts or not relative_path.strip():
        raise BackupRestoreError(f"Unsafe backup attachment path: {relative_path!r}")
    resolved_root = root.resolve()
    resolved_child = (resolved_root / rel).resolve()
    try:
        resolved_child.relative_to(resolved_root)
    except ValueError as exc:
        raise BackupRestoreError(f"Path traversal in backup attachment: {relative_path!r}") from exc
    return resolved_child


def verify_sqlite_database(db_path: Path) -> tuple[bool, tuple[str, ...], dict[str, int], bool]:
    """Run SQLite PRAGMA integrity/foreign_key checks, trigger check, and 10-table counts."""
    if not db_path.is_file():
        raise BackupRestoreError(f"SQLite database file not found: {db_path}")

    with contextlib.closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        integrity_ok = len(integrity_rows) == 1 and str(integrity_rows[0][0]).lower() == "ok"

        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        fk_violations = tuple(f"table={row[0]} rowid={row[1]} parent={row[2]}" for row in fk_rows)

        trig_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?",
            (APPEND_ONLY_TRIGGER_NAME,),
        ).fetchone()
        trigger_verified = trig_row is not None and "ABORT" in str(trig_row[0]).upper()

        existing_tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        row_counts: dict[str, int] = {}
        for table_name in _ALLOWLISTED_TABLES:
            if table_name not in existing_tables:
                raise BackupRestoreError(f"Missing expected table in database: {table_name}")
            # table_name comes exclusively from static db_schema.METADATA.tables.keys().
            count = int(conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0])
            row_counts[table_name] = count

        if trigger_verified and row_counts.get("case_fact_revisions", 0) > 0:
            try:
                conn.execute(
                    "UPDATE case_fact_revisions SET raw_value = raw_value "
                    "WHERE revision_id = (SELECT revision_id FROM case_fact_revisions LIMIT 1)"
                )
            except sqlite3.DatabaseError:
                conn.rollback()
            else:
                conn.rollback()
                trigger_verified = False

    return integrity_ok, fk_violations, row_counts, trigger_verified


def _remove_wal_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(f"{db_path.name}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def create_runtime_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    uploads_dir: Path | None = None,
    bm25_manifest_path: Path | None = None,
    qdrant_snapshot_metadata: Mapping[str, Any] | None = None,
) -> BackupResult:
    """Create a consistent online WAL SQLite backup + attachment SHA-256 snapshot."""
    if not db_path.is_file():
        raise BackupRestoreError(f"Source database does not exist: {db_path}")

    revision = current_database_revision(db_path)
    if not revision:
        raise BackupRestoreError("Source database has no Alembic revision recorded")

    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_db_path = backup_dir / "app.sqlite3"
    staged_backup_db = backup_dir / ".app.sqlite3.staging"
    if staged_backup_db.exists():
        staged_backup_db.unlink()

    with contextlib.closing(sqlite3.connect(db_path, timeout=10.0)) as src_conn:
        with contextlib.closing(sqlite3.connect(staged_backup_db, timeout=10.0)) as dst_conn:
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst_conn.commit()
    os.replace(staged_backup_db, backup_db_path)
    _remove_wal_sidecars(backup_db_path)

    integrity_ok, fk_violations, row_counts, trigger_ok = verify_sqlite_database(backup_db_path)
    if not integrity_ok or fk_violations or not trigger_ok:
        raise BackupRestoreError(
            "Backed-up database failed pre-seal verification "
            f"(integrity_ok={integrity_ok}, fks={fk_violations}, trigger={trigger_ok})"
        )

    uploads_entries: list[BackupFileEntry] = []
    if uploads_dir is not None and uploads_dir.is_dir():
        resolved_uploads = uploads_dir.resolve()
        backup_uploads_dir = backup_dir / "uploads"
        backup_uploads_dir.mkdir(parents=True, exist_ok=True)
        for item in sorted(resolved_uploads.rglob("*")):
            if item.is_symlink():
                raise BackupRestoreError(f"Refusing symlink inside uploads directory: {item}")
            if not item.is_file():
                continue
            rel = item.relative_to(resolved_uploads).as_posix()
            dst_file = _safe_relative_child(backup_uploads_dir, rel)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst_file)
            uploads_entries.append(
                BackupFileEntry(
                    relative_path=rel,
                    size_bytes=item.stat().st_size,
                    sha256=_sha256_file(dst_file),
                )
            )

    bm25_sha: str | None = None
    if bm25_manifest_path is not None and bm25_manifest_path.is_file():
        bm25_sha = _sha256_file(bm25_manifest_path)
        shutil.copy2(bm25_manifest_path, backup_dir / "bm25_manifest.json")

    manifest = BackupManifest(
        created_at=datetime.now(UTC).isoformat(),
        database_filename=backup_db_path.name,
        database_sha256=_sha256_file(backup_db_path),
        alembic_revision=revision,
        append_only_trigger_present=trigger_ok,
        table_row_counts=row_counts,
        uploads=tuple(uploads_entries),
        bm25_manifest_sha256=bm25_sha,
        qdrant_snapshot_metadata=(
            dict(qdrant_snapshot_metadata) if qdrant_snapshot_metadata is not None else None
        ),
    )
    manifest_path = backup_dir / "backup_manifest.json"
    manifest_path.write_bytes((manifest.model_dump_json(indent=2) + "\n").encode("utf-8"))
    return BackupResult(
        backup_dir=str(backup_dir),
        manifest_path=str(manifest_path),
        manifest=manifest,
    )


def restore_runtime_backup(
    backup_dir: Path,
    target_db_path: Path,
    *,
    target_uploads_dir: Path | None = None,
) -> RestoreVerificationResult:
    """Validate backup checksums, restore SQLite & attachments atomically, and verify parity."""
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.is_file():
        raise BackupRestoreError(f"Missing backup manifest: {manifest_path}")

    try:
        manifest = BackupManifest.model_validate(
            json.loads(manifest_path.read_text(encoding="utf-8"))
        )
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise BackupRestoreError(f"Invalid backup manifest: {exc}") from exc

    backup_db_path = _safe_relative_child(backup_dir, manifest.database_filename)
    if not backup_db_path.is_file():
        raise BackupRestoreError(f"Backed-up database missing: {backup_db_path}")
    actual_db_sha = _sha256_file(backup_db_path)
    if actual_db_sha != manifest.database_sha256:
        raise BackupRestoreError(
            "BACKUP_DB_CHECKSUM_MISMATCH: "
            f"expected={manifest.database_sha256}, actual={actual_db_sha}"
        )

    backup_uploads_dir = backup_dir / "uploads"
    verified_upload_sources: list[tuple[BackupFileEntry, Path]] = []
    for entry in manifest.uploads:
        src_file = _safe_relative_child(backup_uploads_dir, entry.relative_path)
        if not src_file.is_file():
            raise BackupRestoreError(f"Backed-up attachment missing: {entry.relative_path}")
        actual_sha = _sha256_file(src_file)
        if actual_sha != entry.sha256:
            raise BackupRestoreError(
                f"BACKUP_ATTACHMENT_CHECKSUM_MISMATCH for {entry.relative_path}"
            )
        verified_upload_sources.append((entry, src_file))

    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    staged_restore_db = target_db_path.with_name(f".{target_db_path.name}.restore_staging")
    if staged_restore_db.exists():
        staged_restore_db.unlink()

    with contextlib.closing(sqlite3.connect(backup_db_path, timeout=10.0)) as src_conn:
        with contextlib.closing(sqlite3.connect(staged_restore_db, timeout=10.0)) as dst_conn:
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst_conn.commit()
    _remove_wal_sidecars(target_db_path)
    os.replace(staged_restore_db, target_db_path)

    attachments_verified = 0
    if target_uploads_dir is not None:
        if target_uploads_dir.exists():
            shutil.rmtree(target_uploads_dir)
        target_uploads_dir.mkdir(parents=True, exist_ok=True)
        for entry, src_file in verified_upload_sources:
            dst_file = _safe_relative_child(target_uploads_dir, entry.relative_path)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            if _sha256_file(dst_file) != entry.sha256:
                raise BackupRestoreError(
                    f"RESTORED_ATTACHMENT_CHECKSUM_MISMATCH: {entry.relative_path}"
                )
            attachments_verified += 1
    else:
        attachments_verified = len(verified_upload_sources)

    integrity_ok, fk_violations, row_counts, trigger_ok = verify_sqlite_database(target_db_path)
    restored_rev = current_database_revision(target_db_path)
    row_counts_matched = row_counts == manifest.table_row_counts

    errors: list[str] = []
    if not integrity_ok:
        errors.append("PRAGMA integrity_check failed")
    if fk_violations:
        errors.append(f"foreign key violations: {fk_violations}")
    if restored_rev != manifest.alembic_revision:
        errors.append(
            "alembic revision mismatch: "
            f"expected={manifest.alembic_revision}, actual={restored_rev}"
        )
    if not trigger_ok:
        errors.append("append-only trigger missing or bypassed")
    if not row_counts_matched:
        errors.append("table row counts do not match backup manifest")

    passed = not errors
    return RestoreVerificationResult(
        passed=passed,
        restored_db_path=str(target_db_path),
        alembic_revision=restored_rev,
        integrity_check_ok=integrity_ok,
        foreign_key_violations=fk_violations,
        append_only_trigger_verified=trigger_ok,
        row_counts_matched=row_counts_matched,
        attachments_verified=attachments_verified,
        table_row_counts=row_counts,
        errors=tuple(errors),
    )


def run_backup_restore_drill(
    source_db_path: Path,
    work_dir: Path,
    *,
    source_uploads_dir: Path | None = None,
    bm25_manifest_path: Path | None = None,
) -> RestoreVerificationResult:
    """Run one complete backup + checksum verification + isolated restore drill."""
    work_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = work_dir / "snapshot"
    restored_db = work_dir / "restored" / "app.sqlite3"
    restored_uploads = work_dir / "restored" / "uploads" if source_uploads_dir is not None else None

    create_runtime_backup(
        source_db_path,
        backup_dir,
        uploads_dir=source_uploads_dir,
        bm25_manifest_path=bm25_manifest_path,
    )
    return restore_runtime_backup(
        backup_dir,
        restored_db,
        target_uploads_dir=restored_uploads,
    )


def build_seeded_drill_workspace(work_dir: Path) -> tuple[Path, Path, Path]:
    """Build a temporary migrated SQLite DB + attachment file for automated drill verification."""
    from vietnamese_labor_law_assistant.decision_support.case_merge import (
        FactRevisionSourceType,
        IncomingCaseFact,
    )
    from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
    from vietnamese_labor_law_assistant.decision_support.models import SourceSpan

    from .case_models import CaseDocumentRecord
    from .case_repository import CaseRepository
    from .conversation_repository import ConversationRepository

    src_dir = work_dir / "source"
    uploads_dir = src_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    db_path = src_dir / "app.sqlite3"

    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    conv = conv_repo.create_conversation("Backup Drill Case Conversation")
    user_msg = conv_repo.add_message(conv["id"], "user", "Hợp đồng lao động 12 tháng.", {})
    conv_repo.set_feedback(user_msg["id"], "up", "drill check")

    case_repo = CaseRepository(db_path)
    case = case_repo.create_case(
        "Backup Drill Case", conversation_id=conv["id"], owner_id="u-drill"
    )
    case_repo.append_fact_revisions(
        case.id,
        [
            IncomingCaseFact(
                fact_id="CF-DRILL-1",
                fact_key="CONTRACT_TYPE",
                fact_type="ENUM",
                raw_value="12 tháng",
                normalized_value="FIXED_TERM_12_TO_36_MONTHS",
                assertion_mode=AssertionMode.EXPLICIT,
                source_type=FactRevisionSourceType.USER_MESSAGE,
                source_ref="user_message:drill-1",
                source_span=SourceSpan(start_offset=0, end_offset=8, text="12 tháng"),
            )
        ],
        owner_id="u-drill",
    )

    stored_name = f"{uuid.uuid4()}.docx"
    sample_file = uploads_dir / stored_name
    sample_bytes = b"PK\x03\x04drill-attachment-content"
    sample_file.write_bytes(sample_bytes)
    case_repo.register_document(
        case.id,
        CaseDocumentRecord(
            id="doc-drill-1",
            case_id=case.id,
            owner_id="u-drill",
            stored_filename=stored_name,
            display_name_sanitized="hop_dong_mau.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            compressed_size_bytes=len(sample_bytes),
            expanded_size_bytes=len(sample_bytes),
            sha256=_sha256_file(sample_file),
            extraction_quality="OK",
            retention_expires_at="2027-01-01T00:00:00+00:00",
            created_at=datetime.now(UTC).isoformat(),
        ),
        owner_id="u-drill",
    )
    return db_path, uploads_dir, work_dir
