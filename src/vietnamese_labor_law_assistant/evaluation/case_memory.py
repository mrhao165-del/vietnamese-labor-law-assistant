"""Offline deterministic Week-9 evaluator for SQLAlchemy migrations and Case Memory."""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import inspect, text

from vietnamese_labor_law_assistant.api.case_models import (
    CaseDocumentRecord,
    CaseEventRecord,
)
from vietnamese_labor_law_assistant.api.case_repository import (
    CaseOwnershipError,
    CaseRepository,
)
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.db_schema import (
    APPEND_ONLY_TRIGGER_NAME,
    HEAD_DATABASE_REVISION,
    DatabaseMigrationError,
    create_sqlite_engine,
    downgrade_database,
    upgrade_database,
)
from vietnamese_labor_law_assistant.api.dependencies import LocalAttachmentCleanupHook
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseMergeAction,
    CaseStatus,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
    IncomingCaseFact,
    project_active_intake_result,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.document_analysis.models import ExtractionQuality


class Week9CaseMemoryCategory(StrEnum):
    """Benchmark categories aligned to the five LOCKED Week-9 thresholds."""

    EXISTING_V1_UPGRADE = "EXISTING_V1_UPGRADE"
    FRESH_DB_MIGRATION = "FRESH_DB_MIGRATION"
    RESTART_RESUME = "RESTART_RESUME"
    APPEND_ONLY_REVISION = "APPEND_ONLY_REVISION"
    CONFLICT_PRESERVATION = "CONFLICT_PRESERVATION"
    DELETE_CASCADE = "DELETE_CASCADE"


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Week9CaseMemoryEvalCase(_StrictEvalModel):
    """Single deterministic offline evaluation case for Week-9 Case Memory."""

    case_id: str = Field(min_length=1, max_length=64)
    category: Week9CaseMemoryCategory
    scenario_id: str = Field(min_length=1, max_length=80)
    description_vi: str = Field(min_length=1, max_length=500)
    frozen_final: bool = False


class Week9CaseMemoryCaseOutcome(_StrictEvalModel):
    """Measured outcome for one Week-9 scenario execution."""

    case_id: str
    category: Week9CaseMemoryCategory
    scenario_id: str
    passed: bool
    orphan_count: int = Field(default=0, ge=0)
    details: str


class Week9CaseMemoryMetrics(_StrictEvalModel):
    """Aggregated Week-9 metrics obeying the zero-denominator null policy."""

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    existing_sqlite_v1_upgrade_pass: float | None = None
    fresh_db_migration_pass: float | None = None
    restart_resume_pass: float | None = None
    fact_revision_append_only_integrity: float | None = None
    delete_cascade_orphan_count: int | None = None


class Week9CaseMemoryEvalReport(_StrictEvalModel):
    """Full Week-9 offline evaluation result bundle."""

    metrics: Week9CaseMemoryMetrics
    outcomes: list[Week9CaseMemoryCaseOutcome]
    failures: list[str] = Field(default_factory=list)


def load_case_memory_eval_cases(path: Path) -> list[Week9CaseMemoryEvalCase]:
    """Load validated JSONL evaluation cases and enforce unique case IDs."""
    cases: list[Week9CaseMemoryEvalCase] = []
    seen_ids: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        case = Week9CaseMemoryEvalCase.model_validate_json(stripped)
        if case.case_id in seen_ids:
            raise ValueError(f"duplicate case_id in Week-9 dataset: {case.case_id}")
        seen_ids.add(case.case_id)
        cases.append(case)
    return cases


def _sample_fact(
    *,
    fact_id: str = "CF-1",
    fact_key: str = "CONTRACT_TYPE",
    fact_type: str = "ENUM",
    raw_value: str = "không xác định thời hạn",
    normalized_value: NormalizedValue = "INDEFINITE",
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE,
    source_ref: str = "user_message:req-1",
) -> IncomingCaseFact:
    return IncomingCaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw_value,
        normalized_value=normalized_value,
        assertion_mode=AssertionMode.EXPLICIT,
        source_type=source_type,
        source_ref=source_ref,
        source_span=SourceSpan(start_offset=0, end_offset=len(raw_value), text=raw_value),
    )


