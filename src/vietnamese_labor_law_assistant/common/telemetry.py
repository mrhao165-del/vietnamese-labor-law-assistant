"""Sanitized structured telemetry event contract and JSONL log aggregator (Week 15 v2.0)."""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .logging import REDACTED_VALUE, SECRET_STRING_PATTERNS, is_sensitive_log_key


class _StrictTelemetryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RequestTelemetryEvent(_StrictTelemetryModel):
    """Sanitized per-request observability payload free of prompts, secrets, and raw PII."""

    event: Literal["assistant_request_telemetry"] = "assistant_request_telemetry"
    level: str | None = Field(default=None, max_length=24)
    timestamp: str = Field(min_length=1, max_length=64)
    request_id: str = Field(min_length=1, max_length=120)
    case_id: str | None = Field(default=None, max_length=120)
    request_mode: str | None = Field(default=None, max_length=64)
    route: str | None = Field(default=None, max_length=80)
    intent: str | None = Field(default=None, max_length=80)
    http_status: int = Field(ge=100, le=599)
    total_latency_ms: float = Field(ge=0.0)
    node_durations_ms: dict[str, float] = Field(default_factory=dict)
    model_durations_ms: dict[str, float] = Field(default_factory=dict)
    tool_durations_ms: dict[str, float] = Field(default_factory=dict)
    tool_count: int = Field(default=0, ge=0)
    tool_names: tuple[str, ...] = ()
    tool_error_codes: tuple[str, ...] = ()
    llm_call_count: int = Field(default=0, ge=0)
    structured_retry_count: int = Field(default=0, ge=0)
    clarification_count: int = Field(default=0, ge=0)
    guardrail_status: str | None = Field(default=None, max_length=64)
    failure_code: str | None = Field(default=None, max_length=80)
    question_sha256: str | None = Field(default=None, max_length=64)


class LatencySummary(_StrictTelemetryModel):
    """Honest latency percentile summary (`None` when denominator count == 0)."""

    count: int = Field(ge=0)
    p50_ms: float | None = None
    p95_ms: float | None = None
    max_ms: float | None = None


class TelemetrySummaryReport(_StrictTelemetryModel):
    """Dashboard-ready summary reconstructed strictly from sanitized JSON logs."""

    total_requests: int = Field(ge=0)
    invalid_lines_skipped: int = Field(ge=0)
    latency_ms: LatencySummary
    by_request_mode: dict[str, int]
    by_route: dict[str, int]
    by_http_status: dict[str, int]
    tool_usage_counts: dict[str, int]
    tool_latency_ms: dict[str, LatencySummary]
    tool_error_counts: dict[str, int]
    guardrail_status_counts: dict[str, int]
    failure_code_counts: dict[str, int]
    clarification_rate: float | None = None
    max_llm_calls: int = Field(ge=0)
    max_tool_calls: int = Field(ge=0)
    pii_leak_detected: int = Field(ge=0)


def compute_percentile_ms(values: Sequence[float], quantile: float) -> float | None:
    """Compute linear-interpolated percentile rounded to 3 decimals, or None if empty."""
    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be between 0.0 and 1.0")
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = quantile * (len(ordered) - 1)
    lower = math.floor(pos)
    upper = math.ceil(pos)
    if lower == upper:
        return round(ordered[lower], 3)
    weight = pos - lower
    interpolated = ordered[lower] * (1.0 - weight) + ordered[upper] * weight
    return round(interpolated, 3)


def summarize_latencies(values: Sequence[float]) -> LatencySummary:
    """Summarize latency distribution without fabricating zeroes on empty input."""
    if not values:
        return LatencySummary(count=0, p50_ms=None, p95_ms=None, max_ms=None)
    return LatencySummary(
        count=len(values),
        p50_ms=compute_percentile_ms(values, 0.50),
        p95_ms=compute_percentile_ms(values, 0.95),
        max_ms=round(max(float(v) for v in values), 3),
    )


