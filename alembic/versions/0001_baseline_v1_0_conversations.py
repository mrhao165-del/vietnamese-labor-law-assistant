"""Baseline v1.0 conversations, messages, and feedback tables.

Revision ID: 0001_baseline_v1_0_conversations
Revises: None
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001_baseline_v1_0_conversations"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REQUIRED_V1_0_COLUMNS: dict[str, set[str]] = {
    "conversations": {"id", "title", "created_at", "updated_at"},
    "messages": {"id", "conversation_id", "role", "content", "metadata_json", "created_at"},
    "feedback": {"message_id", "value", "note", "created_at", "updated_at"},
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    baseline_tables = set(_REQUIRED_V1_0_COLUMNS)
    present = existing_tables & baseline_tables

    if present:
        if present != baseline_tables:
            missing_tables = sorted(baseline_tables - present)
            raise RuntimeError(
                f"corrupted partial baseline v1.0 schema; missing tables: {missing_tables}"
            )
        for table_name, required_cols in _REQUIRED_V1_0_COLUMNS.items():
            actual_cols = {str(col["name"]) for col in inspector.get_columns(table_name)}
            missing_cols = sorted(required_cols - actual_cols)
            if missing_cols:
                raise RuntimeError(
                    f"existing table {table_name} missing required columns: {missing_cols}"
                )
        msg_indexes = {str(idx.get("name")) for idx in inspector.get_indexes("messages")}
        if "idx_messages_conversation_created" not in msg_indexes:
            op.create_index(
                "idx_messages_conversation_created",
                "messages",
                ["conversation_id", "created_at"],
            )
        return

    op.create_table(
        "conversations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_conversations_title_len"),
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
    )
    op.create_index(
        "idx_messages_conversation_created",
        "messages",
        ["conversation_id", "created_at"],
    )
    op.create_table(
        "feedback",
        sa.Column(
            "message_id",
            sa.String(),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("value IN ('up', 'down')", name="ck_feedback_value"),
    )


def downgrade() -> None:
    op.drop_table("feedback")
    op.drop_index("idx_messages_conversation_created", table_name="messages")
    op.drop_table("messages")
    op.drop_table("conversations")
