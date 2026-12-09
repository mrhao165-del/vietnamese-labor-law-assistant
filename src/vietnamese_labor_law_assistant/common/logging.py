"""Structured logging setup with bounded and sanitized request metadata."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any, TextIO

import structlog

from .settings import Settings

REDACTED_VALUE = "[REDACTED]"

_EXACT_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "bearer",
        "cookie",
        "document_text",
        "file_bytes",
        "id_token",
        "jwt",
        "passwd",
        "password",
        "prompt",
        "public_auth_secret",
        "public_jwt_signing_key",
        "question",
        "raw_content",
        "raw_prompt",
        "raw_question",
        "raw_text",
        "refresh_token",
        "secret",
        "source_text",
        "token",
    }
)
_SENSITIVE_KEY_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_password",
    "_passwd",
    "_secret",
    "_token",
)
_SENSITIVE_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "authorization",
    "document_text",
    "file_bytes",
    "passwd",
    "password",
    "raw_content",
    "raw_prompt",
    "raw_text",
    "secret",
    "source_text",
)

SECRET_STRING_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), f"Bearer {REDACTED_VALUE}"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), REDACTED_VALUE),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{16,}\b"), REDACTED_VALUE),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"), REDACTED_VALUE),
)


def is_sensitive_log_key(key: str) -> bool:
    """Return True when a structured log key could hold secrets, raw prompts, or document PII."""
    normalized = key.strip().lower()
    if normalized in _EXACT_SENSITIVE_KEYS:
        return True
    if any(normalized.endswith(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES):
        return True
    return any(part in normalized for part in _SENSITIVE_KEY_SUBSTRINGS)


def redact_sensitive_string(value: str) -> str:
    """Redact common bearer tokens, API keys, and JWT strings embedded in log text."""
    sanitized = value
    for pattern, replacement in SECRET_STRING_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def sanitize_log_value(value: Any, *, key_name: str | None = None) -> Any:
    """Recursively sanitize nested mappings/sequences without mutating caller inputs."""
    if key_name is not None and is_sensitive_log_key(key_name):
        return None if value is None else REDACTED_VALUE
    if isinstance(value, Mapping):
        return {str(k): sanitize_log_value(v, key_name=str(k)) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        sanitized_items = [sanitize_log_value(item) for item in value]
        return tuple(sanitized_items) if isinstance(value, tuple) else sanitized_items
    if isinstance(value, str):
        return redact_sensitive_string(value)
    if isinstance(value, (bytes, bytearray)):
        return REDACTED_VALUE
    return value


def sanitize_log_event(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor stripping sensitive keys, credentials, and raw document/prompt blobs."""
    return {str(key): sanitize_log_value(val, key_name=str(key)) for key, val in event_dict.items()}


def hash_text_sha256(text: str, *, length: int = 64) -> str:
    """Return deterministic SHA-256 hex digest (optionally truncated) without exposing raw text."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digest[:length] if 0 < length < len(digest) else digest


def configure_logging(settings: Settings, stream: TextIO | None = None) -> None:
    """Configure stdlib and structlog processors once at application startup."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        stream=stream,
    )
    renderer = (
        structlog.processors.JSONRenderer()
        if settings.log_format == "json"
        else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            sanitize_log_event,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.log_level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=stream),
        cache_logger_on_first_use=True,
    )


def question_preview(question: str, limit: int = 240) -> str:
    """Return a bounded, secret-redacted question excerpt suitable for local debug logs."""
    return redact_sensitive_string(question[:limit])
