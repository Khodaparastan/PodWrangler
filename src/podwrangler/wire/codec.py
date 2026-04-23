"""Frame codecs — encode/decode bytes ↔ logical (channel, payload) streams.

A :class:`FrameCodec` is the *sole* owner of how stdin/stdout/stderr/error map
onto WebSocket wire bytes.  It knows nothing about URLs, authentication, or
the K8s pod identity — those concerns live in :mod:`.schema` and
:mod:`.transport`.

Three codecs cover every provider the library targets today:

* :class:`K8sChannelCodec`     — native ``v4.channel.k8s.io`` binary framing.
* :class:`RawPTYCodec`         — plain UTF-8 text both ways (PlainTTY-style).
* :class:`StrippedBinaryCodec` — binary frames whose channel byte the reverse
  proxy has already removed; payload is the merged stdout stream.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Protocol

from podwrangler.wire.types import Channel




# ── Protocol ─────────────────────────────────────────────────────────────────


class FrameCodec(Protocol):
    """Structural contract for every wire codec.

    Attributes:
        binary: ``True`` when :meth:`encode` returns :class:`bytes` (i.e.
                the transport must use a binary WebSocket opcode); ``False``
                when it returns :class:`str` (text opcode).
    """

    binary: ClassVar[bool]

    def encode(self, channel: Channel, data: bytes) -> bytes | str: ...
    def decode(self, frame: bytes | str) -> tuple[Channel, bytes]: ...


# ── Shared guard ─────────────────────────────────────────────────────────────


def _require_stdin(codec_name: str, channel: Channel) -> None:
    """Raise :exc:`ValueError` unless *channel* is :attr:`Channel.STDIN`."""
    if channel is not Channel.STDIN:
        raise ValueError(
            f"{codec_name} cannot encode channel {channel!r}; "
            "only stdin is writable on this codec"
        )


# ── K8s v4.channel.k8s.io ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class K8sChannelCodec:
    """Native Kubernetes ``v4.channel.k8s.io`` binary framing.

    Every wire frame is a binary blob whose first byte is the channel
    identifier; the remainder is the payload.
    """

    binary: ClassVar[bool] = True

    def encode(self, channel: Channel, data: bytes) -> bytes:
        if channel not in Channel:
            raise ValueError(f"unknown channel {channel!r}")
        return bytes([int(channel)]) + data

    def decode(self, frame: bytes | str) -> tuple[Channel, bytes]:
        if isinstance(frame, str):
            raise ValueError("K8sChannelCodec expects binary frames, got str")
        if not frame:
            raise ValueError("Cannot decode an empty K8s binary frame")
        try:
            ch = Channel(frame[0])
        except ValueError as exc:
            raise ValueError(f"Unknown K8s channel byte: {frame[0]!r}") from exc
        return ch, frame[1:]


# ── Raw PTY (plain text) ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RawPTYCodec:
    """Plain UTF-8 PTY stream — no channel framing on the wire.

    All output is treated as merged stdout+stderr on :attr:`Channel.STDOUT`;
    input is written as-is to :attr:`Channel.STDIN`.  The resize / error
    channels have no on-the-wire representation and raise if used.
    """

    binary: ClassVar[bool] = False

    def encode(self, channel: Channel, data: bytes) -> str:
        _require_stdin("RawPTYCodec", channel)
        return data.decode("utf-8", errors="replace")

    def decode(self, frame: bytes | str) -> tuple[Channel, bytes]:
        if isinstance(frame, str):
            return Channel.STDOUT, frame.encode("utf-8")
        # Some proxies opportunistically send binary frames for the same
        # merged PTY stream; treat them as raw stdout payloads.
        return Channel.STDOUT, frame


# ── Stripped binary (binary opcode, channel byte removed by proxy) ───────────


@dataclass(frozen=True, slots=True)
class StrippedBinaryCodec:
    """Binary opcode on the wire, but the proxy already stripped the channel byte.

    Semantically identical to :class:`RawPTYCodec` (single merged stdout
    stream) but over a binary WebSocket opcode.
    """

    binary: ClassVar[bool] = True

    def encode(self, channel: Channel, data: bytes) -> bytes:
        _require_stdin("StrippedBinaryCodec", channel)
        return data

    def decode(self, frame: bytes | str) -> tuple[Channel, bytes]:
        if isinstance(frame, str):
            return Channel.STDOUT, frame.encode("utf-8")
        return Channel.STDOUT, frame
