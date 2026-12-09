"""Offline unit tests covering FastAPI route error and filtering branches in api.main."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vietnamese_labor_law_assistant.api import main as api_main
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    get_conversation_repository,
    get_legal_retriever,
    get_rag_service,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.retrieval.errors import (
    ArticleNotFoundError,
    ClauseNotFoundError,
)
from vietnamese_labor_law_assistant.retrieval.models import (
    RetrievalMode,
    RetrievedChunk,
    SearchResponse,
)


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


class _UnusedAssistant:
    async def run(self, question: str, **_: Any) -> Any:
        del question
        raise AssertionError("not reached when conversation_id is missing")


class _RuntimeFailRag:
    def __init__(self, code: str) -> None:
        self.code = code

    def query(self, question: str, top_k: int, include_contexts: bool) -> Any:
        del question, top_k, include_contexts
        raise RuntimeError(self.code)


class _SearchBranchRetriever:
    def __init__(self, *, fail_search: bool = False) -> None:
        self.fail_search = fail_search

    def search(self, query: str, **kwargs: Any) -> SearchResponse:
        if self.fail_search:
            raise ArticleNotFoundError("no matching article")
        row = RetrievedChunk(
            rank=1,
            score=0.9,
            dense_score=0.8,
            sparse_score=0.7,
            rrf_score=0.75,
            reranker_score=0.95,
            chunk_id="chunk-1",
            document_id="law",
            document_name="Law",
            article_number=35,
            content="Nội dung Điều 35",
            source_file="labor_law.docx",
            source_block_start=0,
            source_block_end=1,
            content_sha256="a" * 64,
        )
        return SearchResponse(
            query=query,
            request_id=kwargs["request_id"],
            mode=RetrievalMode.DENSE,
            candidate_k=10,
            top_k=5,
            applied_filters={},
            results=[row],
            result_count=1,
            cache_size=0,
        )

    def get_clause(self, article_number: int, clause_number: int) -> Any:
        del article_number, clause_number
        raise ClauseNotFoundError("missing clause")


def test_api_main_conversation_query_and_search_branches(tmp_path: Path) -> None:
    repo = ConversationRepository(tmp_path / "routes.sqlite3")
    repo.initialize()

    unconfigured = Settings(app_db_path=tmp_path / "routes.sqlite3")
    unconf_app = create_app(unconfigured, semantic_scorer=_ReadyScorer())
    unconf_app.dependency_overrides[get_rag_service] = lambda: _RuntimeFailRag("LLM_NOT_CONFIGURED")
    with TestClient(unconf_app) as client:
        assert client.post("/api/v1/query", json={"question": "Điều 35?"}).status_code == 503
        assert client.post("/api/v1/rag/query", json={"question": "Điều 35?"}).status_code == 503

    configured = Settings(
        app_db_path=tmp_path / "routes.sqlite3",
        openai_api_key=SecretStr("key"),
        llm_model="model",
    )
    app = create_app(configured, semantic_scorer=_ReadyScorer())
    app.dependency_overrides[get_conversation_repository] = lambda: repo
    app.dependency_overrides[get_assistant_service] = _UnusedAssistant
    app.dependency_overrides[get_rag_service] = lambda: _RuntimeFailRag("LLM_NOT_CONFIGURED")
    app.dependency_overrides[get_legal_retriever] = _SearchBranchRetriever

    with TestClient(app) as client:
        created = client.post("/api/v1/conversations", json={"title": "Hồ sơ mới"})
        assert created.status_code == 200
        conv_id = created.json()["id"]
        assert client.delete(f"/api/v1/conversations/{conv_id}").status_code == 204
        assert client.delete("/api/v1/conversations/missing-id").status_code == 404
        assert (
            client.put("/api/v1/messages/missing-msg/feedback", json={"value": "up"}).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/chat",
                json={"question": "Kiểm tra", "conversation_id": "missing-id"},
            ).status_code
            == 404
        )
        assert client.post("/api/v1/query", json={"question": "Điều 35?"}).status_code == 503
        assert client.post("/api/v1/rag/query", json={"question": "Điều 35?"}).status_code == 503

        app.dependency_overrides[get_rag_service] = lambda: _RuntimeFailRag("DOWNSTREAM")
        resp_qdrant = client.post("/api/v1/query", json={"question": "Điều 35?"})
        assert resp_qdrant.status_code == 503
        assert resp_qdrant.json()["error_code"] == "QDRANT_UNAVAILABLE"

        stripped = client.post(
            "/api/v1/search",
            json={
                "query": "Điều 35",
                "mode": "dense",
                "include_content": False,
                "include_scores": False,
            },
        )
        assert stripped.status_code == 200
        first_row = stripped.json()["results"][0]
        assert "content" not in first_row
        assert "score" not in first_row
        assert "reranker_score" not in first_row

        assert client.get("/api/v1/articles/35/clauses/99").status_code == 404

        app.dependency_overrides[get_legal_retriever] = lambda: _SearchBranchRetriever(
            fail_search=True
        )
        assert (
            client.post("/api/v1/search", json={"query": "Điều 999", "mode": "dense"}).status_code
            == 404
        )
        assert api_main.app is not None
