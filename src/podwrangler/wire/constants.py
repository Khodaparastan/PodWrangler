"""Wire-layer constants.

Imports foundation caps from :mod:`podwrangler.core.constants` and defines
wire-specific overrides or derived values.  No runtime I/O.
"""

from __future__ import annotations

from typing import Final

from podwrangler.core.constants import RECV_MAX_CHARS

__all__ = ["SENTINEL_TAIL_MULTIPLIER", "WIRE_MAX_ACCUMULATION_BYTES"]

#: Rolling-tail multiplier for cross-frame sentinel detection.
#: The tail buffer is kept at ``sentinel_len * SENTINEL_TAIL_MULTIPLIER``.
SENTINEL_TAIL_MULTIPLIER: Final[int] = 2

#: Hard cap on binary accumulation buffers (worst case 4 bytes per UTF-8 code-point).
WIRE_MAX_ACCUMULATION_BYTES: Final[int] = RECV_MAX_CHARS * 4
