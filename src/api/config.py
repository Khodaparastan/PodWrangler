from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """API configuration loaded from environment variables or a .env file."""

    model_config = SettingsConfigDict(env_prefix="PODWRANGLER_", env_file=".env", extra="ignore")

    # Database — sqlite:///./pods.db  or  postgresql+asyncpg://user:pass@host/db
    database_url: str = "sqlite+aiosqlite:///./pods.db"

    # API
    api_title: str = "PodWrangler API"
    api_version: str = "0.1.0"
    debug: bool = False

    # Session defaults
    connect_timeout: float = 30.0
    command_timeout: float = 60.0

    @field_validator("database_url")
    @classmethod
    def _check_db_url(cls, v: str) -> str:
        allowed = ("sqlite+aiosqlite", "postgresql+asyncpg")
        if not any(v.startswith(p) for p in allowed):
            raise ValueError(f"database_url must start with one of {allowed}, got {v!r}")
        return v


settings = Settings()
