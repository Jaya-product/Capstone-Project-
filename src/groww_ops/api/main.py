"""FastAPI application entrypoint with Zero-PII middleware and safe error handling."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import unquote_plus

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from groww_ops import __version__
from groww_ops.api.auth import AuthRegistry
from groww_ops.api.deps import SlidingWindowRateLimiter
from groww_ops.api.routers import admin as admin_router
from groww_ops.api.routers import approvals as approvals_router
from groww_ops.api.routers import auth as auth_router
from groww_ops.api.routers import explainers as explainers_router
from groww_ops.api.routers import queue as queue_router
from groww_ops.api.routers import sources as sources_router
from groww_ops.api.routers import weekly as weekly_router
from groww_ops.config import Settings, get_settings
from groww_ops.domain.ports import ClockPort, EmbedderPort, LLMPort, MCPPort
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.pii_logging import install_pii_logging
from groww_ops.guardrails.pii_persistence import register_session_pii_guard
from groww_ops.observability.audit import record_pii_refusal
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.persistence.db import create_db_engine, get_session_factory
from groww_ops.persistence.orm import PIIRefusalEventORM
from groww_ops.persistence.repositories.audit_repo import AuditRepository


def _ensure_audit_table(session_factory: sessionmaker[Session]) -> None:
    """Ensure pii_refusal_events table exists when audit logging runs."""
    bind = session_factory.kw.get("bind")
    if bind is not None:
        PIIRefusalEventORM.__table__.create(bind=bind, checkfirst=True)


def create_app(
    *,
    session_factory: sessionmaker[Session] | None = None,
    clock: ClockPort | None = None,
    llm: LLMPort | None = None,
    embedder: EmbedderPort | None = None,
    mcp_client: MCPPort | None = None,
    reviews_csv_path: Path | str | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    install_pii_logging()
    register_session_pii_guard()

    resolved_settings = settings or get_settings()
    resolved_session_factory = session_factory or get_session_factory(
        create_db_engine(resolved_settings.DATABASE_URL)
    )

    app = FastAPI(
        title="Groww Ops Multi-Agent System",
        version=__version__,
    )
    app.state.session_factory = resolved_session_factory
    app.state.clock = clock
    app.state.llm = llm
    app.state.embedder = embedder
    app.state.mcp_client = mcp_client
    app.state.reviews_csv_path = reviews_csv_path
    app.state.settings = resolved_settings
    app.state.auth_registry = AuthRegistry(resolved_settings)
    app.state.tracer = TraceRecorder(
        max_events=resolved_settings.TRACE_MAX_EVENTS,
        clock=clock,
    )
    app.state.rate_limiter = SlidingWindowRateLimiter(
        max_requests=resolved_settings.INGEST_RATE_LIMIT_REQUESTS,
        window_seconds=resolved_settings.INGEST_RATE_LIMIT_WINDOW_SECONDS,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def zero_pii_ingest_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Inspect query parameters and mutating request bodies for PII before handlers run.
        raw_query = unquote_plus(str(request.url.query))
        query_verdict = detect_pii(raw_query) if raw_query else None
        if query_verdict is not None and query_verdict.has_pii:
            _record_refusal_safely(
                app.state.session_factory,
                loop="response",
                categories=query_verdict.categories,
                clock=app.state.clock,
            )
            return JSONResponse(
                status_code=400,
                content={
                    "status": "REFUSED_PII",
                    "detail": "Personal or sensitive information detected and refused.",
                    "categories": query_verdict.categories,
                },
            )

        if request.method in {"POST", "PUT", "PATCH"}:
            body_bytes = await request.body()
            if body_bytes:
                body_text = body_bytes.decode("utf-8", errors="ignore")
                verdict = detect_pii(body_text)
                if verdict.has_pii:
                    loop_name = (
                        "weekly" if request.url.path.startswith("/api/weekly") else "response"
                    )
                    _record_refusal_safely(
                        app.state.session_factory,
                        loop=loop_name,
                        categories=verdict.categories,
                        clock=app.state.clock,
                    )
                    return JSONResponse(
                        status_code=400,
                        content={
                            "status": "REFUSED_PII",
                            "detail": "Personal or sensitive information detected and refused.",
                            "categories": verdict.categories,
                        },
                    )

        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def safe_validation_exception_handler(
        request: Request, exc: RequestValidationError  # noqa: ARG001
    ) -> JSONResponse:
        # Strip raw user input/ctx from validation errors so PII is never echoed (P1-05).
        sanitized_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": "Invalid request field",
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "detail": sanitized_errors,
            },
        )

    app.include_router(auth_router.router)
    app.include_router(admin_router.router)
    app.include_router(sources_router.router)
    app.include_router(queue_router.router)
    app.include_router(queue_router.questions_router)
    app.include_router(weekly_router.router)
    app.include_router(weekly_router.reviews_router)
    app.include_router(explainers_router.router)
    app.include_router(approvals_router.router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str | bool]:
        return {
            "status": "ok",
            "version": __version__,
            "llm_mode": resolved_settings.LLM_MODE,
            "mcp_mode": resolved_settings.MCP_MODE,
            "canonical_reuse_enabled": resolved_settings.CANONICAL_REUSE_ENABLED,
            "demo_login_enabled": resolved_settings.DEMO_LOGIN_ENABLED,
        }

    return app


def _record_refusal_safely(
    session_factory: sessionmaker[Session],
    *,
    loop: str,
    categories: list[str],
    clock: ClockPort | None,
) -> None:
    _ensure_audit_table(session_factory)
    with session_factory() as session:
        repo = AuditRepository(session)
        record_pii_refusal(repo, loop=loop, categories=categories, clock=clock)


app = create_app()
