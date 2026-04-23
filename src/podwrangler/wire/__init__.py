"""Wire-layer public surface.

Exposes the :class:`FrameCodec` protocol, the three concrete codecs, and
the low-level frame / text helpers used by the session and transport
layers.  Nothing in here performs I/O at import time.

``wire.types`` (the :class:`Channel` enum) is re-exported from the root
because every codec user needs it.
"""

from __future__ import annotations

from .codec import (
    FrameCodec,
    K8sChannelCodec,
    RawPTYCodec,
    StrippedBinaryCodec,
)
from .constants import SENTINEL_TAIL_MULTIPLIER, WIRE_MAX_ACCUMULATION_BYTES
from .types import Channel
from .utils import (
    clean_text,
    drain_idle,
    make_sentinels,
    parse_command_output,
    recv_frame,
    recv_until,
    shell_quote,
    strip_ansi,
)

__all__ = [
    # Constants
    "SENTINEL_TAIL_MULTIPLIER",
    "WIRE_MAX_ACCUMULATION_BYTES",
    # Types
    "Channel",
    # Codecs
    "FrameCodec",
    "K8sChannelCodec",
    "RawPTYCodec",
    "StrippedBinaryCodec",
    # Utils
    "clean_text",
    "drain_idle",
    "make_sentinels",
    "parse_command_output",
    "recv_frame",
    "recv_until",
    "shell_quote",
    "strip_ansi",
]
