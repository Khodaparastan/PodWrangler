"""Low-level helpers shared by the providers / session / transport layers.

Nothing here is provider-specific.  All public names are part of the
library's stable surface.
"""

from __future__ import annotations

import asyncio
import logging
import secrets

from websockets import ClientConnection

from podwrangler.core.constants import (
    ANSI_ESCAPE_RE,
    RECV_MAX_CHARS,
    RECV_MAX_FRAME_CHARS,
)
from podwrangler.core.exceptions import PodConnectionError


logger = logging.getLogger(__name__)


# ── Text helpers ─────────────────────────────────────────────────────────────


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from *text*."""
    return ANSI_ESCAPE_RE.sub("", text)


def clean_text(text: str) -> str:
    r"""Strip ANSI codes and normalise line endings to ``\n``."""
    return strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")


def make_sentinels() -> tuple[str, str]:
    """Return a unique ``(out_sentinel, exit_sentinel)`` pair.

    Tokens are base64url-safe (alphabet ``[A-Za-z0-9_-]``) so they are
    shell-safe inside single-quoted ``echo`` statements and will never
    be mangled by ANSI injection or PTY processing.  Both sentinels are
    guaranteed distinct.
    """
    tag = secrets.token_urlsafe(16)
    return f"__OUT_{tag}__", f"__EXIT_{tag}__"


def shell_quote(value: str) -> str:
    r"""Return *value* safely quoted for embedding in a POSIX shell command.

    Uses single-quote wrapping with internal single-quotes escaped via the
    ``'\''`` idiom — the only universally portable approach in ``/bin/sh``.
    """
    return "'" + value.replace("'", "'\\''") + "'"


# ── WebSocket frame helpers ──────────────────────────────────────────────────


async def recv_frame(
    ws: ClientConnection,
    *,
    max_chars: int = RECV_MAX_FRAME_CHARS,
    pod_label: str = "<session>",
) -> str:
    """Receive one WebSocket frame and return it as a string.

    Binary frames are decoded as strict UTF-8.  This helper is intended for
    **plain-text PTY providers only**; binary-channel providers have their
    own channel-aware receive path in :mod:`podwrangler.session.session`.

    Raises:
        PodConnectionError: if the frame exceeds *max_chars*.
        UnicodeDecodeError: if a binary frame contains invalid UTF-8.
    """
    frame = await ws.recv()
    text: str = frame if isinstance(frame, str) else frame.decode("utf-8")
    if len(text) > max_chars:
        raise PodConnectionError(
            pod_label,
            f"Single frame of {len(text)} chars exceeded per-frame limit "
            f"of {max_chars}",
        )
    return text


async def drain_idle(
    ws: ClientConnection,
    idle_timeout: float,
    *,
    pod_label: str = "<session>",
) -> str:
    """Accumulate cleaned frames until none arrives within *idle_timeout* seconds."""
    chunks: list[str] = []
    while True:
        try:
            async with asyncio.timeout(idle_timeout):
                chunks.append(clean_text(await recv_frame(ws, pod_label=pod_label)))
        except TimeoutError:
            break
    return "".join(chunks)


async def recv_until(
    ws: ClientConnection,
    sentinel: str,
    *,
    max_chars: int = RECV_MAX_CHARS,
    pod_label: str = "<session>",
) -> str:
    """Accumulate cleaned frames until *sentinel* appears.

    Uses a sliding-window boundary check so each frame is scanned only once
    (O(n) total) and sentinels split across frame boundaries are still
    detected.

    Raises:
        ValueError:         if *sentinel* is empty.
        PodConnectionError: if *max_chars* is exceeded before the sentinel
                            is seen.
    """
    if not sentinel:
        raise ValueError("sentinel must be a non-empty string")

    chunks: list[str] = []
    total = 0
    sentinel_len = len(sentinel)
    overlap = ""

    while True:
        chunk = clean_text(await recv_frame(ws, pod_label=pod_label))
        chunks.append(chunk)
        total += len(chunk)

        if total > max_chars:
            raise PodConnectionError(
                pod_label,
                f"Response of {total} chars exceeded limit of {max_chars} "
                "before sentinel was found",
            )

        if sentinel in overlap + chunk:
            return "".join(chunks)

        overlap = chunk[-(sentinel_len - 1):] if sentinel_len > 1 else ""


# ── Output parsing ───────────────────────────────────────────────────────────


def parse_command_output(
    raw: str,
    out_sentinel: str,
    exit_sentinel: str,
) -> tuple[str, int | None]:
    """Extract command output and exit code from a sentinel-wrapped response.

    Expected layout::

        <shell echo / prompt noise>
        <command stdout+stderr>
        <out_sentinel>
        <exit code 0-255>
        <exit_sentinel>

    Returns:
        ``(output, exit_code)``.  *exit_code* is ``None`` when no integer
        is found between the sentinels.

    Raises:
        ValueError: if the two sentinels are equal.
    """
    if out_sentinel == exit_sentinel:
        raise ValueError("out_sentinel and exit_sentinel must differ")

    output_part, _, remainder = raw.partition(out_sentinel)
    exit_part, _, _ = remainder.partition(exit_sentinel)

    output = output_part.strip("\n")

    exit_code: int | None = None
    for line in exit_part.splitlines():
        stripped = line.strip()
        if stripped.lstrip("-").isdigit():
            exit_code = int(stripped)
            break

    return output, exit_code
