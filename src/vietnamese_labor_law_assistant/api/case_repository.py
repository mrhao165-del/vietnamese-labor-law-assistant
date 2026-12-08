"""SQLAlchemy 2.0 Core repository implementing persistent Week-9 Case Memory."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import structlog
from sqlalchemy import RowMapping, and_, delete, desc, insert, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseFactRevision,
    CaseMergeResult,
    CaseStatus,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
    IncomingCaseFact,
    compute_active_revisions,
    merge_case_facts,
    summarize_conflict_groups,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseEvent,
    CaseEventType,
    DatePrecision,
    build_timeline_from_events,
    build_timeline_from_revisions,
)

from .case_models import (
    AttachmentCleanupHook,
    CaseAnalysisRunResponse,
    CaseDeleteResult,
    CaseDetailResponse,
    CaseDocumentRecord,
    CaseEventRecord,
    CaseFactRevisionResponse,
    CaseIssueSnapshotResponse,
    CaseResponse,
    CaseTimelineResponse,
    DocumentDeleteResult,
    FactConflictGroupResponse,
    TemporalConflictResponse,
)
from .db_schema import (
    DatabaseMigrationError,
    case_analysis_runs_table,
    case_conversations_table,
    case_documents_table,
    case_events_table,
    case_fact_revisions_table,
    case_issue_snapshots_table,
    cases_table,
    conversations_table,
    create_sqlite_engine,
    messages_table,
    upgrade_database,
)

_MAX_LIST_LIMIT = 100


class CaseRepositoryError(RuntimeError):
    """Raised when persistent Case Memory storage is unavailable or inconsistent."""


class CaseNotFoundError(KeyError):
    """Raised when a requested case or conversation does not exist."""


class CaseOwnershipError(PermissionError):
    """Raised when deployment ownership rules block access to a case."""


class CaseValidationError(ValueError):
    """Raised when a caller passes an invalid Case Memory argument."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_owner_id(owner_id: str | None) -> str | None:
    if owner_id is None:
        return None
    stripped = owner_id.strip()
    return stripped or None


def _row_to_revision(row: RowMapping) -> CaseFactRevision:
    return CaseFactRevision(
        revision_id=str(row["revision_id"]),
        case_id=str(row["case_id"]),
        fact_id=str(row["fact_id"]),
        revision_number=int(row["revision_number"]),
        fact_key=str(row["fact_key"]),
        fact_type=str(row["fact_type"]),
        raw_value=str(row["raw_value"]),
        normalized_value=json.loads(str(row["normalized_value_json"])),
        assertion_mode=AssertionMode(str(row["assertion_mode"])),
        verification_status=FactRevisionVerificationStatus(str(row["verification_status"])),
        source_type=FactRevisionSourceType(str(row["source_type"])),
        source_ref=str(row["source_ref"]),
        source_span=SourceSpan.model_validate(json.loads(str(row["source_span_json"]))),
        supersedes_revision_id=(
            str(row["supersedes_revision_id"])
            if row["supersedes_revision_id"] is not None
            else None
        ),
        conflict_group_id=(
            str(row["conflict_group_id"]) if row["conflict_group_id"] is not None else None
        ),
        created_at=str(row["created_at"]),
    )


def _row_to_document(row: RowMapping) -> CaseDocumentRecord:
    return CaseDocumentRecord(
        id=str(row["id"]),
        case_id=str(row["case_id"]),
        owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
        stored_filename=str(row["stored_filename"]),
        display_name_sanitized=str(row["display_name_sanitized"]),
        media_type=str(row["media_type"]),
        compressed_size_bytes=int(row["compressed_size_bytes"]),
        expanded_size_bytes=int(row["expanded_size_bytes"]),
        sha256=str(row["sha256"]),
        extraction_quality=str(row["extraction_quality"]),
        retention_expires_at=(
            str(row["retention_expires_at"]) if row["retention_expires_at"] is not None else None
        ),
        created_at=str(row["created_at"]),
    )


def _row_to_event(row: RowMapping) -> CaseEventRecord:
    return CaseEventRecord(
        id=str(row["id"]),
        case_id=str(row["case_id"]),
        event_type=str(row["event_type"]),
        date_value=str(row["date_value"]),
        date_precision=row["date_precision"],
        source_ref=str(row["source_ref"]),
        assertion_mode=AssertionMode(str(row["assertion_mode"])),
        verification_status=FactRevisionVerificationStatus(str(row["verification_status"])),
        conflict_group_id=(
            str(row["conflict_group_id"]) if row["conflict_group_id"] is not None else None
        ),
        created_at=str(row["created_at"]),
    )


