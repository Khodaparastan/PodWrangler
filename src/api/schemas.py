from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

# ── Pod schemas ───────────────────────────────────────────────────────────────


class PodCreate(BaseModel):
    alias: str = Field(min_length=1, description="Unique human-readable name for this pod")
    provider_name: Literal["plaintty", "kubernetes"] = Field(description="Provider type")
    url: str = Field(min_length=1, description="Provider-specific WebSocket URL")
    token: str = Field(default="", description="Auth token (may be embedded in URL)")
    namespace: str | None = Field(default=None, description="Namespace override")
    insecure: bool = Field(default=False, description="Skip TLS certificate verification")


class PodUpdate(BaseModel):
    url: str | None = None
    token: str | None = None
    namespace: str | None = None
    insecure: bool | None = None


class PodResponse(BaseModel):
    id: UUID
    alias: str
    provider_name: str
    url: str
    namespace: str | None
    insecure: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ── Command schemas ───────────────────────────────────────────────────────────


class CommandRequest(BaseModel):
    command: str = Field(min_length=1, description="Shell command to execute")
    timeout: float = Field(default=60.0, gt=0, description="Command timeout in seconds")
    check: bool = Field(default=False, description="Raise on non-zero exit code")


class CommandResultResponse(BaseModel):
    id: UUID
    pod_alias: str
    command: str
    output: str
    exit_code: int | None
    succeeded: bool
    executed_at: datetime

    model_config = {"from_attributes": True}


# ── Multi-pod fan-out schemas ─────────────────────────────────────────────────


class MultiCommandRequest(BaseModel):
    aliases: list[str] = Field(min_length=1, description="List of pod aliases to target")
    command: str = Field(min_length=1, description="Shell command to execute on all pods")
    timeout: float = Field(default=60.0, gt=0)
    check: bool = Field(default=False)


class MultiCommandResultResponse(BaseModel):
    results: list[CommandResultResponse]
    errors: list[PodErrorResponse]


class PodErrorResponse(BaseModel):
    pod_alias: str
    error: str
