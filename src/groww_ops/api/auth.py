"""Session/JWT authentication and RBAC helpers (Phase 7)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from enum import StrEnum

from pydantic import BaseModel

from groww_ops.config import Settings


class Role(StrEnum):
    """Supported application roles for RBAC."""

    REVIEWER = "reviewer"
    ADMIN = "admin"


class AuthUser(BaseModel):
    """Authenticated principal derived strictly from verified JWT/session credentials."""

    username: str
    role: Role


class AuthTokenError(Exception):
    """Raised when a JWT/session token is malformed, expired, or fails signature verification."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(
    user: AuthUser,
    *,
    secret: str,
    ttl_seconds: int,
    now_ts: int | None = None,
) -> str:
    """Mint an HS256 JWT containing username, role, issued-at, and expiry timestamps."""
    if not secret:
        raise ValueError("SESSION_SECRET must not be empty")
    issued_at = int(now_ts if now_ts is not None else time.time())
    expires_at = issued_at + max(1, int(ttl_seconds))
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user.username,
        "role": user.role.value,
        "iat": issued_at,
        "exp": expires_at,
        "jti": secrets.token_hex(8),
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(
    token: str,
    *,
    secret: str,
    now_ts: int | None = None,
) -> AuthUser:
    """Verify an HS256 JWT and return the authenticated AuthUser or raise AuthTokenError."""
    if not secret:
        raise AuthTokenError("Session secret not configured")
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise AuthTokenError("Malformed token")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise AuthTokenError("Invalid token encoding") from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise AuthTokenError("Unsupported token algorithm")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise AuthTokenError("Invalid token signature")

    if not isinstance(payload, dict):
        raise AuthTokenError("Invalid token payload")

    sub = payload.get("sub")
    role_raw = payload.get("role")
    exp = payload.get("exp")
    if not isinstance(sub, str) or not sub.strip():
        raise AuthTokenError("Missing subject")
    if not isinstance(exp, (int, float)):
        raise AuthTokenError("Missing expiry")

    current_ts = int(now_ts if now_ts is not None else time.time())
    if current_ts >= int(exp):
        raise AuthTokenError("Token expired")

    try:
        role = Role(str(role_raw))
    except ValueError as exc:
        raise AuthTokenError("Invalid role claim") from exc

    return AuthUser(username=sub.strip(), role=role)


class _StoredCredential:
    def __init__(self, username: str, role: Role, password: str) -> None:
        self.username = username
        self.role = role
        self.salt = secrets.token_bytes(16)
        self.digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), self.salt, 100_000)

    def verify(self, candidate: str) -> bool:
        computed = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), self.salt, 100_000)
        return hmac.compare_digest(computed, self.digest)


class AuthRegistry:
    """In-memory credential verifier populated from Settings on app startup."""

    def __init__(self, settings: Settings) -> None:
        self._users: dict[str, _StoredCredential] = {}
        for username, password, role in (
            (settings.REVIEWER_USERNAME, settings.REVIEWER_PASSWORD, Role.REVIEWER),
            (settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD, Role.ADMIN),
        ):
            clean_user = username.strip()
            if clean_user and password:
                self._users[clean_user] = _StoredCredential(clean_user, role, password)

    def authenticate(self, username: str, password: str) -> AuthUser | None:
        """Verify username and password in constant time and return AuthUser or None."""
        cred = self._users.get(username.strip())
        if cred is None:
            # Perform dummy PBKDF2 work to keep timing uniform across unknown usernames.
            hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), b"groww-ops-dummy-salt", 100_000
            )
            return None
        if not cred.verify(password):
            return None
        return AuthUser(username=cred.username, role=cred.role)

    def authenticate_admin(self, password: str) -> AuthUser | None:
        """Verify the admin password in constant time without requiring the username."""
        for cred in self._users.values():
            if cred.role is Role.ADMIN:
                if cred.verify(password):
                    return AuthUser(username=cred.username, role=cred.role)
                return None
        hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b"groww-ops-dummy-salt", 100_000)
        return None
