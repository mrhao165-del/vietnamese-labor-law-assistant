"""Offline unit tests for stdlib HS256 JWT authentication and owner resolution."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from vietnamese_labor_law_assistant.api.security import (
    AuthenticationError,
    extract_bearer_token,
    issue_hs256_jwt,
    resolve_request_owner,
    verify_hs256_jwt,
)
from vietnamese_labor_law_assistant.common.settings import Settings

_TEST_SECRET = "week15-unit-test-hs256-secret-key-0123456789"


def _dummy_request(
    *,
    settings: Settings,
    headers: dict[str, str] | None = None,
    authenticated_owner_id: str | None = None,
) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()
    ]
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    req = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/cases",
            "headers": raw_headers,
            "app": app,
        }
    )
    if authenticated_owner_id is not None:
        req.state.authenticated_owner_id = authenticated_owner_id
    return req


def test_hs256_jwt_roundtrip_and_tamper_rejection() -> None:
    token = issue_hs256_jwt(
        subject="user-a",
        secret=_TEST_SECRET,
        now_ts=1_700_000_000,
        ttl_seconds=300,
    )
    principal = verify_hs256_jwt(token, secret=_TEST_SECRET, now_ts=1_700_000_100)
    assert principal.sub == "user-a"
    assert principal.auth_method == "jwt_hs256"

    # Expired token fails closed
    with pytest.raises(AuthenticationError, match="expired"):
        verify_hs256_jwt(token, secret=_TEST_SECRET, now_ts=1_700_000_500, clock_skew_seconds=10)

    # Not-before token in future fails closed
    nbf_token = issue_hs256_jwt(
        subject="user-a",
        secret=_TEST_SECRET,
        now_ts=1_700_000_000,
        not_before_ts=1_700_001_000,
        ttl_seconds=3600,
    )
    with pytest.raises(AuthenticationError, match="not active"):
        verify_hs256_jwt(nbf_token, secret=_TEST_SECRET, now_ts=1_700_000_100, clock_skew_seconds=5)

    # Forged signature & alg=none rejected
    parts = token.split(".")
    with pytest.raises(AuthenticationError, match="signature"):
        verify_hs256_jwt(
            f"{parts[0]}.{parts[1]}.tampered_sig", secret=_TEST_SECRET, now_ts=1_700_000_100
        )

    none_header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    with pytest.raises(AuthenticationError, match="algorithm"):
        verify_hs256_jwt(
            f"{none_header}.{parts[1]}.{parts[2]}", secret=_TEST_SECRET, now_ts=1_700_000_100
        )

    with pytest.raises(AuthenticationError, match="issuer"):
        verify_hs256_jwt(token, secret=_TEST_SECRET, issuer="wrong", now_ts=1_700_000_100)
    with pytest.raises(AuthenticationError, match="audience"):
        verify_hs256_jwt(token, secret=_TEST_SECRET, audience="wrong", now_ts=1_700_000_100)


def test_resolve_request_owner_ignores_spoofed_header_when_jwt_enabled() -> None:
    pub_settings = Settings(
        deployment_profile="public",
        public_jwt_signing_key=_TEST_SECRET,  # type: ignore[arg-type]
    )
    token = issue_hs256_jwt(subject="real-user", secret=_TEST_SECRET)
    req = _dummy_request(
        settings=pub_settings,
        headers={"Authorization": f"Bearer {token}", "X-Owner-ID": "victim-user"},
    )
    assert resolve_request_owner(req, "victim-user") == "real-user"

    # Spoofed middleware state also takes precedence cleanly
    req_with_state = _dummy_request(
        settings=pub_settings,
        headers={"X-Owner-ID": "victim-user"},
        authenticated_owner_id="jwt-owner",
    )
    assert resolve_request_owner(req_with_state, "victim-user") == "jwt-owner"

    # Missing Bearer on public profile with secret configured fails closed
    req_missing = _dummy_request(settings=pub_settings, headers={"X-Owner-ID": "attacker"})
    with pytest.raises(AuthenticationError):
        resolve_request_owner(req_missing, "attacker")

    # Legacy public test mode (without secret) honors X-Owner-ID
    legacy_pub = Settings(deployment_profile="public")
    req_legacy = _dummy_request(settings=legacy_pub, headers={"X-Owner-ID": "owner-1"})
    assert resolve_request_owner(req_legacy, "owner-1") == "owner-1"

    with pytest.raises(AuthenticationError):
        extract_bearer_token("Basic abc123")
