"""Authentication router for session cookie and Bearer JWT login/logout (Phase 7)."""

from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from groww_ops.api.auth import AuthRegistry, AuthUser, create_access_token
from groww_ops.api.deps import (
    get_auth_registry,
    get_settings_dep,
    get_tracer,
    require_authenticated_user,
)
from groww_ops.api.schemas import AuthUserResponse, LoginRequest, LoginResponse
from groww_ops.config import Settings
from groww_ops.observability.tracing import TraceRecorder

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    registry: Annotated[AuthRegistry, Depends(get_auth_registry)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> LoginResponse:
    """Authenticate a reviewer or admin and issue a signed HS256 JWT + HttpOnly cookie."""
    user = registry.authenticate(payload.username, payload.password)
    if user is None:
        tracer.record("auth.login", status="FAILED")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    ttl_seconds = max(60, settings.SESSION_TTL_MINUTES * 60)
    clock = getattr(request.app.state, "clock", None)
    now_ts = int(clock.now().timestamp()) if clock is not None else int(time.time())
    token = create_access_token(
        user,
        secret=settings.SESSION_SECRET,
        ttl_seconds=ttl_seconds,
        now_ts=now_ts,
    )
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=token,
        max_age=ttl_seconds,
        httponly=True,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        secure=settings.AUTH_COOKIE_SECURE,
        path="/",
    )
    tracer.record("auth.login", status="OK", actor_role=user.role.value)
    return LoginResponse(
        access_token=token,
        expires_in=ttl_seconds,
        user=AuthUserResponse(username=user.username, role=user.role.value),
    )


@router.post("/logout")
def logout(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings_dep)],
) -> dict[str, str]:
    """Clear the authenticated session cookie."""
    response.delete_cookie(
        key=settings.AUTH_COOKIE_NAME,
        path="/",
        samesite=settings.AUTH_COOKIE_SAMESITE,
        secure=settings.AUTH_COOKIE_SECURE,
    )
    return {"status": "logged_out"}


@router.get("/me", response_model=AuthUserResponse)
def me(
    user: Annotated[AuthUser, Depends(require_authenticated_user)],
) -> AuthUserResponse:
    """Return the authenticated user's username and role."""
    return AuthUserResponse(username=user.username, role=user.role.value)
