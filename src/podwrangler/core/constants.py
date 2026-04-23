"""Library-wide foundation constants.

All values are immutable and carry zero imports from sibling packages.
Upper layers import from here; this module imports from nothing inside
the library.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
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
]

# ECMA-48 / ANSI escape sequences.
# Matches:
#   * ESC followed by a single Fe byte in the range @-_ (excluding [)
#   * ESC [ … CSI sequence with parameter, intermediate and final bytes
ANSI_ESCAPE_RE: Final[re.Pattern[str]] = re.compile(
    r"\x1B(?:[@-Z\\\]^_]|\[[0-?]*[ -/]*[@-~])"
)

K8S_NAMESPACE_FILE: Final[str] = "/run/secrets/kubernetes.io/serviceaccount/namespace"

# Terminal geometry defaults used when the client does not negotiate a size.
DEFAULT_TERMINAL_COLS: Final[int] = 220
DEFAULT_TERMINAL_ROWS: Final[int] = 50

# Dial / command deadlines (seconds).
DEFAULT_CONNECT_TIMEOUT: Final[float] = 15.0
DEFAULT_COMMAND_TIMEOUT: Final[float] = 30.0

# Reconnect policy.
MAX_RECONNECT_ATTEMPTS: Final[int] = 3
RECONNECT_BACKOFF_BASE: Final[float] = 2.0
RECONNECT_BACKOFF_CAP: Final[float] = 30.0

# Post-connect quiet-period before the first command is accepted.
BANNER_IDLE_TIMEOUT: Final[float] = 0.5

# Receive-side string budget (code-points, not bytes).
RECV_MAX_CHARS: Final[int] = 10 * 1024 * 1024        # 10 Mi
RECV_MAX_FRAME_CHARS: Final[int] = 2 * 1024 * 1024   #  2 Mi
