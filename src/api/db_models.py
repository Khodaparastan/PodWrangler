from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC)


# ── Pod registration ──────────────────────────────────────────────────────────


class PodRecord(SQLModel, table=True):
    """Persisted pod registration (alias + connection details)."""

    __tablename__ = "pods"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    alias: str = Field(index=True, unique=True)
    provider_name: str  # "plaintty" | "kubernetes"
    url: str  # provider-specific WebSocket URL
    token: str  # auth token (stored as plain text; encrypt at rest externally)
    namespace: str | None = Field(default=None)
    insecure: bool = Field(default=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


# ── Command execution history ─────────────────────────────────────────────────


class CommandRecord(SQLModel, table=True):
    """Persisted record of a command execution on a pod."""

    __tablename__ = "commands"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    pod_alias: str = Field(index=True)
    command: str
    output: str
    exit_code: int | None = Field(default=None)
    succeeded: bool
    executed_at: datetime = Field(default_factory=_utcnow)
