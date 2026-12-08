"""Week 15 offline E2E integration test: WAL, backup/restore, public security, overload & logs."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import docx
import httpx
import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import SecretStr

from vietnamese_labor_law_assistant.agent.assistant_service import AssistantResult
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, WorkflowStatus
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.agent.models import AgentResult
from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.backup_restore import run_backup_restore_drill
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.db_schema import HEAD_DATABASE_REVISION
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    resolve_conversation_repository,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.api.security import issue_hs256_jwt
from vietnamese_labor_law_assistant.common.logging import (
    configure_logging,
    hash_text_sha256,
)
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.common.telemetry import (
    RequestTelemetryEvent,
    detect_telemetry_pii_or_secret_leaks,
    summarize_telemetry_jsonl,
)


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _E2EAssistant:
    def __init__(self, *, sleep_seconds: float = 0.0) -> None:
        self.sleep_seconds = sleep_seconds

    async def run(
        self, question: str, *, include_trace: bool = False, **kwargs: Any
    ) -> AssistantResult:
        del include_trace, kwargs
        if self.sleep_seconds > 0.0:
            await asyncio.sleep(self.sleep_seconds)
        return AssistantResult(
            request_mode=RequestMode.DIRECT_QA,
            agent_result=AgentResult(
                request_id="w15-e2e-req",
                question=question,
                intent=AgentIntent.RETRIEVAL_ONLY,
                router_decision="RETRIEVAL_ONLY",
                status=WorkflowStatus.WORKFLOW_VALID,
                answer="Theo Điều 35 Bộ luật Lao động 2019 (45/2019/QH14)...",
                disclaimer="Tham khảo pháp luật lao động.",
                citations=[],
                tool_trace=[],
                workflow_verification={"status": "PASS"},
                verification={"status": "SUPPORTED", "claims": [], "warnings": []},
                latency_ms=3,
            ),
        )


def _docx_payload(text: str) -> bytes:
    document = docx.Document()
    document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_week15_public_security_isolation_backup_and_sanitized_telemetry_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signing_key = "w15-e2e-hs256-key-" + "x" * 24
    fake_caller_secret = "sk-" + "s" * 24
    raw_question = "Hợp đồng xác định thời hạn 12 tháng cần báo trước mấy ngày?"
    db_path = tmp_path / "runtime.sqlite3"
    uploads_dir = tmp_path / "uploads"
    log_buffer = io.StringIO()

    real_configure_logging = configure_logging
    monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
    monkeypatch.setattr(
        api_main,
        "configure_logging",
        lambda cfg: real_configure_logging(cfg, stream=log_buffer),
    )

    try:
        # 1. Fail-closed /ready and upload when public lacks signing key
        unconf_settings = Settings(
            app_db_path=tmp_path / "unconf.sqlite3",
            document_storage_root=tmp_path / "unconf_uploads",
            deployment_profile="public",
            public_jwt_signing_key=None,
            document_public_upload_enabled=False,
        )
        unconf_repo = ConversationRepository(
            unconf_settings.app_db_path, deployment_profile="public"
        )
        unconf_repo.initialize()
        unconf_app = create_app(unconf_settings, semantic_scorer=_ReadyScorer())
        unconf_app.dependency_overrides[get_assistant_service] = lambda: _E2EAssistant()
        unconf_app.dependency_overrides[resolve_conversation_repository] = lambda: unconf_repo
        with TestClient(unconf_app) as client:
            ready_fail = client.get("/ready")
            assert ready_fail.status_code == 503
            assert ready_fail.json()["checks"]["public_auth_configured"] is False

        # 2. Full public profile with HS256 JWT + rate limit + uploads + SQLite WAL
        pub_settings = Settings(
            app_db_path=db_path,
            document_storage_root=uploads_dir,
            deployment_profile="public",
            public_jwt_signing_key=SecretStr(signing_key),
            public_rate_limit_enabled=True,
            public_rate_limit_chat_per_minute=3,
            public_rate_limit_upload_per_minute=2,
            public_rate_limit_general_per_minute=50,
            document_public_upload_enabled=True,
            log_format="json",
            log_level="INFO",
        )
        pub_repo = ConversationRepository(db_path, deployment_profile="public")
        pub_repo.initialize()
        pub_app = create_app(pub_settings, semantic_scorer=_ReadyScorer())
        pub_app.dependency_overrides[get_assistant_service] = lambda: _E2EAssistant()
        pub_app.dependency_overrides[resolve_conversation_repository] = lambda: pub_repo

        now_ts = int(time.time())
        tok_a = issue_hs256_jwt(subject="user-a", secret=signing_key, now_ts=now_ts)
        tok_b = issue_hs256_jwt(subject="user-b", secret=signing_key, now_ts=now_ts)

        with TestClient(pub_app) as client:
            assert client.get("/ready").status_code == 200
            assert client.get("/api/v1/conversations").status_code == 401

            # Owner A chats, creates case, and uploads DOCX
            chat_a = client.post(
                "/api/v1/chat",
                json={"question": raw_question},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert chat_a.status_code == 200
            conv_a = chat_a.json()["conversation_id"]
            msg_a = chat_a.json()["assistant_message_id"]

            case_a_resp = client.post(
                "/api/v1/cases",
                json={"title": "Hồ sơ A", "conversation_id": conv_a},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert case_a_resp.status_code == 201
            case_a = case_a_resp.json()["id"]

            up_a = client.post(
                f"/api/v1/cases/{case_a}/documents",
                headers={"Authorization": f"Bearer {tok_a}"},
                files={
                    "file": (
                        "hop_dong_a.docx",
                        _docx_payload("Hợp đồng lao động xác định thời hạn 12 tháng."),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
            )
            assert up_a.status_code == 201
            doc_a = up_a.json()["document"]["id"]

            # Owner B attempting cross-access (even with spoofed X-Owner-ID) is denied 403
            spoof_headers = {"Authorization": f"Bearer {tok_b}", "X-Owner-ID": "user-a"}
            assert (
                client.get(
                    f"/api/v1/conversations/{conv_a}/messages", headers=spoof_headers
                ).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/messages/{msg_a}/feedback",
                    json={"value": "down"},
                    headers=spoof_headers,
                ).status_code
                == 403
            )
            assert (
                client.delete(f"/api/v1/conversations/{conv_a}", headers=spoof_headers).status_code
                == 403
            )
            assert client.get(f"/api/v1/cases/{case_a}", headers=spoof_headers).status_code == 403
            assert (
                client.get(
                    f"/api/v1/cases/{case_a}/documents/{doc_a}/analysis", headers=spoof_headers
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/cases",
                    json={"title": "Hijack", "conversation_id": conv_a},
                    headers=spoof_headers,
                ).status_code
                == 403
            )

            # Burst chat triggers 429 with Retry-After cleanly without breaking /health
            for _ in range(2):
                assert (
                    client.post(
                        "/api/v1/chat",
                        json={"question": f"Điều 35 với token {fake_caller_secret}"},
                        headers={"Authorization": f"Bearer {tok_a}"},
                    ).status_code
                    == 200
                )
            rate_limited = client.post(
                "/api/v1/chat",
                json={"question": "Request 4 bị rate limit"},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert rate_limited.status_code == 429
            assert int(rate_limited.headers["Retry-After"]) >= 1
            assert client.get("/health").status_code == 200

        # 3. Verify SQLite WAL + online backup/restore drill preserves exact data and attachments
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            assert journal == "wal"

        drill = run_backup_restore_drill(
            db_path,
            tmp_path / "restore_drill",
            source_uploads_dir=uploads_dir,
        )
        assert drill.passed is True
        assert drill.alembic_revision == HEAD_DATABASE_REVISION
        assert drill.attachments_verified >= 1
        assert drill.row_counts_matched is True

        # 4. Verify structured JSON telemetry logs have 0 secret or plaintext query leaks
        log_lines = [line for line in log_buffer.getvalue().splitlines() if line.strip()]
        summary = summarize_telemetry_jsonl(
            log_lines, forbidden_literals=(raw_question, fake_caller_secret, signing_key)
        )
        assert summary.total_requests >= 3
        assert summary.pii_leak_detected == 0
        telemetry_rows = [
            json.loads(line) for line in log_lines if '"assistant_request_telemetry"' in line
        ]
        first_ev = RequestTelemetryEvent.model_validate(telemetry_rows[0])
        assert first_ev.question_sha256 == hash_text_sha256(raw_question, length=16)
        assert not detect_telemetry_pii_or_secret_leaks(
            telemetry_rows[0], forbidden_literals=(raw_question, fake_caller_secret, signing_key)
        )
    finally:
        structlog.reset_defaults()


def test_week15_concurrency_guard_overload_shed_503_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
    settings = Settings(
        app_db_path=tmp_path / "shed.sqlite3",
        document_storage_root=tmp_path / "uploads",
        api_max_concurrent_heavy_requests=1,
        api_overload_acquire_timeout_seconds=0.05,
    )
    repo = ConversationRepository(settings.app_db_path)
    repo.initialize()
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    app.dependency_overrides[get_assistant_service] = lambda: _E2EAssistant(sleep_seconds=0.18)
    app.dependency_overrides[resolve_conversation_repository] = lambda: repo

    async def _blast() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await asyncio.gather(
                *(
                    client.post("/api/v1/chat", json={"question": f"Điều 35 #{idx}"})
                    for idx in range(4)
                )
            )

    responses = asyncio.run(_blast())
    codes = [r.status_code for r in responses]
    assert 200 in codes
    assert 503 in codes
    assert all(
        r.json()["error_code"] == "SERVER_OVERLOADED" for r in responses if r.status_code == 503
    )
