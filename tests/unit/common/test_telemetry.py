"""Offline unit tests for sanitized telemetry contract and JSONL log aggregation."""

from __future__ import annotations

import json

import pytest

from vietnamese_labor_law_assistant.common.telemetry import (
    RequestTelemetryEvent,
    compute_percentile_ms,
    detect_telemetry_pii_or_secret_leaks,
    summarize_telemetry_jsonl,
)


def test_telemetry_empty_input_returns_honest_none_without_fabrication() -> None:
    report = summarize_telemetry_jsonl(["", "not-valid-json", json.dumps(["array"])])
    assert report.total_requests == 0
    assert report.invalid_lines_skipped == 2
    assert report.latency_ms.count == 0
    assert report.latency_ms.p50_ms is None
    assert report.latency_ms.p95_ms is None
    assert report.clarification_rate is None
    assert report.pii_leak_detected == 0
    assert compute_percentile_ms([], 0.5) is None
    with pytest.raises(ValueError, match="quantile"):
        compute_percentile_ms([10.0], 1.5)


def test_telemetry_summarizes_percentiles_distributions_and_detects_leaks() -> None:
    ev1 = RequestTelemetryEvent(
        timestamp="2026-12-08T00:00:00Z",
        request_id="req-1",
        case_id="case-1",
        request_mode="DIRECT_QA",
        route="RETRIEVAL_ONLY",
        intent="RETRIEVAL_ONLY",
        http_status=200,
        total_latency_ms=100.0,
        node_durations_ms={"classify_intent": 20.0, "retrieval_tools": 50.0},
        model_durations_ms={"reranker": 30.0},
        tool_durations_ms={"search_labor_law": 48.0},
        tool_count=1,
        tool_names=("search_labor_law",),
        llm_call_count=2,
        structured_retry_count=0,
        clarification_count=0,
        guardrail_status="SUPPORTED",
        question_sha256="a" * 16,
    )
    ev2 = RequestTelemetryEvent(
        timestamp="2026-12-08T00:00:02Z",
        request_id="req-2",
        case_id="case-2",
        request_mode="CASE_ANALYSIS",
        route="CASE_ANALYSIS",
        http_status=200,
        total_latency_ms=300.0,
        node_durations_ms={"case_intake": 120.0},
        tool_durations_ms={"get_article": 12.0},
        tool_count=1,
        tool_names=("get_article",),
        tool_error_codes=("AMBIGUOUS_DOCUMENT",),
        llm_call_count=1,
        structured_retry_count=1,
        clarification_count=1,
        guardrail_status="CLARIFICATION_REQUIRED",
        failure_code="AMBIGUOUS_DOCUMENT",
        question_sha256="b" * 16,
    )
    non_telemetry_line = json.dumps({"event": "api_request_completed", "status": 200})
    leaked_line = json.dumps({"event": "leaked_debug", "raw_text": "Nguyen Van B CCCD 999999999"})

    report = summarize_telemetry_jsonl(
        [
            ev1.model_dump_json(),
            non_telemetry_line,
            leaked_line,
            ev2.model_dump_json(),
        ],
        forbidden_literals=("Nguyen Van B",),
    )

    assert report.total_requests == 2
    assert report.invalid_lines_skipped == 0
    assert report.latency_ms.p50_ms == 200.0
    assert report.latency_ms.p95_ms == 290.0
    assert report.latency_ms.max_ms == 300.0
    assert report.by_request_mode == {"CASE_ANALYSIS": 1, "DIRECT_QA": 1}
    assert report.by_route == {"CASE_ANALYSIS": 1, "RETRIEVAL_ONLY": 1}
    assert report.tool_usage_counts == {"get_article": 1, "search_labor_law": 1}
    assert report.tool_error_counts == {"AMBIGUOUS_DOCUMENT": 1}
    assert report.guardrail_status_counts == {
        "CLARIFICATION_REQUIRED": 1,
        "SUPPORTED": 1,
    }
    assert report.failure_code_counts == {"AMBIGUOUS_DOCUMENT": 1}
    assert report.clarification_rate == 0.5
    assert report.max_llm_calls == 2
    assert report.max_tool_calls == 1
    assert report.pii_leak_detected == 2

    fake_key = "sk-" + "k" * 24
    assert detect_telemetry_pii_or_secret_leaks(
        {"event": "bad", "nested": [{"text": f"leak {fake_key}"}], "document_text": "secret"},
        forbidden_literals=("leak ",),
    )

    structlog_json_line = json.dumps({**ev1.model_dump(mode="json"), "level": "info"})
    parsed_ev = RequestTelemetryEvent.model_validate(json.loads(structlog_json_line))
    assert parsed_ev.level == "info"
    structlog_summary = summarize_telemetry_jsonl([structlog_json_line])
    assert structlog_summary.total_requests == 1
    assert structlog_summary.invalid_lines_skipped == 0
