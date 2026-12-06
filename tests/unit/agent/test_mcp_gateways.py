from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from vietnamese_labor_law_assistant.agent.errors import CalculatorToolError, RetrievalToolError
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    PlannedGatewayCall,
    RetrievalMcpGateway,
)


class _Response:
    def model_dump(self, *, mode: str) -> dict[str, Any]:
        assert mode == "json"
        return {"ok": True}


class _RetrievalClient:
    def __init__(self, *, slow_clause: bool = False, fail_second: bool = False) -> None:
        self.article_number: int | None = None
        self.session_opens = 0
        self.calls: list[str] = []
        self.slow_clause = slow_clause
        self.fail_second = fail_second

    @asynccontextmanager
    async def session(self):
        self.session_opens += 1
        yield object()

    async def get_article(self, session: object, article_number: int) -> _Response:
        del session
        self.calls.append("get_article")
        self.article_number = article_number
        return _Response()

    async def get_clause(
        self, session: object, article_number: int, clause_number: int
    ) -> _Response:
        del session, article_number, clause_number
        self.calls.append("get_clause")
        if self.slow_clause:
            await asyncio.sleep(0.1)
        if self.fail_second:
            raise OSError("broken stdio pipe")
        return _Response()

    async def search_labor_law(self, session: object, **kwargs: Any) -> _Response:
        del session, kwargs
        self.calls.append("search_labor_law")
        return _Response()

    async def get_document_metadata(self, session: object) -> _Response:
        del session
        self.calls.append("get_document_metadata")
        return _Response()


class _CalculatorClient:
    def __init__(self) -> None:
        self.session_opens = 0
        self.calls: list[str] = []

    @asynccontextmanager
    async def session(self):
        self.session_opens += 1
        yield object()

    async def calculate_notice_period(self, session: object, **kwargs: Any) -> _Response:
        del session, kwargs
        self.calls.append("calculate_notice_period")
        return _Response()

    async def calculate_contract_duration(self, session: object, **kwargs: Any) -> _Response:
        del session, kwargs
        self.calls.append("calculate_contract_duration")
        return _Response()


@pytest.mark.asyncio
async def test_get_article_adapts_router_article_id_to_mcp_article_number() -> None:
    client = _RetrievalClient()

    response = await RetrievalMcpGateway(cast(Any, client)).execute(
        "get_article", {"article_id": 35}
    )

    assert response == {"ok": True}
    assert client.article_number == 35


@pytest.mark.asyncio
async def test_execute_batch_reuses_single_session_and_rejects_empty_or_invalid() -> None:
    ret_client = _RetrievalClient()
    ret_gateway = RetrievalMcpGateway(cast(Any, ret_client))

    assert await ret_gateway.execute_batch([]) == []
    assert ret_client.session_opens == 0

    with pytest.raises(RetrievalToolError, match="not a retrieval tool"):
        await ret_gateway.execute_batch(
            [PlannedGatewayCall(tool_name="calculate_notice_period", arguments={})]
        )
    assert ret_client.session_opens == 0

    results = await ret_gateway.execute_batch(
        [
            PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35}),
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 20, "clause_number": 1}
            ),
        ]
    )
    assert results == [{"ok": True}, {"ok": True}]
    assert ret_client.session_opens == 1
    assert ret_client.calls == ["get_article", "get_clause"]

    calc_client = _CalculatorClient()
    calc_gateway = CalculatorMcpGateway(cast(Any, calc_client))
    assert await calc_gateway.execute_batch([]) == []
    with pytest.raises(CalculatorToolError, match="not a calculator tool"):
        await calc_gateway.execute_batch(
            [PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35})]
        )
    assert calc_client.session_opens == 0
    calc_results = await calc_gateway.execute_batch(
        [
            PlannedGatewayCall(
                tool_name="calculate_notice_period", arguments={"contract_type": "INDEFINITE"}
            ),
            PlannedGatewayCall(
                tool_name="calculate_contract_duration",
                arguments={
                    "contract_type": "FIXED_TERM",
                    "start_date": "2025-01-01",
                    "end_date": "2026-01-01",
                },
            ),
        ]
    )
    assert calc_results == [{"ok": True}, {"ok": True}]
    assert calc_client.session_opens == 1


@pytest.mark.asyncio
async def test_execute_batch_aborts_cleanly_after_timeout_or_transport_error() -> None:
    slow_client = _RetrievalClient(slow_clause=True)
    timed_out = await RetrievalMcpGateway(cast(Any, slow_client)).execute_batch(
        [
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 20, "clause_number": 1}
            ),
            PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35}),
        ],
        per_call_timeout_seconds=0.01,
    )
    assert timed_out[0]["ok"] is False
    assert timed_out[0]["error"]["code"] == "MCP_CALL_TIMEOUT"
    assert timed_out[1]["error"]["code"] == "MCP_BATCH_ABORTED_AFTER_TRANSPORT_ERROR"
    assert slow_client.calls == ["get_clause"]

    broken_client = _RetrievalClient(fail_second=True)
    errored = await RetrievalMcpGateway(cast(Any, broken_client)).execute_batch(
        [
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 20, "clause_number": 1}
            ),
            PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35}),
        ]
    )
    assert errored[0]["error"]["code"] == "MCP_TRANSPORT_ERROR"
    assert errored[1]["error"]["code"] == "MCP_BATCH_ABORTED_AFTER_TRANSPORT_ERROR"
    assert broken_client.calls == ["get_clause"]


