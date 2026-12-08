"""Offline unit tests for online SQLite WAL backup, attachment checksums, and restore drill."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.api.backup_restore import (
    BackupRestoreError,
    build_seeded_drill_workspace,
    create_runtime_backup,
    restore_runtime_backup,
    run_backup_restore_drill,
)
from vietnamese_labor_law_assistant.api.db_schema import HEAD_DATABASE_REVISION


def test_backup_restore_drill_preserves_wal_rows_trigger_and_attachments(tmp_path: Path) -> None:
    source_db, uploads_dir, _ = build_seeded_drill_workspace(tmp_path / "seed")
    bm25_manifest = tmp_path / "bm25_manifest.json"
    bm25_manifest.write_text('{"chunk_count": 682}\n', encoding="utf-8")

    result = run_backup_restore_drill(
        source_db,
        tmp_path / "drill",
        source_uploads_dir=uploads_dir,
        bm25_manifest_path=bm25_manifest,
    )
    assert result.passed is True
    assert result.alembic_revision == HEAD_DATABASE_REVISION
    assert result.integrity_check_ok is True
    assert result.foreign_key_violations == ()
    assert result.append_only_trigger_verified is True
    assert result.row_counts_matched is True
    assert result.attachments_verified == 1
    assert result.table_row_counts["conversations"] == 1
    assert result.table_row_counts["cases"] == 1
    assert result.table_row_counts["case_fact_revisions"] == 1
    assert result.table_row_counts["case_documents"] == 1

    # Confirm append-only trigger actively aborts UPDATE on the restored DB
    restored_db = Path(result.restored_db_path)
    with contextlib.closing(sqlite3.connect(restored_db)) as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("UPDATE case_fact_revisions SET raw_value = 'mutated'")


def test_restore_rejects_tampered_checksums_and_missing_manifest(tmp_path: Path) -> None:
    source_db, uploads_dir, _ = build_seeded_drill_workspace(tmp_path / "seed")
    backup_dir = tmp_path / "backup"
    create_runtime_backup(source_db, backup_dir, uploads_dir=uploads_dir)

    # Tampered attachment bytes must fail BEFORE overwriting target DB
    target_db = tmp_path / "target" / "app.sqlite3"
    att = next((backup_dir / "uploads").rglob("*.docx"))
    att.write_bytes(b"tampered")
    with pytest.raises(BackupRestoreError, match="BACKUP_ATTACHMENT_CHECKSUM_MISMATCH"):
        restore_runtime_backup(backup_dir, target_db, target_uploads_dir=tmp_path / "target_up")
    assert not target_db.exists()

    # Fresh backup with tampered manifest DB sha fails closed
    backup2 = tmp_path / "backup2"
    create_runtime_backup(source_db, backup2, uploads_dir=uploads_dir)
    manifest_file = backup2 / "backup_manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest["database_sha256"] = "0" * 64
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BackupRestoreError, match="BACKUP_DB_CHECKSUM_MISMATCH"):
        restore_runtime_backup(backup2, target_db)

    with pytest.raises(BackupRestoreError, match="Missing backup manifest"):
        restore_runtime_backup(tmp_path / "no_backup", target_db)
