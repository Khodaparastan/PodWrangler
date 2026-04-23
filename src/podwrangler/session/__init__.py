"""Session-layer public surface."""

from __future__ import annotations

from .pool import PodSessionManager, default_key_for
from .proxy import (
    ProxyConfig,
    ProxySession,
    ProxyStats,
    QueueProxyClient,
    proxy_connect,
)
from .session import PodSession
from .stream import (
    JsonLineAuditLog,
    NullAuditLog,
    QueueStreamClient,
    StdioStreamClient,
    StreamConfig,
    StreamSession,
    StreamStats,
    stream_pod_output,
)
from .types import (
    AuditEvent,
    AuditLog,
    Direction,
    HookCommand,
    HookConnect,
    HookInt,
    KeyFn,
    ProxyClient,
    SessionFactory,
    SessionKey,
    StreamClient,
)

__all__ = [
    # Core session
    "PodSession",
    # Pool
    "PodSessionManager",
    "default_key_for",
    # Stream
    "JsonLineAuditLog",
    "NullAuditLog",
    "QueueStreamClient",
    "StdioStreamClient",
    "StreamConfig",
    "StreamSession",
    "StreamStats",
    "stream_pod_output",
    # Proxy
    "ProxyConfig",
    "ProxySession",
    "ProxyStats",
    "QueueProxyClient",
    "proxy_connect",
    # Types / protocols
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
