"""Wire-layer type definitions.

Defines the ``Channel`` enum and ``FrameCodec`` protocol — the two
primitives every codec and transport implementation depends on.
"""

from __future__ import annotations

from enum import IntEnum
from typing import ClassVar, Protocol, runtime_checkable

__all__ = ["Channel", "FrameCodec"]


class Channel(IntEnum):
    """Logical stream identifiers used uniformly across codecs."""

    STDIN = 0
    STDOUT = 1
    STDERR = 2
    ERROR = 3
    RESIZE = 4


@runtime_checkable
class FrameCodec(Protocol):
    """Bidirectional bytes ↔ ``(Channel, payload)`` translator.
    """

    #: ``True`` when the WebSocket opcode for data frames is binary.
    binary: ClassVar[bool]

    def encode(self, channel: Channel, data: bytes) -> bytes | str:
        """Encode a logical ``(channel, data)`` into a wire frame payload."""
        ...

    def decode(self, frame: bytes | str) -> tuple[Channel, bytes]:
        """Decode a wire frame into ``(channel, payload)``."""
        ...
