"""Add nullable owner_id and owner index to conversations table for Week 15 isolation.

Revision ID: 0003_conversation_owner_id
Revises: 0002_case_memory_tables
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_conversation_owner_id"
down_revision: str | Sequence[str] | None = "0002_case_memory_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {str(col["name"]) for col in inspector.get_columns("conversations")}
    indexes = {str(idx.get("name")) for idx in inspector.get_indexes("conversations")}

    # Native ALTER TABLE ADD COLUMN avoids recreating conversations and cascading FKs.
    if "owner_id" not in columns:
        op.add_column("conversations", sa.Column("owner_id", sa.String(), nullable=True))
    if "idx_conversations_owner_updated" not in indexes:
        op.create_index(
            "idx_conversations_owner_updated",
            "conversations",
            ["owner_id", "updated_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {str(col["name"]) for col in inspector.get_columns("conversations")}
    indexes = {str(idx.get("name")) for idx in inspector.get_indexes("conversations")}

    if "idx_conversations_owner_updated" in indexes:
        op.drop_index("idx_conversations_owner_updated", table_name="conversations")
    if "owner_id" in columns:
        op.drop_column("conversations", "owner_id")
