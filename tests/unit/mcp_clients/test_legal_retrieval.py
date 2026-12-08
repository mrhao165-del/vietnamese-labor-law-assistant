"""Offline unit tests for LegalRetrievalMcpClient Week 14 temporal and source arguments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import (
    LegalRetrievalMcpClient,
    McpProtocolError,
)


@dataclass
class _FakeCallResult:
    structuredContent: dict[str, Any] | None
    isError: bool = False


class _FakeSession:
    def __init__(self, responses: list[_FakeCallResult]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        read_timeout_seconds: Any = None,
    ) -> _FakeCallResult:
        del read_timeout_seconds
        self.calls.append((name, arguments))
        return self._responses.pop(0)


def _ok_article_envelope(article_number: int = 35) -> _FakeCallResult:
    return _FakeCallResult(
        isError=False,
        structuredContent={
            "ok": True,
            "data": {
                "article_number": article_number,
                "article_title": f"Điều {article_number}",
                "document_id": "vn_bll_2019",
                "document_name": "Bộ luật Lao động 2019",
                "source_label": "45/2019/QH14",
                "clauses": [],
            },
            "error": None,
            "meta": {"tool": "get_article", "schema_version": "1.0", "request_id": "req-1"},
        },
    )


def _ok_clause_envelope(article_number: int = 35, clause_number: int = 1) -> _FakeCallResult:
    return _FakeCallResult(
        isError=False,
        structuredContent={
            "ok": True,
            "data": {
                "rank": 1,
                "chunk_id": "llv2_test",
                "document_id": "vn_bll_2019",
                "document_name": "Bộ luật Lao động 2019",
                "article_number": article_number,
                "clause_number": clause_number,
                "content": "Nội dung khoản",
                "score": 1.0,
                "source_label": "45/2019/QH14",
            },
            "error": None,
            "meta": {"tool": "get_clause", "schema_version": "1.0", "request_id": "req-2"},
        },
    )


def _ok_search_envelope() -> _FakeCallResult:
    return _FakeCallResult(
        isError=False,
        structuredContent={
            "ok": True,
            "data": {
                "query": "Điều 35",
                "retrieval_mode": "hybrid",
                "candidate_k": 10,
                "top_k": 5,
                "applied_filters": {},
                "result_count": 0,
                "results": [],
            },
            "error": None,
            "meta": {"tool": "search_labor_law", "schema_version": "1.0", "request_id": "req-3"},
        },
    )


@pytest.mark.asyncio
async def test_legal_retrieval_mcp_client_omits_optional_week14_args_when_none() -> None:
    client = LegalRetrievalMcpClient()
    session = _FakeSession(
        [_ok_search_envelope(), _ok_article_envelope(35), _ok_clause_envelope(35, 1)]
    )

    search_res = await client.search_labor_law(session, "Điều 35", top_k=5)  # type: ignore[arg-type]
    article_res = await client.get_article(session, 35)  # type: ignore[arg-type]
    clause_res = await client.get_clause(session, 35, 1)  # type: ignore[arg-type]

    assert search_res.ok is True
    assert article_res.ok is True
    assert clause_res.ok is True
    assert session.calls == [
        ("search_labor_law", {"query": "Điều 35", "top_k": 5}),
        ("get_article", {"article_number": 35}),
        ("get_clause", {"article_number": 35, "clause_number": 1}),
    ]


@pytest.mark.asyncio
async def test_legal_retrieval_mcp_client_forwards_temporal_and_source_args() -> None:
    client = LegalRetrievalMcpClient()
    session = _FakeSession(
        [
            _ok_search_envelope(),
            _ok_article_envelope(35),
            _ok_clause_envelope(35, 1),
        ]
    )

    await client.search_labor_law(
        session,  # type: ignore[arg-type]
        "Điều 35",
        top_k=3,
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2021-01-01",
        as_of_date="2024-06-01",
    )
    await client.get_article(
        session,  # type: ignore[arg-type]
        35,
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2021-01-01",
        as_of_date="2024-06-01",
        query_text="45/2019/QH14",
    )
    await client.get_clause(
        session,  # type: ignore[arg-type]
        35,
        1,
        document_id="vn_bll_2019",
        document_version_id="vn_bll_2019@2021-01-01",
        as_of_date="2024-06-01",
        query_text="Bộ luật Lao động 2019",
    )

    assert session.calls == [
        (
            "search_labor_law",
            {
                "query": "Điều 35",
                "top_k": 3,
                "document_id": "vn_bll_2019",
                "document_version_id": "vn_bll_2019@2021-01-01",
                "as_of_date": "2024-06-01",
            },
        ),
        (
            "get_article",
            {
                "article_number": 35,
                "document_id": "vn_bll_2019",
                "document_version_id": "vn_bll_2019@2021-01-01",
                "as_of_date": "2024-06-01",
                "query_text": "45/2019/QH14",
            },
        ),
        (
            "get_clause",
            {
                "article_number": 35,
                "clause_number": 1,
                "document_id": "vn_bll_2019",
                "document_version_id": "vn_bll_2019@2021-01-01",
                "as_of_date": "2024-06-01",
                "query_text": "Bộ luật Lao động 2019",
            },
        ),
    ]


@pytest.mark.asyncio
async def test_legal_retrieval_mcp_client_parses_ambiguous_document_error() -> None:
    client = LegalRetrievalMcpClient()
    session = _FakeSession(
        [
            _FakeCallResult(
                isError=True,
                structuredContent={
                    "ok": False,
                    "data": None,
                    "error": {
                        "code": "AMBIGUOUS_DOCUMENT",
                        "message": "Multiple candidate legal documents match query.",
                        "retryable": False,
                        "details": {
                            "candidate_documents_summary": (
                                "vn_bll_2019 (Bộ luật Lao động 2019); "
                                "vn_bll_partial (Văn bản hợp nhất 99)"
                            )
                        },
                    },
                    "meta": {"tool": "get_article", "schema_version": "1.0", "request_id": "r-amb"},
                },
            )
        ]
    )

    resp = await client.get_article(session, 35)  # type: ignore[arg-type]
    assert resp.ok is False
    assert resp.error is not None
    assert resp.error.code == "AMBIGUOUS_DOCUMENT"
    summary = resp.error.details["candidate_documents_summary"]
    assert isinstance(summary, str)
    assert "vn_bll_2019 (Bộ luật Lao động 2019)" in summary
    assert "vn_bll_partial (Văn bản hợp nhất 99)" in summary

    bad_session = _FakeSession(
        [
            _FakeCallResult(
                isError=False,
                structuredContent={
                    "ok": False,
                    "data": None,
                    "error": {"code": "AMBIGUOUS_DOCUMENT", "message": "x", "retryable": False},
                    "meta": {"tool": "get_article", "schema_version": "1.0", "request_id": "r-bad"},
                },
            )
        ]
    )
    with pytest.raises(McpProtocolError, match="error flag did not match"):
        await client.get_article(bad_session, 35)  # type: ignore[arg-type]
