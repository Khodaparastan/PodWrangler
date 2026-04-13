from __future__ import annotations

from enum import StrEnum, auto


class ConnectionState(StrEnum):
    """Lifecycle states for a :class:`PodSession`.

    Transitions
    -----------
    DISCONNECTED → CONNECTING → CONNECTED → CLOSING → CLOSED
                                         ↘ RECONNECTING → CONNECTING (retry loop)
    """

    DISCONNECTED = auto()
    CONNECTING = auto()
    RECONNECTING = auto()
    CONNECTED = auto()
    CLOSING = auto()
    CLOSED = auto()
