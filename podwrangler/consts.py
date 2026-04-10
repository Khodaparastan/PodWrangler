from __future__ import annotations

import re
from typing import Final

ANSI_ESCAPE_RE: Final[re.Pattern[str]] = re.compile(
    r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])"
)
RUNFLARE_WSS_RE: Final[re.Pattern[str]] = re.compile(
    r"wss://stream\.runflare\.com/exec/(\d+)/?$"
)
K8S_NAMESPACE_FILE: Final[str] = "/run/secrets/kubernetes.io/serviceaccount/namespace"
DEFAULT_TERMINAL_COLS: Final[int] = 220
DEFAULT_CONNECT_TIMEOUT: Final[float] = 15.0
DEFAULT_COMMAND_TIMEOUT: Final[float] = 30.0
MAX_RECONNECT_ATTEMPTS: Final[int] = 3
RECONNECT_BACKOFF_BASE: Final[float] = 2.0
_BANNER_IDLE_TIMEOUT: Final[float] = 0.5
_RECV_MAX_CHARS: Final[int] = (
    10 * 1024 * 1024
)  # 10 MiB per-response character cap (ASCII-equivalent)
