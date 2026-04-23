"""Async WebSocket session for K8s-pod exec, transport-agnostic.

:class:`PodSession` is written against the K8s pod/exec model.  All
transport-specific behaviour (URL build, auth injection, frame codec,
shell init, namespace detection) is delegated to ``provider.transport``
and ``provider.schema``.

Concurrency
-----------
All high-level public methods (``connect``, ``close``, ``run``,
``run_many``) acquire ``self._lock`` before mutating state or using the
socket; concurrent ``run`` calls therefore queue naturally.

The low-level streaming API (``attach``, ``send_stdin``, ``resize``) is
**not** serialised against ``run`` — mixing them on the same session is
only safe when the caller owns the session exclusively.  If you need
concurrent streaming plus ``run``, use two separate sessions.

Error recovery
--------------
Any :class:`OSError` / :class:`WebSocketException` / :class:`TimeoutError`
raised mid-``run()`` tears the socket down and transitions the session to
:attr:`ConnectionState.CLOSED`, so subsequent ``run()`` calls either fail
loudly with :class:`PodNotConnectedError` or (with ``auto_reconnect=True``)
trigger a clean reconnect.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import ssl
import sys
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import suppress
from typing import Any, Final, Self

from websockets import WebSocketException
from websockets.asyncio.client import ClientConnection as AsyncClientConnection
from websockets.asyncio.client import connect as ws_connect

from podwrangler.core.constants import (
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    MAX_RECONNECT_ATTEMPTS,
    RECONNECT_BACKOFF_BASE,
    RECONNECT_BACKOFF_CAP,
    RECV_MAX_CHARS,
)
from podwrangler.core.enums import ConnectionState
from podwrangler.core.exceptions import (
    NamespaceDetectionError,
    PodClientError,
    PodCommandTimeoutError,
    PodConnectionError,
    PodNotConnectedError,
)
from podwrangler.core.models import CommandResult
from podwrangler.providers import Channel, Credentials, PodIdentity, Provider
from podwrangler.session.types import HookCommand, HookConnect, HookInt
from podwrangler.wire.utils import (
    make_sentinels,
    parse_command_output,
    recv_until,
    shell_quote,
)

logger = logging.getLogger(__name__)

# ── Module-level helpers ──────────────────────────────────────────────────────

_URL_SECRET_RE: Final = re.compile(
    r"([?&](?:token|access_token|apikey|api_key)=)[^&]+", re.IGNORECASE
)


def _make_insecure_ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _pod_label(provider: Provider, identity: PodIdentity) -> str:
    return f"{provider.name}/{identity.label}"


def _redact_url(url: str) -> str:
    return _URL_SECRET_RE.sub(r"\1***", url)


# Upper bound in bytes for any single command response (UTF-8 worst-case).
_RECV_MAX_BYTES: Final[int] = RECV_MAX_CHARS * 4


# ── Session ───────────────────────────────────────────────────────────────────


class PodSession:
    """Async WebSocket session for executing commands inside a Kubernetes pod.

    Usage::

        provider = runflare()
        identity = PodIdentity(
            pod_name="ring2-...",
            cluster="stream.runflare.com/48454",
        )
        creds = Credentials(query_token=SecretStr("…"))
        async with PodSession(provider, identity, creds) as s:
            result = await s.run("ls -la")

    Key invariant: ``self._ws`` is non-``None`` iff
    ``self._state is ConnectionState.CONNECTED``.
    """

    __slots__ = (
        "auto_reconnect",
        "command_timeout",
        "connect_timeout",
        "credentials",
        "identity",
        "insecure",
        "max_reconnect_attempts",
        "on_command",
        "on_connect",
        "on_disconnect",
        "on_reconnect_attempt",
        "provider",
        "reconnect_backoff_base",
        "reconnect_backoff_cap",
        "reconnect_jitter",
        "_ever_connected",
        "_lock",
        "_log",
        "_log_extra",
        "_namespace",
        "_namespace_override",
        "_reconnect_count",
        "_state",
        "_ws",
        "_ws_ctx",
    )

    def __init__(
        self,
        provider: Provider,
        identity: PodIdentity,
        credentials: Credentials,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        command_timeout: float | None = None,
        auto_reconnect: bool = False,
        insecure: bool = False,
        max_reconnect_attempts: int = MAX_RECONNECT_ATTEMPTS,
        reconnect_backoff_base: float = RECONNECT_BACKOFF_BASE,
        reconnect_backoff_cap: float = RECONNECT_BACKOFF_CAP,
        reconnect_jitter: float = 0.0,
        on_connect: HookConnect | None = None,
        on_disconnect: HookConnect | None = None,
        on_reconnect_attempt: HookInt | None = None,
        on_command: HookCommand | None = None,
    ) -> None:
        self.provider = provider
        self.identity = identity
        self.credentials = credentials
        self.connect_timeout = connect_timeout
        self.command_timeout: float = (
            command_timeout if command_timeout is not None else DEFAULT_COMMAND_TIMEOUT
        )
        self.auto_reconnect = auto_reconnect
        self.insecure = insecure
        self.max_reconnect_attempts = max_reconnect_attempts
        self.reconnect_backoff_base = reconnect_backoff_base
        self.reconnect_backoff_cap = reconnect_backoff_cap
        self.reconnect_jitter = reconnect_jitter
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.on_reconnect_attempt = on_reconnect_attempt
        self.on_command = on_command

        self._namespace_override: str | None = namespace
        self._namespace: str | None = namespace
        self._ws: AsyncClientConnection | None = None
        self._ws_ctx: Any | None = None
        self._state: ConnectionState = ConnectionState.DISCONNECTED
        self._reconnect_count: int = 0
        self._ever_connected: bool = False
        self._log_extra: dict[str, Any] = {
            "pod": identity.pod_name,
            "cluster": identity.cluster,
            "provider": provider.name,
            "label": self.label,
        }
        self._log = logging.LoggerAdapter(
            logger.getChild(self.label.replace("/", ".")),
            self._log_extra,
        )
        self._lock: asyncio.Lock = asyncio.Lock()

    # ── Context manager ───────────────────────────────────────────────────────

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def label(self) -> str:
        return _pod_label(self.provider, self.identity)

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def namespace(self) -> str | None:
        return self._namespace

    @property
    def is_connected(self) -> bool:
        return self._state is ConnectionState.CONNECTED and self._ws is not None

    # ── Connection lifecycle ──────────────────────────────────────────────────

    async def connect(self) -> None:
        """Open the WebSocket connection and initialise the remote shell.

        Idempotent: a second call while already connected emits a warning
        and returns immediately.

        Raises:
            PodConnectionError:      on network / TLS / timeout failure.
            NamespaceDetectionError: if namespace auto-detection fails.
        """
        async with self._lock:
            self._reconnect_count = 0
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        if self._state is ConnectionState.CONNECTED:
            self._log.warning("Already connected — ignoring connect()")
            return
        if self._state is ConnectionState.CLOSING:
            raise PodConnectionError(self.label, "Cannot connect while closing")

        self._state = ConnectionState.CONNECTING

        url = self.provider.schema.build(self.identity, self.credentials)
        dial = self.provider.transport.prepare_dial(url, self.credentials)

        self._log.info("Connecting to %s", _redact_url(dial.url))

        ws_kwargs: dict[str, Any] = {}
        if dial.subprotocols:
            ws_kwargs["subprotocols"] = list(dial.subprotocols)
        if dial.headers:
            ws_kwargs["additional_headers"] = dict(dial.headers)

        # TLS resolution precedence:
        #   1. insecure=True                 → unverified context
        #   2. dial.verify is an SSLContext  → use it directly
        #   3. dial.verify is False          → unverified context
        #   4. dial.verify is True (default) → system trust store
        if dial.url.startswith("wss"):
            if self.insecure:
                ws_kwargs["ssl"] = _make_insecure_ssl_ctx()
            elif isinstance(dial.verify, ssl.SSLContext):
                ws_kwargs["ssl"] = dial.verify
            elif dial.verify is False:
                ws_kwargs["ssl"] = _make_insecure_ssl_ctx()

        ws_ctx = ws_connect(dial.url, **ws_kwargs)
        ws: AsyncClientConnection | None = None
        transport = self.provider.transport

        try:
            # One absolute deadline covers dial + shell_init + ns-detect.
            async with asyncio.timeout(self.connect_timeout):
                ws = await ws_ctx.__aenter__()
                await transport.shell_init.init(ws, self.identity)

                if self._namespace_override is not None:
                    namespace: str = self._namespace_override
                    self._log.debug("Using supplied namespace %r", namespace)
                else:
                    namespace = await transport.namespace_detector.detect(
                        ws, self.identity
                    )

        except BaseException as exc:
            if ws is not None:
                with suppress(Exception):
                    await ws_ctx.__aexit__(*sys.exc_info())

            self._state = ConnectionState.CLOSED
            self._ws = None
            self._ws_ctx = None
            self._namespace = self._namespace_override

            if isinstance(exc, NamespaceDetectionError):
                raise
            if isinstance(exc, TimeoutError):
                raise PodConnectionError(
                    self.label,
                    f"Connection timed out after {self.connect_timeout}s",
                ) from exc
            if isinstance(exc, (OSError, WebSocketException)):
                raise PodConnectionError(self.label, f"Network error: {exc}") from exc
            raise

        self._ws = ws
        self._ws_ctx = ws_ctx
        self._namespace = namespace
        self._state = ConnectionState.CONNECTED
        self._ever_connected = True
        self._reconnect_count = 0
        self._log.info(
            "Connected — namespace=%r pod=%s", namespace, self.identity.pod_name
        )
        await self._fire(self.on_connect, self)

    async def close(self) -> None:
        """Gracefully close the WebSocket connection.  Idempotent."""
        async with self._lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        if self._state in (ConnectionState.CLOSING, ConnectionState.CLOSED):
            return

        was_connected = self._state is ConnectionState.CONNECTED
        self._state = ConnectionState.CLOSING
        self._log.info("Closing connection")

        if self._ws is not None and self._ws_ctx is not None:
            try:
                await self._ws_ctx.__aexit__(None, None, None)
            except (OSError, WebSocketException) as exc:
                self._log.warning("Error during close: %s", exc)
            finally:
                self._ws = None
                self._ws_ctx = None

        self._reconnect_count = 0
        self._state = ConnectionState.CLOSED
        self._log.info("Connection closed")
        if was_connected or self._ever_connected:
            await self._fire(self.on_disconnect, self)

    async def _teardown_after_error_locked(self) -> None:
        if self._ws is not None and self._ws_ctx is not None:
            with suppress(Exception):
                await self._ws_ctx.__aexit__(None, None, None)
        self._ws = None
        self._ws_ctx = None
        self._state = ConnectionState.CLOSED
        await self._fire(self.on_disconnect, self)

    # ── Event-hook plumbing ───────────────────────────────────────────────────

    async def _fire(self, hook: Callable[..., Any] | None, /, *args: Any) -> None:
        if hook is None:
            return
        try:
            result = hook(*args)
            if asyncio.iscoroutine(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception:
            self._log.warning(
                "Event hook %r raised",
                getattr(hook, "__name__", hook),
                exc_info=True,
            )

    # ── Reconnection ──────────────────────────────────────────────────────────

    async def _ensure_connected_locked(self) -> None:
        if self.is_connected:
            return

        if not self.auto_reconnect:
            raise PodNotConnectedError(self.label)

        if self._reconnect_count >= self.max_reconnect_attempts:
            raise PodConnectionError(
                self.label,
                f"Max reconnection attempts ({self.max_reconnect_attempts}) exceeded",
            )

        attempt = self._reconnect_count + 1
        self._state = ConnectionState.RECONNECTING
        self._log.warning(
            "Reconnecting (attempt %d/%d)…",
            attempt,
            self.max_reconnect_attempts,
        )
        await self._fire(self.on_reconnect_attempt, self, attempt)

        if self._reconnect_count > 0:
            delay = min(
                self.reconnect_backoff_base**self._reconnect_count,
                self.reconnect_backoff_cap,
            )
            if self.reconnect_jitter > 0:
                delay += random.uniform(0.0, self.reconnect_jitter)
            self._log.debug("Backoff %.2fs before attempt %d", delay, attempt)
            await asyncio.sleep(delay)

        self._reconnect_count += 1
        self._state = ConnectionState.DISCONNECTED
        await self._connect_locked()

    # ── Command execution ─────────────────────────────────────────────────────

    async def run(
        self,
        command: str,
        *,
        timeout: float | None = None,
        check: bool = False,
    ) -> CommandResult:
        """Execute *command* inside the pod shell and return the result."""
        effective_timeout = timeout if timeout is not None else self.command_timeout
        async with self._lock:
            await self._ensure_connected_locked()
            result = await self._run_locked(
                command,
                timeout=effective_timeout,
                check=check,
                pod_label=self.label,
            )
        await self._fire(self.on_command, self, result)
        return result

    async def _run_locked(
        self,
        command: str,
        *,
        timeout: float,
        check: bool,
        pod_label: str,
    ) -> CommandResult:
        if not command.strip():
            self._log.warning("Empty command — returning empty result")
            return CommandResult(
                command=command, output="", exit_code=0, pod_label=pod_label
            )

        if self._ws is None:
            raise PodNotConnectedError(self.label)

        out_sentinel, exit_sentinel = make_sentinels()
        wrapped = (
            f"{command} 2>&1; __pw_rc=$?; "
            f"echo {shell_quote(out_sentinel)}; "
            f'echo "$__pw_rc"; '
            f"echo {shell_quote(exit_sentinel)}\n"
        )

        codec = self.provider.transport.codec
        self._log.debug("run: %r", command)

        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(codec.encode(Channel.STDIN, wrapped.encode()))
                raw = await self._recv_until_text(exit_sentinel)

        except TimeoutError as exc:
            self._log.error("Timeout running %r — tearing down socket", command)
            await self._teardown_after_error_locked()
            raise PodCommandTimeoutError(pod_label, command, timeout) from exc
        except (OSError, WebSocketException) as exc:
            self._log.error("WebSocket error running %r: %s", command, exc)
            await self._teardown_after_error_locked()
            raise PodConnectionError(pod_label, f"WebSocket error: {exc}") from exc

        output, exit_code = parse_command_output(raw, out_sentinel, exit_sentinel)
        self._log.debug("run complete: exit=%s, %d chars", exit_code, len(output))

        result = CommandResult(
            command=command,
            output=output,
            exit_code=exit_code,
            pod_label=pod_label,
        )
        if check:
            result.raise_on_error()
        return result

    async def _recv_until_text(self, sentinel: str) -> str:
        """Receive frames until *sentinel* appears, returning decoded text.

        Honours :data:`RECV_MAX_CHARS` on both the text and binary paths.

        For binary codecs, accumulates into a full buffer (needed for
        :func:`parse_command_output`) but uses a rolling suffix check to
        avoid O(n²) ``in`` scans on the growing buffer.
        """
        assert self._ws is not None  # noqa: S101 — invariant from caller
        codec = self.provider.transport.codec

        if not codec.binary:
            return await recv_until(self._ws, sentinel, pod_label=self.label)

        sentinel_bytes = sentinel.encode()
        sentinel_len = len(sentinel_bytes)

        accumulated = bytearray()
        tail = bytearray()  # rolling suffix for cross-frame sentinel detection

        while True:
            frame = await self._ws.recv()
            if isinstance(frame, str):
                chunk = frame.encode()
            else:
                channel, payload = codec.decode(frame)
                if channel in (Channel.STDOUT, Channel.STDERR):
                    chunk = bytes(payload)
                elif channel is Channel.ERROR and payload:
                    raise PodConnectionError(
                        self.label, f"Server error frame: {payload!r}"
                    )
                else:
                    continue

            accumulated.extend(chunk)
            tail.extend(chunk)

            if len(accumulated) > _RECV_MAX_BYTES:
                raise PodConnectionError(
                    self.label,
                    f"Response of {len(accumulated)} bytes exceeded limit "
                    f"of {_RECV_MAX_BYTES} before sentinel was found",
                )

            if len(tail) > sentinel_len * 2:
                tail = tail[-(sentinel_len * 2):]

            if sentinel_bytes in tail:
                break

        return accumulated.decode(errors="replace")

    async def run_many(
        self,
        commands: Sequence[str],
        *,
        timeout_each: float | None = None,
        check: bool = False,
        stop_on_error: bool = False,
        atomic: bool = False,
    ) -> list[CommandResult]:
        """Run *commands* sequentially, returning one :class:`CommandResult` each.

        Args:
            atomic: When ``True``, holds ``self._lock`` for the entire batch
                    so no other caller can interleave commands between them.
                    When ``False``, the lock is re-acquired per command so
                    other callers can progress between commands on the same
                    session.

        Note:
            With ``atomic=False``, a concurrent ``close()`` between two
            commands will cause the next command to attempt a reconnect
            (if ``auto_reconnect=True``) or raise :exc:`PodNotConnectedError`.
        """
        effective_timeout = (
            timeout_each if timeout_each is not None else self.command_timeout
        )
        total = len(commands)
        results: list[CommandResult] = []

        async def _run_one(idx: int, cmd: str) -> CommandResult:
            self._log.debug("run_many [%d/%d]: %r", idx, total, cmd)
            try:
                return await self._run_locked(
                    cmd,
                    timeout=effective_timeout,
                    check=check,
                    pod_label=self.label,
                )
            except PodClientError as exc:
                if stop_on_error or check:
                    self._log.warning(
                        "Stopping run_many at command %d/%d due to error",
                        idx,
                        total,
                    )
                    raise
                self._log.error(
                    "run_many [%d/%d] failed (captured): %s", idx, total, exc
                )
                return CommandResult(
                    command=cmd,
                    output=f"[captured error] {exc}",
                    exit_code=None,
                    pod_label=self.label,
                    error=exc,
                )

        if atomic:
            async with self._lock:
                await self._ensure_connected_locked()
                for idx, cmd in enumerate(commands, 1):
                    results.append(await _run_one(idx, cmd))
        else:
            for idx, cmd in enumerate(commands, 1):
                async with self._lock:
                    await self._ensure_connected_locked()
                    results.append(await _run_one(idx, cmd))

        return results

    # ── Streaming / attach API ────────────────────────────────────────────────

    async def attach(self) -> AsyncGenerator[tuple[Channel, bytes]]:
        if self._ws is None or self._state is not ConnectionState.CONNECTED:
            raise PodNotConnectedError(self.label)

        codec = self.provider.transport.codec
        ws = self._ws
        try:
            while True:
                frame = await ws.recv()
                yield codec.decode(frame)
        except (OSError, WebSocketException) as exc:
            self._log.debug("attach iterator ended: %s", exc)
            return

    async def send_stdin(self, data: bytes | str) -> None:
        if self._ws is None or self._state is not ConnectionState.CONNECTED:
            raise PodNotConnectedError(self.label)

        payload = data.encode() if isinstance(data, str) else bytes(data)
        codec = self.provider.transport.codec
        try:
            await self._ws.send(codec.encode(Channel.STDIN, payload))
        except (OSError, WebSocketException) as exc:
            raise PodConnectionError(self.label, f"send_stdin failed: {exc}") from exc

    async def resize(self, cols: int, rows: int) -> None:
        if self._ws is None or self._state is not ConnectionState.CONNECTED:
            raise PodNotConnectedError(self.label)

        cols = max(1, int(cols))
        rows = max(1, int(rows))
        codec = self.provider.transport.codec
        try:
            if codec.binary:
                payload = json.dumps({"Width": cols, "Height": rows}).encode()
                await self._ws.send(codec.encode(Channel.RESIZE, payload))
            else:
                cmd = f"stty cols {cols} rows {rows}\n"
                await self._ws.send(codec.encode(Channel.STDIN, cmd.encode()))
        except (OSError, WebSocketException) as exc:
            raise PodConnectionError(self.label, f"resize failed: {exc}") from exc

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        ns = self._namespace or "<unresolved>"
        return (
            f"PodSession("
            f"pod={self.identity.pod_name!r}, "
            f"provider={self.provider.name!r}, "
            f"namespace={ns!r}, "
            f"state={self._state.value}, "
            f"auto_reconnect={self.auto_reconnect})"
        )
