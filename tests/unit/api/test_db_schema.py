"""Offline unit tests for SQLAlchemy 2.0 Core schema and programmatic Alembic helpers."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from vietnamese_labor_law_assistant.api.db_schema import (
    HEAD_DATABASE_REVISION,
    METADATA,
    DatabaseMigrationError,
    build_sqlite_url,
    create_sqlite_engine,
    current_database_revision,
    downgrade_database,
    resolve_alembic_directory,
    upgrade_database,
)


def test_metadata_defines_all_ten_v1_3_tables() -> None:
    assert set(METADATA.tables) == {
        "conversations",
        "messages",
        "feedback",
        "cases",
        "case_conversations",
        "case_fact_revisions",
        "case_analysis_runs",
        "case_issue_snapshots",
        "case_events",
        "case_documents",
    }


def test_sqlite_url_handles_percent_and_spaces_and_foreign_keys(tmp_path: Path) -> None:
    db_path = tmp_path / "100% dir name" / "runtime.sqlite3"
    assert str(build_sqlite_url(db_path)).startswith("sqlite:///")
    assert current_database_revision(db_path) is None

    rev = upgrade_database(db_path)
    assert rev == HEAD_DATABASE_REVISION
    assert current_database_revision(db_path) == HEAD_DATABASE_REVISION

    engine = create_sqlite_engine(db_path)
    try:
        with engine.connect() as conn:
            pragma = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            journal_mode = str(conn.execute(text("PRAGMA journal_mode")).scalar_one()).lower()
            assert pragma == 1
            assert journal_mode == "wal"
    finally:
        engine.dispose()

    mid = downgrade_database(db_path, revision="0001_baseline_v1_0_conversations")
    assert mid == "0001_baseline_v1_0_conversations"
    assert upgrade_database(db_path) == HEAD_DATABASE_REVISION


def test_alembic_resolution_and_failure_paths_are_fail_closed(tmp_path: Path) -> None:
    alembic_dir = resolve_alembic_directory()
    assert (alembic_dir / "env.py").is_file()

    with pytest.raises(DatabaseMigrationError):
        resolve_alembic_directory(tmp_path / "missing-alembic")

    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    with pytest.raises(DatabaseMigrationError):
        upgrade_database(blocker / "db.sqlite3")
    with pytest.raises(DatabaseMigrationError):
        downgrade_database(tmp_path / "missing.sqlite3", revision="nonexistent_rev")
