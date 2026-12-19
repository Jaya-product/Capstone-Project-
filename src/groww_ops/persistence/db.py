"""SQLAlchemy engine, session factory, and declarative base."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, Select, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from groww_ops.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def is_postgresql(session: Session) -> bool:
    """Return True when the session's bound engine uses PostgreSQL."""
    bind = session.get_bind()
    return bind is not None and bind.dialect.name.startswith("postgresql")


def build_skip_locked_select(stmt: Select[Any]) -> Select[Any]:
    """Attach PostgreSQL `FOR UPDATE SKIP LOCKED` row-level locking to a SELECT statement."""
    return stmt.with_for_update(skip_locked=True)


def try_acquire_pg_advisory_xact_lock(session: Session, lock_key: int) -> bool:
    """Attempt a non-blocking PostgreSQL transaction advisory lock (no-op True on SQLite)."""
    if not is_postgresql(session):
        return True
    acquired = session.execute(
        text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
        {"lock_key": int(lock_key)},
    ).scalar()
    return bool(acquired)


def normalize_database_url(database_url: str) -> str:
    """Normalize Render/Heroku postgres:// URLs to SQLAlchemy psycopg3 driver URLs."""
    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine for SQLite or PostgreSQL."""
    url = normalize_database_url(database_url or get_settings().DATABASE_URL)
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False}, future=True)
    # Keep pool small for Render free tier (512 MB RAM & low Postgres connection limits).
    return create_engine(
        url,
        pool_size=2,
        max_overflow=3,
        pool_pre_ping=True,
        pool_recycle=300,
        future=True,
    )


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return a configured sessionmaker bound to the given or default engine."""
    bound_engine = engine or create_db_engine()
    return sessionmaker(
        bind=bound_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