def _seed_v1_0_database(db_path: Path) -> tuple[str, str]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conv_id = "conv-v1-legacy"
    msg_id = "msg-v1-legacy"
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            """
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE feedback (
                message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                value TEXT NOT NULL CHECK(value IN ('up', 'down')),
                note TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX idx_messages_conversation_created
            ON messages(conversation_id, created_at);
            """
        )
        conn.execute(
            "INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "V1.0 Legacy Case", "2026-07-15T00:00:00+00:00", "2026-07-15T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO messages(id, conversation_id, role, content, metadata_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                msg_id,
                conv_id,
                "assistant",
                "Nội dung Điều 35 BLLĐ 2019",
                '{"final_status":"WORKFLOW_VALID"}',
                "2026-07-15T00:00:01+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO feedback(message_id, value, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (msg_id, "up", "accurate", "2026-07-15T00:00:02+00:00", "2026-07-15T00:00:02+00:00"),
        )
    return conv_id, msg_id


def _scenario_fresh_create_schema(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "fresh.sqlite3"
    rev = upgrade_database(db_path)
    engine = create_sqlite_engine(db_path)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            trigger_exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='trigger' AND name=:n"),
                {"n": APPEND_ONLY_TRIGGER_NAME},
            ).fetchone()
    finally:
        engine.dispose()
    expected = {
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
        "alembic_version",
    }
    ok = rev == HEAD_DATABASE_REVISION and expected.issubset(tables) and trigger_exists is not None
    return ok, 0, f"revision={rev}, tables={len(tables)}"


def _scenario_fresh_downgrade_upgrade_roundtrip(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "roundtrip.sqlite3"
    upgrade_database(db_path)
    conv_repo = ConversationRepository(db_path)
    conv = conv_repo.create_conversation("Preserved baseline conversation")
    conv_repo.add_message(conv["id"], "user", "Điều 20 quy định gì?", {})

    downgrade_rev = downgrade_database(db_path, revision="0001_baseline_v1_0_conversations")
    engine = create_sqlite_engine(db_path)
    try:
        with engine.connect() as conn:
            mid_tables = set(inspect(conn).get_table_names())
    finally:
        engine.dispose()
    reupgrade_rev = upgrade_database(db_path)
    msgs = conv_repo.messages(conv["id"])
    ok = (
        downgrade_rev == "0001_baseline_v1_0_conversations"
        and "cases" not in mid_tables
        and "case_fact_revisions" not in mid_tables
        and reupgrade_rev == HEAD_DATABASE_REVISION
        and len(msgs) == 1
    )
    return ok, 0, f"downgrade={downgrade_rev}, reupgrade={reupgrade_rev}, msgs={len(msgs)}"


def _scenario_v1_0_upgrade_preserves_data(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "legacy_v1.sqlite3"
    conv_id, _ = _seed_v1_0_database(db_path)
    rev = upgrade_database(db_path)
    conv_repo = ConversationRepository(db_path)
    case_repo = CaseRepository(db_path)
    msgs = conv_repo.messages(conv_id)
    created = case_repo.create_case("Linked Legacy Case", conversation_id=conv_id)
    found = case_repo.find_case_for_conversation(conv_id)
    ok = (
        rev == HEAD_DATABASE_REVISION
        and len(msgs) == 1
        and msgs[0]["feedback"] == "up"
        and found is not None
        and found.id == created.id
    )
    return ok, 0, f"revision={rev}, legacy_feedback={msgs[0]['feedback']}"


def _scenario_v1_0_idempotent_reupgrade(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "idempotent_v1.sqlite3"
    conv_id, _ = _seed_v1_0_database(db_path)
    rev1 = upgrade_database(db_path)
    rev2 = upgrade_database(db_path)
    rows = ConversationRepository(db_path).messages(conv_id)
    ok = rev1 == HEAD_DATABASE_REVISION and rev2 == rev1 and len(rows) == 1
    return ok, 0, f"rev1={rev1}, rev2={rev2}"


def _scenario_corrupted_v1_0_fails_closed(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "corrupted.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            "CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL);\n"
            "CREATE TABLE messages (\n"
            "    id TEXT PRIMARY KEY,\n"
            "    conversation_id TEXT NOT NULL,\n"
            "    role TEXT NOT NULL,\n"
            "    content TEXT NOT NULL,\n"
            "    metadata_json TEXT NOT NULL,\n"
            "    created_at TEXT NOT NULL\n"
            ");\n"
            "CREATE TABLE feedback (\n"
            "    message_id TEXT PRIMARY KEY,\n"
            "    value TEXT NOT NULL,\n"
            "    note TEXT,\n"
            "    created_at TEXT NOT NULL,\n"
            "    updated_at TEXT NOT NULL\n"
            ");"
        )
    failed_closed = False
    try:
        upgrade_database(db_path)
    except DatabaseMigrationError:
        failed_closed = True
    return failed_closed, 0, f"failed_closed={failed_closed}"


def _scenario_insert_first_revision(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "ins.sqlite3")
    repo.initialize()
    case = repo.create_case("Initial fact case")
    merged = repo.append_fact_revisions(case.id, [_sample_fact()])
    revs = repo.list_fact_revisions(case.id)
    ok = (
        len(revs) == 1
        and merged.entries[0].action is CaseMergeAction.INSERTED
        and revs[0].verification_status is FactRevisionVerificationStatus.UNVERIFIED
        and revs[0].supersedes_revision_id is None
    )
    return ok, 0, f"rev_count={len(revs)}"


def _scenario_idempotent_duplicate_skip(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "dup.sqlite3")
    repo.initialize()
    case = repo.create_case("Duplicate skip case")
    fact = _sample_fact()
    repo.append_fact_revisions(case.id, [fact])
    merged = repo.append_fact_revisions(case.id, [fact])
    revs = repo.list_fact_revisions(case.id)
    ok = len(revs) == 1 and merged.entries[0].action is CaseMergeAction.DUPLICATE_SKIPPED
    return ok, 0, f"rev_count={len(revs)}"


def _scenario_same_source_supersede(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "sup.sqlite3")
    repo.initialize()
    case = repo.create_case("Same source supersede")
    r1 = repo.append_fact_revisions(case.id, [_sample_fact(source_ref="user_message:req-1")])
    r2 = repo.append_fact_revisions(
        case.id,
        [_sample_fact(fact_id="CF-9", raw_value="không xác định", source_ref="user_message:req-2")],
    )
    history = repo.list_fact_revisions(case.id)
    active = repo.list_fact_revisions(case.id, active_only=True)
    ok = (
        len(history) == 2
        and len(active) == 1
        and active[0].revision_number == 2
        and active[0].supersedes_revision_id == r1.new_revisions[0].revision_id
        and r2.entries[0].action is CaseMergeAction.SUPERSEDED_SAME_VALUE
        and active[0].verification_status is FactRevisionVerificationStatus.UNVERIFIED
    )
    return ok, 0, f"history={len(history)}, active_rev={active[0].revision_number}"


def _scenario_cross_source_corroboration(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "corr.sqlite3")
    repo.initialize()
    case = repo.create_case("Corroboration case")
    repo.append_fact_revisions(case.id, [_sample_fact(source_ref="user_message:req-1")])
    r2 = repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-doc-1",
                raw_value="hợp đồng không xác định thời hạn",
                source_type=FactRevisionSourceType.USER_DOCUMENT,
                source_ref="user_document:doc-1:p1",
            )
        ],
    )
    history = repo.list_fact_revisions(case.id)
    active = repo.list_fact_revisions(case.id, active_only=True)
    ok = (
        len(history) == 2
        and len(active) == 1
        and r2.entries[0].action is CaseMergeAction.CORROBORATED_CROSS_SOURCE
        and active[0].verification_status is FactRevisionVerificationStatus.CORROBORATED
    )
    return ok, 0, f"status={active[0].verification_status.value}"