class CaseRepository:
    """SQLAlchemy 2.0 Core adapter owning Case Memory CRUD, revisions, runs, and cascade."""

    def __init__(
        self,
        database_path: Path,
        *,
        deployment_profile: Literal["local", "public"] = "local",
        attachment_cleanup_hook: AttachmentCleanupHook | None = None,
    ) -> None:
        self.database_path = database_path
        self.deployment_profile = deployment_profile
        self.attachment_cleanup_hook = attachment_cleanup_hook

    def initialize(self) -> str:
        """Apply Alembic migrations to the configured runtime database."""
        try:
            return upgrade_database(self.database_path)
        except DatabaseMigrationError as exc:
            raise CaseRepositoryError("runtime database is unavailable") from exc

    def _require_valid_owner_for_write(self, owner_id: str | None) -> str | None:
        normalized = _normalize_owner_id(owner_id)
        if self.deployment_profile == "public" and normalized is None:
            raise CaseOwnershipError("owner_id is required in public deployment profile")
        return normalized

    def _authorize_owner(self, row_owner_id: str | None, caller_owner_id: str | None) -> None:
        normalized_caller = _normalize_owner_id(caller_owner_id)
        if self.deployment_profile == "public":
            if normalized_caller is None or row_owner_id != normalized_caller:
                raise CaseOwnershipError("case ownership verification failed")
            return
        if row_owner_id is not None and normalized_caller is not None:
            if row_owner_id != normalized_caller:
                raise CaseOwnershipError("case ownership verification failed")

    def _load_authorized_case_row(
        self,
        connection: Any,
        case_id: str,
        caller_owner_id: str | None,
    ) -> RowMapping:
        row = (
            connection.execute(select(cases_table).where(cases_table.c.id == case_id))
            .mappings()
            .first()
        )
        if row is None:
            raise CaseNotFoundError("case not found")
        self._authorize_owner(
            str(row["owner_id"]) if row["owner_id"] is not None else None,
            caller_owner_id,
        )
        return row

    def _conversation_ids_for_case(self, connection: Any, case_id: str) -> list[str]:
        rows = connection.execute(
            select(case_conversations_table.c.conversation_id)
            .where(case_conversations_table.c.case_id == case_id)
            .order_by(case_conversations_table.c.linked_at.asc())
        ).scalars()
        return [str(item) for item in rows]

    def _load_revisions(self, connection: Any, case_id: str) -> list[CaseFactRevision]:
        rows = (
            connection.execute(
                select(case_fact_revisions_table)
                .where(case_fact_revisions_table.c.case_id == case_id)
                .order_by(
                    case_fact_revisions_table.c.created_at.asc(),
                    text("rowid ASC"),
                )
            )
            .mappings()
            .all()
        )
        return [_row_to_revision(row) for row in rows]

    def _run_with_engine(self):
        return create_sqlite_engine(self.database_path)

    def create_case(
        self,
        title: str,
        *,
        owner_id: str | None = None,
        conversation_id: str | None = None,
        status: CaseStatus = CaseStatus.OPEN,
    ) -> CaseResponse:
        stripped = title.strip()
        if not stripped or len(stripped) > 120:
            raise CaseValidationError("case title is invalid")
        effective_owner = self._require_valid_owner_for_write(owner_id)
        now = _now()
        case_id = str(uuid.uuid4())
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                if conversation_id is not None:
                    conv_row = (
                        conn.execute(
                            select(conversations_table.c.id, conversations_table.c.owner_id).where(
                                conversations_table.c.id == conversation_id
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if conv_row is None:
                        raise CaseNotFoundError("conversation not found")
                    conv_owner = (
                        str(conv_row["owner_id"]) if conv_row["owner_id"] is not None else None
                    )
                    if conv_owner is not None:
                        self._authorize_owner(conv_owner, effective_owner)
                conn.execute(
                    insert(cases_table).values(
                        id=case_id,
                        owner_id=effective_owner,
                        title=stripped,
                        status=status.value,
                        created_at=now,
                        updated_at=now,
                    )
                )
                linked_convs: list[str] = []
                if conversation_id is not None:
                    conn.execute(
                        insert(case_conversations_table).values(
                            case_id=case_id,
                            conversation_id=conversation_id,
                            linked_at=now,
                        )
                    )
                    linked_convs.append(conversation_id)
                return CaseResponse(
                    id=case_id,
                    owner_id=effective_owner,
                    title=stripped,
                    status=status,
                    created_at=now,
                    updated_at=now,
                    conversation_ids=linked_convs,
                )
        except (CaseNotFoundError, CaseOwnershipError, CaseValidationError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to create case") from exc
        finally:
            engine.dispose()

    def get_case(self, case_id: str, *, owner_id: str | None = None) -> CaseResponse:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                row = self._load_authorized_case_row(conn, case_id, owner_id)
                conv_ids = self._conversation_ids_for_case(conn, case_id)
                return CaseResponse(
                    id=str(row["id"]),
                    owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
                    title=str(row["title"]),
                    status=CaseStatus(str(row["status"])),
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                    conversation_ids=conv_ids,
                )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load case") from exc
        finally:
            engine.dispose()

    def list_cases(
        self,
        *,
        limit: int = 50,
        status: CaseStatus | None = None,
        owner_id: str | None = None,
    ) -> list[CaseResponse]:
        if limit < 1 or limit > _MAX_LIST_LIMIT:
            raise CaseValidationError(f"limit must be between 1 and {_MAX_LIST_LIMIT}")
        normalized_owner = self._require_valid_owner_for_write(owner_id)
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                stmt = select(cases_table)
                filters: list[Any] = []
                if normalized_owner is not None:
                    filters.append(cases_table.c.owner_id == normalized_owner)
                if status is not None:
                    filters.append(cases_table.c.status == status.value)
                if filters:
                    stmt = stmt.where(and_(*filters))
                stmt = stmt.order_by(desc(cases_table.c.updated_at)).limit(limit)
                rows = conn.execute(stmt).mappings().all()
                return [
                    CaseResponse(
                        id=str(row["id"]),
                        owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
                        title=str(row["title"]),
                        status=CaseStatus(str(row["status"])),
                        created_at=str(row["created_at"]),
                        updated_at=str(row["updated_at"]),
                        conversation_ids=self._conversation_ids_for_case(conn, str(row["id"])),
                    )
                    for row in rows
                ]
        except CaseOwnershipError:
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to list cases") from exc
        finally:
            engine.dispose()

    def update_case_status(
        self,
        case_id: str,
        status: CaseStatus,
        *,
        owner_id: str | None = None,
    ) -> CaseResponse:
        now = _now()
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                row = self._load_authorized_case_row(conn, case_id, owner_id)
                conn.execute(
                    update(cases_table)
                    .where(cases_table.c.id == case_id)
                    .values(status=status.value, updated_at=now)
                )
                conv_ids = self._conversation_ids_for_case(conn, case_id)
                return CaseResponse(
                    id=str(row["id"]),
                    owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
                    title=str(row["title"]),
                    status=status,
                    created_at=str(row["created_at"]),
                    updated_at=now,
                    conversation_ids=conv_ids,
                )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to update case status") from exc
        finally:
            engine.dispose()

    def link_conversation(
        self,
        case_id: str,
        conversation_id: str,
        *,
        owner_id: str | None = None,
    ) -> None:
        now = _now()
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                conv_row = (
                    conn.execute(
                        select(conversations_table.c.id, conversations_table.c.owner_id).where(
                            conversations_table.c.id == conversation_id
                        )
                    )
                    .mappings()
                    .first()
                )
                if conv_row is None:
                    raise CaseNotFoundError("conversation not found")
                conv_owner = str(conv_row["owner_id"]) if conv_row["owner_id"] is not None else None
                if conv_owner is not None:
                    self._authorize_owner(conv_owner, owner_id)
                already_linked = conn.execute(
                    select(case_conversations_table.c.case_id).where(
                        and_(
                            case_conversations_table.c.case_id == case_id,
                            case_conversations_table.c.conversation_id == conversation_id,
                        )
                    )
                ).first()
                if already_linked is None:
                    conn.execute(
                        insert(case_conversations_table).values(
                            case_id=case_id,
                            conversation_id=conversation_id,
                            linked_at=now,
                        )
                    )
                conn.execute(
                    update(cases_table).where(cases_table.c.id == case_id).values(updated_at=now)
                )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to link conversation to case") from exc
        finally:
            engine.dispose()

    def find_case_for_conversation(
        self,
        conversation_id: str,
        *,
        owner_id: str | None = None,
    ) -> CaseResponse | None:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                row = (
                    conn.execute(
                        select(cases_table)
                        .join(
                            case_conversations_table,
                            cases_table.c.id == case_conversations_table.c.case_id,
                        )
                        .where(case_conversations_table.c.conversation_id == conversation_id)
                        .order_by(desc(cases_table.c.updated_at))
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return None
                self._authorize_owner(
                    str(row["owner_id"]) if row["owner_id"] is not None else None,
                    owner_id,
                )
                case_id = str(row["id"])
                return CaseResponse(
                    id=case_id,
                    owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
                    title=str(row["title"]),
                    status=CaseStatus(str(row["status"])),
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                    conversation_ids=self._conversation_ids_for_case(conn, case_id),
                )
        except CaseOwnershipError:
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to find case for conversation") from exc
        finally:
            engine.dispose()

    def list_fact_revisions(
        self,
        case_id: str,
        *,
        active_only: bool = False,
        owner_id: str | None = None,
    ) -> list[CaseFactRevision]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                revisions = self._load_revisions(conn, case_id)
                return list(compute_active_revisions(revisions)) if active_only else revisions
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load case fact revisions") from exc
        finally:
            engine.dispose()

    def append_fact_revisions(
        self,
        case_id: str,
        incoming_facts: Sequence[CaseFact | IncomingCaseFact],
        *,
        explicit_correction: bool = False,
        target_supersedes_revision_id: str | None = None,
        target_conflict_group_id: str | None = None,
        owner_id: str | None = None,
    ) -> CaseMergeResult:
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                existing = self._load_revisions(conn, case_id)
                result = merge_case_facts(
                    case_id,
                    existing,
                    incoming_facts,
                    explicit_correction=explicit_correction,
                    target_supersedes_revision_id=target_supersedes_revision_id,
                    target_conflict_group_id=target_conflict_group_id,
                )
                if result.new_revisions:
                    conn.execute(
                        insert(case_fact_revisions_table),
                        [
                            {
                                "revision_id": rev.revision_id,
                                "case_id": rev.case_id,
                                "fact_id": rev.fact_id,
                                "revision_number": rev.revision_number,
                                "fact_key": rev.fact_key,
                                "fact_type": rev.fact_type,
                                "raw_value": rev.raw_value,
                                "normalized_value_json": json.dumps(
                                    rev.normalized_value, ensure_ascii=False
                                ),
                                "assertion_mode": rev.assertion_mode.value,
                                "verification_status": rev.verification_status.value,
                                "source_type": rev.source_type.value,
                                "source_ref": rev.source_ref,
                                "source_span_json": rev.source_span.model_dump_json(),
                                "supersedes_revision_id": rev.supersedes_revision_id,
                                "conflict_group_id": rev.conflict_group_id,
                                "created_at": rev.created_at,
                            }
                            for rev in result.new_revisions
                        ],
                    )
                    conn.execute(
                        update(cases_table)
                        .where(cases_table.c.id == case_id)
                        .values(updated_at=_now())
                    )
                return result
        except ValueError as exc:
            raise CaseValidationError(str(exc)) from exc
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError, IntegrityError) as exc:
            raise CaseRepositoryError("failed to append case fact revisions") from exc
        finally:
            engine.dispose()

    def record_analysis_run(
        self,
        case_id: str,
        *,
        request_id: str,
        status: str,
        asked_fact_keys: Sequence[str],
        summary: Mapping[str, Any],
        issue_snapshots: Sequence[Mapping[str, Any]] = (),
        case_status: CaseStatus | None = None,
        owner_id: str | None = None,
    ) -> CaseAnalysisRunResponse:
        run_id = str(uuid.uuid4())
        now = _now()
        clean_keys = [str(key) for key in asked_fact_keys]
        summary_dict = dict(summary)
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                conn.execute(
                    insert(case_analysis_runs_table).values(
                        id=run_id,
                        case_id=case_id,
                        request_id=request_id,
                        status=status,
                        asked_fact_keys_json=json.dumps(clean_keys, ensure_ascii=False),
                        summary_json=json.dumps(summary_dict, ensure_ascii=False),
                        created_at=now,
                    )
                )
                if issue_snapshots:
                    conn.execute(
                        insert(case_issue_snapshots_table),
                        [
                            {
                                "id": str(uuid.uuid4()),
                                "case_id": case_id,
                                "run_id": run_id,
                                "issue_code": str(item["issue_code"]),
                                "status": str(item["status"]),
                                "payload_json": json.dumps(
                                    dict(item.get("payload") or {}), ensure_ascii=False
                                ),
                                "created_at": now,
                            }
                            for item in issue_snapshots
                        ],
                    )
                case_updates: dict[str, Any] = {"updated_at": now}
                if case_status is not None:
                    case_updates["status"] = case_status.value
                conn.execute(
                    update(cases_table).where(cases_table.c.id == case_id).values(**case_updates)
                )
                return CaseAnalysisRunResponse(
                    id=run_id,
                    case_id=case_id,
                    request_id=request_id,
                    status=status,
                    asked_fact_keys=clean_keys,
                    summary=summary_dict,
                    created_at=now,
                )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to record case analysis run") from exc
        finally:
            engine.dispose()

    def list_asked_fact_keys(self, case_id: str, *, owner_id: str | None = None) -> frozenset[str]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                rows = (
                    conn.execute(
                        select(
                            case_analysis_runs_table.c.status,
                            case_analysis_runs_table.c.asked_fact_keys_json,
                        )
                        .where(case_analysis_runs_table.c.case_id == case_id)
                        .order_by(
                            desc(case_analysis_runs_table.c.created_at),
                            text("rowid DESC"),
                        )
                    )
                    .mappings()
                    .all()
                )
                asked: set[str] = set()
                for row in rows:
                    if str(row["status"]) != "CLARIFICATION_REQUIRED":
                        break
                    raw_keys = json.loads(str(row["asked_fact_keys_json"]))
                    if isinstance(raw_keys, list):
                        for item in raw_keys:
                            if isinstance(item, str) and item.strip():
                                asked.add(item.strip())
                return frozenset(asked)
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load asked fact keys") from exc
        finally:
            engine.dispose()

    def latest_candidate_issues(
        self, case_id: str, *, owner_id: str | None = None
    ) -> tuple[CandidateIssue, ...]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                latest_run_id = conn.execute(
                    select(case_analysis_runs_table.c.id)
                    .where(case_analysis_runs_table.c.case_id == case_id)
                    .order_by(
                        desc(case_analysis_runs_table.c.created_at),
                        text("rowid DESC"),
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if latest_run_id is None:
                    return ()
                issue_rows = conn.execute(
                    select(
                        case_issue_snapshots_table.c.issue_code,
                        case_issue_snapshots_table.c.status,
                    )
                    .where(
                        and_(
                            case_issue_snapshots_table.c.case_id == case_id,
                            case_issue_snapshots_table.c.run_id == str(latest_run_id),
                        )
                    )
                    .order_by(text("rowid ASC"))
                ).all()
                candidates: list[CandidateIssue] = []
                seen: set[IssueCode] = set()
                for issue_code_raw, status_raw in issue_rows:
                    if str(status_raw) == "RESOLVED_OUT":
                        continue
                    try:
                        code = IssueCode(str(issue_code_raw))
                    except ValueError:
                        continue
                    if code not in seen:
                        seen.add(code)
                        candidates.append(CandidateIssue(issue_code=code))
                return tuple(candidates)
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load latest candidate issues") from exc
        finally:
            engine.dispose()

    def load_source_texts_by_ref(
        self, case_id: str, *, owner_id: str | None = None
    ) -> dict[str, str]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                rows = conn.execute(
                    select(messages_table.c.metadata_json, messages_table.c.content)
                    .join(
                        case_conversations_table,
                        messages_table.c.conversation_id
                        == case_conversations_table.c.conversation_id,
                    )
                    .where(
                        and_(
                            case_conversations_table.c.case_id == case_id,
                            messages_table.c.role == "user",
                        )
                    )
                    .order_by(messages_table.c.created_at.asc())
                ).all()
                mapping: dict[str, str] = {}
                for raw_meta, content in rows:
                    try:
                        parsed = json.loads(str(raw_meta))
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict):
                        ref = parsed.get("source_ref")
                        if isinstance(ref, str) and ref:
                            mapping[ref] = str(content)
                return mapping
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load case source texts") from exc
        finally:
            engine.dispose()

    def register_document(
        self,
        case_id: str,
        document: CaseDocumentRecord,
        *,
        owner_id: str | None = None,
    ) -> CaseDocumentRecord:
        if document.case_id != case_id:
            raise CaseValidationError("document.case_id must match case_id")
        effective_owner = self._require_valid_owner_for_write(
            owner_id if owner_id is not None else document.owner_id
        )
        normalized_doc = document.model_copy(
            update={"owner_id": effective_owner if document.owner_id is None else document.owner_id}
        )
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                conn.execute(
                    insert(case_documents_table).values(
                        id=normalized_doc.id,
                        case_id=normalized_doc.case_id,
                        owner_id=normalized_doc.owner_id,
                        stored_filename=normalized_doc.stored_filename,
                        display_name_sanitized=normalized_doc.display_name_sanitized,
                        media_type=normalized_doc.media_type,
                        compressed_size_bytes=normalized_doc.compressed_size_bytes,
                        expanded_size_bytes=normalized_doc.expanded_size_bytes,
                        sha256=normalized_doc.sha256,
                        extraction_quality=normalized_doc.extraction_quality,
                        retention_expires_at=normalized_doc.retention_expires_at,
                        created_at=normalized_doc.created_at,
                    )
                )
                return normalized_doc
        except (CaseNotFoundError, CaseOwnershipError, CaseValidationError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError, IntegrityError) as exc:
            raise CaseRepositoryError("failed to register case document") from exc
        finally:
            engine.dispose()

    def list_documents(
        self, case_id: str, *, owner_id: str | None = None
    ) -> list[CaseDocumentRecord]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                rows = (
                    conn.execute(
                        select(case_documents_table)
                        .where(case_documents_table.c.case_id == case_id)
                        .order_by(case_documents_table.c.created_at.asc())
                    )
                    .mappings()
                    .all()
                )
                return [_row_to_document(row) for row in rows]
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to list case documents") from exc
        finally:
            engine.dispose()

    def get_document(
        self, case_id: str, document_id: str, *, owner_id: str | None = None
    ) -> CaseDocumentRecord:
        """Fetch one persisted document metadata record belonging to case_id."""
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                row = (
                    conn.execute(
                        select(case_documents_table).where(
                            and_(
                                case_documents_table.c.case_id == case_id,
                                case_documents_table.c.id == document_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise CaseNotFoundError(f"document {document_id} not found")
                return _row_to_document(row)
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to load case document") from exc
        finally:
            engine.dispose()

    def delete_document(
        self, case_id: str, document_id: str, *, owner_id: str | None = None
    ) -> DocumentDeleteResult:
        """Delete one case document row and invoke post-commit physical attachment cleanup."""
        engine = self._run_with_engine()
        target_doc: CaseDocumentRecord | None = None
        deleted = False
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                row = (
                    conn.execute(
                        select(case_documents_table).where(
                            and_(
                                case_documents_table.c.case_id == case_id,
                                case_documents_table.c.id == document_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return DocumentDeleteResult(
                        case_id=case_id,
                        document_id=document_id,
                        deleted=False,
                        attachment_cleaned=False,
                    )
                target_doc = _row_to_document(row)
                result = conn.execute(
                    delete(case_documents_table).where(
                        and_(
                            case_documents_table.c.case_id == case_id,
                            case_documents_table.c.id == document_id,
                        )
                    )
                )
                deleted = bool(result.rowcount)
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to delete case document") from exc
        finally:
            engine.dispose()

        if not deleted or target_doc is None:
            return DocumentDeleteResult(
                case_id=case_id,
                document_id=document_id,
                deleted=False,
                attachment_cleaned=False,
            )

        cleaned = True
        if self.attachment_cleanup_hook is not None:
            try:
                failed_ids = list(self.attachment_cleanup_hook.delete_attachments([target_doc]))
                cleaned = target_doc.id not in failed_ids
            except Exception as exc:
                structlog.get_logger(__name__).warning(
                    "document_attachment_cleanup_failed",
                    case_id=case_id,
                    document_id=document_id,
                    exception_type=type(exc).__name__,
                )
                cleaned = False
        return DocumentDeleteResult(
            case_id=case_id,
            document_id=document_id,
            deleted=True,
            attachment_cleaned=cleaned,
        )

    def purge_expired_documents(self, *, now_iso: str | None = None) -> list[str]:
        """Remove documents past retention_expires_at and invoke attachment cleanup hook."""
        cutoff = now_iso or _now()
        engine = self._run_with_engine()
        expired_docs: list[CaseDocumentRecord] = []
        try:
            with engine.begin() as conn:
                rows = (
                    conn.execute(
                        select(case_documents_table).where(
                            and_(
                                case_documents_table.c.retention_expires_at.is_not(None),
                                case_documents_table.c.retention_expires_at <= cutoff,
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                expired_docs = [_row_to_document(item) for item in rows]
                if expired_docs:
                    conn.execute(
                        delete(case_documents_table).where(
                            case_documents_table.c.id.in_([doc.id for doc in expired_docs])
                        )
                    )
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to purge expired case documents") from exc
        finally:
            engine.dispose()

        if expired_docs and self.attachment_cleanup_hook is not None:
            try:
                self.attachment_cleanup_hook.delete_attachments(expired_docs)
            except Exception as exc:
                structlog.get_logger(__name__).warning(
                    "expired_attachment_cleanup_failed",
                    expired_count=len(expired_docs),
                    exception_type=type(exc).__name__,
                )
        return [doc.id for doc in expired_docs]

    def record_event(
        self,
        case_id: str,
        event_record: CaseEventRecord,
        *,
        owner_id: str | None = None,
    ) -> CaseEventRecord:
        if event_record.case_id != case_id:
            raise CaseValidationError("event.case_id must match case_id")
        engine = self._run_with_engine()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                conn.execute(
                    insert(case_events_table).values(
                        id=event_record.id,
                        case_id=event_record.case_id,
                        event_type=event_record.event_type,
                        date_value=event_record.date_value,
                        date_precision=event_record.date_precision,
                        source_ref=event_record.source_ref,
                        assertion_mode=event_record.assertion_mode.value,
                        verification_status=event_record.verification_status.value,
                        conflict_group_id=event_record.conflict_group_id,
                        created_at=event_record.created_at,
                    )
                )
                return event_record
        except (CaseNotFoundError, CaseOwnershipError, CaseValidationError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError, IntegrityError) as exc:
            raise CaseRepositoryError("failed to record case event") from exc
        finally:
            engine.dispose()

    def list_events(self, case_id: str, *, owner_id: str | None = None) -> list[CaseEventRecord]:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                rows = (
                    conn.execute(
                        select(case_events_table)
                        .where(case_events_table.c.case_id == case_id)
                        .order_by(case_events_table.c.created_at.asc(), text("rowid ASC"))
                    )
                    .mappings()
                    .all()
                )
                return [_row_to_event(row) for row in rows]
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to list case events") from exc
        finally:
            engine.dispose()

    def sync_case_events(
        self,
        case_id: str,
        events: Sequence[CaseEvent],
        *,
        owner_id: str | None = None,
    ) -> list[CaseEventRecord]:
        """Append new timeline events idempotently without overwriting prior records."""
        engine = self._run_with_engine()
        now = _now()
        try:
            with engine.begin() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                existing_rows = (
                    conn.execute(
                        select(case_events_table)
                        .where(case_events_table.c.case_id == case_id)
                        .order_by(case_events_table.c.created_at.asc(), text("rowid ASC"))
                    )
                    .mappings()
                    .all()
                )
                existing_records = [_row_to_event(row) for row in existing_rows]
                seen_signatures = {
                    (
                        rec.event_type,
                        rec.date_value,
                        rec.date_precision,
                        rec.source_ref,
                    )
                    for rec in existing_records
                }
                to_insert: list[dict[str, Any]] = []
                for ev in events:
                    sig = (
                        ev.event_type.value,
                        ev.date_value,
                        ev.date_precision.value,
                        ev.source_ref,
                    )
                    if sig in seen_signatures:
                        continue
                    seen_signatures.add(sig)
                    to_insert.append(
                        {
                            "id": str(uuid.uuid4()),
                            "case_id": case_id,
                            "event_type": ev.event_type.value,
                            "date_value": ev.date_value,
                            "date_precision": ev.date_precision.value,
                            "source_ref": ev.source_ref,
                            "assertion_mode": ev.assertion_mode.value,
                            "verification_status": ev.verification_status.value,
                            "conflict_group_id": ev.conflict_group_id,
                            "created_at": now,
                        }
                    )
                if to_insert:
                    conn.execute(insert(case_events_table), to_insert)
                    conn.execute(
                        update(cases_table)
                        .where(cases_table.c.id == case_id)
                        .values(updated_at=now)
                    )
                    for row_dict in to_insert:
                        existing_records.append(
                            CaseEventRecord(
                                id=str(row_dict["id"]),
                                case_id=case_id,
                                event_type=str(row_dict["event_type"]),
                                date_value=str(row_dict["date_value"]),
                                date_precision=row_dict["date_precision"],
                                source_ref=str(row_dict["source_ref"]),
                                assertion_mode=AssertionMode(str(row_dict["assertion_mode"])),
                                verification_status=FactRevisionVerificationStatus(
                                    str(row_dict["verification_status"])
                                ),
                                conflict_group_id=row_dict["conflict_group_id"],
                                created_at=now,
                            )
                        )
                return existing_records
        except (CaseNotFoundError, CaseOwnershipError, CaseValidationError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError, IntegrityError) as exc:
            raise CaseRepositoryError("failed to sync case events") from exc
        finally:
            engine.dispose()

    def get_case_timeline(
        self, case_id: str, *, owner_id: str | None = None
    ) -> CaseTimelineResponse:
        """Reconstruct a conflict-preserving timeline from stored events and active revisions."""
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                self._load_authorized_case_row(conn, case_id, owner_id)
                event_rows = (
                    conn.execute(
                        select(case_events_table)
                        .where(case_events_table.c.case_id == case_id)
                        .order_by(case_events_table.c.created_at.asc(), text("rowid ASC"))
                    )
                    .mappings()
                    .all()
                )
                revisions = self._load_revisions(conn, case_id)

            stored_records = [_row_to_event(item) for item in event_rows]
            domain_events: list[CaseEvent] = []
            record_by_sig: dict[tuple[str, str, str, str], CaseEventRecord] = {}
            for idx, rec in enumerate(stored_records, start=1):
                sig = (rec.event_type, rec.date_value, rec.date_precision, rec.source_ref)
                record_by_sig[sig] = rec
                src_type = (
                    FactRevisionSourceType.USER_DOCUMENT
                    if rec.source_ref.startswith("user_document:")
                    else FactRevisionSourceType.USER_MESSAGE
                )
                domain_events.append(
                    CaseEvent(
                        event_id=f"EVT-DB-{idx:03d}",
                        event_type=CaseEventType(rec.event_type),
                        date_value=rec.date_value,
                        date_precision=DatePrecision(rec.date_precision),
                        source_type=src_type,
                        source_ref=rec.source_ref,
                        source_span=SourceSpan(
                            start_offset=0,
                            end_offset=len(rec.date_value),
                            text=rec.date_value,
                        ),
                        assertion_mode=rec.assertion_mode,
                        verification_status=(
                            FactRevisionVerificationStatus.DISPUTED
                            if rec.conflict_group_id is not None
                            else rec.verification_status
                        ),
                        conflict_group_id=rec.conflict_group_id,
                    )
                )

            rev_timeline = build_timeline_from_revisions(revisions)
            next_idx = len(domain_events) + 1
            for rev_ev in rev_timeline.events:
                sig = (
                    rev_ev.event_type.value,
                    rev_ev.date_value,
                    rev_ev.date_precision.value,
                    rev_ev.source_ref,
                )
                if sig not in record_by_sig:
                    domain_events.append(
                        rev_ev.model_copy(update={"event_id": f"EVT-REV-{next_idx:03d}"})
                    )
                    next_idx += 1

            merged_timeline = build_timeline_from_events(domain_events)
            fallback_now = _now()
            out_records: list[CaseEventRecord] = []
            domain_id_to_out_id: dict[str, str] = {}
            for ev in merged_timeline.events:
                sig = (
                    ev.event_type.value,
                    ev.date_value,
                    ev.date_precision.value,
                    ev.source_ref,
                )
                matched_rec = record_by_sig.get(sig)
                out_id = matched_rec.id if matched_rec is not None else ev.event_id
                domain_id_to_out_id[ev.event_id] = out_id
                out_records.append(
                    CaseEventRecord(
                        id=out_id,
                        case_id=case_id,
                        event_type=ev.event_type.value,
                        date_value=ev.date_value,
                        date_precision=ev.date_precision.value,
                        source_ref=ev.source_ref,
                        assertion_mode=ev.assertion_mode,
                        verification_status=ev.verification_status,
                        conflict_group_id=ev.conflict_group_id,
                        created_at=matched_rec.created_at
                        if matched_rec is not None
                        else fallback_now,
                    )
                )

            return CaseTimelineResponse(
                case_id=case_id,
                events=out_records,
                conflicts=[
                    TemporalConflictResponse(
                        conflict_group_id=c.conflict_group_id,
                        conflict_kind=c.conflict_kind.value,
                        event_ids=[domain_id_to_out_id.get(eid, eid) for eid in c.event_ids],
                        event_types=[et.value for et in c.event_types],
                        reason_vi=c.reason_vi,
                        affected_fact_keys=list(c.affected_fact_keys),
                        blocks_calculator=c.blocks_calculator,
                    )
                    for c in merged_timeline.conflicts
                ],
                calculator_ready_dates={
                    et.value: d.isoformat()
                    for et, d in merged_timeline.calculator_ready_dates.items()
                },
                blocked_event_types=[
                    g.event_type.value for g in merged_timeline.blocked_event_gates
                ],
            )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError, ValueError) as exc:
            raise CaseRepositoryError("failed to inspect case timeline") from exc
        finally:
            engine.dispose()

    def get_case_detail(self, case_id: str, *, owner_id: str | None = None) -> CaseDetailResponse:
        engine = self._run_with_engine()
        try:
            with engine.connect() as conn:
                row = self._load_authorized_case_row(conn, case_id, owner_id)
                conv_ids = self._conversation_ids_for_case(conn, case_id)
                revisions = self._load_revisions(conn, case_id)
                active_facts = compute_active_revisions(revisions)
                open_conflicts = [
                    group for group in summarize_conflict_groups(revisions) if not group.resolved
                ]
                run_rows = (
                    conn.execute(
                        select(case_analysis_runs_table)
                        .where(case_analysis_runs_table.c.case_id == case_id)
                        .order_by(
                            desc(case_analysis_runs_table.c.created_at),
                            text("rowid DESC"),
                        )
                        .limit(20)
                    )
                    .mappings()
                    .all()
                )
                runs = [
                    CaseAnalysisRunResponse(
                        id=str(item["id"]),
                        case_id=str(item["case_id"]),
                        request_id=str(item["request_id"]),
                        status=str(item["status"]),
                        asked_fact_keys=list(json.loads(str(item["asked_fact_keys_json"]))),
                        summary=dict(json.loads(str(item["summary_json"]))),
                        created_at=str(item["created_at"]),
                    )
                    for item in run_rows
                ]
                latest_snapshots: list[CaseIssueSnapshotResponse] = []
                if runs:
                    snap_rows = (
                        conn.execute(
                            select(case_issue_snapshots_table)
                            .where(
                                and_(
                                    case_issue_snapshots_table.c.case_id == case_id,
                                    case_issue_snapshots_table.c.run_id == runs[0].id,
                                )
                            )
                            .order_by(text("rowid ASC"))
                        )
                        .mappings()
                        .all()
                    )
                    latest_snapshots = [
                        CaseIssueSnapshotResponse(
                            id=str(item["id"]),
                            case_id=str(item["case_id"]),
                            run_id=str(item["run_id"]),
                            issue_code=str(item["issue_code"]),
                            status=item["status"],
                            payload=dict(json.loads(str(item["payload_json"]))),
                            created_at=str(item["created_at"]),
                        )
                        for item in snap_rows
                    ]
                doc_rows = (
                    conn.execute(
                        select(case_documents_table)
                        .where(case_documents_table.c.case_id == case_id)
                        .order_by(case_documents_table.c.created_at.asc())
                    )
                    .mappings()
                    .all()
                )
                event_rows = (
                    conn.execute(
                        select(case_events_table)
                        .where(case_events_table.c.case_id == case_id)
                        .order_by(case_events_table.c.created_at.asc())
                    )
                    .mappings()
                    .all()
                )
                return CaseDetailResponse(
                    case=CaseResponse(
                        id=str(row["id"]),
                        owner_id=str(row["owner_id"]) if row["owner_id"] is not None else None,
                        title=str(row["title"]),
                        status=CaseStatus(str(row["status"])),
                        created_at=str(row["created_at"]),
                        updated_at=str(row["updated_at"]),
                        conversation_ids=conv_ids,
                    ),
                    active_facts=[
                        CaseFactRevisionResponse.from_domain(rev) for rev in active_facts
                    ],
                    revision_history=[
                        CaseFactRevisionResponse.from_domain(rev) for rev in revisions
                    ],
                    open_conflicts=[
                        FactConflictGroupResponse.from_domain(group) for group in open_conflicts
                    ],
                    latest_issue_snapshots=latest_snapshots,
                    recent_runs=runs,
                    documents=[_row_to_document(item) for item in doc_rows],
                    events=[_row_to_event(item) for item in event_rows],
                )
        except (CaseNotFoundError, CaseOwnershipError):
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to inspect case detail") from exc
        finally:
            engine.dispose()

    def delete_case(self, case_id: str, *, owner_id: str | None = None) -> CaseDeleteResult:
        engine = self._run_with_engine()
        docs_to_clean: list[CaseDocumentRecord] = []
        deleted = False
        try:
            with engine.begin() as conn:
                row = (
                    conn.execute(
                        select(cases_table.c.id, cases_table.c.owner_id).where(
                            cases_table.c.id == case_id
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return CaseDeleteResult(case_id=case_id, deleted=False)
                self._authorize_owner(
                    str(row["owner_id"]) if row["owner_id"] is not None else None,
                    owner_id,
                )
                doc_rows = (
                    conn.execute(
                        select(case_documents_table).where(
                            case_documents_table.c.case_id == case_id
                        )
                    )
                    .mappings()
                    .all()
                )
                docs_to_clean = [_row_to_document(item) for item in doc_rows]
                result = conn.execute(delete(cases_table).where(cases_table.c.id == case_id))
                deleted = bool(result.rowcount)
        except CaseOwnershipError:
            raise
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to delete case") from exc
        finally:
            engine.dispose()

        if not deleted:
            return CaseDeleteResult(case_id=case_id, deleted=False)

        failed_ids: list[str] = []
        if docs_to_clean and self.attachment_cleanup_hook is not None:
            try:
                failed_ids = list(self.attachment_cleanup_hook.delete_attachments(docs_to_clean))
            except Exception as exc:
                structlog.get_logger(__name__).warning(
                    "case_attachment_cleanup_failed",
                    case_id=case_id,
                    exception_type=type(exc).__name__,
                )
                failed_ids = [doc.id for doc in docs_to_clean]
        failed_set = set(failed_ids)
        cleaned_ids = [doc.id for doc in docs_to_clean if doc.id not in failed_set]
        return CaseDeleteResult(
            case_id=case_id,
            deleted=True,
            cleaned_document_ids=cleaned_ids,
            failed_document_ids=failed_ids,
        )

    def count_orphans(self) -> dict[str, int]:
        """Count orphaned child rows across every Week-9 foreign-key table."""
        engine = self._run_with_engine()
        queries = {
            "case_conversations": (
                "SELECT COUNT(*) FROM case_conversations cc "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = cc.case_id) "
                "OR NOT EXISTS (SELECT 1 FROM conversations v WHERE v.id = cc.conversation_id)"
            ),
            "case_fact_revisions": (
                "SELECT COUNT(*) FROM case_fact_revisions r "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = r.case_id) "
                "OR (r.supersedes_revision_id IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM case_fact_revisions p "
                "WHERE p.revision_id = r.supersedes_revision_id))"
            ),
            "case_analysis_runs": (
                "SELECT COUNT(*) FROM case_analysis_runs r "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = r.case_id)"
            ),
            "case_issue_snapshots": (
                "SELECT COUNT(*) FROM case_issue_snapshots s "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = s.case_id) "
                "OR NOT EXISTS (SELECT 1 FROM case_analysis_runs r WHERE r.id = s.run_id)"
            ),
            "case_events": (
                "SELECT COUNT(*) FROM case_events e "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = e.case_id)"
            ),
            "case_documents": (
                "SELECT COUNT(*) FROM case_documents d "
                "WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.id = d.case_id)"
            ),
        }
        try:
            with engine.connect() as conn:
                return {
                    table_name: int(conn.execute(text(sql)).scalar_one())
                    for table_name, sql in queries.items()
                }
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise CaseRepositoryError("failed to inspect case orphan counts") from exc
        finally:
            engine.dispose()


def extract_fact_values_map(revisions: Sequence[CaseFactRevision]) -> dict[str, NormalizedValue]:
    """Return active normalized values keyed by ``fact_key`` when unambiguous."""
    values: dict[str, NormalizedValue] = {}
    for rev in compute_active_revisions(revisions):
        if rev.fact_key not in values:
            values[rev.fact_key] = rev.normalized_value
    return values
