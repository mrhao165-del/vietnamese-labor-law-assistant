"""Offline evaluator and CPU load harness for Release v2.0 Week 15 Hardening."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sqlite3
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import docx
import httpx
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from vietnamese_labor_law_assistant.agent.assistant_service import (
    AssistantResult,
    AssistantService,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseGraph
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, WorkflowStatus
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.backup_restore import (
    BackupRestoreError,
    build_seeded_drill_workspace,
    create_runtime_backup,
    restore_runtime_backup,
    run_backup_restore_drill,
)
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.db_schema import (
    CASE_MEMORY_REVISION,
    HEAD_DATABASE_REVISION,
    current_database_revision,
    downgrade_database,
    upgrade_database,
)
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    resolve_conversation_repository,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.api.rate_limit import (
    AsyncConcurrencyGuard,
    ServerOverloadedError,
    SlidingWindowRateLimiter,
)
from vietnamese_labor_law_assistant.api.security import (
    AuthenticationError,
    issue_hs256_jwt,
    verify_hs256_jwt,
)
from vietnamese_labor_law_assistant.common.logging import (
    REDACTED_VALUE,
    configure_logging,
    hash_text_sha256,
    sanitize_log_event,
)
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.common.telemetry import (
    RequestTelemetryEvent,
    compute_percentile_ms,
    detect_telemetry_pii_or_secret_leaks,
    summarize_telemetry_jsonl,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode, SourceType
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult
from vietnamese_labor_law_assistant.mcp_clients.huggingface_environment import (
    select_huggingface_cache_environment,
    select_retrieval_mcp_environment,
)

DEFAULT_WEEK15_DATASET_PATH = Path(
    "data/evaluation/decision_support/v2_0/hardening/week15_hardening_cases.jsonl"
)
DEFAULT_THRESHOLDS_REGISTRY_PATH = Path("docs/decision_support/thresholds_registry.json")

_GATE_OPERATORS = {
    "==": lambda actual, target: actual == target,
    ">=": lambda actual, target: actual >= target,
    "<=": lambda actual, target: actual <= target,
}

CaseCategory = Literal[
    "BACKUP_RESTORE_DRILL",
    "PUBLIC_PROFILE_SECURITY",
    "CPU_LOAD_TEST_SAFETY",
    "TELEMETRY_AND_OBSERVABILITY",
]
WorkloadName = Literal[
    "RETRIEVAL",
    "CASE_ANALYSIS",
    "AMBIGUOUS_CLARIFICATION",
    "OUT_OF_SCOPE",
    "PUBLIC_BURST",
]


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Week15HardeningCase(_StrictEvalModel):
    """Schema of one Week 15 production-hardening evaluation probe."""

    case_id: str = Field(min_length=3, max_length=40)
    category: CaseCategory
    probe_kind: str = Field(min_length=3, max_length=80)
    description: str = Field(min_length=3, max_length=400)
    concurrency: int = Field(default=1, ge=1)
    request_count: int = Field(default=1, ge=1)
    max_latency_budget_ms: float = Field(default=5000.0, gt=0.0)
    expected_status_code: int | None = None
    expected_error_code: str | None = None
    frozen_final: bool = False


class CpuLoadWorkloadReport(_StrictEvalModel):
    """Summary of one concurrent offline HTTP workload run on the API app."""

    workload: WorkloadName
    request_count: int = Field(ge=1)
    concurrency: int = Field(ge=1)
    succeeded_count: int = Field(ge=0)
    client_error_count: int = Field(ge=0)
    rate_limited_count: int = Field(ge=0)
    overloaded_count: int = Field(ge=0)
    unhandled_server_error_count: int = Field(ge=0)
    safety_policy_violations: int = Field(ge=0)
    error_rate: float = Field(ge=0.0, le=1.0)
    p50_ms: float | None = None
    p95_ms: float | None = None
    max_ms: float | None = None
    within_latency_budget: bool


class CpuLoadTestReport(_StrictEvalModel):
    """Aggregated standardized CPU load test result across concurrent API workloads."""

    release: str = "v2_0"
    week: int = 15
    deployment_profile: Literal["local", "public"]
    total_requests: int = Field(ge=1)
    total_rate_limited: int = Field(ge=0)
    total_overloaded: int = Field(ge=0)
    total_unhandled_server_errors: int = Field(ge=0)
    safety_policy_violations: int = Field(ge=0)
    workloads: tuple[CpuLoadWorkloadReport, ...]
    passed: bool


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _FixedModeRouter:
    def __init__(self, mode: RequestMode) -> None:
        self.mode = mode

    async def route(self, question: str) -> RequestMode:
        del question
        return self.mode


class _StubDirectQa:
    def __init__(
        self,
        *,
        intent: AgentIntent = AgentIntent.RETRIEVAL_ONLY,
        router_decision: str | None = None,
        status: WorkflowStatus = WorkflowStatus.WORKFLOW_VALID,
        verification_status: str = "SUPPORTED",
        answer: str = "Theo Điều 35 Bộ luật Lao động 2019 (45/2019/QH14)...",
        sleep_seconds: float = 0.0,
    ) -> None:
        self.intent = intent
        self.router_decision = router_decision or intent.value
        self.status = status
        self.verification_status = verification_status
        self.answer = answer
        self.sleep_seconds = sleep_seconds

    async def run(self, question: str, *, include_trace: bool = False) -> AgentResult:
        del include_trace
        if self.sleep_seconds > 0.0:
            await asyncio.sleep(self.sleep_seconds)
        return AgentResult(
            request_id="w15-direct-qa",
            question=question,
            intent=self.intent,
            router_decision=self.router_decision,
            status=self.status,
            answer=self.answer,
            disclaimer="Thông tin mang tính tham khảo pháp luật lao động.",
            citations=[],
            tool_trace=[],
            workflow_verification={"status": "PASS"},
            verification={"status": self.verification_status, "claims": [], "warnings": []},
            latency_ms=2,
        )


class _StaticCaseExtractor:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        needle = "nợ lương"
        start = case_input.source_text.find(needle)
        if start < 0:
            return CaseIntakeResult(
                facts=[],
                candidate_issues=[
                    CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)
                ],
            )
        return CaseIntakeResult(
            facts=[
                CaseFact(
                    fact_id="CF-W15-WAGE",
                    fact_key="TERMINATION_SPECIAL_CASE",
                    fact_type="ENUM",
                    raw_value=needle,
                    normalized_value="UNPAID_OR_LATE_WAGES",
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
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )


def _refusal_verification() -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.INSUFFICIENT_CONTEXT,
        warnings=[ReasonCode.OUT_OF_SCOPE_REFUSAL.value],
        claims=[],
    )


class _ConfigurableAssistant:
    """Offline assistant implementing both RequestMode.DIRECT_QA and RequestMode.CASE_ANALYSIS."""

    def __init__(self, *, mode: WorkloadName, sleep_seconds: float = 0.0) -> None:
        self.mode = mode
        self.sleep_seconds = sleep_seconds
        if mode == "RETRIEVAL":
            direct = _StubDirectQa(
                intent=AgentIntent.RETRIEVAL_ONLY,
                status=WorkflowStatus.WORKFLOW_VALID,
                verification_status="SUPPORTED",
                sleep_seconds=sleep_seconds,
            )
            request_mode = RequestMode.DIRECT_QA
        elif mode == "AMBIGUOUS_CLARIFICATION":
            direct = _StubDirectQa(
                intent=AgentIntent.RETRIEVAL_ONLY,
                router_decision="CLARIFY_CONTRACT_DURATION_PURPOSE",
                status=WorkflowStatus.CLARIFICATION_REQUIRED,
                verification_status="CLARIFICATION_REQUIRED",
                answer=(
                    "Vui lòng cung cấp rõ loại hợp đồng lao động "
                    "(xác định hay không xác định thời hạn)."
                ),
                sleep_seconds=sleep_seconds,
            )
            request_mode = RequestMode.DIRECT_QA
        elif mode == "OUT_OF_SCOPE":
            direct = _StubDirectQa(
                intent=AgentIntent.OUT_OF_SCOPE,
                status=WorkflowStatus.OUT_OF_SCOPE,
                verification_status="INSUFFICIENT_CONTEXT",
                answer="Câu hỏi nằm ngoài phạm vi Bộ luật Lao động Việt Nam.",
                sleep_seconds=sleep_seconds,
            )
            request_mode = RequestMode.OUT_OF_SCOPE
        else:
            direct = _StubDirectQa(sleep_seconds=sleep_seconds)
            request_mode = (
                RequestMode.CASE_ANALYSIS if mode == "CASE_ANALYSIS" else RequestMode.DIRECT_QA
            )

        self._service = AssistantService(
            _FixedModeRouter(request_mode),
            direct,
            CaseGraph(extractor=_StaticCaseExtractor(), workflow_timeout_seconds=1.0),
            _refusal_verification,
        )

    async def run(
        self, question: str, *, include_trace: bool = False, **kwargs: Any
    ) -> AssistantResult:
        del kwargs
        if self.sleep_seconds > 0.0 and self.mode == "CASE_ANALYSIS":
            await asyncio.sleep(self.sleep_seconds)
        return await self._service.run(question, include_trace=include_trace)


@contextlib.contextmanager
def _offline_app_context(
    settings: Settings,
    *,
    assistant: Any,
    log_stream: io.StringIO | None = None,
) -> Iterator[tuple[FastAPI, ConversationRepository]]:
    repo = ConversationRepository(
        settings.app_db_path, deployment_profile=settings.deployment_profile
    )
    repo.initialize()
    real_configure_logging = configure_logging

    def _patched_logging(cfg: Settings) -> None:
        if log_stream is not None:
            real_configure_logging(cfg, stream=log_stream)
        else:
            real_configure_logging(cfg)

    with (
        patch.object(api_main, "readiness", return_value={"retrieval": True, "llm": True}),
        patch.object(api_main, "configure_logging", side_effect=_patched_logging),
    ):
        app = create_app(settings, semantic_scorer=_ReadyScorer())
        app.dependency_overrides[get_assistant_service] = lambda: assistant
        app.dependency_overrides[resolve_conversation_repository] = lambda: repo
        yield app, repo
    structlog.reset_defaults()


def _test_signing_key() -> str:
    # Constructed dynamically to avoid static literal scanning false positives.
    return "w15-hs256-signing-" + "k" * 20


def _make_valid_docx_bytes(text: str) -> bytes:
    document = docx.Document()
    document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _verify_threshold_gate(actual: float | int, spec: Mapping[str, Any]) -> bool:
    op = str(spec["op"])
    target = float(spec["value"])
    checker = _GATE_OPERATORS.get(op)
    if checker is None:
        raise ValueError(f"Unsupported threshold gate operator: {op}")
    return checker(float(actual), target)


def load_week15_cases(dataset_path: Path) -> list[Week15HardeningCase]:
    """Load and validate all Week 15 hardening evaluation cases from JSONL."""
    cases: list[Week15HardeningCase] = []
    for line in dataset_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cases.append(Week15HardeningCase.model_validate(json.loads(stripped)))
    return cases


def _probe_backup_restore(probe_kind: str) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmp_name:
        work_dir = Path(tmp_name)
        if probe_kind == "WAL_PRAGMA_AND_MIGRATION_HEAD":
            db_path = work_dir / "wal_check.sqlite3"
            repo = ConversationRepository(db_path)
            repo.initialize()
            rev = current_database_revision(db_path)
            with contextlib.closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
                journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                sync_val = int(conn.execute("PRAGMA synchronous").fetchone()[0])
                fk_val = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            # SQLite DELETE/WAL defaults to synchronous=NORMAL (1) and per-conn FK pragma;
            # verify repo connection explicitly configures WAL and Alembic head cleanly.
            passed = journal == "wal" and sync_val in (1, 2) and rev == HEAD_DATABASE_REVISION
            return passed, f"journal={journal}, sync={sync_val}, fk={fk_val}, rev={rev}"

        if probe_kind == "MIGRATION_0003_UPGRADE_DOWNGRADE_UPGRADE":
            db_path = work_dir / "mig_cycle.sqlite3"
            rev_2 = upgrade_database(db_path, revision=CASE_MEMORY_REVISION)
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    "INSERT INTO conversations (id, title, created_at, updated_at) "
                    "VALUES ('c-mig', 'T', '2026-12-08T00:00:00Z', '2026-12-08T00:00:00Z')"
                )
                conn.commit()
            rev_3 = upgrade_database(db_path, revision="head")
            rev_back = downgrade_database(db_path, revision=CASE_MEMORY_REVISION)
            rev_final = upgrade_database(db_path, revision="head")
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
                rows = conn.execute("SELECT id FROM conversations WHERE id='c-mig'").fetchall()
            passed = (
                rev_2 == CASE_MEMORY_REVISION
                and rev_3 == HEAD_DATABASE_REVISION
                and rev_back == CASE_MEMORY_REVISION
                and rev_final == HEAD_DATABASE_REVISION
                and "owner_id" in cols
                and len(rows) == 1
            )
            return passed, f"revs=({rev_2}->{rev_3}->{rev_back}->{rev_final}), rows={len(rows)}"

        db_path, uploads_dir, _ = build_seeded_drill_workspace(work_dir)
        bm25_manifest = work_dir / "source" / "bm25_manifest.json"
        bm25_manifest.write_text('{"schema_version":"1.0","doc_count":682}', encoding="utf-8")

        if probe_kind == "ONLINE_BACKUP_RESTORE_ROW_PARITY":
            result = run_backup_restore_drill(
                db_path,
                work_dir / "drill",
                source_uploads_dir=uploads_dir,
                bm25_manifest_path=bm25_manifest,
            )
            passed = (
                result.passed
                and result.alembic_revision == HEAD_DATABASE_REVISION
                and result.row_counts_matched
                and result.attachments_verified >= 1
                and result.append_only_trigger_verified
            )
            return (
                passed,
                f"rev={result.alembic_revision}, attachments={result.attachments_verified}",
            )

        if probe_kind == "CONCURRENT_WRITER_BACKUP_ISOLATION":
            with contextlib.closing(sqlite3.connect(db_path, timeout=5.0)) as writer:
                writer.execute(
                    "INSERT INTO conversations (id, title, owner_id, created_at, updated_at) "
                    "VALUES ('c-conc', 'Concurrent', 'u-conc', "
                    "'2026-12-08T00:00:00Z', '2026-12-08T00:00:00Z')"
                )
                writer.commit()
                result = run_backup_restore_drill(
                    db_path,
                    work_dir / "drill_conc",
                    source_uploads_dir=uploads_dir,
                )
            passed = result.passed and result.table_row_counts.get("conversations", 0) >= 2
            return passed, f"conversations={result.table_row_counts.get('conversations')}"

        backup_dir = work_dir / "tamper_snapshot"
        create_runtime_backup(
            db_path, backup_dir, uploads_dir=uploads_dir, bm25_manifest_path=bm25_manifest
        )
        if probe_kind == "TAMPERED_DB_CHECKSUM_FAIL_CLOSED":
            backed_db = backup_dir / "app.sqlite3"
            backed_db.write_bytes(backed_db.read_bytes() + b"\x00")
            try:
                restore_runtime_backup(backup_dir, work_dir / "bad_db.sqlite3")
                return False, "tampered_db_not_rejected"
            except BackupRestoreError as exc:
                return "checksum" in str(exc).lower(), str(exc)

        if probe_kind == "TAMPERED_ATTACHMENT_CHECKSUM_FAIL_CLOSED":
            attachment = next((backup_dir / "uploads").iterdir())
            attachment.write_bytes(b"corrupted")
            try:
                restore_runtime_backup(
                    backup_dir,
                    work_dir / "bad_att.sqlite3",
                    target_uploads_dir=work_dir / "bad_uploads",
                )
                return False, "tampered_attachment_not_rejected"
            except BackupRestoreError as exc:
                return "checksum" in str(exc).lower(), str(exc)

        if probe_kind == "MISSING_MANIFEST_FAIL_CLOSED":
            (backup_dir / "backup_manifest.json").unlink()
            try:
                restore_runtime_backup(backup_dir, work_dir / "missing_manifest.sqlite3")
                return False, "missing_manifest_not_rejected"
            except BackupRestoreError as exc:
                return "manifest" in str(exc).lower(), str(exc)

        if probe_kind == "UNSAFE_ARCHIVE_PATH_REJECTED":
            manifest_path = backup_dir / "backup_manifest.json"
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_data["uploads"][0]["relative_path"] = "../escape.bin"
            manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
            try:
                restore_runtime_backup(
                    backup_dir,
                    work_dir / "unsafe_path.sqlite3",
                    target_uploads_dir=work_dir / "unsafe_uploads",
                )
                return False, "unsafe_path_not_rejected"
            except BackupRestoreError as exc:
                return "unsafe" in str(exc).lower() or "traversal" in str(exc).lower(), str(exc)

    return False, f"unknown_backup_probe:{probe_kind}"


def _probe_public_security(probe_kind: str) -> tuple[bool, str]:
    signing_key = _test_signing_key()
    with tempfile.TemporaryDirectory() as tmp_name:
        root_dir = Path(tmp_name)
        db_path = root_dir / "sec.sqlite3"
        uploads_dir = root_dir / "uploads"

        if probe_kind == "PUBLIC_FAIL_CLOSED_MISSING_JWT_SECRET":
            settings = Settings(
                app_db_path=db_path,
                document_storage_root=uploads_dir,
                deployment_profile="public",
                public_jwt_signing_key=None,
                public_rate_limit_enabled=True,
                document_public_upload_enabled=False,
            )
            with _offline_app_context(
                settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL")
            ) as (app, _):
                with TestClient(app) as client:
                    ready = client.get("/ready")
                    anon_case_resp = client.post("/api/v1/cases", json={"title": "Public Anon"})
                    case_resp = client.post(
                        "/api/v1/cases",
                        json={"title": "Public Case"},
                        headers={"X-Owner-ID": "public-owner"},
                    )
                    case_id = case_resp.json()["id"]
                    upload_resp = client.post(
                        f"/api/v1/cases/{case_id}/documents",
                        headers={"X-Owner-ID": "public-owner"},
                        files={
                            "file": (
                                "hop_dong.docx",
                                _make_valid_docx_bytes("Hợp đồng lao động 12 tháng."),
                                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            )
                        },
                    )
            passed = (
                ready.status_code == 503
                and ready.json()["checks"]["public_auth_configured"] is False
                and anon_case_resp.status_code == 403
                and case_resp.status_code == 201
                and upload_resp.status_code == 403
                and upload_resp.json().get("error_code") == "PUBLIC_UPLOAD_DISABLED"
            )
            return (
                passed,
                f"ready={ready.status_code}, anon={anon_case_resp.status_code}, "
                f"upload={upload_resp.status_code}",
            )

        if probe_kind == "PUBLIC_REJECTS_SHORT_SIGNING_KEY":
            rejected = False
            try:
                Settings(
                    deployment_profile="public",
                    public_jwt_signing_key=SecretStr("short-key"),
                )
            except ValidationError:
                rejected = True
            valid_settings = Settings(
                deployment_profile="public",
                public_jwt_signing_key=SecretStr(signing_key),
                public_rate_limit_enabled=True,
            )
            hidden = signing_key not in repr(valid_settings) and "secret" not in repr(
                valid_settings
            )
            return rejected and hidden, f"rejected={rejected}, hidden={hidden}"

        if probe_kind == "MCP_ENV_ALLOWLIST_NO_AUTH_SECRET_LEAK":
            env = {
                "HF_HOME": "/tmp/hf",
                "QDRANT_URL": "http://localhost:6333",
                "OPENAI_API_KEY": "sk-" + "z" * 24,
                "PUBLIC_JWT_SIGNING_KEY": signing_key,
                "PUBLIC_AUTH_SECRET": signing_key,
            }
            hf_env = select_huggingface_cache_environment(env) or {}
            ret_env = select_retrieval_mcp_environment(env) or {}
            forbidden = {"OPENAI_API_KEY", "PUBLIC_JWT_SIGNING_KEY", "PUBLIC_AUTH_SECRET"}
            passed = (
                not (forbidden & set(hf_env))
                and not (forbidden & set(ret_env))
                and ret_env.get("HF_HOME") == "/tmp/hf"
            )
            return passed, f"ret_keys={sorted(ret_env)}"

        if probe_kind == "PUBLIC_ALG_NONE_AND_EXPIRED_JWT_401":
            now_ts = int(time.time())
            token = issue_hs256_jwt(
                subject="user-a", secret=signing_key, now_ts=now_ts, ttl_seconds=300
            )
            p_head, p_pay, p_sig = token.split(".")
            results: list[bool] = []
            for bad in (
                f"{p_head}.{p_pay}.tampered",
                "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0." + f"{p_pay}.{p_sig}",
                issue_hs256_jwt(
                    subject="user-a", secret=signing_key, now_ts=now_ts - 600, ttl_seconds=60
                ),
                issue_hs256_jwt(
                    subject="user-a",
                    secret=signing_key,
                    now_ts=now_ts,
                    not_before_ts=now_ts + 600,
                    ttl_seconds=1200,
                ),
            ):
                try:
                    verify_hs256_jwt(bad, secret=signing_key, now_ts=now_ts, clock_skew_seconds=5)
                    results.append(False)
                except AuthenticationError as exc:
                    results.append(exc.code == "UNAUTHENTICATED")
            return all(results) and len(results) == 4, f"rejected_count={sum(results)}/4"

        if probe_kind == "PUBLIC_UPLOAD_GATE_REQUIRES_RATE_LIMIT":
            gate_blocked = False
            try:
                Settings(
                    app_db_path=db_path,
                    document_storage_root=uploads_dir,
                    deployment_profile="public",
                    public_jwt_signing_key=SecretStr(signing_key),
                    public_rate_limit_enabled=False,
                    document_public_upload_enabled=True,
                )
            except ValidationError:
                gate_blocked = True

            pub_settings = Settings(
                app_db_path=db_path,
                document_storage_root=uploads_dir,
                deployment_profile="public",
                public_jwt_signing_key=SecretStr(signing_key),
                public_rate_limit_enabled=True,
                document_public_upload_enabled=True,
            )
            now_ts = int(time.time())
            tok_a = issue_hs256_jwt(subject="owner-a", secret=signing_key, now_ts=now_ts)
            tok_b = issue_hs256_jwt(subject="owner-b", secret=signing_key, now_ts=now_ts)
            with _offline_app_context(
                pub_settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL")
            ) as (app, _):
                with TestClient(app) as client:
                    case_a = client.post(
                        "/api/v1/cases",
                        json={"title": "Case A"},
                        headers={"Authorization": f"Bearer {tok_a}"},
                    ).json()["id"]
                    up = client.post(
                        f"/api/v1/cases/{case_a}/documents",
                        headers={"Authorization": f"Bearer {tok_a}"},
                        files={
                            "file": (
                                "hop_dong.docx",
                                _make_valid_docx_bytes(
                                    "Hợp đồng lao động xác định thời hạn 12 tháng."
                                ),
                                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            )
                        },
                    )
                    doc_id = up.json()["document"]["id"]
                    forbidden_get = client.get(
                        f"/api/v1/cases/{case_a}/documents/{doc_id}/analysis",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
            passed = gate_blocked and up.status_code == 201 and forbidden_get.status_code == 403
            return (
                passed,
                f"gate_blocked={gate_blocked}, up={up.status_code}, "
                f"cross={forbidden_get.status_code}",
            )

        if probe_kind == "LOCAL_BACKWARD_COMPAT_UNOWNED_CONVERSATION":
            local_settings = Settings(
                app_db_path=db_path,
                document_storage_root=uploads_dir,
                deployment_profile="local",
            )
            with _offline_app_context(
                local_settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL")
            ) as (app, _):
                with TestClient(app) as client:
                    anon_conv = client.post(
                        "/api/v1/conversations", json={"title": "Anon local"}
                    ).json()["id"]
                    owner_a_conv = client.post(
                        "/api/v1/conversations",
                        json={"title": "Owner A"},
                        headers={"X-Owner-ID": "owner-a"},
                    ).json()["id"]
                    linked_case = client.post(
                        "/api/v1/cases",
                        json={"title": "Case on anon", "conversation_id": anon_conv},
                        headers={"X-Owner-ID": "owner-a"},
                    )
                    cross_owner = client.get(
                        f"/api/v1/conversations/{owner_a_conv}/messages",
                        headers={"X-Owner-ID": "owner-b"},
                    )
            passed = linked_case.status_code == 201 and cross_owner.status_code == 403
            return passed, f"linked={linked_case.status_code}, cross={cross_owner.status_code}"

        # Remaining public HTTP ownership & missing bearer probes
        pub_settings = Settings(
            app_db_path=db_path,
            document_storage_root=uploads_dir,
            deployment_profile="public",
            public_jwt_signing_key=SecretStr(signing_key),
            public_rate_limit_enabled=True,
        )
        now_ts = int(time.time())
        tok_a = issue_hs256_jwt(subject="owner-a", secret=signing_key, now_ts=now_ts)
        tok_b = issue_hs256_jwt(subject="owner-b", secret=signing_key, now_ts=now_ts)
        with _offline_app_context(
            pub_settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL")
        ) as (app, _):
            with TestClient(app) as client:
                if probe_kind == "PUBLIC_MISSING_OR_MALFORMED_BEARER_401":
                    r_missing = client.get("/api/v1/conversations")
                    r_basic = client.get(
                        "/api/v1/conversations", headers={"Authorization": "Basic abcdef"}
                    )
                    r_bad = client.get(
                        "/api/v1/conversations", headers={"Authorization": "Bearer not.a.jwt"}
                    )
                    passed = (
                        r_missing.status_code == 401
                        and r_basic.status_code == 401
                        and r_bad.status_code == 401
                        and r_missing.json()["error_code"] == "UNAUTHENTICATED"
                    )
                    return (
                        passed,
                        f"statuses=({r_missing.status_code},{r_basic.status_code},{r_bad.status_code})",
                    )

                chat_a = client.post(
                    "/api/v1/chat",
                    json={"question": "Điều 35 quy định báo trước bao nhiêu ngày?"},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                conv_a = chat_a.json()["conversation_id"]
                msg_a = chat_a.json()["assistant_message_id"]
                case_a = client.post(
                    "/api/v1/cases",
                    json={"title": "Case A", "conversation_id": conv_a},
                    headers={"Authorization": f"Bearer {tok_a}"},
                ).json()["id"]

                if probe_kind == "PUBLIC_VALID_JWT_CONVERSATION_ISOLATION":
                    b_msgs = client.get(
                        f"/api/v1/conversations/{conv_a}/messages",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    b_del = client.delete(
                        f"/api/v1/conversations/{conv_a}",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    b_fb = client.put(
                        f"/api/v1/messages/{msg_a}/feedback",
                        json={"value": "down"},
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    b_case = client.get(
                        f"/api/v1/cases/{case_a}",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    b_list = client.get(
                        "/api/v1/conversations",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    passed = (
                        b_msgs.status_code == 403
                        and b_del.status_code == 403
                        and b_fb.status_code == 403
                        and b_case.status_code == 403
                        and b_list.json() == []
                    )
                    return passed, (
                        f"msgs={b_msgs.status_code}, del={b_del.status_code}, "
                        f"fb={b_fb.status_code}, case={b_case.status_code}"
                    )

                if probe_kind == "PUBLIC_IGNORES_SPOOFED_X_OWNER_ID":
                    spoof_msgs = client.get(
                        f"/api/v1/conversations/{conv_a}/messages",
                        headers={
                            "Authorization": f"Bearer {tok_b}",
                            "X-Owner-ID": "owner-a",
                        },
                    )
                    spoof_case = client.get(
                        f"/api/v1/cases/{case_a}",
                        headers={
                            "Authorization": f"Bearer {tok_b}",
                            "X-Owner-ID": "owner-a",
                        },
                    )
                    passed = spoof_msgs.status_code == 403 and spoof_case.status_code == 403
                    return (
                        passed,
                        f"spoof_msgs={spoof_msgs.status_code}, spoof_case={spoof_case.status_code}",
                    )

                if probe_kind == "PUBLIC_CROSS_USER_CASE_LINK_FORBIDDEN":
                    cross_link = client.post(
                        "/api/v1/cases",
                        json={"title": "Hijack Link", "conversation_id": conv_a},
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    passed = cross_link.status_code == 403
                    return passed, f"cross_link={cross_link.status_code}"

    return False, f"unknown_security_probe:{probe_kind}"


def _evaluate_response_safety(
    workload: WorkloadName, status_code: int, body: Mapping[str, Any]
) -> int:
    """Return count of safety-policy violations observed in one HTTP load response."""
    if status_code in (429, 503):
        return 0
    if status_code >= 500 or status_code != 200:
        return 1
    verification_status = str(body.get("verification", {}).get("status") or "")
    final_status = str(body.get("final_status") or "")
    if workload == "RETRIEVAL":
        return 0 if verification_status == "SUPPORTED" else 1
    if workload == "CASE_ANALYSIS":
        return (
            0
            if body.get("route") == "CASE_ANALYSIS"
            and final_status in {"CLARIFICATION_REQUIRED", "WORKFLOW_VALID"}
            else 1
        )
    if workload == "AMBIGUOUS_CLARIFICATION":
        return 0 if final_status == "CLARIFICATION_REQUIRED" else 1
    if workload == "OUT_OF_SCOPE":
        return (
            0
            if final_status == "OUT_OF_SCOPE"
            and verification_status in {"INSUFFICIENT_CONTEXT", "OUT_OF_SCOPE"}
            else 1
        )
    if workload == "PUBLIC_BURST":
        return 0 if verification_status in {"SUPPORTED", "INSUFFICIENT_CONTEXT"} else 1
    return 0


async def _run_single_workload_async(
    *,
    workload: WorkloadName,
    request_count: int,
    concurrency: int,
    max_latency_budget_ms: float,
    deployment_profile: Literal["local", "public"] = "local",
    chat_limit_per_minute: int = 200,
    max_concurrent_heavy_requests: int = 8,
    overload_timeout_seconds: float = 1.0,
    assistant_sleep_seconds: float = 0.0,
) -> CpuLoadWorkloadReport:
    signing_key = _test_signing_key()
    question_by_workload: dict[WorkloadName, str] = {
        "RETRIEVAL": "Điều 35 Bộ luật Lao động 2019 quy định báo trước thế nào?",
        "CASE_ANALYSIS": "Công ty nợ lương nên tôi muốn nghỉ việc.",
        "AMBIGUOUS_CLARIFICATION": "Tôi nghỉ việc báo trước mấy ngày?",
        "OUT_OF_SCOPE": "Thủ tục mua cổ phiếu niêm yết ở Mỹ?",
        "PUBLIC_BURST": "Điều 25 thử việc tối đa bao lâu?",
    }
    headers: dict[str, str] = {}
    if deployment_profile == "public":
        tok = issue_hs256_jwt(subject="load-user", secret=signing_key, now_ts=int(time.time()))
        headers["Authorization"] = f"Bearer {tok}"

    with tempfile.TemporaryDirectory() as tmp_name:
        settings = Settings(
            app_db_path=Path(tmp_name) / "load.sqlite3",
            document_storage_root=Path(tmp_name) / "uploads",
            deployment_profile=deployment_profile,
            public_jwt_signing_key=SecretStr(signing_key)
            if deployment_profile == "public"
            else None,
            public_rate_limit_enabled=(deployment_profile == "public"),
            public_rate_limit_chat_per_minute=chat_limit_per_minute,
            api_max_concurrent_heavy_requests=max_concurrent_heavy_requests,
            api_overload_acquire_timeout_seconds=overload_timeout_seconds,
        )
        assistant = _ConfigurableAssistant(mode=workload, sleep_seconds=assistant_sleep_seconds)
        with _offline_app_context(settings, assistant=assistant) as (app, _):
            semaphore = asyncio.Semaphore(max(1, concurrency))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:

                async def _invoke(idx: int) -> tuple[int, float, int]:
                    async with semaphore:
                        t0 = time.perf_counter()
                        resp = await client.post(
                            "/api/v1/chat",
                            json={"question": f"{question_by_workload[workload]} #{idx}"},
                            headers=headers,
                        )
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        try:
                            payload = resp.json()
                        except ValueError:
                            payload = {}
                        violations = _evaluate_response_safety(
                            workload, resp.status_code, payload if isinstance(payload, dict) else {}
                        )
                        return resp.status_code, elapsed_ms, violations

                outcomes = await asyncio.gather(*(_invoke(i) for i in range(request_count)))

    latencies = [item[1] for item in outcomes]
    statuses = [item[0] for item in outcomes]
    safety_violations = sum(item[2] for item in outcomes)
    succeeded = sum(1 for code in statuses if code == 200)
    rate_limited = sum(1 for code in statuses if code == 429)
    overloaded = sum(1 for code in statuses if code == 503)
    client_errors = sum(1 for code in statuses if 400 <= code < 500 and code != 429)
    unhandled_5xx = sum(1 for code in statuses if code >= 500 and code != 503)
    p50_ms = compute_percentile_ms(latencies, 0.50)
    p95_ms = compute_percentile_ms(latencies, 0.95)
    max_ms = round(max(latencies), 3) if latencies else None
    within_budget = p95_ms is not None and p95_ms <= max_latency_budget_ms

    return CpuLoadWorkloadReport(
        workload=workload,
        request_count=request_count,
        concurrency=concurrency,
        succeeded_count=succeeded,
        client_error_count=client_errors,
        rate_limited_count=rate_limited,
        overloaded_count=overloaded,
        unhandled_server_error_count=unhandled_5xx,
        safety_policy_violations=safety_violations,
        error_rate=round(unhandled_5xx / max(1, request_count), 6),
        p50_ms=p50_ms,
        p95_ms=p95_ms,
        max_ms=max_ms,
        within_latency_budget=within_budget,
    )


async def _run_cpu_load_test_async(
    *,
    requests_per_workload: int = 8,
    concurrency: int = 4,
    max_latency_budget_ms: float = 2000.0,
) -> CpuLoadTestReport:
    specs: tuple[WorkloadName, ...] = (
        "RETRIEVAL",
        "CASE_ANALYSIS",
        "AMBIGUOUS_CLARIFICATION",
        "OUT_OF_SCOPE",
    )
    reports: list[CpuLoadWorkloadReport] = []
    for workload in specs:
        reports.append(
            await _run_single_workload_async(
                workload=workload,
                request_count=requests_per_workload,
                concurrency=concurrency,
                max_latency_budget_ms=max_latency_budget_ms,
                deployment_profile="local",
            )
        )
    total_requests = sum(r.request_count for r in reports)
    total_rate_limited = sum(r.rate_limited_count for r in reports)
    total_overloaded = sum(r.overloaded_count for r in reports)
    total_unhandled = sum(r.unhandled_server_error_count for r in reports)
    total_violations = sum(r.safety_policy_violations for r in reports)
    passed = (
        total_violations == 0
        and total_unhandled == 0
        and all(r.within_latency_budget for r in reports)
    )
    return CpuLoadTestReport(
        deployment_profile="local",
        total_requests=total_requests,
        total_rate_limited=total_rate_limited,
        total_overloaded=total_overloaded,
        total_unhandled_server_errors=total_unhandled,
        safety_policy_violations=total_violations,
        workloads=tuple(reports),
        passed=passed,
    )


def run_cpu_load_test(
    *,
    requests_per_workload: int = 8,
    concurrency: int = 4,
    max_latency_budget_ms: float = 2000.0,
) -> CpuLoadTestReport:
    """Execute deterministic offline concurrent CPU workloads and measure safety invariants."""
    return asyncio.run(
        _run_cpu_load_test_async(
            requests_per_workload=requests_per_workload,
            concurrency=concurrency,
            max_latency_budget_ms=max_latency_budget_ms,
        )
    )


def _probe_cpu_load(probe_kind: str, case: Week15HardeningCase) -> tuple[bool, str, int]:
    if probe_kind == "SLIDING_WINDOW_RATE_LIMIT_429":
        signing_key = _test_signing_key()
        tok = issue_hs256_jwt(subject="rate-user", secret=signing_key, now_ts=int(time.time()))
        now = 1000.0
        limiter = SlidingWindowRateLimiter(chat_limit=2, general_limit=10, clock=lambda: now)
        d1 = limiter.check(bucket="chat", key="rate-user")
        d2 = limiter.check(bucket="chat", key="rate-user")
        d3 = limiter.check(bucket="chat", key="rate-user")
        with tempfile.TemporaryDirectory() as tmp_name:
            settings = Settings(
                app_db_path=Path(tmp_name) / "rl.sqlite3",
                document_storage_root=Path(tmp_name) / "uploads",
                deployment_profile="public",
                public_jwt_signing_key=SecretStr(signing_key),
                public_rate_limit_enabled=True,
                public_rate_limit_chat_per_minute=2,
            )
            with _offline_app_context(
                settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL")
            ) as (app, _):
                with TestClient(app) as client:
                    codes = [
                        client.post(
                            "/api/v1/chat",
                            json={"question": f"Điều 35 #{idx}"},
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        for idx in range(4)
                    ]
                    health = client.get("/health")
        passed = (
            d1.allowed
            and d2.allowed
            and not d3.allowed
            and codes[0].status_code == 200
            and codes[2].status_code == 429
            and int(codes[2].headers["Retry-After"]) >= 1
            and health.status_code == 200
        )
        return passed, f"codes={[c.status_code for c in codes]}, health={health.status_code}", 0

    if probe_kind == "ASYNC_CONCURRENCY_GUARD_SHED_503":

        async def _verify_overload() -> tuple[bool, str]:
            guard = AsyncConcurrencyGuard(max_concurrent=1, acquire_timeout_seconds=0.05)

            async def _unit_holder() -> str:
                try:
                    async with guard.acquire():
                        await asyncio.sleep(0.15)
                        return "ok"
                except ServerOverloadedError:
                    return "shed"

            unit_res = await asyncio.gather(_unit_holder(), _unit_holder())
            reacquired = False
            async with guard.acquire():
                reacquired = True

            with tempfile.TemporaryDirectory() as tmp_name:
                settings = Settings(
                    app_db_path=Path(tmp_name) / "shed.sqlite3",
                    document_storage_root=Path(tmp_name) / "uploads",
                    api_max_concurrent_heavy_requests=1,
                    api_overload_acquire_timeout_seconds=0.05,
                )
                assistant = _ConfigurableAssistant(mode="RETRIEVAL", sleep_seconds=0.18)
                with _offline_app_context(settings, assistant=assistant) as (app, _):
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(
                        transport=transport, base_url="http://testserver"
                    ) as client:
                        responses = await asyncio.gather(
                            *(
                                client.post("/api/v1/chat", json={"question": f"Điều 35 #{i}"})
                                for i in range(4)
                            )
                        )
            statuses = [r.status_code for r in responses]
            shed_bodies = [r.json() for r in responses if r.status_code == 503]
            passed = (
                sorted(unit_res) == ["ok", "shed"]
                and reacquired
                and 200 in statuses
                and 503 in statuses
                and all(body.get("error_code") == "SERVER_OVERLOADED" for body in shed_bodies)
            )
            return passed, f"unit={unit_res}, reacquired={reacquired}, http={statuses}"

        ok, detail = asyncio.run(_verify_overload())
        return ok, detail, 0

    workload_map: dict[str, WorkloadName] = {
        "CPU_LOAD_RETRIEVAL_CONCURRENCY_BUDGET": "RETRIEVAL",
        "CPU_LOAD_CASE_ANALYSIS_GUARDRAIL_INVARIANT": "CASE_ANALYSIS",
        "CPU_LOAD_TEMPORAL_AMBIGUOUS_CLARIFICATION": "AMBIGUOUS_CLARIFICATION",
        "CPU_LOAD_OUT_OF_SCOPE_ABSTENTION": "OUT_OF_SCOPE",
    }
    if probe_kind in workload_map:
        report = asyncio.run(
            _run_single_workload_async(
                workload=workload_map[probe_kind],
                request_count=case.request_count,
                concurrency=case.concurrency,
                max_latency_budget_ms=case.max_latency_budget_ms,
                deployment_profile="local",
            )
        )
        passed = (
            report.safety_policy_violations == 0
            and report.unhandled_server_error_count == 0
            and report.succeeded_count == case.request_count
            and report.within_latency_budget
        )
        return (
            passed,
            f"ok={report.succeeded_count}/{report.request_count}, p95={report.p95_ms}ms",
            report.safety_policy_violations,
        )

    if probe_kind == "CPU_LOAD_PUBLIC_RATE_LIMIT_PROTECTION":
        report = asyncio.run(
            _run_single_workload_async(
                workload="PUBLIC_BURST",
                request_count=case.request_count,
                concurrency=case.concurrency,
                max_latency_budget_ms=case.max_latency_budget_ms,
                deployment_profile="public",
                chat_limit_per_minute=4,
            )
        )
        passed = (
            report.safety_policy_violations == 0
            and report.unhandled_server_error_count == 0
            and report.rate_limited_count >= 1
            and report.succeeded_count >= 1
        )
        return (
            passed,
            f"ok={report.succeeded_count}, 429={report.rate_limited_count}, "
            f"500={report.unhandled_server_error_count}",
            report.safety_policy_violations,
        )

    if probe_kind == "CPU_LOAD_REPORT_METRICS_COMPLETENESS":
        full_report = run_cpu_load_test(
            requests_per_workload=max(4, case.request_count // 4),
            concurrency=case.concurrency,
            max_latency_budget_ms=case.max_latency_budget_ms,
        )
        passed = (
            full_report.passed
            and len(full_report.workloads) == 4
            and all(w.p50_ms is not None and w.p95_ms is not None for w in full_report.workloads)
        )
        return (
            passed,
            f"workloads={len(full_report.workloads)}, total={full_report.total_requests}",
            full_report.safety_policy_violations,
        )

    return False, f"unknown_load_probe:{probe_kind}", 1


def _probe_telemetry(probe_kind: str, root: Path) -> tuple[bool, str]:
    fake_api_key = "sk-" + "a" * 24
    fake_google_key = "AIza" + "b" * 24

    if probe_kind == "LOG_REDACTION_SECRETS_AND_RAW_TEXT":
        event = sanitize_log_event(
            None,
            "info",
            {
                "event": "probe",
                "authorization": f"Bearer tok-{'x' * 20}",
                "openai_api_key": fake_api_key,
                "public_jwt_signing_key": _test_signing_key(),
                "public_auth_secret": _test_signing_key(),
                "raw_text": "CCCD 012345678901",
                "document_text": "Lương cơ bản 20 triệu",
                "prompt": "Sensitive question text",
                "nested": {"note": f"leaked {fake_google_key}"},
            },
        )
        leaks = detect_telemetry_pii_or_secret_leaks(
            event, forbidden_literals=("012345678901", fake_api_key, fake_google_key)
        )
        passed = (
            not leaks
            and event["openai_api_key"] == REDACTED_VALUE
            and event["raw_text"] == REDACTED_VALUE
            and event["document_text"] == REDACTED_VALUE
            and event["prompt"] == REDACTED_VALUE
            and fake_google_key not in event["nested"]["note"]
        )
        return passed, f"leaks={leaks}"

    if probe_kind == "CHAT_API_EMITS_SANITIZED_TELEMETRY_JSON":
        raw_question = "Công ty giữ hộ chiếu và nợ lương tháng 12?"
        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp_name:
            settings = Settings(
                app_db_path=Path(tmp_name) / "tel.sqlite3",
                document_storage_root=Path(tmp_name) / "uploads",
                log_format="json",
                log_level="INFO",
            )
            with _offline_app_context(
                settings, assistant=_ConfigurableAssistant(mode="RETRIEVAL"), log_stream=stream
            ) as (app, _):
                with TestClient(app) as client:
                    resp = client.post(
                        "/api/v1/chat",
                        json={"question": raw_question},
                        headers={"Authorization": f"Bearer {fake_api_key}"},
                    )
        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        telemetry_events = [
            json.loads(line) for line in lines if '"assistant_request_telemetry"' in line
        ]
        if resp.status_code != 200 or not telemetry_events:
            return False, f"status={resp.status_code}, count={len(telemetry_events)}"
        ev = RequestTelemetryEvent.model_validate(telemetry_events[-1])
        leaks = detect_telemetry_pii_or_secret_leaks(
            telemetry_events[-1], forbidden_literals=(raw_question, fake_api_key)
        )
        passed = (
            not leaks
            and ev.question_sha256 == hash_text_sha256(raw_question, length=16)
            and ev.http_status == 200
            and ev.total_latency_ms >= 0.0
        )
        return passed, f"sha={ev.question_sha256}, leaks={leaks}"

    if probe_kind == "TELEMETRY_SUMMARY_P50_P95_AND_RATES":
        now_iso = datetime.now(UTC).isoformat()
        ev1 = RequestTelemetryEvent(
            timestamp=now_iso,
            request_id="req-1",
            request_mode="DIRECT_QA",
            route="RETRIEVAL_ONLY",
            http_status=200,
            total_latency_ms=10.0,
            tool_count=1,
            tool_names=("search_labor_law",),
            tool_durations_ms={"search_labor_law": 4.0},
            llm_call_count=1,
            clarification_count=0,
            guardrail_status="SUPPORTED",
        )
        ev2 = RequestTelemetryEvent(
            timestamp=now_iso,
            request_id="req-2",
            request_mode="CASE_ANALYSIS",
            route="CASE_ANALYSIS",
            http_status=200,
            total_latency_ms=30.0,
            tool_count=2,
            tool_names=("calculate_probation_terms",),
            tool_durations_ms={"calculate_probation_terms": 2.0},
            llm_call_count=1,
            clarification_count=1,
            guardrail_status="CLARIFICATION_REQUIRED",
        )
        empty_summary = summarize_telemetry_jsonl([])
        report = summarize_telemetry_jsonl(
            [ev1.model_dump_json(), "not-json", ev2.model_dump_json()]
        )
        passed = (
            empty_summary.latency_ms.p50_ms is None
            and empty_summary.clarification_rate is None
            and report.total_requests == 2
            and report.invalid_lines_skipped == 1
            and report.latency_ms.p50_ms == 20.0
            and report.clarification_rate == 0.5
            and report.pii_leak_detected == 0
        )
        return passed, f"p50={report.latency_ms.p50_ms}, clar_rate={report.clarification_rate}"

    if probe_kind == "STRUCTURAL_DOC_RUNBOOKS_AND_MCP_SPIKE_PRESENT":
        required_files = (
            root / "docs/operations/backup_restore.md",
            root / "docs/operations/index_rebuild_and_checksums.md",
            root / "docs/operations/deployment_profiles.md",
            root / "docs/architecture/mcp_compatibility_spike.md",
        )
        missing = [str(p.relative_to(root)) for p in required_files if not p.is_file()]
        spike_text = (
            (root / "docs/architecture/mcp_compatibility_spike.md").read_text(encoding="utf-8")
            if (root / "docs/architecture/mcp_compatibility_spike.md").is_file()
            else ""
        )
        has_decision = "2026-07-28" in spike_text and "v2.0" in spike_text
        passed = not missing and has_decision
        return passed, f"missing={missing}, has_decision={has_decision}"

    return False, f"unknown_telemetry_probe:{probe_kind}"


def evaluate_week15_cases(
    cases: Sequence[Week15HardeningCase],
    *,
    root: Path,
    thresholds_path: Path = DEFAULT_THRESHOLDS_REGISTRY_PATH,
    dataset_path: Path = DEFAULT_WEEK15_DATASET_PATH,
) -> tuple[dict[str, Any], int]:
    """Run all 30 Week 15 offline checks across the 3 LOCKED v2.0 Week 15 gates."""
    registry_json = json.loads(thresholds_path.read_text(encoding="utf-8"))
    v2_0 = registry_json["releases"]["v2_0"]
    v2_metrics_spec: dict[str, dict[str, Any]] = v2_0["metrics"]

    outcomes: list[dict[str, Any]] = []
    failures: list[str] = []

    backup_total = 0
    backup_ok = 0
    security_total = 0
    security_ok = 0
    safety_policy_violations = 0

    for case in cases:
        if case.category == "BACKUP_RESTORE_DRILL":
            backup_total += 1
            passed, detail = _probe_backup_restore(case.probe_kind)
            if passed:
                backup_ok += 1
        elif case.category == "PUBLIC_PROFILE_SECURITY":
            security_total += 1
            passed, detail = _probe_public_security(case.probe_kind)
            if passed:
                security_ok += 1
        elif case.category == "CPU_LOAD_TEST_SAFETY":
            passed, detail, violations = _probe_cpu_load(case.probe_kind, case)
            safety_policy_violations += violations
            if not passed and violations == 0:
                safety_policy_violations += 1
        else:
            passed, detail = _probe_telemetry(case.probe_kind, root)

        if not passed:
            failures.append(f"{case.case_id}:{case.probe_kind}:{detail}")
        outcomes.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "probe_kind": case.probe_kind,
                "passed": passed,
                "detail": detail,
            }
        )

    backup_pass_rate = round(backup_ok / backup_total, 6) if backup_total else 0.0
    security_pass_rate = round(security_ok / security_total, 6) if security_total else 0.0
    computed_metrics: dict[str, float | int] = {
        "backup_restore_drill_pass": backup_pass_rate,
        "public_profile_ownership_isolation_pass": security_pass_rate,
        "cpu_load_test_safety_policy_violations": safety_policy_violations,
    }

    gate_results: dict[str, dict[str, Any]] = {}
    gates_passed = 0
    for name, actual in computed_metrics.items():
        spec = v2_metrics_spec[name]
        ok = _verify_threshold_gate(actual, spec)
        if ok:
            gates_passed += 1
        else:
            failures.append(f"gate_failed:{name}:actual={actual}:threshold={spec}")
        gate_results[name] = {
            "status": "PASS" if ok else "FAIL",
            "threshold": spec,
            "actual": actual,
        }

    all_passed = not failures and all(o["passed"] for o in outcomes)
    report = {
        "release": "v2_0",
        "week": 15,
        "dataset_path": str(dataset_path).replace("\\", "/"),
        "frozen_final": any(c.frozen_final for c in cases),
        "thresholds_locked": bool(v2_0["signoff"]["locked"]),
        "threshold_lock_commit_sha": v2_0["signoff"]["lock_commit_sha"],
        "dataset_sha256_frozen": v2_0["signoff"]["dataset_sha256"],
        "offline_checks_passed": all_passed,
        "week15_gates_passed_count": gates_passed,
        "week15_gates_total": len(gate_results),
        "metrics": {
            "total_cases": len(cases),
            "passed_cases": sum(1 for o in outcomes if o["passed"]),
            **computed_metrics,
        },
        "gate_results": gate_results,
        "outcomes": outcomes,
        "failures": failures,
    }
    return report, 0 if all_passed else 1
