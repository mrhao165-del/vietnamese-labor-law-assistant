"""SQLAlchemy 2.0 Core schema metadata and programmatic Alembic migration helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, cast

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.util.exc import CommandError
from sqlalchemy import (
    CheckConstraint,
    Column,
    Engine,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    text,
)
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from alembic import command

CASE_MEMORY_REVISION = "0002_case_memory_tables"
HEAD_DATABASE_REVISION = "0003_conversation_owner_id"
APPEND_ONLY_TRIGGER_NAME = "trg_case_fact_revisions_append_only"
APPEND_ONLY_TRIGGER_SQL = (
    f"CREATE TRIGGER IF NOT EXISTS {APPEND_ONLY_TRIGGER_NAME} "
    "BEFORE UPDATE ON case_fact_revisions "
    "BEGIN "
    "SELECT RAISE(ABORT, 'case_fact_revisions is append-only'); "
    "END;"
)


class DatabaseMigrationError(RuntimeError):
    """Raised when the configured runtime database cannot be migrated or inspected safely."""


METADATA = MetaData()

conversations_table = Table(
    "conversations",
    METADATA,
    Column("id", String, primary_key=True),
    Column("owner_id", String, nullable=True),
    Column("title", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_conversations_title_len"),
    Index("idx_conversations_owner_updated", "owner_id", "updated_at"),
)

messages_table = Table(
    "messages",
    METADATA,
    Column("id", String, primary_key=True),
    Column(
        "conversation_id",
        String,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("role", String, nullable=False),
    Column("content", Text, nullable=False),
    Column("metadata_json", Text, nullable=False, server_default=text("'{}'")),
    Column("created_at", String, nullable=False),
    CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
    Index("idx_messages_conversation_created", "conversation_id", "created_at"),
)

feedback_table = Table(
    "feedback",
    METADATA,
    Column(
        "message_id",
        String,
        ForeignKey("messages.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("value", String, nullable=False),
    Column("note", Text, nullable=True),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    CheckConstraint("value IN ('up', 'down')", name="ck_feedback_value"),
)

cases_table = Table(
    "cases",
    METADATA,
    Column("id", String, primary_key=True),
    Column("owner_id", String, nullable=True),
    Column("title", String, nullable=False),
    Column("status", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_cases_title_len"),
    CheckConstraint(
        "status IN ('OPEN', 'CLARIFYING', 'ANALYZED', 'ARCHIVED')",
        name="ck_cases_status",
    ),
    Index("idx_cases_updated", "updated_at"),
    Index("idx_cases_owner_updated", "owner_id", "updated_at"),
)

case_conversations_table = Table(
    "case_conversations",
    METADATA,
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "conversation_id",
        String,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("linked_at", String, nullable=False),
    Index("idx_case_conversations_conversation", "conversation_id"),
)

case_fact_revisions_table = Table(
    "case_fact_revisions",
    METADATA,
    Column("revision_id", String, primary_key=True),
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("fact_id", String, nullable=False),
    Column("revision_number", Integer, nullable=False),
    Column("fact_key", String, nullable=False),
    Column("fact_type", String, nullable=False),
    Column("raw_value", Text, nullable=False),
    Column("normalized_value_json", Text, nullable=False),
    Column("assertion_mode", String, nullable=False),
    Column("verification_status", String, nullable=False),
    Column("source_type", String, nullable=False),
    Column("source_ref", String, nullable=False),
    Column("source_span_json", Text, nullable=False),
    Column(
        "supersedes_revision_id",
        String,
        ForeignKey("case_fact_revisions.revision_id", ondelete="CASCADE"),
        nullable=True,
    ),
    Column("conflict_group_id", String, nullable=True),
    Column("created_at", String, nullable=False),
    CheckConstraint("revision_number >= 1", name="ck_cfr_rev_num"),
    CheckConstraint("assertion_mode IN ('EXPLICIT', 'INFERRED')", name="ck_cfr_assertion_mode"),
    CheckConstraint(
        "verification_status IN ('UNVERIFIED', 'CORROBORATED', 'DISPUTED')",
        name="ck_cfr_verification_status",
    ),
    CheckConstraint(
        "source_type IN ('USER_MESSAGE', 'USER_DOCUMENT')",
        name="ck_cfr_source_type",
    ),
    UniqueConstraint("case_id", "fact_id", "revision_number", name="uq_cfr_case_fact_rev"),
    Index("idx_cfr_case_fact_key", "case_id", "fact_key"),
    Index("idx_cfr_case_created", "case_id", "created_at"),
)

case_analysis_runs_table = Table(
    "case_analysis_runs",
    METADATA,
    Column("id", String, primary_key=True),
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("request_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("asked_fact_keys_json", Text, nullable=False, server_default=text("'[]'")),
    Column("summary_json", Text, nullable=False, server_default=text("'{}'")),
    Column("created_at", String, nullable=False),
    Index("idx_car_case_created", "case_id", "created_at"),
)

case_issue_snapshots_table = Table(
    "case_issue_snapshots",
    METADATA,
    Column("id", String, primary_key=True),
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "run_id",
        String,
        ForeignKey("case_analysis_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("issue_code", String, nullable=False),
    Column("status", String, nullable=False),
    Column("payload_json", Text, nullable=False, server_default=text("'{}'")),
    Column("created_at", String, nullable=False),
    CheckConstraint(
        "status IN ('CANDIDATE', 'ACTIVE', 'POSSIBLE', 'RESOLVED_OUT', 'UNSUPPORTED_SCOPE')",
        name="ck_cis_status",
    ),
    Index("idx_cis_case_run", "case_id", "run_id"),
)

case_events_table = Table(
    "case_events",
    METADATA,
    Column("id", String, primary_key=True),
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("event_type", String, nullable=False),
    Column("date_value", String, nullable=False),
    Column("date_precision", String, nullable=False),
    Column("source_ref", String, nullable=False),
    Column("assertion_mode", String, nullable=False),
    Column("verification_status", String, nullable=False),
    Column("conflict_group_id", String, nullable=True),
    Column("created_at", String, nullable=False),
    CheckConstraint(
        "date_precision IN ('EXACT', 'MONTH', 'YEAR', 'RELATIVE', 'UNKNOWN')",
        name="ck_ce_date_precision",
    ),
    CheckConstraint("assertion_mode IN ('EXPLICIT', 'INFERRED')", name="ck_ce_assertion_mode"),
    CheckConstraint(
        "verification_status IN ('UNVERIFIED', 'CORROBORATED', 'DISPUTED')",
        name="ck_ce_verification_status",
    ),
    Index("idx_ce_case_created", "case_id", "created_at"),
)

case_documents_table = Table(
    "case_documents",
    METADATA,
    Column("id", String, primary_key=True),
    Column(
        "case_id",
        String,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("owner_id", String, nullable=True),
    Column("stored_filename", String, nullable=False),
    Column("display_name_sanitized", String, nullable=False),
    Column("media_type", String, nullable=False),
    Column("compressed_size_bytes", Integer, nullable=False),
    Column("expanded_size_bytes", Integer, nullable=False),
    Column("sha256", String, nullable=False),
    Column("extraction_quality", String, nullable=False),
    Column("retention_expires_at", String, nullable=True),
    Column("created_at", String, nullable=False),
    CheckConstraint("compressed_size_bytes >= 0", name="ck_cd_comp_size"),
    CheckConstraint("expanded_size_bytes >= 0", name="ck_cd_exp_size"),
    CheckConstraint("length(sha256) = 64", name="ck_cd_sha256_len"),
    Index("idx_cd_case_created", "case_id", "created_at"),
)


def build_sqlite_url(database_path: Path) -> URL:
    """Build a safe SQLAlchemy SQLite URL without ConfigParser interpolation hazards."""
    return URL.create("sqlite", database=str(database_path.resolve()))


class _SqliteCursor(Protocol):
    def execute(self, statement: str, /) -> object: ...
    def close(self) -> None: ...


def _configure_sqlite_pragma(dbapi_connection: object, _connection_record: object) -> None:
    cursor = getattr(dbapi_connection, "cursor", None)
    if callable(cursor):
        cur = cast(Callable[[], _SqliteCursor], cursor)()
        try:
            cur.execute("PRAGMA foreign_keys = ON")
            cur.execute("PRAGMA busy_timeout = 5000")
            cur.execute("PRAGMA journal_mode = WAL")
            cur.execute("PRAGMA synchronous = NORMAL")
        finally:
            cur.close()


def create_sqlite_engine(database_path: Path) -> Engine:
    """Create a NullPool SQLAlchemy 2.0 Engine with SQLite foreign keys enabled."""
    engine = create_engine(build_sqlite_url(database_path), poolclass=NullPool)
    event.listen(engine, "connect", _configure_sqlite_pragma)
    return engine


def resolve_alembic_directory(explicit_dir: Path | None = None) -> Path:
    """Locate the repository ``alembic`` directory for editable and packaged installs."""
    if explicit_dir is not None:
        resolved = explicit_dir.resolve()
        if (resolved / "env.py").is_file():
            return resolved
        raise DatabaseMigrationError("alembic directory is unavailable")

    candidates: list[Path] = []
    for ancestor in Path(__file__).resolve().parents:
        candidates.append(ancestor / "alembic")
    candidates.extend([Path.cwd() / "alembic", Path("/app/alembic")])
    for candidate in candidates:
        if (candidate / "env.py").is_file():
            return candidate.resolve()
    raise DatabaseMigrationError("alembic directory is unavailable")


def _build_alembic_config(alembic_dir: Path, connection: object) -> Config:
    ini_path = alembic_dir.parent / "alembic.ini"
    config = Config(str(ini_path)) if ini_path.is_file() else Config()
    config.set_main_option("script_location", str(alembic_dir).replace("%", "%%"))
    config.attributes["connection"] = connection
    return config


def upgrade_database(
    database_path: Path,
    *,
    revision: str = "head",
    alembic_dir: Path | None = None,
) -> str:
    """Ensure SQLite parent directory exists and upgrade schema cleanly via Alembic."""
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
        resolved_dir = resolve_alembic_directory(alembic_dir)
        engine = create_sqlite_engine(database_path)
        try:
            with engine.begin() as connection:
                cfg = _build_alembic_config(resolved_dir, connection)
                command.upgrade(cfg, revision)
                current = MigrationContext.configure(connection).get_current_revision()
                return current or ""
        finally:
            engine.dispose()
    except DatabaseMigrationError:
        raise
    except (OSError, sqlite3.Error, SQLAlchemyError, CommandError, RuntimeError, ValueError) as exc:
        raise DatabaseMigrationError("runtime database migration failed") from exc


def downgrade_database(
    database_path: Path,
    *,
    revision: str,
    alembic_dir: Path | None = None,
) -> str | None:
    """Downgrade SQLite schema to a prior Alembic revision cleanly."""
    try:
        resolved_dir = resolve_alembic_directory(alembic_dir)
        engine = create_sqlite_engine(database_path)
        try:
            with engine.begin() as connection:
                cfg = _build_alembic_config(resolved_dir, connection)
                command.downgrade(cfg, revision)
                return MigrationContext.configure(connection).get_current_revision()
        finally:
            engine.dispose()
    except DatabaseMigrationError:
        raise
    except (OSError, sqlite3.Error, SQLAlchemyError, CommandError, RuntimeError, ValueError) as exc:
        raise DatabaseMigrationError("runtime database downgrade failed") from exc


def current_database_revision(database_path: Path) -> str | None:
    """Inspect the active Alembic revision of an existing SQLite database."""
    if not database_path.is_file():
        return None
    try:
        engine = create_sqlite_engine(database_path)
        try:
            with engine.connect() as connection:
                return MigrationContext.configure(connection).get_current_revision()
        finally:
            engine.dispose()
    except (OSError, sqlite3.Error, SQLAlchemyError, RuntimeError) as exc:
        raise DatabaseMigrationError("runtime database revision lookup failed") from exc