def _scenario_two_way_conflict_append_only(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "conflict2.sqlite3"
    repo = CaseRepository(db_path)
    repo.initialize()
    case = repo.create_case("Two-way conflict")
    first = repo.append_fact_revisions(case.id, [_sample_fact(source_ref="user_message:req-1")])
    first_rev_id = first.new_revisions[0].revision_id
    second = repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-2",
                raw_value="hợp đồng 12 tháng",
                normalized_value="FIXED_TERM_12_TO_36_MONTHS",
                source_ref="user_message:req-2",
            )
        ],
    )
    history = repo.list_fact_revisions(case.id)
    active = repo.list_fact_revisions(case.id, active_only=True)

    update_blocked = False
    engine = create_sqlite_engine(db_path)
    try:
        with engine.begin() as conn:
            try:
                conn.execute(
                    text(
                        "UPDATE case_fact_revisions SET raw_value='tampered' WHERE revision_id=:rid"
                    ),
                    {"rid": first_rev_id},
                )
            except Exception:
                update_blocked = True
    finally:
        engine.dispose()

    ok = (
        len(history) == 3
        and len(active) == 2
        and all(
            item.verification_status is FactRevisionVerificationStatus.DISPUTED for item in active
        )
        and len(second.open_conflicts) == 1
        and update_blocked
    )
    return ok, 0, f"history={len(history)}, trigger_blocked={update_blocked}"


