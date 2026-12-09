"""Offline unit tests for SQLAlchemy CaseRepository CRUD, trigger, cascade, and ownership."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from vietnamese_labor_law_assistant.api.case_models import (
    CaseDocumentRecord,
    CaseEventRecord,
)
from vietnamese_labor_law_assistant.api.case_repository import (
    CaseNotFoundError,
    CaseOwnershipError,
    CaseRepository,
    CaseRepositoryError,
    CaseValidationError,
    extract_fact_values_map,
)
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.db_schema import create_sqlite_engine
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseStatus,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
    IncomingCaseFact,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseEvent,
    CaseEventType,
    DatePrecision,
    TemporalConflictKind,
)


def _fact(
    *,
    fact_id: str = "CF-1",
    fact_key: str = "CONTRACT_TYPE",
    fact_type: str = "ENUM",
    raw_value: str = "không xác định thời hạn",
    normalized_value: NormalizedValue = "INDEFINITE",
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE,
    source_ref: str = "user_message:r1",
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


def test_case_repository_crud_trigger_cascade_and_hooks(tmp_path: Path) -> None:
    db_path = tmp_path / "repo.sqlite3"
    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    conv1 = conv_repo.create_conversation("C1")
    conv2 = conv_repo.create_conversation("C2")
    conv_repo.add_message(
        conv1["id"], "user", "Hợp đồng không xác định thời hạn", {"source_ref": "user_message:r1"}
    )
    conv_repo.add_message(
        conv2["id"], "user", "Bắt đầu 2024-03-01", {"source_ref": "user_message:r2"}
    )

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    stored = "22222222-2222-4222-8222-222222222222.docx"
    file_path = upload_dir / stored
    file_path.write_bytes(b"mock-docx")

    class _Cleanup:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.called_with: list[str] = []

        def delete_attachments(self, documents: Sequence[CaseDocumentRecord]) -> tuple[str, ...]:
            for doc in documents:
                self.called_with.append(doc.id)
                if self.fail:
                    raise OSError("disk busy")
                (upload_dir / doc.stored_filename).unlink(missing_ok=True)
            return ()

    hook = _Cleanup()
    repo = CaseRepository(db_path, attachment_cleanup_hook=hook)
    case = repo.create_case("Case Title", conversation_id=conv1["id"])
    repo.link_conversation(case.id, conv2["id"])
    repo.link_conversation(case.id, conv2["id"])  # idempotent

    # 5-revision chain plus runs, snapshots, event, and document.
    for idx in range(5):
        repo.append_fact_revisions(
            case.id,
            [_fact(raw_value="không xác định thời hạn", source_ref=f"user_message:rev-{idx}")],
        )
    repo.append_fact_revisions(
        case.id,
        [
            _fact(
                fact_id="CF-2",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2024-03-01",
                normalized_value="2024-03-01",
                source_ref="user_message:r2",
            )
        ],
    )
    assert extract_fact_values_map(repo.list_fact_revisions(case.id, active_only=True)) == {
        "CONTRACT_TYPE": "INDEFINITE",
        "CONTRACT_START_DATE": "2024-03-01",
    }

    # SQLite BEFORE UPDATE trigger must reject in-place mutation of case_fact_revisions.
    engine = create_sqlite_engine(db_path)
    try:
        with engine.begin() as conn:
            with pytest.raises(IntegrityError, match="append-only"):
                conn.execute(
                    text("UPDATE case_fact_revisions SET raw_value='edited' WHERE case_id=:cid"),
                    {"cid": case.id},
                )
    finally:
        engine.dispose()

    repo.update_case_status(case.id, CaseStatus.CLARIFYING)
    repo.record_analysis_run(
        case.id,
        request_id="req-1",
        status="CLARIFICATION_REQUIRED",
        asked_fact_keys=["EMPLOYEE_ROLE"],
        summary={"status": "CLARIFICATION_REQUIRED"},
        issue_snapshots=[
            {"issue_code": "CONTRACT_TERM", "status": "ACTIVE"},
            {"issue_code": "EMPLOYEE_UNILATERAL_TERMINATION", "status": "RESOLVED_OUT"},
        ],
        case_status=CaseStatus.CLARIFYING,
    )
    assert repo.list_asked_fact_keys(case.id) == frozenset({"EMPLOYEE_ROLE"})
    assert repo.latest_candidate_issues(case.id) == (
        CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
    )
    assert set(repo.load_source_texts_by_ref(case.id)) == {
        "user_message:r1",
        "user_message:r2",
    }

    repo.record_event(
        case.id,
        CaseEventRecord(
            id="ev-1",
            case_id=case.id,
            event_type="CONTRACT_START",
            date_value="2024-03-01",
            date_precision="EXACT",
            source_ref="user_message:r2",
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
            stored_filename=stored,
            display_name_sanitized="contract.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            compressed_size_bytes=9,
            expanded_size_bytes=9,
            sha256="b" * 64,
            extraction_quality="HIGH_TEXT",
            created_at="2026-12-07T00:00:00+00:00",
        ),
    )
    detail = repo.get_case_detail(case.id)
    assert len(detail.revision_history) == 6
    assert len(detail.active_facts) == 2
    assert len(detail.documents) == 1
    assert len(detail.events) == 1
    assert repo.list_cases(status=CaseStatus.CLARIFYING)[0].id == case.id

    # Cascade delete removes 5-revision chain + child tables without triggering BEFORE UPDATE.
    deleted = repo.delete_case(case.id)
    assert deleted.deleted is True
    assert deleted.cleaned_document_ids == ["doc-1"]
    assert not file_path.exists()
    assert sum(repo.count_orphans().values()) == 0
    assert len(conv_repo.messages(conv1["id"])) == 1
    assert not repo.delete_case("missing").deleted

    # Failing cleanup hook keeps DB delete intact and reports failed_document_ids.
    c2 = repo.create_case("Failing cleanup")
    doc_fail = CaseDocumentRecord(
        id="doc-fail",
        case_id=c2.id,
        stored_filename=stored,
        display_name_sanitized="contract.docx",
        media_type="application/octet-stream",
        compressed_size_bytes=1,
        expanded_size_bytes=1,
        sha256="c" * 64,
        extraction_quality="OK",
        created_at="2026-12-07T00:00:00+00:00",
    )
    file_path.write_bytes(b"still-here")
    failing_repo = CaseRepository(db_path, attachment_cleanup_hook=_Cleanup(fail=True))
    failing_repo.register_document(c2.id, doc_fail)
    res_fail = failing_repo.delete_case(c2.id)
    assert res_fail.deleted is True
    assert res_fail.failed_document_ids == ["doc-fail"]
    assert file_path.exists()


def test_case_repository_validation_ownership_and_error_paths(tmp_path: Path) -> None:
    db_path = tmp_path / "public.sqlite3"
    repo = CaseRepository(db_path, deployment_profile="public")
    repo.initialize()

    with pytest.raises(CaseValidationError):
        repo.create_case("   ", owner_id="u1")
    with pytest.raises(CaseValidationError):
        repo.list_cases(limit=0, owner_id="u1")
    with pytest.raises(CaseOwnershipError):
        repo.create_case("Missing owner")
    with pytest.raises(CaseNotFoundError):
        repo.create_case("Missing conv", owner_id="u1", conversation_id="missing-conv")
    with pytest.raises(CaseNotFoundError):
        repo.get_case("missing", owner_id="u1")

    owned = repo.create_case("Owner A Case", owner_id="owner-a")
    with pytest.raises(CaseOwnershipError):
        repo.get_case(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.delete_case(owned.id, owner_id="owner-b")
    with pytest.raises(CaseValidationError):
        repo.register_document(
            owned.id,
            CaseDocumentRecord(
                id="d1",
                case_id="other-case",
                stored_filename="33333333-3333-4333-8333-333333333333.pdf",
                display_name_sanitized="x.pdf",
                media_type="application/pdf",
                compressed_size_bytes=1,
                expanded_size_bytes=1,
                sha256="d" * 64,
                extraction_quality="HIGH_TEXT",
                created_at="2026-12-07T00:00:00+00:00",
            ),
            owner_id="owner-a",
        )

    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")
    with pytest.raises(CaseRepositoryError):
        CaseRepository(blocker / "db.sqlite3").initialize()

    # Local profile enforces ownership isolation whenever both row and caller carry distinct owners.
    local_db = tmp_path / "local_auth.sqlite3"
    local_repo = CaseRepository(local_db)
    local_repo.initialize()
    local_case = local_repo.create_case("Local owned", owner_id="u1")
    with pytest.raises(CaseOwnershipError):
        local_repo.get_case(local_case.id, owner_id="u2")

    # Public profile filters list_cases by owner and guards conversation lookups.
    owned_conv = ConversationRepository(db_path).create_conversation(title="Owned conv")
    repo.link_conversation(owned.id, str(owned_conv["id"]), owner_id="owner-a")
    assert [c.id for c in repo.list_cases(owner_id="owner-a")] == [owned.id]
    assert repo.find_case_for_conversation("no-such-conv", owner_id="owner-a") is None
    with pytest.raises(CaseOwnershipError):
        repo.find_case_for_conversation(str(owned_conv["id"]), owner_id="owner-b")

    # Cross-method ownership, validation, not-found, and snapshot fallback branches.
    assert repo.latest_candidate_issues(owned.id, owner_id="owner-a") == ()
    with pytest.raises(CaseNotFoundError):
        repo.update_case_status("missing-case", CaseStatus.CLARIFYING, owner_id="owner-a")
    with pytest.raises(CaseNotFoundError):
        repo.link_conversation("missing-case", str(owned_conv["id"]), owner_id="owner-a")
    with pytest.raises(CaseOwnershipError):
        repo.list_fact_revisions(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.append_fact_revisions(owned.id, [_fact()], owner_id="owner-b")
    with pytest.raises(CaseValidationError):
        repo.append_fact_revisions(
            owned.id,
            [_fact(fact_id="CF-BAD")],
            explicit_correction=True,
            target_supersedes_revision_id="nonexistent-rev",
            owner_id="owner-a",
        )
    with pytest.raises(CaseOwnershipError):
        repo.record_analysis_run(
            owned.id,
            request_id="req-bad",
            status="CLARIFICATION_REQUIRED",
            asked_fact_keys=("NOTICE_DAYS",),
            summary={},
            owner_id="owner-b",
        )
    with pytest.raises(CaseOwnershipError):
        repo.list_asked_fact_keys(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.latest_candidate_issues(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.load_source_texts_by_ref(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.list_documents(owned.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.get_case_detail(owned.id, owner_id="owner-b")

    bad_event = CaseEventRecord(
        id="ev-bad",
        case_id="other-case",
        event_type="CONTRACT_SIGNED",
        date_value="2025-01-01",
        date_precision="EXACT",
        source_ref="user_message:r1",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactRevisionVerificationStatus.UNVERIFIED,
        created_at="2026-12-07T00:00:00+00:00",
    )
    with pytest.raises(CaseValidationError):
        repo.record_event(owned.id, bad_event, owner_id="owner-a")
    with pytest.raises(CaseNotFoundError):
        repo.record_event(
            "missing-case",
            bad_event.model_copy(update={"case_id": "missing-case"}),
            owner_id="owner-a",
        )

    doc_ok = CaseDocumentRecord(
        id="doc-ok",
        case_id=owned.id,
        owner_id="owner-a",
        stored_filename="44444444-4444-4444-8444-444444444444.pdf",
        display_name_sanitized="ok.pdf",
        media_type="application/pdf",
        compressed_size_bytes=1,
        expanded_size_bytes=1,
        sha256="e" * 64,
        extraction_quality="HIGH_TEXT",
        created_at="2026-12-07T00:00:00+00:00",
    )
    repo.register_document(owned.id, doc_ok, owner_id="owner-a")
    assert [d.id for d in repo.list_documents(owned.id, owner_id="owner-a")] == ["doc-ok"]

    # Clarifying streak stops at the most recent non-clarifying run; unknown issue_code is ignored.
    repo.record_analysis_run(
        owned.id,
        request_id="req-old",
        status="CLARIFICATION_REQUIRED",
        asked_fact_keys=("OLD_KEY",),
        summary={},
        owner_id="owner-a",
    )
    repo.record_analysis_run(
        owned.id,
        request_id="req-mid",
        status="READY_FOR_APPLICATION",
        asked_fact_keys=("MID_KEY",),
        summary={},
        owner_id="owner-a",
    )
    repo.record_analysis_run(
        owned.id,
        request_id="req-new",
        status="CLARIFICATION_REQUIRED",
        asked_fact_keys=("NEW_KEY",),
        summary={},
        issue_snapshots=[
            {"issue_code": "UNKNOWN_LEGACY_CODE", "status": "ACTIVE", "payload": {}},
            {
                "issue_code": IssueCode.EMPLOYEE_UNILATERAL_TERMINATION.value,
                "status": "ACTIVE",
            },
        ],
        owner_id="owner-a",
    )
    assert repo.list_asked_fact_keys(owned.id, owner_id="owner-a") == frozenset({"NEW_KEY"})
    assert [
        item.issue_code for item in repo.latest_candidate_issues(owned.id, owner_id="owner-a")
    ] == [IssueCode.EMPLOYEE_UNILATERAL_TERMINATION]

    # Malformed metadata_json in linked user messages is skipped safely when loading source texts.
    engine = create_sqlite_engine(db_path)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO messages "
                    "(id, conversation_id, role, content, created_at, metadata_json) "
                    "VALUES (:id, :cid, 'user', :content, :ts, :meta)"
                ),
                {
                    "id": "m-bad-json",
                    "cid": str(owned_conv["id"]),
                    "content": "corrupt metadata turn",
                    "ts": "2026-12-07T00:01:00+00:00",
                    "meta": "{not-json",
                },
            )
    finally:
        engine.dispose()
    assert repo.load_source_texts_by_ref(owned.id, owner_id="owner-a") == {}


def test_case_repository_wraps_sqlite_errors_on_uninitialized_db(tmp_path: Path) -> None:
    empty_db = tmp_path / "uninitialized.sqlite3"
    empty_db.write_bytes(b"")
    repo = CaseRepository(empty_db)

    with pytest.raises(CaseRepositoryError):
        repo.create_case("No schema")
    with pytest.raises(CaseRepositoryError):
        repo.get_case("c1")
    with pytest.raises(CaseRepositoryError):
        repo.list_cases()
    with pytest.raises(CaseRepositoryError):
        repo.update_case_status("c1", CaseStatus.CLARIFYING)
    with pytest.raises(CaseRepositoryError):
        repo.link_conversation("c1", "conv-1")
    with pytest.raises(CaseRepositoryError):
        repo.find_case_for_conversation("conv-1")
    with pytest.raises(CaseRepositoryError):
        repo.list_fact_revisions("c1")
    with pytest.raises(CaseRepositoryError):
        repo.append_fact_revisions("c1", [_fact()])
    with pytest.raises(CaseRepositoryError):
        repo.record_analysis_run(
            "c1", request_id="r1", status="READY", asked_fact_keys=(), summary={}
        )
    with pytest.raises(CaseRepositoryError):
        repo.list_asked_fact_keys("c1")
    with pytest.raises(CaseRepositoryError):
        repo.latest_candidate_issues("c1")
    with pytest.raises(CaseRepositoryError):
        repo.load_source_texts_by_ref("c1")
    with pytest.raises(CaseRepositoryError):
        repo.register_document(
            "c1",
            CaseDocumentRecord(
                id="d1",
                case_id="c1",
                stored_filename="55555555-5555-4555-8555-555555555555.pdf",
                display_name_sanitized="d.pdf",
                media_type="application/pdf",
                compressed_size_bytes=1,
                expanded_size_bytes=1,
                sha256="f" * 64,
                extraction_quality="OK",
                created_at="2026-12-07T00:00:00+00:00",
            ),
        )
    with pytest.raises(CaseRepositoryError):
        repo.list_documents("c1")
    with pytest.raises(CaseRepositoryError):
        repo.record_event(
            "c1",
            CaseEventRecord(
                id="ev-1",
                case_id="c1",
                event_type="CONTRACT_SIGNED",
                date_value="2025-01-01",
                date_precision="EXACT",
                source_ref="user_message:r1",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=FactRevisionVerificationStatus.UNVERIFIED,
                created_at="2026-12-07T00:00:00+00:00",
            ),
        )
    with pytest.raises(CaseRepositoryError):
        repo.get_case_detail("c1")
    with pytest.raises(CaseRepositoryError):
        repo.delete_case("c1")
    with pytest.raises(CaseRepositoryError):
        repo.count_orphans()
    with pytest.raises(CaseRepositoryError):
        repo.list_events("c1")
    with pytest.raises(CaseRepositoryError):
        repo.sync_case_events("c1", [])
    with pytest.raises(CaseRepositoryError):
        repo.get_case_timeline("c1")


def test_case_repository_sync_case_events_and_timeline_reconciliation(tmp_path: Path) -> None:
    db_path = tmp_path / "timeline.sqlite3"
    repo = CaseRepository(db_path, deployment_profile="public")
    repo.initialize()
    case = repo.create_case("Kiểm tra timeline", owner_id="owner-a")

    ev_start = CaseEvent(
        event_id="EVT-001",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2025-01-01",
        date_precision=DatePrecision.EXACT,
        source_type=FactRevisionSourceType.USER_MESSAGE,
        source_ref="user_message:t1",
        source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-01-01"),
        assertion_mode=AssertionMode.EXPLICIT,
    )
    ev_end_ambig = CaseEvent(
        event_id="EVT-002",
        event_type=CaseEventType.CONTRACT_END,
        date_value="cuối tháng sau",
        date_precision=DatePrecision.RELATIVE,
        source_type=FactRevisionSourceType.USER_MESSAGE,
        source_ref="user_message:t1",
        source_span=SourceSpan(start_offset=0, end_offset=14, text="cuối tháng sau"),
        assertion_mode=AssertionMode.EXPLICIT,
    )

    first_sync = repo.sync_case_events(case.id, [ev_start, ev_end_ambig], owner_id="owner-a")
    assert len(first_sync) == 2
    # Idempotent second sync does not duplicate existing rows.
    second_sync = repo.sync_case_events(case.id, [ev_start], owner_id="owner-a")
    assert len(second_sync) == 2
    assert len(repo.list_events(case.id, owner_id="owner-a")) == 2

    # Turn 2 appends a conflicting start date via fact revisions without deleting prior events.
    repo.append_fact_revisions(
        case.id,
        [
            _fact(
                fact_id="CF-START-2",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2025-02-01",
                normalized_value="2025-02-01",
                source_type=FactRevisionSourceType.USER_DOCUMENT,
                source_ref="user_document:contract-1",
            )
        ],
        owner_id="owner-a",
    )

    timeline = repo.get_case_timeline(case.id, owner_id="owner-a")
    assert len(timeline.events) == 3
    returned_ids = {ev.id for ev in timeline.events}
    assert timeline.calculator_ready_dates == {}
    assert "CONTRACT_START" in timeline.blocked_event_types
    assert "CONTRACT_END" in timeline.blocked_event_types
    assert len(timeline.conflicts) == 1
    assert (
        timeline.conflicts[0].conflict_kind == TemporalConflictKind.SAME_EVENT_DATE_CONFLICT.value
    )
    assert set(timeline.conflicts[0].event_ids).issubset(returned_ids)

    with pytest.raises(CaseOwnershipError):
        repo.list_events(case.id, owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.sync_case_events(case.id, [], owner_id="owner-b")
    with pytest.raises(CaseOwnershipError):
        repo.get_case_timeline(case.id, owner_id="owner-b")


def test_case_repository_document_get_delete_and_purge_expired(tmp_path: Path) -> None:
    db_path = tmp_path / "doc_ops.sqlite3"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    deleted_docs: list[str] = []

    class _TrackingCleanup:
        def __init__(self, *, fail: bool = False) -> None:
            self.fail = fail

        def delete_attachments(self, documents: Sequence[CaseDocumentRecord]) -> tuple[str, ...]:
            if self.fail:
                raise RuntimeError("cleanup boom")
            for doc in documents:
                (uploads / doc.stored_filename).unlink(missing_ok=True)
                deleted_docs.append(doc.id)
            return ()

    repo = CaseRepository(db_path, attachment_cleanup_hook=_TrackingCleanup())
    repo.initialize()
    case = repo.create_case("Doc lifecycle")

    f1 = uploads / "44444444-4444-4444-8444-444444444444.docx"
    f2 = uploads / "55555555-5555-4555-8555-555555555555.pdf"
    f3 = uploads / "66666666-6666-4666-8666-666666666666.pdf"
    for f in (f1, f2, f3):
        f.write_bytes(b"payload")

    doc1 = repo.register_document(
        case.id,
        CaseDocumentRecord(
            id="doc-1",
            case_id=case.id,
            stored_filename=f1.name,
            display_name_sanitized="one.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            compressed_size_bytes=7,
            expanded_size_bytes=12,
            sha256="1" * 64,
            extraction_quality="OK",
            retention_expires_at="2026-12-10T00:00:00+00:00",
            created_at="2026-12-07T00:00:00+00:00",
        ),
    )
    doc_expired = repo.register_document(
        case.id,
        CaseDocumentRecord(
            id="doc-expired",
            case_id=case.id,
            stored_filename=f2.name,
            display_name_sanitized="expired.pdf",
            media_type="application/pdf",
            compressed_size_bytes=7,
            expanded_size_bytes=7,
            sha256="2" * 64,
            extraction_quality="OK",
            retention_expires_at="2025-01-01T00:00:00+00:00",
            created_at="2025-01-01T00:00:00+00:00",
        ),
    )
    doc_fail_hook = repo.register_document(
        case.id,
        CaseDocumentRecord(
            id="doc-fail-hook",
            case_id=case.id,
            stored_filename=f3.name,
            display_name_sanitized="keep.pdf",
            media_type="application/pdf",
            compressed_size_bytes=7,
            expanded_size_bytes=7,
            sha256="3" * 64,
            extraction_quality="OK",
            created_at="2026-12-07T00:00:00+00:00",
        ),
    )

    loaded = repo.get_document(case.id, doc1.id)
    assert loaded.id == doc1.id
    with pytest.raises(CaseNotFoundError):
        repo.get_document(case.id, "missing-doc")

    miss_del = repo.delete_document(case.id, "missing-doc")
    assert miss_del.deleted is False and miss_del.attachment_cleaned is False

    ok_del = repo.delete_document(case.id, doc1.id)
    assert ok_del.deleted is True and ok_del.attachment_cleaned is True
    assert not f1.exists()
    assert doc1.id in deleted_docs

    purged = repo.purge_expired_documents(now_iso="2026-12-07T12:00:00+00:00")
    assert purged == [doc_expired.id]
    assert not f2.exists()

    fail_repo = CaseRepository(db_path, attachment_cleanup_hook=_TrackingCleanup(fail=True))
    fail_del = fail_repo.delete_document(case.id, doc_fail_hook.id)
    assert fail_del.deleted is True and fail_del.attachment_cleaned is False
    assert repo.list_documents(case.id) == []
    assert repo.count_orphans()["case_documents"] == 0
