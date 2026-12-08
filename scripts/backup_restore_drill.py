"""CLI for online SQLite WAL + attachment backup, restore, and automated drill verification."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from vietnamese_labor_law_assistant.api.backup_restore import (
    BackupRestoreError,
    build_seeded_drill_workspace,
    create_runtime_backup,
    restore_runtime_backup,
    run_backup_restore_drill,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    backup_cmd = subparsers.add_parser("backup", help="Create an online SQLite + uploads backup.")
    backup_cmd.add_argument("--db-path", type=Path, required=True)
    backup_cmd.add_argument("--backup-dir", type=Path, required=True)
    backup_cmd.add_argument("--uploads-dir", type=Path)
    backup_cmd.add_argument("--bm25-manifest", type=Path)

    restore_cmd = subparsers.add_parser("restore", help="Restore and verify a backup snapshot.")
    restore_cmd.add_argument("--backup-dir", type=Path, required=True)
    restore_cmd.add_argument("--target-db", type=Path, required=True)
    restore_cmd.add_argument("--target-uploads", type=Path)

    drill_cmd = subparsers.add_parser(
        "drill", help="Run full backup + restore verification drill into a temporary workspace."
    )
    drill_cmd.add_argument("--source-db", type=Path)
    drill_cmd.add_argument("--source-uploads", type=Path)
    drill_cmd.add_argument("--bm25-manifest", type=Path)

    args = parser.parse_args()
    try:
        if args.command == "backup":
            result = create_runtime_backup(
                args.db_path,
                args.backup_dir,
                uploads_dir=args.uploads_dir,
                bm25_manifest_path=args.bm25_manifest,
            )
            print(result.model_dump_json(indent=2))
            return 0
        if args.command == "restore":
            result = restore_runtime_backup(
                args.backup_dir,
                args.target_db,
                target_uploads_dir=args.target_uploads,
            )
            print(result.model_dump_json(indent=2))
            return 0 if result.passed else 1

        with tempfile.TemporaryDirectory(prefix="vlla_drill_") as tmp_dir_str:
            work_dir = Path(tmp_dir_str)
            if args.source_db is not None:
                source_db = args.source_db
                source_uploads = args.source_uploads
            else:
                source_db, source_uploads, _ = build_seeded_drill_workspace(work_dir)
            result = run_backup_restore_drill(
                source_db,
                work_dir / "drill_out",
                source_uploads_dir=source_uploads,
                bm25_manifest_path=args.bm25_manifest,
            )
            print(result.model_dump_json(indent=2))
            return 0 if result.passed else 1
    except BackupRestoreError as exc:
        print(f"Backup/restore failed safely: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
