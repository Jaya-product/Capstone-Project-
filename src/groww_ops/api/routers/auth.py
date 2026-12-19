"""Authentication router for session cookie and Bearer JWT login/logout (Phase 7)."""

from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from groww_ops.api.auth import AuthRegistry, AuthUser, Role, create_access_token
from groww_ops.api.deps import (
    get_auth_registry,
    get_settings_dep,
    get_tracer,
    require_authenticated_user,
)
from groww_ops.api.schemas import (
    AdminLoginRequest,
    AuthUserResponse,
    LoginRequest,
    LoginResponse,
)
from groww_ops.config import Settings
from groww_ops.observability.tracing import TraceRecorder

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _issue_session(
    user: AuthUser,
    *,
    request: Request,
    response: Response,
    settings: Settings,
    tracer: TraceRecorder,
    event_name: str,
) -> LoginResponse:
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
    tracer.record(event_name, status="OK", actor_role=user.role.value)
    return LoginResponse(
        access_token=token,
        expires_in=ttl_seconds,
        user=AuthUserResponse(
            username=user.username,
            role=user.role.value,
            demo_mode=settings.DEMO_LOGIN_ENABLED,
        ),
    )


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
    return _issue_session(
        user,
        request=request,
        response=response,
        settings=settings,
        tracer=tracer,
        event_name="auth.login",
    )


@router.post("/demo", response_model=LoginResponse)
def demo_login(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> LoginResponse:
    """Auto-sign-in a visitor as the demo reviewer when DEMO_LOGIN_ENABLED=true."""
    if not settings.DEMO_LOGIN_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo login is disabled.",
        )
    reviewer_username = settings.REVIEWER_USERNAME.strip() or "reviewer"
    demo_user = AuthUser(username=reviewer_username, role=Role.REVIEWER)
    return _issue_session(
        demo_user,
        request=request,
        response=response,
        settings=settings,
        tracer=tracer,
        event_name="auth.demo_login",
    )


@router.post("/admin-login", response_model=LoginResponse)
def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
    registry: Annotated[AuthRegistry, Depends(get_auth_registry)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> LoginResponse:
    """Authenticate the admin account using password only."""
    user = registry.authenticate_admin(payload.password)
    if user is None:
        tracer.record("auth.admin_login", status="FAILED")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin password.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _issue_session(
        user,
        request=request,
        response=response,
        settings=settings,
        tracer=tracer,
        event_name="auth.admin_login",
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
    settings: Annotated[Settings, Depends(get_settings_dep)],
) -> AuthUserResponse:
    """Return the authenticated user's username and role."""
    return AuthUserResponse(
        username=user.username,
        role=user.role.value,
        demo_mode=settings.DEMO_LOGIN_ENABLED,
    )
