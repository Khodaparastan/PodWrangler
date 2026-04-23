"""Provider-layer wire and discovery constants."""

from __future__ import annotations

from typing import Final

from podwrangler.core.constants import RECV_MAX_CHARS

__all__ = [
    "DEFAULT_DISCOVERY_PAGE_LIMIT",
    "DEFAULT_DISCOVERY_TIMEOUT",
    "K8S_EXEC_SUBPROTOCOL",
    "SENTINEL_MAX_BYTES",
]

#: Sub-protocol token negotiated during the native K8s WebSocket handshake.
K8S_EXEC_SUBPROTOCOL: Final[str] = "v4.channel.k8s.io"

#: Per-sentinel accumulation cap for K8sShellInit (bytes).
SENTINEL_MAX_BYTES: Final[int] = RECV_MAX_CHARS * 4

#: Default timeout for K8s API / REST discovery HTTP calls.
DEFAULT_DISCOVERY_TIMEOUT: Final[float] = 10.0

#: Default page size for K8s API paginated pod listing.
DEFAULT_DISCOVERY_PAGE_LIMIT: Final[int] = 500
