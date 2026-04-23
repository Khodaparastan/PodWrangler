"""Session-layer tuning constants.

These are the defaults for ``StreamConfig``, ``ProxyConfig``, and
``PodSessionManager``.  Centralising them here means a single place
to tune for a given deployment without touching dataclass definitions.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "DEFAULT_CLIENT_RECV_TIMEOUT",
    "DEFAULT_HEARTBEAT_INTERVAL",
    "DEFAULT_MAX_FRAME_BYTES",
    "DEFAULT_QUEUE_MAXSIZE",
    "PROXY_HEARTBEAT_INTERVAL",
    "PROXY_MAX_FRAME_BYTES",
    "STREAM_LOCK_TIMEOUT",
]

#: Seconds to wait for a client frame before re-checking for cancellation.
DEFAULT_CLIENT_RECV_TIMEOUT: Final[float] = 1.0

#: Seconds between keep-alive signals sent to the pod.
DEFAULT_HEARTBEAT_INTERVAL: Final[float] = 20.0

#: Per-frame size cap on client→pod frames (StreamSession).
DEFAULT_MAX_FRAME_BYTES: Final[int] = 64 * 1024  # 64 KiB

#: Per-frame size cap on client→pod frames (ProxySession).
PROXY_MAX_FRAME_BYTES: Final[int] = 256 * 1024  # 256 KiB

#: Seconds between WebSocket ping frames in ProxySession.
PROXY_HEARTBEAT_INTERVAL: Final[float] = 20.0

#: Max frames buffered between pod reader and client writer.
DEFAULT_QUEUE_MAXSIZE: Final[int] = 256

#: Seconds to wait for the per-session exclusivity lock.
STREAM_LOCK_TIMEOUT: Final[float] = 5.0
