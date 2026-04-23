"""Session-layer type aliases, enums, and protocols.

Centralises all callable signatures, direction enums, and client/audit
protocols so that ``session.py``, ``pool.py``, ``stream.py``, and
``proxy.py`` all import from one place rather than defining private
aliases inline.

:class:`AuditEvent` is defined here (rather than in ``stream.py``) so that
both ``stream.py`` and ``proxy.py`` can import it without creating a
circular dependency via :class:`AuditLog`.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum, auto
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from podwrangler.core.credentials import Credentials
from podwrangler.core.identity import PodIdentity
from podwrangler.core.models import CommandResult
from podwrangler.providers import Channel
from podwrangler.providers.factory import Provider

if TYPE_CHECKING:
    from podwrangler.session.session import PodSession

__all__ = [
    "AuditEvent",
    "AuditLog",
    "Direction",
    "HookCommand",
    "HookConnect",
    "HookInt",
    "KeyFn",
    "ProxyClient",
    "SessionFactory",
    "SessionKey",
    "StreamClient",
]

# ── Primitive aliases ─────────────────────────────────────────────────────────

type SessionKey = str

type HookConnect = Callable[[PodSession], Awaitable[None] | None]
type HookInt = Callable[[PodSession, int], Awaitable[None] | None]
type HookCommand = Callable[[PodSession, CommandResult], Awaitable[None] | None]

type SessionFactory = Callable[[Provider, PodIdentity, Credentials], PodSession]
type KeyFn = Callable[[Provider, PodIdentity, Credentials], SessionKey]


# ── Direction enum ────────────────────────────────────────────────────────────


class Direction(StrEnum):
    """Frame travel direction relative to the pod."""

    POD_TO_CLIENT = auto()
    CLIENT_TO_POD = auto()


# ── AuditEvent ────────────────────────────────────────────────────────────────


def _utc_iso_ms() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """One auditable frame event."""

    session_id: str
    pod_label: str
    direction: Direction
    channel: Channel
    size_bytes: int
    ts: float = field(default_factory=time.monotonic)
    wall_ts: str = field(default_factory=_utc_iso_ms)


# ── Protocols ─────────────────────────────────────────────────────────────────


@runtime_checkable
class AuditLog(Protocol):
    """Sink for :class:`AuditEvent` records."""

    def write(self, event: AuditEvent) -> None: ...
    async def flush(self) -> None: ...


@runtime_checkable
class StreamClient(Protocol):
    """Minimal interface :class:`StreamSession` needs from the client side."""

    async def send(self, data: bytes) -> None: ...
    async def recv(self) -> bytes | None: ...
    async def close(self) -> None: ...


@runtime_checkable
class ProxyClient(Protocol):
    """Raw-frame interface for the client side of a transparent proxy.

    Unlike :class:`StreamClient` (which works in decoded ``bytes``),
    :class:`ProxyClient` works in **raw WebSocket frames** — either
    ``bytes`` (binary opcode) or ``str`` (text opcode) — preserving the
    exact wire representation.
    """

    async def send_raw(self, frame: bytes | str) -> None: ...
    async def recv_raw(self) -> bytes | str | None: ...
    async def close(self) -> None: ...
