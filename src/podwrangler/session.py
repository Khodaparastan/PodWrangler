from __future__ import annotations

import asyncio
import logging
import re as _re
import ssl
import sys
from collections.abc import Sequence
from typing import Any, Self

from websockets import ClientConnection, WebSocketException
from websockets.asyncio.client import connect as ws_connect

from .consts import (
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    MAX_RECONNECT_ATTEMPTS,
    RECONNECT_BACKOFF_BASE,
)
from .enums import ConnectionState
from .exceptions import (
    NamespaceDetectionError,
    PodClientError,
    PodCommandTimeoutError,
    PodConnectionError,
    PodNotConnectedError,
)
from .models import CommandResult, PodConfig, PodEndpoint
from .providers.base import ProviderSpec, WssSchema
from .utils import _make_sentinels, _parse_command_output, _recv_until

logger = logging.getLogger(__name__)


class PodSession:
    """Async WebSocket session for executing commands inside a Kubernetes pod.

    :class:`PodSession` is provider-agnostic: all transport-specific behaviour
    (URL construction, shell initialisation, namespace detection) is delegated
    to ``endpoint.provider``.

    Usage::

        provider = PlainTTYProvider()
        endpoint = PodEndpoint.from_url(wss_url, provider)
        async with PodSession(endpoint) as s:
            result = await s.run("ls -la")

    Thread / task safety
    --------------------
    All public methods acquire ``self._lock`` before mutating state.
    Concurrent :meth:`run` calls are serialised — the remote shell is
    **stateful**, so interleaving is intentional and documented.
    """

    __slots__ = (
        "endpoint",
        "connect_timeout",
        "auto_reconnect",
        "insecure",
        "_namespace_override",
        "_namespace",
        "_ws",
        "_ws_ctx",
        "_wss_schema",
        "_state",
        "_reconnect_count",
        "_log",
        "_lock",
    )

    def __init__(
        self,
        endpoint: PodEndpoint,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        auto_reconnect: bool = False,
        insecure: bool = False,
    ) -> None:
        self.endpoint = endpoint
        self.connect_timeout = connect_timeout
        self.auto_reconnect = auto_reconnect
        self.insecure = insecure

        self._namespace_override: str | None = namespace
        self._namespace: str | None = namespace
        self._ws: ClientConnection | None = None
        self._ws_ctx: ClientConnection | None = None
        self._wss_schema: WssSchema | None = None
        self._state: ConnectionState = ConnectionState.DISCONNECTED
        self._reconnect_count: int = 0
        self._log = logger.getChild(endpoint.label)
        self._lock: asyncio.Lock = asyncio.Lock()

    # ── Alternate constructors ─────────────────────────────────────────────────

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    @classmethod
    def from_url(
        cls,
        url: str,
        provider: ProviderSpec,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        auto_reconnect: bool = False,
        insecure: bool = False,
    ) -> Self:
        """Construct a :class:`PodSession` by parsing *url* with *provider*.

        Args:
            url:             Provider-specific WebSocket URL.
            provider:        The :class:`ProviderSpec` that owns this URL.
            namespace:       Namespace override — skips auto-detection.
            connect_timeout: Timeout for the initial connection attempt.
            auto_reconnect:  Automatically reconnect on unexpected disconnect.
            insecure:        Skip TLS certificate verification.
        """
        return cls(
            PodEndpoint.from_url(url, provider),
            namespace=namespace,
            connect_timeout=connect_timeout,
            auto_reconnect=auto_reconnect,
            insecure=insecure,
        )

    # ── Properties ─────────────────────────────────────────────────────────────

    @property
    def state(self) -> ConnectionState:
        """Current lifecycle state of this session."""
        return self._state

    @property
    def namespace(self) -> str | None:
        """Resolved Kubernetes namespace, or ``None`` if not yet connected."""
        return self._namespace

    @property
    def config(self) -> PodConfig | None:
        """Resolved :class:`PodConfig`, or ``None`` if namespace is unknown."""
        if self._namespace is None:
            return None
        return PodConfig(endpoint=self.endpoint, namespace=self._namespace)

    @property
    def is_connected(self) -> bool:
        """``True`` iff the session is in :attr:`ConnectionState.CONNECTED`."""
        return self._state is ConnectionState.CONNECTED and self._ws is not None

    # ── Connection lifecycle ───────────────────────────────────────────────────

    async def connect(self) -> None:
        """Open the WebSocket connection and initialise the remote shell.

        Idempotent: a second call while already connected emits a warning and
        returns immediately.

        Raises:
            PodConnectionError:      on network / TLS / timeout failure.
            NamespaceDetectionError: if namespace auto-detection fails.
            PodNotConnectedError:    if the session is ``CLOSED`` and
                                     ``auto_reconnect=False``.
        """
        async with self._lock:
            await self._connect_locked()

    async def _connect_locked(self) -> None:  # noqa: C901 — complexity justified
        """Internal connect; must be called with ``self._lock`` held."""
        if self._state is ConnectionState.CONNECTED:
            self._log.warning("Already connected — ignoring connect()")
            return

        if self._state in (ConnectionState.CONNECTING, ConnectionState.RECONNECTING):
            # Should not happen in normal flow (lock prevents re-entry), but
            # guard against future refactors that might call this recursively.
            raise PodConnectionError(self.endpoint.label, "Connect called during active attempt")

        if self._state in (ConnectionState.CLOSING,):
            raise PodConnectionError(self.endpoint.label, "Cannot connect while closing")

        # CLOSED → new connection only allowed when auto_reconnect=True.
        if self._state is ConnectionState.CLOSED and not self.auto_reconnect:
            raise PodNotConnectedError(self.endpoint.label)

        self._state = ConnectionState.CONNECTING

        # Resolve WSS schema; redact token from log output.
        schema = self.endpoint.wss_schema
        safe_url = _re.sub(r"([?&]token=)[^&]+", r"\1***", schema.url)
        self._log.info("Connecting to %s", safe_url)

        ws_kwargs: dict[str, Any] = {}
        if schema.subprotocols:
            ws_kwargs["subprotocols"] = list(schema.subprotocols)

        # K8s Bearer token is sent as an Authorization header, never in the URL.
        bearer = schema.extra.get("bearer_token")
        if bearer:
            ws_kwargs.setdefault("additional_headers", {})["Authorization"] = f"Bearer {bearer}"

        if self.insecure and schema.url.startswith("wss"):
            _ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            _ssl_ctx.check_hostname = False
            _ssl_ctx.verify_mode = ssl.CERT_NONE
            ws_kwargs["ssl"] = _ssl_ctx

        ws_ctx: ClientConnection = ws_connect(schema.url, **ws_kwargs)
        ws: ClientConnection | None = None
        provider = self.endpoint.provider

        try:
            async with asyncio.timeout(self.connect_timeout):
                ws = await ws_ctx.__aenter__()

                # Provider-specific shell initialisation (banner drain, PS1 setup, …).
                await provider.init_shell(ws, schema)

                # Namespace resolution — use override when supplied.
                if self._namespace_override is not None:
                    namespace: str = self._namespace_override
                    self._log.debug("Using supplied namespace %r", namespace)
                else:
                    namespace = await provider.detect_namespace(ws, self.endpoint.identity, schema)

        except BaseException as exc:
            # Ensure the underlying socket is closed before re-raising.
            if ws is not None:
                try:
                    await ws_ctx.__aexit__(*sys.exc_info())
                except Exception:
                    self._log.debug(
                        "Suppressed secondary error during WS cleanup", exc_info=True
                    )

            self._state = ConnectionState.CLOSED
            self._ws = None
            self._ws_ctx = None
            self._wss_schema = None
            # Reset namespace to caller-supplied override so a stale detected
            # value is never visible on a CLOSED session.
            self._namespace = self._namespace_override

            if isinstance(exc, NamespaceDetectionError):
                raise
            if isinstance(exc, TimeoutError):
                raise PodConnectionError(
                    self.endpoint.label,
                    f"Connection timed out after {self.connect_timeout}s",
                ) from exc
            if isinstance(exc, (OSError, WebSocketException)):
                raise PodConnectionError(
                    self.endpoint.label, f"Network error: {exc}"
                ) from exc
            raise

        self._ws = ws
        self._ws_ctx = ws_ctx
        self._wss_schema = schema
        self._namespace = namespace
        self._state = ConnectionState.CONNECTED
        self._reconnect_count = 0
        self._log.info(
            "Connected — namespace=%r pod=%s",
            self._namespace,
            self.endpoint.identity.pod_name,
        )

    async def close(self) -> None:
        """Gracefully close the WebSocket connection.

        Idempotent — safe to call on an already-closed session.
        """
        async with self._lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        """Internal close; must be called with ``self._lock`` held."""
        if self._state in (ConnectionState.CLOSING, ConnectionState.CLOSED):
            return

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
                self._wss_schema = None

        self._reconnect_count = 0
        self._state = ConnectionState.CLOSED
        self._log.info("Connection closed")

    # ── Reconnection ───────────────────────────────────────────────────────────

    async def _ensure_connected_locked(self) -> None:
        """Assert connected state, reconnecting if ``auto_reconnect=True``.

        Must be called with ``self._lock`` held.

        Raises:
            PodNotConnectedError: if not connected and ``auto_reconnect=False``.
            PodConnectionError:   if max reconnect attempts are exceeded.
        """
        if self.is_connected:
            return

        if not self.auto_reconnect:
            raise PodNotConnectedError(self.endpoint.label)

        if self._reconnect_count >= MAX_RECONNECT_ATTEMPTS:
            raise PodConnectionError(
                self.endpoint.label,
                f"Max reconnection attempts ({MAX_RECONNECT_ATTEMPTS}) exceeded",
            )

        attempt = self._reconnect_count + 1
        self._state = ConnectionState.RECONNECTING
        self._log.warning("Reconnecting (attempt %d/%d)…", attempt, MAX_RECONNECT_ATTEMPTS)

        # Exponential backoff: no delay on first attempt, then 2^n seconds.
        if self._reconnect_count > 0:
            delay = RECONNECT_BACKOFF_BASE**self._reconnect_count
            self._log.debug("Backoff %.1fs before attempt %d", delay, attempt)
            await asyncio.sleep(delay)

        # Increment *after* a failed attempt so the count reflects actual
        # failed network calls, not calls attempted (avoids off-by-one).
        try:
            await self._connect_locked()
        except Exception:
            self._reconnect_count += 1
            raise

    # ── Command execution ──────────────────────────────────────────────────────

    async def run(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        check: bool = False,
    ) -> CommandResult:
        """Execute *command* inside the pod shell and return the result.

        Args:
            command: Shell command string (passed verbatim to the remote shell).
            timeout: Maximum seconds to wait for the command to complete.
            check:   If ``True``, raise :exc:`PodCommandError` on non-zero exit.

        Returns:
            :class:`CommandResult` with output, exit code, and metadata.

        Raises:
            PodNotConnectedError:    if the session is not connected.
            PodCommandTimeoutError:  if *timeout* is exceeded.
            PodConnectionError:      on WebSocket / network errors.
            PodCommandError:         if *check* is ``True`` and exit code ≠ 0.
        """
        async with self._lock:
            await self._ensure_connected_locked()
            pod_label = self.config.label if self.config else self.endpoint.label
            return await self._run_locked(command, timeout=timeout, check=check, pod_label=pod_label)

    async def _run_locked(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        check: bool = False,
        pod_label: str,
    ) -> CommandResult:
        """Execute *command*; must be called with ``self._lock`` held."""
        if not command.strip():
            self._log.warning("Empty command — returning empty result")
            return CommandResult(command=command, output="", exit_code=0, pod_label=pod_label)

        if self._ws is None:
            raise PodNotConnectedError(self.endpoint.label)

        out_sentinel, exit_sentinel = _make_sentinels()

        # Build a single-line chain to prevent PTY line-buffering from sending
        # the echo statements before the main command finishes.
        wrapped = (
            f"{command} 2>&1; "
            f"echo '{out_sentinel}'; "
            f"echo $?; "
            f"echo '{exit_sentinel}'\n"
        )

        self._log.debug("run: %r", command)

        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(wrapped)
                raw = await _recv_until(self._ws, exit_sentinel)

        except TimeoutError as exc:
            self._log.error("Timeout running %r", command)
            raise PodCommandTimeoutError(pod_label, command, timeout) from exc
        except (OSError, WebSocketException) as exc:
            self._log.error("WebSocket error running %r: %s", command, exc)
            raise PodConnectionError(pod_label, f"WebSocket error: {exc}") from exc

        output, exit_code = _parse_command_output(raw, out_sentinel, exit_sentinel)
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

    async def run_many(
        self,
        commands: Sequence[str],
        *,
        timeout_each: float = DEFAULT_COMMAND_TIMEOUT,
        check: bool = False,
        stop_on_error: bool = False,
    ) -> list[CommandResult]:
        """Run *commands* sequentially, returning one :class:`CommandResult` each.

        .. note::
            **Non-atomic batch**: the lock is acquired *per command*, not for
            the entire sequence.  Between commands another coroutine may
            interleave.  Because the remote shell is stateful (working
            directory, environment variables), callers must not rely on
            isolation when concurrent ``run()`` calls are possible.

        Args:
            commands:      Ordered sequence of shell commands.
            timeout_each:  Per-command timeout in seconds.
            check:         Raise :exc:`PodCommandError` on first non-zero exit
                           (takes priority over *stop_on_error*).
            stop_on_error: Re-raise the first :exc:`PodClientError` and abort
                           the batch.  When ``False`` (default) errors are
                           captured into :attr:`CommandResult.error` and
                           execution continues.
        """
        results: list[CommandResult] = []
        total = len(commands)

        for idx, cmd in enumerate(commands, 1):
            async with self._lock:
                await self._ensure_connected_locked()
                pod_label = self.config.label if self.config else self.endpoint.label
                self._log.debug("run_many [%d/%d]: %r", idx, total, cmd)
                try:
                    result = await self._run_locked(
                        cmd, timeout=timeout_each, check=check, pod_label=pod_label
                    )
                except PodClientError as exc:
                    if stop_on_error:
                        self._log.warning(
                            "Stopping run_many at command %d/%d due to error", idx, total
                        )
                        raise
                    self._log.error("run_many [%d/%d] failed (captured): %s", idx, total, exc)
                    result = CommandResult(
                        command=cmd,
                        output=f"[captured error] {exc}",
                        exit_code=None,
                        pod_label=pod_label,
                        error=exc,
                    )
            results.append(result)

        return results

    # ── Dunder ─────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        ns = self._namespace or "<unresolved>"
        return (
            f"PodSession(pod={self.endpoint.identity.pod_name!r}, "
            f"provider={self.endpoint.provider.name!r}, "
            f"namespace={ns!r}, "
            f"state={self._state.value}, "
            f"auto_reconnect={self.auto_reconnect})"
        )
