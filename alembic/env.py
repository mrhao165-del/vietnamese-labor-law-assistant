"""Alembic migration environment configured for SQLAlchemy 2.0 Core and SQLite batch mode."""

from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from vietnamese_labor_law_assistant.api.db_schema import (
    METADATA,
    build_sqlite_url,
    create_sqlite_engine,
)

config = context.config
target_metadata = METADATA


def _resolve_db_path() -> Path:
    x_args = context.get_x_argument(as_dictionary=True)
    raw_path = x_args.get("db_path") or os.environ.get("APP_DB_PATH") or "data/runtime/app.sqlite3"
    return Path(raw_path)


def run_migrations_offline() -> None:
    """Emit DDL SQL statements without opening a live database connection."""
    url = str(build_sqlite_url(_resolve_db_path()))
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Execute migrations synchronously against a live SQLite connection."""
    provided_connection = config.attributes.get("connection")
    if provided_connection is not None:
        context.configure(
            connection=provided_connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    if config.config_file_name is not None:
        fileConfig(config.config_file_name, disable_existing_loggers=False)

    db_path = _resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_sqlite_engine(db_path)
    try:
        with engine.begin() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
