"""Public surface of the transport-agnostic core.

Re-exports the small, stable set of value objects, enums, constants and
exceptions that every higher-level layer (providers, session, API) depends
on.  Nothing in here performs I/O.
"""

from __future__ import annotations

from .constants import (
    ANSI_ESCAPE_RE,
    BANNER_IDLE_TIMEOUT,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_TERMINAL_COLS,
    DEFAULT_TERMINAL_ROWS,
    K8S_NAMESPACE_FILE,
    MAX_RECONNECT_ATTEMPTS,
    RECONNECT_BACKOFF_BASE,
    RECONNECT_BACKOFF_CAP,
    RECV_MAX_CHARS,
    RECV_MAX_FRAME_CHARS,
)
from .credentials import Credentials
from .enums import ConnectionState
from .exceptions import (
    NamespaceDetectionError,
    PodAuthenticationError,
    PodClientError,
    PodCommandError,
    PodCommandTimeoutError,
    PodConfigValidationError,
    PodConnectionError,
    PodNotConnectedError,
    PodNotFoundError,
    PodURLParseError,
)
from .identity import PodIdentity, derive_service
from .models import CommandResult
from .types import NonEmptyStr, Port, PositiveInt, Timeout

__all__ = [
    # Constants
    "ANSI_ESCAPE_RE",
    "BANNER_IDLE_TIMEOUT",
    "DEFAULT_COMMAND_TIMEOUT",
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_TERMINAL_COLS",
    "DEFAULT_TERMINAL_ROWS",
    "K8S_NAMESPACE_FILE",
    "MAX_RECONNECT_ATTEMPTS",
    "RECONNECT_BACKOFF_BASE",
    "RECONNECT_BACKOFF_CAP",
    "RECV_MAX_CHARS",
    "RECV_MAX_FRAME_CHARS",
    # Value objects
    "CommandResult",
    "Credentials",
    "PodIdentity",
    "derive_service",
    # Enums
    "ConnectionState",
    # Exceptions
    "NamespaceDetectionError",
    "PodAuthenticationError",
    "PodClientError",
    "PodCommandError",
    "PodCommandTimeoutError",
    "PodConfigValidationError",
    "PodConnectionError",
    "PodNotConnectedError",
    "PodNotFoundError",
    "PodURLParseError",
    # Types
    "NonEmptyStr",
    "Port",
    "PositiveInt",
    "Timeout",
]
