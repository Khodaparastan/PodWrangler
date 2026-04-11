from __future__ import annotations

import asyncio
import logging
import secrets

from websockets import ClientConnection

from .consts import _RECV_MAX_CHARS, ANSI_ESCAPE_RE
from .exceptions import PodConnectionError

logger = logging.getLogger(__name__)


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def _clean(text: str) -> str:
    return strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")


def _make_sentinels() -> tuple[str, str]:
    tag = secrets.token_urlsafe(16)
    return f"__OUT_{tag}__", f"__EXIT_{tag}__"


async def _recv_frame(ws: ClientConnection) -> str:
    frame = await ws.recv()
    return frame if isinstance(frame, str) else frame.decode()


async def _drain_idle(ws: ClientConnection, idle_timeout: float) -> str:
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
    chunks: list[str] = []
    total = 0
    while True:
        chunk = await _recv_frame(ws)
        chunks.append(chunk)
        total += len(chunk)
        if total > max_chars:
            raise PodConnectionError(
                "<session>",
                f"Response exceeded {max_chars}-char limit before sentinel was found",
            )
        raw_combined = "".join(chunks)
        if sentinel in raw_combined:
            return _clean(raw_combined)


def _parse_command_output(
    raw: str,
    out_sentinel: str,
    exit_sentinel: str,
) -> tuple[str, int | None]:
    output_part, _, remainder = raw.partition(out_sentinel)
    exit_part, _, _ = remainder.partition(exit_sentinel)

    # Use rstrip("\n") rather than strip() to preserve intentional leading/
    # trailing whitespace in command output (e.g. `echo "  hello  "`).
    output = output_part.rstrip("\n")

    exit_code: int | None = None
    for line in exit_part.splitlines():
        stripped = line.strip()
        # bash $? is always 0-255; we also accept an optional leading minus sign
        # for defensive compatibility with wrapper scripts that may emit negative
        # codes (the comment previously contradicted the implementation).
        if stripped.lstrip("-").isdigit():
            exit_code = int(stripped)
            break

    return output, exit_code
