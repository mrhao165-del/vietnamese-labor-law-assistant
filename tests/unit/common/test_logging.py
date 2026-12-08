"""Offline unit tests for structured log sanitization and secret/PII redaction."""

from __future__ import annotations

import io
import json

import structlog

from vietnamese_labor_law_assistant.common.logging import (
    REDACTED_VALUE,
    configure_logging,
    hash_text_sha256,
    question_preview,
    redact_sensitive_string,
    sanitize_log_event,
    sanitize_log_value,
)
from vietnamese_labor_law_assistant.common.settings import Settings


def test_sanitize_log_value_redacts_keys_and_embedded_secret_tokens() -> None:
    fake_openai = "sk-" + "a" * 28
    fake_google = "AIza" + "b" * 28
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyLTEifQ.sig123456"

    payload = {
        "request_id": "req-1",
        "tool_count": 2,
        "openai_api_key": fake_openai,
        "authorization": f"Bearer {fake_jwt}",
        "document_text": "Nguyen Van A CCCD 012345678901",
        "nested": {
            "prompt": "raw user prompt",
            "note": f"key={fake_google} and header=Bearer mysecretvalue123",
            "token": "raw-token-value",
        },
        "items": [fake_openai, b"raw-bytes"],
    }
    sanitized = sanitize_log_value(payload)
    assert sanitized["request_id"] == "req-1"
    assert sanitized["tool_count"] == 2
    assert sanitized["openai_api_key"] == REDACTED_VALUE
    assert sanitized["authorization"] == REDACTED_VALUE
    assert sanitized["document_text"] == REDACTED_VALUE
    assert sanitized["nested"]["prompt"] == REDACTED_VALUE
    assert sanitized["nested"]["token"] == REDACTED_VALUE
    assert fake_google not in sanitized["nested"]["note"]
    assert "mysecretvalue123" not in sanitized["nested"]["note"]
    assert sanitized["items"] == [REDACTED_VALUE, REDACTED_VALUE]

    # Caller input dict stays unmodified
    assert payload["document_text"] == "Nguyen Van A CCCD 012345678901"


def test_configure_logging_emits_sanitized_json_and_hash_helper() -> None:
    stream = io.StringIO()
    configure_logging(Settings(log_format="json", log_level="INFO"), stream=stream)
    fake_secret = "sk-" + "z" * 26
    logger = structlog.get_logger("test_common_logging")
    logger.info(
        "unit_event",
        request_id="req-log-1",
        public_auth_secret=fake_secret,
        raw_text="sensitive document body",
        message=f"failed with {fake_secret}",
    )

    line = stream.getvalue().strip().splitlines()[-1]
    decoded = json.loads(line)
    assert decoded["request_id"] == "req-log-1"
    assert decoded["public_auth_secret"] == REDACTED_VALUE
    assert decoded["raw_text"] == REDACTED_VALUE
    assert fake_secret not in decoded["message"]

    assert hash_text_sha256("Điều 35", length=16) == hash_text_sha256("Điều 35", length=16)
    assert len(hash_text_sha256("Điều 35", length=16)) == 16
    assert len(hash_text_sha256("Điều 35")) == 64
    assert fake_secret not in question_preview(f"test {fake_secret}")
    assert sanitize_log_event(None, "info", {"secret": "abc"})["secret"] == REDACTED_VALUE
    assert "tok99999999" not in redact_sensitive_string("Bearer tok99999999")
