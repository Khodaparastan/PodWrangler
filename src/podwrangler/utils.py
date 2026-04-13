from __future__ import annotations

import asyncio
import logging
import secrets

from websockets import ClientConnection

from .consts import _RECV_MAX_CHARS, _RECV_MAX_FRAME_CHARS, ANSI_ESCAPE_RE
from .exceptions import PodConnectionError

logger = logging.getLogger(__name__)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from *text*."""
    return ANSI_ESCAPE_RE.sub("", text)


def _clean(text: str) -> str:
    """Strip ANSI codes and normalise line endings to ``\\n``."""
    return strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")


def _make_sentinels() -> tuple[str, str]:
    """Return a unique ``(out_sentinel, exit_sentinel)`` pair.

    Tokens are base64url-safe (alphabet ``[A-Za-z0-9_-]``) so they are
    shell-safe inside single-quoted ``echo`` statements.
    """
    tag = secrets.token_urlsafe(16)
    return f"__OUT_{tag}__", f"__EXIT_{tag}__"


async def _recv_frame(ws: ClientConnection, max_chars: int = _RECV_MAX_FRAME_CHARS) -> str:
    """Receive one WebSocket frame and return it as a string.

    Args:
        ws:        Open WebSocket connection.
        max_chars: Per-frame character cap.  Frames larger than this raise
                   :exc:`~pod_client.exceptions.PodConnectionError`.

    Raises:
        PodConnectionError: if the frame exceeds *max_chars*.
    """
    frame = await ws.recv()
    text = frame if isinstance(frame, str) else frame.decode()
    if len(text) > max_chars:
        raise PodConnectionError(
            "<session>",
            f"Single frame exceeded {max_chars}-char per-frame limit",
        )
    return text


async def _drain_idle(ws: ClientConnection, idle_timeout: float) -> str:
    """Accumulate frames until no new frame arrives within *idle_timeout* seconds.

    Returns:
        Cleaned concatenation of all received frames.
    """
    chunks: list[str] = []
    while True:
        try:
            async with asyncio.timeout(idle_timeout):
                chunks.append(await _recv_frame(ws))
        except TimeoutError:
            break
    return _clean("".join(chunks))


async def _recv_until(
    ws: ClientConnection,
    sentinel: str,
    max_chars: int = _RECV_MAX_CHARS,
) -> str:
    """Accumulate frames until *sentinel* appears in the stream.

    Uses a **sliding-window** approach for sentinel detection so that each
    frame is scanned only once — O(n) total rather than O(n²).

    Args:
        ws:        Open WebSocket connection.
        sentinel:  String that marks the end of the expected response.
        max_chars: Total character cap across all accumulated frames.

    Returns:
        Cleaned concatenation of all frames up to and including the
        sentinel.

    Raises:
        PodConnectionError: if *max_chars* is exceeded before the sentinel
            is found.
    """
    if not sentinel:
        raise ValueError("sentinel must be a non-empty string")

    chunks: list[str] = []
    total = 0
    sentinel_len = len(sentinel)
    # ``overlap`` holds the last (sentinel_len - 1) characters from the
    # previous chunk so that sentinels split across frame boundaries are
    # detected without re-scanning the entire accumulated buffer.
    overlap: str = ""

    while True:
        chunk = await _recv_frame(ws)
        chunks.append(chunk)
        total += len(chunk)

        if total > max_chars:
            raise PodConnectionError(
                "<session>",
                f"Response exceeded {max_chars}-char limit before sentinel was found",
            )

        # Scan only the boundary window + new chunk — O(len(chunk)) per frame.
        window = overlap + chunk
        if sentinel in window:
            return _clean("".join(chunks))

        # Retain the tail for the next iteration's boundary check.
        overlap = chunk[-(sentinel_len - 1) :] if sentinel_len > 1 else ""


def _parse_command_output(
    raw: str,
    out_sentinel: str,
    exit_sentinel: str,
) -> tuple[str, int | None]:
    """Extract command output and exit code from a sentinel-wrapped response.

    The expected stream layout is::

        <shell echo / prompt noise>
        <command stdout+stderr>
        <out_sentinel>
        <exit code (0-255)>
        <exit_sentinel>

    Args:
        raw:           Cleaned raw text from :func:`_recv_until`.
        out_sentinel:  Marks the boundary between output and exit code.
        exit_sentinel: Marks the end of the exit code section.

    Returns:
        ``(output, exit_code)`` — *exit_code* is ``None`` if no parseable
        integer was found between the sentinels.
    """
    output_part, _, remainder = raw.partition(out_sentinel)
    exit_part, _, _ = remainder.partition(exit_sentinel)

    # Strip surrounding blank lines introduced by shell prompt echo while
    # preserving internal whitespace and indentation.
    output = output_part.strip("\n")

    exit_code: int | None = None
    for line in exit_part.splitlines():
        stripped = line.strip()
        # Standard bash $? is 0-255; accept optional leading '-' for
        # defensive compatibility with wrapper scripts emitting negative codes.
        if stripped.lstrip("-").isdigit():
            exit_code = int(stripped)
            break

    return output, exit_code
