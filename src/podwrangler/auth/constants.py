"""Auth-layer timing and retry constants."""

from __future__ import annotations

from typing import Final

__all__ = [
    "DEFAULT_PLUGIN_TIMEOUT",
    "EXP_SKEW_SECONDS",
]

#: Refresh the cached exec-plugin token this many seconds before true expiry.
EXP_SKEW_SECONDS: Final[float] = 30.0

#: Default wall-clock timeout for one exec-plugin subprocess invocation.
DEFAULT_PLUGIN_TIMEOUT: Final[float] = 30.0
