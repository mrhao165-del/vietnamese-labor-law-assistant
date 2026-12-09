"""Week 16 full offline E2E regression & release verification for v2.0."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.dependencies import resolve_conversation_repository
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.api.security import issue_hs256_jwt
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.evaluation.security_and_release_v2 import (
    DEFAULT_THRESHOLDS_REGISTRY_PATH,
    DEFAULT_WEEK16_DATASET_PATH,
    audit_evidence_non_waiver,
    build_v2_0_checksums,
    evaluate_week16_security_cases,
    load_week16_security_cases,
)
from vietnamese_labor_law_assistant.ingestion.writers import read_articles_jsonl, read_chunks_jsonl
from vietnamese_labor_law_assistant.retrieval.article_coverage import audit_article_lookup_coverage
from vietnamese_labor_law_assistant.retrieval.service import LegalRetriever


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


def test_week16_full_release_regressions_security_and_checksums(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[2]

    # 1. Historical v1.0 canonical corpus regression (220/220 articles, 682 chunks untouched)
    articles = read_articles_jsonl(root / "data/processed/labor_law_articles.jsonl")
    chunks = read_chunks_jsonl(root / "data/processed/labor_law_clauses.jsonl")
    assert len(chunks) == 682
    coverage = audit_article_lookup_coverage(
        LegalRetriever(Settings(), chunks=chunks),
        (article.article_number for article in articles),
        chunks,
    )
    assert coverage.complete

    # 2. Week 16 36-case adversarial security suite & frozen evidence non-waiver
    cases = load_week16_security_cases(root / DEFAULT_WEEK16_DATASET_PATH)
    sec_report, exit_code = evaluate_week16_security_cases(
        cases,
        root=root,
        thresholds_path=root / DEFAULT_THRESHOLDS_REGISTRY_PATH,
        dataset_path=DEFAULT_WEEK16_DATASET_PATH,
    )
    assert exit_code == 0
    assert sec_report["week16_gates_passed_count"] == 2
    assert sec_report["metrics"]["passed_cases"] == 36
    waived_count, waiver_findings = audit_evidence_non_waiver(
        root, root / DEFAULT_THRESHOLDS_REGISTRY_PATH
    )
    assert waived_count == 0 and waiver_findings == []

    # 3. Public-profile cross-owner HTTP isolation against forged header escalation
    signing_key = "w16-e2e-signing-" + "k" * 24
    monkeypatch.setattr(api_main, "readiness", lambda _: {"retrieval": True, "llm": True})
    settings = Settings(
        app_db_path=tmp_path / "rel_sec.sqlite3",
        document_storage_root=tmp_path / "uploads",
        deployment_profile="public",
        public_jwt_signing_key=SecretStr(signing_key),
        public_rate_limit_enabled=True,
    )
    repo = ConversationRepository(settings.app_db_path, deployment_profile="public")
    repo.initialize()
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    app.dependency_overrides[resolve_conversation_repository] = lambda: repo

    now_ts = int(time.time())
    tok_a = issue_hs256_jwt(subject="owner-a", secret=signing_key, now_ts=now_ts)
    tok_b = issue_hs256_jwt(subject="owner-b", secret=signing_key, now_ts=now_ts)

    import asyncio

    async def _probe_http() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = await client.post(
                "/api/v1/cases",
                json={"title": "Release Security Case"},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert created.status_code == 201
            case_id = created.json()["id"]

            spoofed = await client.get(
                f"/api/v1/cases/{case_id}",
                headers={"Authorization": f"Bearer {tok_b}", "X-Owner-ID": "owner-a"},
            )
            assert spoofed.status_code == 403

            no_auth = await client.get(f"/api/v1/cases/{case_id}")
            assert no_auth.status_code == 401

    asyncio.run(_probe_http())

    # 4. Verify v2.0 checksums and manifest match actual disk bytes whenever present
    checksums_path = root / "evaluation/results/decision_support/v2_0/v2_0_checksums.json"
    if checksums_path.is_file():
        recorded = json.loads(checksums_path.read_text(encoding="utf-8"))
        live = build_v2_0_checksums(root)
        assert recorded["files"] == live["files"]
