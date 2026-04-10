from __future__ import annotations

import asyncio
import logging
import secrets

from websockets import ClientConnection

from .consts import _BANNER_IDLE_TIMEOUT, ANSI_ESCAPE_RE
from .exceptions import PodConfigValidationError

logger = logging.getLogger(__name__)


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def _clean(text: str) -> str:
    return strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")


def _validate_positive_int(value: int, field_name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise PodConfigValidationError(
            field_name, value, f"must be int, got {type(value).__name__}"
        )
    if value <= 0:
        raise PodConfigValidationError(field_name, value, "must be positive")


def _validate_non_empty_string(value: str, field_name: str) -> None:
    if not isinstance(value, str):
        raise PodConfigValidationError(
            field_name, value, f"must be str, got {type(value).__name__}"
        )
    if not value.strip():
        raise PodConfigValidationError(
            field_name, value, "cannot be empty or whitespace"
        )


def _make_sentinels() -> tuple[str, str]:
    tag = secrets.token_urlsafe(16)
    return f"__OUT_{tag}__", f"__EXIT_{tag}__"


def _derive_service(pod_name: str) -> str:
    parts = pod_name.rsplit("-", 2)
    service = parts[0] if len(parts) == 3 else pod_name
    logger.debug("Derived service %r from pod name %r", service, pod_name)
    return service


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


async def _recv_until(ws: ClientConnection, sentinel: str) -> str:
    chunks: list[str] = []
    while True:
        chunks.append(await _recv_frame(ws))
        raw_combined = "".join(chunks)
        if sentinel in raw_combined:
            return _clean(raw_combined)


async def _init_shell(ws: ClientConnection, cols: int) -> None:
    # ── Phase 1: absorb banner / initial prompt ──────────────────────────────
    banner = await _drain_idle(ws, _BANNER_IDLE_TIMEOUT)
    logger.debug("Phase 1 — banner drained (%d chars)", len(banner))

    # ── Phase 2: atomic init + ready probe ──────────────────────────────────
    ready_sentinel = f"__READY_{secrets.token_urlsafe(16)}__"
    init_payload = f"PS1=''\nstty -echo cols {cols}\necho '{ready_sentinel}'\n"
    await ws.send(init_payload)
    await _recv_until(ws, ready_sentinel)
    logger.debug(
        "Phase 2 — shell initialised (PS1 suppressed, echo off, cols=%d)", cols
    )


def _parse_command_output(
    raw: str,
    out_sentinel: str,
    exit_sentinel: str,
) -> tuple[str, int | None]:
    output_part, _, remainder = raw.partition(out_sentinel)
    exit_part, _, _ = remainder.partition(exit_sentinel)

    output = output_part.strip()

    exit_code: int | None = None
    for line in exit_part.splitlines():
        stripped = line.strip()
        if stripped.isdigit():
            exit_code = int(stripped)
            break

    return output, exit_code
