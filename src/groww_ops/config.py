"""Central configuration constants and environment-driven mode flags."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Hard architectural caps and thresholds (single source of truth)
REPLY_MAX_SENTENCES: int = 3
PULSE_MAX_WORDS: int = 250
EXPLAINER_MAX_BULLETS: int = 6
MAX_THEMES: int = 5
FREQ_THRESHOLD: int = 5
FREQ_WINDOW_DAYS: int = 7
MIN_REVIEW_CHARS: int = 20
TREND_DELTA_THRESHOLD: float = 0.03

# Anchored theme taxonomy (D11)
FIXED_THEMES: tuple[str, ...] = (
    "onboarding",
    "KYC",
    "payments",
    "statements",
    "withdrawals",
)


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    DATABASE_URL: str = "sqlite:///./groww_ops_dev.db"
    CORS_ALLOWED_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"
    SEED_DEMO_DATA: bool = False

    # Mode flags
    MCP_MODE: Literal["dryrun", "live"] = "dryrun"
    LLM_MODE: Literal["fake", "real"] = "fake"
    CANONICAL_REUSE_ENABLED: bool = True
    DEMO_LOGIN_ENABLED: bool = False

    @field_validator("MCP_MODE", mode="before")
    @classmethod
    def _normalize_mcp_mode(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"dry_run", "dry-run", "dryrun"}:
                return "dryrun"
            if normalized == "live":
                return "live"
        return value

    @model_validator(mode="after")
    def _force_dryrun_in_demo_mode(self) -> Settings:
        if self.DEMO_LOGIN_ENABLED:
            self.MCP_MODE = "dryrun"
        return self

    # Constants mirrored on Settings for DI convenience
    REPLY_MAX_SENTENCES: int = REPLY_MAX_SENTENCES
    PULSE_MAX_WORDS: int = PULSE_MAX_WORDS
    EXPLAINER_MAX_BULLETS: int = EXPLAINER_MAX_BULLETS
    MAX_THEMES: int = MAX_THEMES
    FREQ_THRESHOLD: int = FREQ_THRESHOLD
    FREQ_WINDOW_DAYS: int = FREQ_WINDOW_DAYS
    MIN_REVIEW_CHARS: int = MIN_REVIEW_CHARS
    TREND_DELTA_THRESHOLD: float = TREND_DELTA_THRESHOLD

    # Secrets / external integration config
    LLM_PROVIDER: str = "groq"
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    CRON_SECRET: str = "dev-cron-secret"
    SESSION_SECRET: str = "dev-session-secret"
    SESSION_TTL_MINUTES: int = 480
    AUTH_COOKIE_NAME: str = "groww_ops_session"
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    REVIEWER_USERNAME: str = "reviewer"
    REVIEWER_PASSWORD: str = "reviewer-dev-pass"
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin-dev-pass"
    INGEST_RATE_LIMIT_REQUESTS: int = 30
    INGEST_RATE_LIMIT_WINDOW_SECONDS: int = 60
    QUEUE_PROCESSING_TIMEOUT_SECONDS: int = 300
    TRACE_MAX_EVENTS: int = 500
    GOOGLE_DOC_ID: str = ""
    GMAIL_USER_ID: str = "me"
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REFRESH_TOKEN: str = ""

    @field_validator("GOOGLE_DOC_ID", mode="before")
    @classmethod
    def _extract_google_doc_id(cls, value: object) -> object:
        if isinstance(value, str):
            trimmed = value.strip()
            match = re.search(r"docs\.google\.com/document/d/([a-zA-Z0-9_-]+)", trimmed)
            if match:
                return match.group(1)
            return trimmed
        return value

    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS_ALLOWED_ORIGINS into a clean list."""
        return [
            origin.strip().rstrip("/")
            for origin in self.CORS_ALLOWED_ORIGINS.split(",")
            if origin.strip()
        ]


def get_settings() -> Settings:
    """Return a fresh Settings instance."""
    return Settings()
