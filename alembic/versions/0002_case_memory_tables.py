"""Create Week-9 v1.3 Case Memory tables and append-only revision trigger.

Revision ID: 0002_case_memory_tables
Revises: 0001_baseline_v1_0_conversations
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from vietnamese_labor_law_assistant.api.db_schema import (
    APPEND_ONLY_TRIGGER_NAME,
    APPEND_ONLY_TRIGGER_SQL,
)

revision: str = "0002_case_memory_tables"
down_revision: str | Sequence[str] | None = "0001_baseline_v1_0_conversations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "cases" not in existing:
        op.create_table(
            "cases",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("owner_id", sa.String(), nullable=True),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("updated_at", sa.String(), nullable=False),
            sa.CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_cases_title_len"),
            sa.CheckConstraint(
                "status IN ('OPEN', 'CLARIFYING', 'ANALYZED', 'ARCHIVED')",
                name="ck_cases_status",
            ),
        )
        op.create_index("idx_cases_updated", "cases", ["updated_at"])
        op.create_index("idx_cases_owner_updated", "cases", ["owner_id", "updated_at"])

    if "case_conversations" not in existing:
        op.create_table(
            "case_conversations",
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "conversation_id",
                sa.String(),
                sa.ForeignKey("conversations.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("linked_at", sa.String(), nullable=False),
        )
        op.create_index(
            "idx_case_conversations_conversation",
            "case_conversations",
            ["conversation_id"],
        )

    if "case_fact_revisions" not in existing:
        op.create_table(
            "case_fact_revisions",
            sa.Column("revision_id", sa.String(), primary_key=True),
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("fact_id", sa.String(), nullable=False),
            sa.Column("revision_number", sa.Integer(), nullable=False),
            sa.Column("fact_key", sa.String(), nullable=False),
            sa.Column("fact_type", sa.String(), nullable=False),
            sa.Column("raw_value", sa.Text(), nullable=False),
            sa.Column("normalized_value_json", sa.Text(), nullable=False),
            sa.Column("assertion_mode", sa.String(), nullable=False),
            sa.Column("verification_status", sa.String(), nullable=False),
            sa.Column("source_type", sa.String(), nullable=False),
            sa.Column("source_ref", sa.String(), nullable=False),
            sa.Column("source_span_json", sa.Text(), nullable=False),
            sa.Column(
                "supersedes_revision_id",
                sa.String(),
                sa.ForeignKey("case_fact_revisions.revision_id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("conflict_group_id", sa.String(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.CheckConstraint("revision_number >= 1", name="ck_cfr_rev_num"),
            sa.CheckConstraint(
                "assertion_mode IN ('EXPLICIT', 'INFERRED')",
                name="ck_cfr_assertion_mode",
            ),
            sa.CheckConstraint(
                "verification_status IN ('UNVERIFIED', 'CORROBORATED', 'DISPUTED')",
                name="ck_cfr_verification_status",
            ),
            sa.CheckConstraint(
                "source_type IN ('USER_MESSAGE', 'USER_DOCUMENT')",
                name="ck_cfr_source_type",
            ),
            sa.UniqueConstraint(
                "case_id", "fact_id", "revision_number", name="uq_cfr_case_fact_rev"
            ),
        )
        op.create_index(
            "idx_cfr_case_fact_key",
            "case_fact_revisions",
            ["case_id", "fact_key"],
        )
        op.create_index(
            "idx_cfr_case_created",
            "case_fact_revisions",
            ["case_id", "created_at"],
        )

    op.execute(sa.text(APPEND_ONLY_TRIGGER_SQL))

    if "case_analysis_runs" not in existing:
        op.create_table(
            "case_analysis_runs",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("request_id", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column(
                "asked_fact_keys_json",
                sa.Text(),
                nullable=False,
                server_default=sa.text("'[]'"),
            ),
            sa.Column(
                "summary_json",
                sa.Text(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
            sa.Column("created_at", sa.String(), nullable=False),
        )
        op.create_index("idx_car_case_created", "case_analysis_runs", ["case_id", "created_at"])

    if "case_issue_snapshots" not in existing:
        op.create_table(
            "case_issue_snapshots",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "run_id",
                sa.String(),
                sa.ForeignKey("case_analysis_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("issue_code", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column(
                "payload_json",
                sa.Text(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.CheckConstraint(
                "status IN ("
                "'CANDIDATE', 'ACTIVE', 'POSSIBLE', 'RESOLVED_OUT', 'UNSUPPORTED_SCOPE'"
                ")",
                name="ck_cis_status",
            ),
        )
        op.create_index("idx_cis_case_run", "case_issue_snapshots", ["case_id", "run_id"])

    if "case_events" not in existing:
        op.create_table(
            "case_events",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_type", sa.String(), nullable=False),
            sa.Column("date_value", sa.String(), nullable=False),
            sa.Column("date_precision", sa.String(), nullable=False),
            sa.Column("source_ref", sa.String(), nullable=False),
            sa.Column("assertion_mode", sa.String(), nullable=False),
            sa.Column("verification_status", sa.String(), nullable=False),
            sa.Column("conflict_group_id", sa.String(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.CheckConstraint(
                "date_precision IN ('EXACT', 'MONTH', 'YEAR', 'RELATIVE', 'UNKNOWN')",
                name="ck_ce_date_precision",
            ),
            sa.CheckConstraint(
                "assertion_mode IN ('EXPLICIT', 'INFERRED')",
                name="ck_ce_assertion_mode",
            ),
            sa.CheckConstraint(
                "verification_status IN ('UNVERIFIED', 'CORROBORATED', 'DISPUTED')",
                name="ck_ce_verification_status",
            ),
        )
        op.create_index("idx_ce_case_created", "case_events", ["case_id", "created_at"])

    if "case_documents" not in existing:
        op.create_table(
            "case_documents",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column(
                "case_id",
                sa.String(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("owner_id", sa.String(), nullable=True),
            sa.Column("stored_filename", sa.String(), nullable=False),
            sa.Column("display_name_sanitized", sa.String(), nullable=False),
            sa.Column("media_type", sa.String(), nullable=False),
            sa.Column("compressed_size_bytes", sa.Integer(), nullable=False),
            sa.Column("expanded_size_bytes", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.String(), nullable=False),
            sa.Column("extraction_quality", sa.String(), nullable=False),
            sa.Column("retention_expires_at", sa.String(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.CheckConstraint("compressed_size_bytes >= 0", name="ck_cd_comp_size"),
            sa.CheckConstraint("expanded_size_bytes >= 0", name="ck_cd_exp_size"),
            sa.CheckConstraint("length(sha256) = 64", name="ck_cd_sha256_len"),
        )
        op.create_index("idx_cd_case_created", "case_documents", ["case_id", "created_at"])


def downgrade() -> None:
    op.execute(sa.text(f"DROP TRIGGER IF EXISTS {APPEND_ONLY_TRIGGER_NAME}"))
    op.drop_index("idx_cd_case_created", table_name="case_documents")
    op.drop_table("case_documents")
    op.drop_index("idx_ce_case_created", table_name="case_events")
    op.drop_table("case_events")
    op.drop_index("idx_cis_case_run", table_name="case_issue_snapshots")
    op.drop_table("case_issue_snapshots")
    op.drop_index("idx_car_case_created", table_name="case_analysis_runs")
    op.drop_table("case_analysis_runs")
    op.drop_index("idx_cfr_case_created", table_name="case_fact_revisions")
    op.drop_index("idx_cfr_case_fact_key", table_name="case_fact_revisions")
    op.drop_table("case_fact_revisions")
    op.drop_index("idx_case_conversations_conversation", table_name="case_conversations")
    op.drop_table("case_conversations")
    op.drop_index("idx_cases_owner_updated", table_name="cases")
    op.drop_index("idx_cases_updated", table_name="cases")
    op.drop_table("cases")
