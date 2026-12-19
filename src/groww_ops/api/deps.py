"""FastAPI dependencies for DB sessions, RBAC auth, cron secret, and rate limiting (Phase 7)."""

from __future__ import annotations

import hmac
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Generator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from groww_ops.api.auth import (
    AuthRegistry,
    AuthTokenError,
    AuthUser,
    Role,
    decode_access_token,
)
from groww_ops.config import Settings, get_settings
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.persistence.db import Base


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by caller identity."""

    def __init__(self, *, max_requests: int = 30, window_seconds: int = 60) -> None:
        self._max_requests = max(1, max_requests)
        self._window_seconds = max(1, window_seconds)
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_consume(self, key: str, *, now_ts: float) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) for `key` at timestamp `now_ts`."""
        cutoff = now_ts - float(self._window_seconds)
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_requests:
                oldest = bucket[0]
                retry_after = max(1, int((oldest + float(self._window_seconds)) - now_ts) + 1)
                return False, retry_after
            bucket.append(now_ts)
            return True, 0

    def reset(self) -> None:
        """Clear all tracked rate-limit buckets."""
        with self._lock:
            self._buckets.clear()


def _current_timestamp(request: Request) -> float:
    clock = getattr(request.app.state, "clock", None)
    if clock is not None:
        return clock.now().timestamp()
    return time.time()


def get_settings_dep(request: Request) -> Settings:
    """Return app-configured Settings instance."""
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """Yield an isolated SQLAlchemy Session bound to app.state.session_factory."""
    session_factory = request.app.state.session_factory
    bind = session_factory.kw.get("bind")
    if bind is not None:
        Base.metadata.create_all(bind=bind, checkfirst=True)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def get_auth_registry(request: Request) -> AuthRegistry:
    """Return the AuthRegistry stored on app.state (initializing lazily if absent)."""
    registry = getattr(request.app.state, "auth_registry", None)
    if isinstance(registry, AuthRegistry):
        return registry
    registry = AuthRegistry(get_settings_dep(request))
    request.app.state.auth_registry = registry
    return registry


def get_tracer(request: Request) -> TraceRecorder:
    """Return the ID/count-only TraceRecorder stored on app.state."""
    tracer = getattr(request.app.state, "tracer", None)
    if isinstance(tracer, TraceRecorder):
        return tracer
    settings = get_settings_dep(request)
    tracer = TraceRecorder(
        max_events=settings.TRACE_MAX_EVENTS,
        clock=getattr(request.app.state, "clock", None),
    )
    request.app.state.tracer = tracer
    return tracer


def get_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    """Return the ingest SlidingWindowRateLimiter stored on app.state."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if isinstance(limiter, SlidingWindowRateLimiter):
        return limiter
    settings = get_settings_dep(request)
    limiter = SlidingWindowRateLimiter(
        max_requests=settings.INGEST_RATE_LIMIT_REQUESTS,
        window_seconds=settings.INGEST_RATE_LIMIT_WINDOW_SECONDS,
    )
    request.app.state.rate_limiter = limiter
    return limiter


def get_current_user_optional(request: Request) -> AuthUser | None:
    """Extract and verify Bearer JWT or session cookie; raise 401 if a supplied token is invalid."""
    settings = get_settings_dep(request)
    auth_header = request.headers.get("Authorization", "").strip()
    token: str | None = None
    if auth_header:
        scheme, _, credentials = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not credentials.strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Authorization header; expected Bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = credentials.strip()
    else:
        cookie_token = request.cookies.get(settings.AUTH_COOKIE_NAME)
        if cookie_token:
            token = cookie_token.strip()

    if not token:
        return None

    try:
        return decode_access_token(
            token,
            secret=settings.SESSION_SECRET,
            now_ts=int(_current_timestamp(request)),
        )
    except AuthTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_authenticated_user(
    user: Annotated[AuthUser | None, Depends(get_current_user_optional)],
) -> AuthUser:
    """Require a valid authenticated session or Bearer JWT."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_role(*allowed_roles: Role) -> Callable[..., AuthUser]:
    """Build a FastAPI dependency enforcing membership in `allowed_roles`."""
    allowed = frozenset(allowed_roles)

    def _dependency(
        user: Annotated[AuthUser, Depends(require_authenticated_user)],
    ) -> AuthUser:
        if user.role not in allowed:
            needed = ", ".join(sorted(r.value for r in allowed))
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions: requires role ({needed}).",
            )
        return user

    return _dependency


require_reviewer_or_admin = require_role(Role.REVIEWER, Role.ADMIN)
require_admin = require_role(Role.ADMIN)


def require_cron_or_admin(request: Request) -> AuthUser:
    """Authorize `POST /api/weekly/run` via `X-Cron-Secret` header OR an authenticated admin."""
    settings = get_settings_dep(request)
    provided_secret = request.headers.get("X-Cron-Secret")
    if provided_secret is not None:
        expected = settings.CRON_SECRET
        if not expected or not hmac.compare_digest(provided_secret.strip(), expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid X-Cron-Secret header.",
            )
        return AuthUser(username="cron:scheduler", role=Role.ADMIN)

    user = get_current_user_optional(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication or valid X-Cron-Secret header required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.role != Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions: requires admin role or X-Cron-Secret.",
        )
    return user


def enforce_ingest_rate_limit(
    request: Request,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    limiter: Annotated[SlidingWindowRateLimiter, Depends(get_rate_limiter)],
) -> AuthUser:
    """Enforce sliding-window rate limiting on `POST /api/queue/ingest`."""
    client_host = request.client.host if request.client else "unknown"
    key = f"ingest:{user.username}:{client_host}"
    allowed, retry_after = limiter.check_and_consume(key, now_ts=_current_timestamp(request))
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for /api/queue/ingest. Please retry later.",
            headers={"Retry-After": str(retry_after)},
        )
    return user