@pytest.mark.asyncio
async def test_execute_batch_preserves_results_when_session_teardown_raises() -> None:
    class _TeardownFailClient(_RetrievalClient):
        @asynccontextmanager
        async def session(self):
            self.session_opens += 1
            try:
                yield object()
            finally:
                raise RuntimeError("teardown boom")

    class _InitTimeoutSession:
        async def __aenter__(self) -> object:
            raise TimeoutError("init timeout")

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            del exc_type, exc, tb

    class _InitTimeoutClient(_RetrievalClient):
        def session(self) -> _InitTimeoutSession:  # type: ignore[override]
            return _InitTimeoutSession()

    teardown_client = _TeardownFailClient(slow_clause=True)
    timed_out = await RetrievalMcpGateway(cast(Any, teardown_client)).execute_batch(
        [
            PlannedGatewayCall(
                tool_name="get_clause", arguments={"article_number": 20, "clause_number": 1}
            ),
            PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35}),
        ],
        per_call_timeout_seconds=0.01,
    )
    assert timed_out[0]["error"]["code"] == "MCP_CALL_TIMEOUT"
    assert timed_out[1]["error"]["code"] == "MCP_BATCH_ABORTED_AFTER_TRANSPORT_ERROR"

    init_timeout_client = _InitTimeoutClient()
    init_timed_out = await RetrievalMcpGateway(cast(Any, init_timeout_client)).execute_batch(
        [PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35})]
    )
    assert init_timed_out[0]["error"]["code"] == "MCP_SESSION_INIT_TIMEOUT"

    calc_timed_out = await CalculatorMcpGateway(cast(Any, init_timeout_client)).execute_batch(
        [PlannedGatewayCall(tool_name="calculate_notice_period", arguments={})]
    )
    assert calc_timed_out[0]["error"]["code"] == "MCP_SESSION_INIT_TIMEOUT"


@pytest.mark.asyncio
async def test_gateways_handle_search_metadata_init_errors_and_invalid_inputs() -> None:
    ret_client = _RetrievalClient()
    ret_gw = RetrievalMcpGateway(cast(Any, ret_client))

    with pytest.raises(RetrievalToolError, match="unknown retrieval tool"):
        await ret_gw.execute("no_such_tool", {})
    with pytest.raises(RetrievalToolError, match="positive integer"):
        await ret_gw.execute("get_article", {"article_number": 0})
    with pytest.raises(RetrievalToolError, match="positive integer"):
        await ret_gw.execute("get_clause", {"article_number": 35, "clause_number": True})

    meta_and_search = await ret_gw.execute_batch(
        [
            PlannedGatewayCall(tool_name="search_labor_law", arguments={"query": "hợp đồng"}),
            PlannedGatewayCall(tool_name="get_document_metadata", arguments={}),
        ]
    )
    assert meta_and_search == [{"ok": True}, {"ok": True}]
    assert ret_client.calls == ["search_labor_law", "get_document_metadata"]

    with pytest.raises(CalculatorToolError, match="unknown calculator tool"):
        await CalculatorMcpGateway(cast(Any, _CalculatorClient())).execute("bad_calc", {})

    class _InitFailSession:
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        async def __aenter__(self) -> object:
            raise self.exc

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            del exc_type, exc, tb

    class _BrokenSessionClient:
        def session(self) -> _InitFailSession:
            return _InitFailSession(RuntimeError("spawn error"))

    ret_err = await RetrievalMcpGateway(cast(Any, _BrokenSessionClient())).execute_batch(
        [PlannedGatewayCall(tool_name="get_article", arguments={"article_number": 35})]
    )
    assert ret_err[0]["error"]["code"] == "MCP_SESSION_INIT_ERROR"

    calc_err = await CalculatorMcpGateway(cast(Any, _BrokenSessionClient())).execute_batch(
        [PlannedGatewayCall(tool_name="calculate_notice_period", arguments={})]
    )
    assert calc_err[0]["error"]["code"] == "MCP_SESSION_INIT_ERROR"

    # Preserve CalculatorMcpGateway batch output even if session teardown fails.
    class _TeardownCalcClient(_CalculatorClient):
        @asynccontextmanager
        async def session(self):
            try:
                yield object()
            finally:
                raise RuntimeError("calc teardown boom")

    calc_teardown_ok = await CalculatorMcpGateway(cast(Any, _TeardownCalcClient())).execute_batch(
        [PlannedGatewayCall(tool_name="calculate_notice_period", arguments={})]
    )
    assert calc_teardown_ok == [{"ok": True}]
