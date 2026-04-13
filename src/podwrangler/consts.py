from __future__ import annotations

import re
from typing import Final

ANSI_ESCAPE_RE: Final[re.Pattern[str]] = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
PLAINTTY_WSS_RE: Final[re.Pattern[str]] = re.compile(r"wss://[^/]+/exec/(\d+)/?$")
K8S_NAMESPACE_FILE: Final[str] = "/run/secrets/kubernetes.io/serviceaccount/namespace"

DEFAULT_TERMINAL_COLS: Final[int] = 220
DEFAULT_CONNECT_TIMEOUT: Final[float] = 15.0
DEFAULT_COMMAND_TIMEOUT: Final[float] = 30.0

MAX_RECONNECT_ATTEMPTS: Final[int] = 3
RECONNECT_BACKOFF_BASE: Final[float] = 2.0

# How long to wait for the login banner to stop streaming before proceeding
# with shell initialisation.  Increase for slow clusters or high-latency links.
_BANNER_IDLE_TIMEOUT: Final[float] = 0.5

# Per-response Unicode code-point cap applied by _recv_until.
# Note: this counts Python str characters, not UTF-8 bytes.
_RECV_MAX_CHARS: Final[int] = 10 * 1024 * 1024  # 10 Mi code-points

# Per-frame character cap applied by _recv_frame before the response-level cap.
_RECV_MAX_FRAME_CHARS: Final[int] = 2 * 1024 * 1024  # 2 Mi code-points