def _scenario_three_way_conflict_group(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "conflict3.sqlite3")
    repo.initialize()
    case = repo.create_case("Three-way conflict")
    repo.append_fact_revisions(case.id, [_sample_fact(source_ref="user_message:req-1")])
    repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-2",
                raw_value="24 tháng",
                normalized_value="FIXED_TERM",
                source_ref="user_message:req-2",
            )
        ],
    )
    merged3 = repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-3",
                raw_value="thử việc",
                normalized_value="PROBATION",
                source_ref="user_message:req-3",
            )
        ],
    )
    active = repo.list_fact_revisions(case.id, active_only=True)
    ok = (
        len(active) == 3
        and len(merged3.open_conflicts) == 1
        and len(merged3.open_conflicts[0].distinct_values) == 3
    )
    return ok, 0, f"distinct_values={len(merged3.open_conflicts[0].distinct_values)}"


def _scenario_explicit_correction_closes_and_reopens(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "correct.sqlite3")
    repo.initialize()
    case = repo.create_case("Resolve and reopen conflict")
    repo.append_fact_revisions(case.id, [_sample_fact(source_ref="user_message:req-1")])
    c1 = repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-2",
                raw_value="xác định thời hạn",
                normalized_value="FIXED_TERM",
                source_ref="user_message:req-2",
            )
        ],
    )
    cg1_id = c1.open_conflicts[0].conflict_group_id
    resolved = repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-fix",
                raw_value="thử việc",
                normalized_value="PROBATION",
                source_ref="user_message:req-3",
            )
        ],
        explicit_correction=True,
        target_conflict_group_id=cg1_id,
    )
    reopened = repo.append_fact_revisions(
        case.id,
        [_sample_fact(fact_id="CF-new", source_ref="user_message:req-4")],
    )
    cg2_id = reopened.open_conflicts[0].conflict_group_id
    ok = (
        len(resolved.open_conflicts) == 0
        and len(resolved.active_revisions) == 1
        and len(reopened.open_conflicts) == 1
        and cg2_id != cg1_id
    )
    return ok, 0, f"cg1={cg1_id}, cg2={cg2_id}"


