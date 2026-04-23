"""Lifecycle enums for :class:`~podwrangler.session.PodSession`."""

from __future__ import annotations

from enum import StrEnum, auto, unique


@unique
class ConnectionState(StrEnum):
    """Lifecycle states for a :class:`PodSession`.

    Transitions::

        DISCONNECTED ──► CONNECTING ──► CONNECTED ──► CLOSING ──► CLOSED
                             ▲               │
                             │               ▼
                             └─── RECONNECTING
                                             │
                                  (on failure)▼
                                           CLOSED
    """

    DISCONNECTED = auto()
    CONNECTING = auto()
    RECONNECTING = auto()
    CONNECTED = auto()
    CLOSING = auto()
    CLOSED = auto()

    @property
    def is_active(self) -> bool:
        """``True`` when the session is mid-handshake or established."""
        return self in (
            ConnectionState.CONNECTING,
            ConnectionState.RECONNECTING,
            ConnectionState.CONNECTED,
        )

    @property
    def is_closing(self) -> bool:
        """``True`` when the session is tearing down but not yet closed."""
        return self is ConnectionState.CLOSING

    @property
    def is_terminal(self) -> bool:
        """``True`` when no further transitions are expected without a new ``connect()``."""
        return self is ConnectionState.CLOSED

    @property
    def can_connect(self) -> bool:
        """``True`` when a :meth:`PodSession.connect` call is permitted."""
        return self in (ConnectionState.DISCONNECTED, ConnectionState.CLOSED)
