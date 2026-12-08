"""Stdlib HS256 JWT authentication and owner resolution helpers for FastAPI (Week 15)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.common.settings import Settings, get_settings


class _StrictSecurityModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AuthenticatedPrincipal(_StrictSecurityModel):
    """Verified identity principal bound to an incoming request."""

    sub: str = Field(min_length=1, max_length=120)
    issuer: str = Field(min_length=1, max_length=120)
    audience: str = Field(min_length=1, max_length=120)
    expires_at: int
    auth_method: Literal["jwt_hs256", "legacy_header", "local_anonymous"] = "jwt_hs256"


class AuthenticationError(PermissionError):
    """Raised when public authentication is missing, invalid, or expired."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment or any(ch.isspace() for ch in segment):
        raise AuthenticationError("UNAUTHENTICATED", "Malformed token segment.")
    padding = "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode((segment + padding).encode("ascii"))
    except Exception as exc:
        raise AuthenticationError("UNAUTHENTICATED", "Invalid base64url token encoding.") from exc


def issue_hs256_jwt(
    *,
    subject: str,
    secret: str,
    issuer: str = "vietnamese-labor-law-assistant",
    audience: str = "vlla-api",
    ttl_seconds: int = 3600,
    now_ts: int | None = None,
    not_before_ts: int | None = None,
) -> str:
    """Sign a minimal HS256 JWT using Python stdlib hmac/hashlib only."""
    clean_sub = subject.strip()
    if not clean_sub:
        raise ValueError("subject must not be blank")
    if len(secret.strip()) < 32:
        raise ValueError("secret must be at least 32 characters")
    issued_at = int(time.time()) if now_ts is None else int(now_ts)
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": clean_sub,
        "iss": issuer,
        "aud": audience,
        "iat": issued_at,
        "exp": issued_at + int(ttl_seconds),
    }
    if not_before_ts is not None:
        payload["nbf"] = int(not_before_ts)
    header_b64 = _b64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def verify_hs256_jwt(
    token: str,
    *,
    secret: str,
    issuer: str = "vietnamese-labor-law-assistant",
    audience: str = "vlla-api",
    clock_skew_seconds: int = 30,
    now_ts: int | None = None,
) -> AuthenticatedPrincipal:
    """Verify HS256 JWT strictly, rejecting alg=none, bad signature, exp/nbf, and claim drift."""
    parts = token.strip().split(".")
    if len(parts) != 3 or any(not part for part in parts):
        raise AuthenticationError("UNAUTHENTICATED", "Invalid Bearer token structure.")
    header_b64, payload_b64, sig_b64 = parts

    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except AuthenticationError:
        raise
    except Exception as exc:
        raise AuthenticationError("UNAUTHENTICATED", "Invalid token JSON payload.") from exc

    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AuthenticationError("UNAUTHENTICATED", "Token header and claims must be objects.")
    if header.get("alg") != "HS256":
        raise AuthenticationError("UNAUTHENTICATED", "Unsupported JWT signing algorithm.")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    actual_sig = _b64url_decode(sig_b64)
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise AuthenticationError("UNAUTHENTICATED", "Invalid Bearer token signature.")

    now = int(time.time()) if now_ts is None else int(now_ts)
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        raise AuthenticationError("UNAUTHENTICATED", "Token expiration claim is required.")
    if now - clock_skew_seconds >= int(exp):
        raise AuthenticationError("UNAUTHENTICATED", "Bearer token has expired.")

    nbf = payload.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            raise AuthenticationError("UNAUTHENTICATED", "Invalid not-before claim.")
        if now + clock_skew_seconds < int(nbf):
            raise AuthenticationError("UNAUTHENTICATED", "Bearer token is not active yet.")

    if payload.get("iss") != issuer:
        raise AuthenticationError("UNAUTHENTICATED", "Bearer token issuer mismatch.")

    aud = payload.get("aud")
    aud_ok = (isinstance(aud, str) and aud == audience) or (
        isinstance(aud, list) and audience in aud
    )
    if not aud_ok:
        raise AuthenticationError("UNAUTHENTICATED", "Bearer token audience mismatch.")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip() or len(sub.strip()) > 120:
        raise AuthenticationError("UNAUTHENTICATED", "Bearer token subject is invalid.")

    return AuthenticatedPrincipal(
        sub=sub.strip(),
        issuer=issuer,
        audience=audience,
        expires_at=int(exp),
        auth_method="jwt_hs256",
    )


def extract_bearer_token(authorization_header: str | None) -> str:
    """Extract JWT token from `Authorization: Bearer <token>` or fail closed."""
    if not authorization_header:
        raise AuthenticationError("UNAUTHENTICATED", "Missing Authorization header.")
    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("UNAUTHENTICATED", "Authorization header must use Bearer scheme.")
    return parts[1].strip()


def normalize_owner_header(owner_id: str | None) -> str | None:
    if owner_id is None:
        return None
    stripped = owner_id.strip()
    return stripped or None


def resolve_active_settings(request: Request) -> Settings:
    """Read per-app settings attached to app.state, falling back to get_settings()."""
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


def resolve_request_owner(
    request: Request,
    legacy_owner_header: str | None = None,
) -> str | None:
    """Resolve authenticated owner_id, ignoring forged X-Owner-ID when JWT is enabled."""
    authenticated = getattr(request.state, "authenticated_owner_id", None)
    if isinstance(authenticated, str) and authenticated.strip():
        return authenticated.strip()

    settings = resolve_active_settings(request)
    if settings.deployment_profile == "public" and settings.public_jwt_signing_key is not None:
        token = extract_bearer_token(request.headers.get("Authorization"))
        principal = verify_hs256_jwt(
            token,
            secret=settings.public_jwt_signing_key.get_secret_value(),
            issuer=settings.public_auth_issuer,
            audience=settings.public_auth_audience,
            clock_skew_seconds=settings.public_auth_clock_skew_seconds,
        )
        return principal.sub

    auth_header = request.headers.get("Authorization")
    if settings.public_jwt_signing_key is not None and auth_header:
        token = extract_bearer_token(auth_header)
        principal = verify_hs256_jwt(
            token,
            secret=settings.public_jwt_signing_key.get_secret_value(),
            issuer=settings.public_auth_issuer,
            audience=settings.public_auth_audience,
            clock_skew_seconds=settings.public_auth_clock_skew_seconds,
        )
        return principal.sub

    return normalize_owner_header(legacy_owner_header)