def _scenario_fact_id_collision_multi_turn(tmp: Path) -> tuple[bool, int, str]:
    repo = CaseRepository(tmp / "collision.sqlite3")
    repo.initialize()
    case = repo.create_case("Collision safe mint")
    repo.append_fact_revisions(
        case.id, [_sample_fact(fact_id="CF-1", source_ref="user_message:req-1")]
    )
    repo.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-1",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2024-03-01",
                normalized_value="2024-03-01",
                source_ref="user_message:req-2",
            )
        ],
    )
    active = repo.list_fact_revisions(case.id, active_only=True)
    ids = {item.fact_id for item in active}
    ok = len(active) == 2 and ids == {"CF-1", "CF-MEM-0001"}
    return ok, 0, f"fact_ids={sorted(ids)}"


def _scenario_restart_resume_multi_conversation(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "resume.sqlite3"
    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    conv1 = conv_repo.create_conversation("Turn 1 conv")
    conv_repo.add_message(
        conv1["id"],
        "user",
        "Hợp đồng không xác định thời hạn",
        {"source_ref": "user_message:req-1"},
    )
    repo1 = CaseRepository(db_path)
    case = repo1.create_case("Resume case", conversation_id=conv1["id"])
    repo1.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                raw_value="không xác định thời hạn",
                source_ref="user_message:req-1",
            )
        ],
    )
    repo1.record_analysis_run(
        case.id,
        request_id="req-1",
        status="CLARIFICATION_REQUIRED",
        asked_fact_keys=["CONTRACT_START_DATE"],
        summary={"status": "CLARIFICATION_REQUIRED"},
        issue_snapshots=[{"issue_code": "CONTRACT_TERM", "status": "ACTIVE"}],
        case_status=CaseStatus.CLARIFYING,
    )

    # Fresh repository instance simulating restart + second conversation
    repo2 = CaseRepository(db_path)
    conv2 = conv_repo.create_conversation("Turn 2 conv")
    conv_repo.add_message(
        conv2["id"],
        "user",
        "Từ ngày 2024-03-01",
        {"source_ref": "user_message:req-2"},
    )
    repo2.link_conversation(case.id, conv2["id"])
    repo2.append_fact_revisions(
        case.id,
        [
            _sample_fact(
                fact_id="CF-2",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2024-03-01",
                normalized_value="2024-03-01",
                source_ref="user_message:req-2",
            )
        ],
    )
    active = repo2.list_fact_revisions(case.id, active_only=True)
    issues = repo2.latest_candidate_issues(case.id)
    projected = project_active_intake_result(active, issues)
    source_texts = repo2.load_source_texts_by_ref(case.id)
    asked = repo2.list_asked_fact_keys(case.id)
    ok = (
        len(projected.facts) == 2
        and issues == (CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),)
        and set(source_texts) == {"user_message:req-1", "user_message:req-2"}
        and asked == frozenset({"CONTRACT_START_DATE"})
    )
    return ok, 0, f"projected_facts={len(projected.facts)}, refs={len(source_texts)}"


