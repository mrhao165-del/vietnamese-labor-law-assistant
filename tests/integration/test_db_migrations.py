"""Integration tests for Alembic SQLite migrations and Case Memory restart/resume."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantService
from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceBundle,
    CaseExecutionTelemetry,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.case_models import CaseDocumentRecord
from vietnamese_labor_law_assistant.api.case_repository import CaseRepository
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.db_schema import (
    APPEND_ONLY_TRIGGER_NAME,
    HEAD_DATABASE_REVISION,
    DatabaseMigrationError,
    create_sqlite_engine,
    current_database_revision,
    downgrade_database,
    upgrade_database,
)
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    get_case_repository,
    get_conversation_repository,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode, SourceType
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    CANONICAL_CLAUSES_PATH,
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

ROOT = Path(__file__).resolve().parents[2]


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _FixedRouter:
    def __init__(self, mode: RequestMode) -> None:
        self.mode = mode

    async def route(self, question: str) -> RequestMode:
        del question
        return self.mode


class _UnusedDirectQa:
    async def run(self, question: str, *, include_trace: bool = False) -> AgentResult:
        raise AssertionError(
            f"Direct QA must not run for CASE_ANALYSIS: {question}, {include_trace}"
        )


def _refusal_verification() -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.INSUFFICIENT_CONTEXT,
        warnings=[ReasonCode.OUT_OF_SCOPE_REFUSAL.value],
    )


def _grounded_fact(
    case_input: CaseIntakeInput,
    needle: str,
    *,
    fact_id: str,
    fact_key: str,
    fact_type: str,
    normalized_value: NormalizedValue,
) -> CaseFact:
    start = case_input.source_text.index(needle)
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=needle,
        normalized_value=normalized_value,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=case_input.source_ref,
        source_span=SourceSpan(
            start_offset=start,
            end_offset=start + len(needle),
            text=needle,
        ),
    )


def _create_raw_v1_0_db(db_path: Path) -> tuple[str, str]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conv_id = "legacy-conv-1"
    msg_id = "legacy-msg-1"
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
            (conv_id, "Điều 35", "2026-07-15T10:00:00+00:00", "2026-07-15T10:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO messages(id, conversation_id, role, content, metadata_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                msg_id,
                conv_id,
                "assistant",
                "Khoản 1 Điều 35 quy định quyền đơn phương chấm dứt hợp đồng.",
                '{"final_status":"WORKFLOW_VALID"}',
                "2026-07-15T10:00:01+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO feedback(message_id, value, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (msg_id, "up", "rất hữu ích", "2026-07-15T10:00:02+00:00", "2026-07-15T10:00:02+00:00"),
        )
    return conv_id, msg_id


def test_existing_v1_0_db_upgrades_via_cli_and_programmatically_preserving_data(
    tmp_path: Path,
) -> None:
    db_cli = tmp_path / "v1_cli.sqlite3"
    conv_id, _ = _create_raw_v1_0_db(db_cli)

    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"db_path={db_cli}", "upgrade", "head"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert current_database_revision(db_cli) == HEAD_DATABASE_REVISION

    # Re-running programmatically is idempotent and preserves v1.0 rows.
    assert upgrade_database(db_cli) == HEAD_DATABASE_REVISION
    conv_repo = ConversationRepository(db_cli)
    msgs = conv_repo.messages(conv_id)
    assert len(msgs) == 1
    assert msgs[0]["feedback"] == "up"
    assert msgs[0]["content"].startswith("Khoản 1 Điều 35")

    engine = create_sqlite_engine(db_cli)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            trig = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='trigger' AND name=:n"),
                {"n": APPEND_ONLY_TRIGGER_NAME},
            ).fetchone()
    finally:
        engine.dispose()
    assert {"cases", "case_conversations", "case_fact_revisions", "case_documents"}.issubset(tables)
    assert trig is not None


def test_fresh_db_upgrade_and_downgrade_roundtrip_and_corrupt_schema_fail_closed(
    tmp_path: Path,
) -> None:
    fresh_db = tmp_path / "fresh.sqlite3"
    assert upgrade_database(fresh_db) == HEAD_DATABASE_REVISION
    conv_repo = ConversationRepository(fresh_db)
    conv = conv_repo.create_conversation("Fresh V1.3")
    conv_repo.add_message(conv["id"], "user", "Hỏi Điều 20", {})

    assert downgrade_database(fresh_db, revision="0001_baseline_v1_0_conversations") == (
        "0001_baseline_v1_0_conversations"
    )
    engine = create_sqlite_engine(fresh_db)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
    finally:
        engine.dispose()
    assert "cases" not in tables
    assert "conversations" in tables
    assert upgrade_database(fresh_db) == HEAD_DATABASE_REVISION
    assert len(conv_repo.messages(conv["id"])) == 1

    # Partial corrupted v1.0 DB fails closed instead of silently skipping.
    partial_db = tmp_path / "partial.sqlite3"
    with sqlite3.connect(partial_db) as conn:
        conn.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
    with pytest.raises(DatabaseMigrationError):
        upgrade_database(partial_db)


def test_http_case_restart_resume_conflict_resolution_and_cascade_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "app_v1_3.sqlite3"
    upload_root = tmp_path / "uploads"
    upload_root.mkdir()
    stored_filename = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa.pdf"
    attachment_path = upload_root / stored_filename
    attachment_path.write_bytes(b"%PDF-1.4\n%fake\n")

    class _UploadCleanup:
        def delete_attachments(self, documents: Sequence[CaseDocumentRecord]) -> tuple[str, ...]:
            for item in documents:
                (upload_root / item.stored_filename).unlink(missing_ok=True)
            return ()

    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    art20_chunk = canonical.get(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1)
    assert art20_chunk is not None

    class _StubEvidenceRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                collected_chunk_ids=(art20_chunk.chunk_id,),
                telemetry=CaseExecutionTelemetry(
                    tool_count=len(plan.items), retrieval_call_count=len(plan.items)
                ),
                all_required_succeeded=True,
            )

    def _build_client(extractor: Any) -> TestClient:
        settings = Settings(app_db_path=db_path)
        conv_repo = ConversationRepository(db_path)
        conv_repo.initialize()
        case_repo = CaseRepository(db_path, attachment_cleanup_hook=_UploadCleanup())
        rule_runner = BundleCaseRuleRunner(DecisionSupportRuleService(canonical_registry=canonical))
        guardrail_runner = BundleCaseGuardrailRunner(
            guardrail_service=DecisionSupportGuardrailService(CitationGuardrailService(canonical)),
            canonical_registry=canonical,
        )
        graph = CaseGraph(
            extractor=extractor,
            evidence_executor=_StubEvidenceRunner(),
            rule_runner=rule_runner,
            guardrail_runner=guardrail_runner,
            workflow_timeout_seconds=10.0,
        )
        assistant = AssistantService(
            _FixedRouter(RequestMode.CASE_ANALYSIS),
            _UnusedDirectQa(),
            graph,
            _refusal_verification,
        )
        app = create_app(settings, semantic_scorer=_ReadyScorer())
        app.dependency_overrides[get_assistant_service] = lambda: assistant
        app.dependency_overrides[get_conversation_repository] = lambda: conv_repo
        app.dependency_overrides[get_case_repository] = lambda: case_repo
        monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
        return TestClient(app)

    class _Turn1Extractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            return CaseIntakeResult(
                facts=[
                    _grounded_fact(
                        case_input,
                        "không xác định thời hạn",
                        fact_id="CF-1",
                        fact_key="CONTRACT_TYPE",
                        fact_type="ENUM",
                        normalized_value="INDEFINITE",
                    )
                ],
                candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
            )

    class _Turn2Extractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            # Reuses CF-1 intentionally and only emits the newly clarified date.
            return CaseIntakeResult(
                facts=[
                    _grounded_fact(
                        case_input,
                        "2024-03-01",
                        fact_id="CF-1",
                        fact_key="CONTRACT_START_DATE",
                        fact_type="DATE",
                        normalized_value="2024-03-01",
                    )
                ],
                candidate_issues=[],
            )

    class _Turn3ConflictExtractor:
        async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
            return CaseIntakeResult(
                facts=[
                    _grounded_fact(
                        case_input,
                        "hợp đồng 12 tháng",
                        fact_id="CF-1",
                        fact_key="CONTRACT_TYPE",
                        fact_type="ENUM",
                        normalized_value="FIXED_TERM_12_TO_36_MONTHS",
                    )
                ],
                candidate_issues=[],
            )

    # Turn 1 (Conversation 1): asks for CONTRACT_START_DATE and persists case_id.
    with _build_client(_Turn1Extractor()) as client1:
        res1 = client1.post(
            "/api/v1/chat",
            json={"question": "Tôi ký hợp đồng không xác định thời hạn thì thế nào?"},
        )
        assert res1.status_code == 200
        body1 = res1.json()
        case_id = body1["case_id"]
        conv1_id = body1["conversation_id"]
        assert case_id is not None
        assert body1["final_status"] == "CLARIFICATION_REQUIRED"

    # Simulate process restart: new TestClient + repositories reading the same SQLite DB.
    # Turn 2 resumes the exact same case_id in a NEW conversation_id!
    with _build_client(_Turn2Extractor()) as client2:
        res2 = client2.post(
            "/api/v1/chat",
            json={
                "case_id": case_id,
                "question": "Ngày bắt đầu làm việc là 2024-03-01.",
            },
        )
        assert res2.status_code == 200
        body2 = res2.json()
        conv2_id = body2["conversation_id"]
        assert conv2_id != conv1_id
        assert body2["case_id"] == case_id
        assert body2["final_status"] == "WORKFLOW_VALID"
        assert body2["pipeline_version"] == "v1.2-case-decision-support"
        assert body2["verification"]["status"] == "SUPPORTED"
        assert (
            body2["case_summary"]["legal_applications"][0]["rule_id"] == "DS_ART20_1_A_INDEFINITE"
        )

        # Turn 3 adds conflicting contract type -> held in DISPUTED state for clarification.
    with _build_client(_Turn3ConflictExtractor()) as client3:
        res3 = client3.post(
            "/api/v1/chat",
            json={
                "case_id": case_id,
                "conversation_id": conv2_id,
                "question": "À thực ra là hợp đồng 12 tháng.",
            },
        )
        assert res3.status_code == 200
        body3 = res3.json()
        assert body3["final_status"] == "CLARIFICATION_REQUIRED"

        detail = client3.get(f"/api/v1/cases/{case_id}").json()
        assert len(detail["open_conflicts"]) == 1
        assert detail["case"]["conversation_ids"] == [conv1_id, conv2_id]

        # Explicit correction clears the open conflict group cleanly.
        corr = client3.post(
            f"/api/v1/cases/{case_id}/facts/correct",
            json={
                "fact_key": "CONTRACT_TYPE",
                "raw_value": "không xác định thời hạn",
                "normalized_value": "INDEFINITE",
                "fact_type": "ENUM",
            },
        )
        assert corr.status_code == 200
        assert corr.json()["open_conflicts"] == []

        # Register mock document, then DELETE case -> cascade leaves 0 orphans & removes file.
        verifier_repo = CaseRepository(db_path, attachment_cleanup_hook=_UploadCleanup())
        verifier_repo.register_document(
            case_id,
            CaseDocumentRecord(
                id="doc-cascade-1",
                case_id=case_id,
                stored_filename=stored_filename,
                display_name_sanitized="hop_dong.pdf",
                media_type="application/pdf",
                compressed_size_bytes=16,
                expanded_size_bytes=16,
                sha256="e" * 64,
                extraction_quality="HIGH_TEXT",
                created_at="2026-12-07T00:00:00+00:00",
            ),
        )
        deleted = client3.delete(f"/api/v1/cases/{case_id}")
        assert deleted.status_code == 204
        assert sum(verifier_repo.count_orphans().values()) == 0
        assert not attachment_path.exists()
        assert client3.get(f"/api/v1/conversations/{conv1_id}/messages").status_code == 200
        assert client3.get(f"/api/v1/conversations/{conv2_id}/messages").status_code == 200