def _scan_payload_for_leaks(
    value: Any,
    *,
    path: str,
    forbidden_literals: tuple[str, ...],
    findings: list[str],
) -> None:
    if isinstance(value, Mapping):
        for raw_key, nested in value.items():
            key = str(raw_key)
            next_path = f"{path}.{key}" if path else key
            if is_sensitive_log_key(key) and nested not in (None, REDACTED_VALUE):
                findings.append(f"sensitive_key_exposed:{next_path}")
            _scan_payload_for_leaks(
                nested, path=next_path, forbidden_literals=forbidden_literals, findings=findings
            )
        return
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, item in enumerate(value):
            _scan_payload_for_leaks(
                item,
                path=f"{path}[{index}]",
                forbidden_literals=forbidden_literals,
                findings=findings,
            )
        return
    if isinstance(value, str):
        for pattern, _ in SECRET_STRING_PATTERNS:
            if REDACTED_VALUE not in value and pattern.search(value):
                findings.append(f"secret_pattern_exposed:{path}")
                break
        for literal in forbidden_literals:
            if literal in value:
                findings.append(f"forbidden_literal_exposed:{path}")
                break


def detect_telemetry_pii_or_secret_leaks(
    payload: Mapping[str, Any],
    *,
    forbidden_literals: Sequence[str] = (),
) -> list[str]:
    """Detect exposed sensitive keys, unredacted credentials, or caller PII/document substrings."""
    normalized_literals = tuple(
        item for item in forbidden_literals if isinstance(item, str) and len(item) >= 4
    )
    findings: list[str] = []
    _scan_payload_for_leaks(
        payload,
        path="",
        forbidden_literals=normalized_literals,
        findings=findings,
    )
    return findings


def summarize_telemetry_jsonl(
    lines: Iterable[str],
    *,
    forbidden_literals: Sequence[str] = (),
) -> TelemetrySummaryReport:
    """Reconstruct latency percentiles and tool/guardrail distributions from JSON log lines."""
    events: list[RequestTelemetryEvent] = []
    invalid_lines_skipped = 0
    pii_leak_detected = 0

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            invalid_lines_skipped += 1
            continue
        if not isinstance(parsed, dict):
            invalid_lines_skipped += 1
            continue

        leaks = detect_telemetry_pii_or_secret_leaks(parsed, forbidden_literals=forbidden_literals)
        pii_leak_detected += len(leaks)

        if parsed.get("event") != "assistant_request_telemetry":
            continue
        try:
            event = RequestTelemetryEvent.model_validate(parsed)
        except ValidationError:
            invalid_lines_skipped += 1
            continue
        events.append(event)

    total_requests = len(events)
    latencies = [event.total_latency_ms for event in events]
    mode_counts = Counter(event.request_mode or "UNKNOWN" for event in events)
    route_counts = Counter(event.route or "UNKNOWN" for event in events)
    status_counts = Counter(str(event.http_status) for event in events)
    tool_counts: Counter[str] = Counter()
    tool_durations: dict[str, list[float]] = {}
    tool_error_counts: Counter[str] = Counter()
    guardrail_counts: Counter[str] = Counter()
    failure_counts: Counter[str] = Counter()

    clarified_requests = 0
    max_llm_calls = 0
    max_tool_calls = 0

    for event in events:
        if event.clarification_count > 0:
            clarified_requests += 1
        max_llm_calls = max(max_llm_calls, event.llm_call_count)
        max_tool_calls = max(max_tool_calls, event.tool_count)
        for tool_name in event.tool_names:
            tool_counts[tool_name] += 1
        for tool_name, duration_ms in event.tool_durations_ms.items():
            tool_durations.setdefault(tool_name, []).append(float(duration_ms))
        for error_code in event.tool_error_codes:
            tool_error_counts[error_code] += 1
        if event.guardrail_status is not None:
            guardrail_counts[event.guardrail_status] += 1
        if event.failure_code is not None:
            failure_counts[event.failure_code] += 1

    clarification_rate = (
        round(clarified_requests / total_requests, 6) if total_requests > 0 else None
    )

    return TelemetrySummaryReport(
        total_requests=total_requests,
        invalid_lines_skipped=invalid_lines_skipped,
        latency_ms=summarize_latencies(latencies),
        by_request_mode=dict(sorted(mode_counts.items())),
        by_route=dict(sorted(route_counts.items())),
        by_http_status=dict(sorted(status_counts.items())),
        tool_usage_counts=dict(sorted(tool_counts.items())),
        tool_latency_ms={
            name: summarize_latencies(vals) for name, vals in sorted(tool_durations.items())
        },
        tool_error_counts=dict(sorted(tool_error_counts.items())),
        guardrail_status_counts=dict(sorted(guardrail_counts.items())),
        failure_code_counts=dict(sorted(failure_counts.items())),
        clarification_rate=clarification_rate,
        max_llm_calls=max_llm_calls,
        max_tool_calls=max_tool_calls,
        pii_leak_detected=pii_leak_detected,
    )