def _scenario_delete_cascade_zero_orphans(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "cascade.sqlite3"
    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    conv = conv_repo.create_conversation("Standalone user conversation")
    conv_repo.add_message(conv["id"], "user", "Hỏi về hợp đồng", {"source_ref": "user_message:r1"})

    upload_root = tmp / "uploads"
    upload_root.mkdir(parents=True, exist_ok=True)
    stored_name = "11111111-1111-4111-8111-111111111111.pdf"
    (upload_root / stored_name).write_bytes(b"%PDF-1.4 sample")

    repo = CaseRepository(db_path, attachment_cleanup_hook=LocalAttachmentCleanupHook(upload_root))
    case = repo.create_case("Cascade case", conversation_id=conv["id"])
    for idx in range(5):
        repo.append_fact_revisions(
            case.id,
            [_sample_fact(raw_value="không xác định thời hạn", source_ref=f"user_message:r-{idx}")],
        )
    repo.record_analysis_run(
        case.id,
        request_id="r-run",
        status="EVIDENCE_SKELETON_READY",
        asked_fact_keys=[],
        summary={"ok": True},
        issue_snapshots=[{"issue_code": "CONTRACT_TERM", "status": "ACTIVE"}],
    )
    repo.record_event(
        case.id,
        CaseEventRecord(
            id="evt-1",
            case_id=case.id,
            event_type="CONTRACT_START",
            date_value="2024-03-01",
            date_precision="EXACT",
            source_ref="user_message:r-0",
            assertion_mode=AssertionMode.EXPLICIT,
            verification_status=FactRevisionVerificationStatus.UNVERIFIED,
            created_at="2026-12-07T00:00:00+00:00",
        ),
    )
    repo.register_document(
        case.id,
        CaseDocumentRecord(
            id="doc-1",
            case_id=case.id,
            stored_filename=stored_name,
            display_name_sanitized="hop_dong.pdf",
            media_type="application/pdf",
            compressed_size_bytes=15,
            expanded_size_bytes=15,
            sha256="a" * 64,
            extraction_quality=ExtractionQuality.OK.value,
            created_at="2026-12-07T00:00:00+00:00",
        ),
    )

    deleted = repo.delete_case(case.id)
    orphans = repo.count_orphans()
    total_orphans = sum(orphans.values())
    file_removed = not (upload_root / stored_name).exists()
    conv_intact = len(conv_repo.messages(conv["id"])) == 1
    ok = (
        deleted.deleted
        and deleted.cleaned_document_ids == ["doc-1"]
        and total_orphans == 0
        and file_removed
        and conv_intact
    )
    return ok, total_orphans, f"orphans={total_orphans}, file_removed={file_removed}"


def _scenario_public_profile_ownership_isolation(tmp: Path) -> tuple[bool, int, str]:
    db_path = tmp / "public.sqlite3"
    local_init = CaseRepository(db_path, deployment_profile="public")
    local_init.initialize()

    missing_owner_blocked = False
    try:
        local_init.create_case("No owner")
    except CaseOwnershipError:
        missing_owner_blocked = True

    owned = local_init.create_case("User A Case", owner_id="user-a")
    cross_owner_blocked = False
    try:
        local_init.get_case(owned.id, owner_id="user-b")
    except CaseOwnershipError:
        cross_owner_blocked = True

    cross_owner_delete_blocked = False
    try:
        local_init.delete_case(owned.id, owner_id="user-b")
    except CaseOwnershipError:
        cross_owner_delete_blocked = True

    loaded = local_init.get_case(owned.id, owner_id="user-a")
    deleted = local_init.delete_case(owned.id, owner_id="user-a")
    total_orphans = sum(local_init.count_orphans().values())
    ok = (
        missing_owner_blocked
        and cross_owner_blocked
        and cross_owner_delete_blocked
        and loaded.id == owned.id
        and deleted.deleted
        and total_orphans == 0
    )
    return (
        ok,
        total_orphans,
        f"missing_blocked={missing_owner_blocked}, cross_blocked={cross_owner_blocked}, "
        f"cross_delete_blocked={cross_owner_delete_blocked}",
    )


_SCENARIOS: dict[str, Callable[[Path], tuple[bool, int, str]]] = {
    "fresh_create_schema": _scenario_fresh_create_schema,
    "fresh_downgrade_upgrade_roundtrip": _scenario_fresh_downgrade_upgrade_roundtrip,
    "v1_0_upgrade_preserves_data": _scenario_v1_0_upgrade_preserves_data,
    "v1_0_idempotent_reupgrade": _scenario_v1_0_idempotent_reupgrade,
    "corrupted_v1_0_fails_closed": _scenario_corrupted_v1_0_fails_closed,
    "insert_first_revision": _scenario_insert_first_revision,
    "idempotent_duplicate_skip": _scenario_idempotent_duplicate_skip,
    "same_source_supersede": _scenario_same_source_supersede,
    "cross_source_corroboration": _scenario_cross_source_corroboration,
    "two_way_conflict_append_only": _scenario_two_way_conflict_append_only,
    "three_way_conflict_group": _scenario_three_way_conflict_group,
    "explicit_correction_closes_and_reopens": _scenario_explicit_correction_closes_and_reopens,
    "fact_id_collision_multi_turn": _scenario_fact_id_collision_multi_turn,
    "restart_resume_multi_conversation": _scenario_restart_resume_multi_conversation,
    "delete_cascade_zero_orphans": _scenario_delete_cascade_zero_orphans,
    "public_profile_ownership_isolation": _scenario_public_profile_ownership_isolation,
}


def _rate_or_null(items: Sequence[Week9CaseMemoryCaseOutcome]) -> float | None:
    if not items:
        return None
    return round(sum(1 for item in items if item.passed) / len(items), 6)


def evaluate_case_memory_cases(
    cases: Sequence[Week9CaseMemoryEvalCase],
) -> Week9CaseMemoryEvalReport:
    """Execute all offline Week-9 cases inside isolated temporary SQLite directories."""
    outcomes: list[Week9CaseMemoryCaseOutcome] = []
    failures: list[str] = []

    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp_root = Path(raw_tmp)
        for index, case in enumerate(cases):
            runner = _SCENARIOS.get(case.scenario_id)
            if runner is None:
                outcomes.append(
                    Week9CaseMemoryCaseOutcome(
                        case_id=case.case_id,
                        category=case.category,
                        scenario_id=case.scenario_id,
                        passed=False,
                        orphan_count=0,
                        details="unknown scenario_id",
                    )
                )
                failures.append(f"{case.case_id}: unknown scenario_id {case.scenario_id}")
                continue
            case_dir = tmp_root / f"case_{index}"
            case_dir.mkdir(parents=True, exist_ok=True)
            passed, orphan_count, details = runner(case_dir)
            outcomes.append(
                Week9CaseMemoryCaseOutcome(
                    case_id=case.case_id,
                    category=case.category,
                    scenario_id=case.scenario_id,
                    passed=passed,
                    orphan_count=orphan_count,
                    details=details,
                )
            )
            if not passed:
                failures.append(f"{case.case_id} ({case.scenario_id}): {details}")

    upgrade_cases = [
        item for item in outcomes if item.category is Week9CaseMemoryCategory.EXISTING_V1_UPGRADE
    ]
    fresh_cases = [
        item for item in outcomes if item.category is Week9CaseMemoryCategory.FRESH_DB_MIGRATION
    ]
    resume_cases = [
        item for item in outcomes if item.category is Week9CaseMemoryCategory.RESTART_RESUME
    ]
    append_cases = [
        item
        for item in outcomes
        if item.category
        in {
            Week9CaseMemoryCategory.APPEND_ONLY_REVISION,
            Week9CaseMemoryCategory.CONFLICT_PRESERVATION,
        }
    ]
    cascade_cases = [
        item for item in outcomes if item.category is Week9CaseMemoryCategory.DELETE_CASCADE
    ]

    metrics = Week9CaseMemoryMetrics(
        total_cases=len(outcomes),
        passed_cases=sum(1 for item in outcomes if item.passed),
        existing_sqlite_v1_upgrade_pass=_rate_or_null(upgrade_cases),
        fresh_db_migration_pass=_rate_or_null(fresh_cases),
        restart_resume_pass=_rate_or_null(resume_cases),
        fact_revision_append_only_integrity=_rate_or_null(append_cases),
        delete_cascade_orphan_count=(
            sum(item.orphan_count for item in cascade_cases) if cascade_cases else None
        ),
    )
    return Week9CaseMemoryEvalReport(metrics=metrics, outcomes=outcomes, failures=failures)
