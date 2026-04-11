from __future__ import annotations

import asyncio
import base64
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
from .utils import (
    _make_sentinels,
    _parse_command_output,
    _recv_until,
)

logger = logging.getLogger(__name__)


class PodSession:
    """Async WebSocket session for executing commands inside a Kubernetes pod.

    ``PodSession`` is provider-agnostic: all transport-specific behaviour
    (URL construction, shell initialisation, namespace detection) is
    delegated to ``endpoint.provider``.

    Usage::

        provider = PlainTTYProvider()
        endpoint = PodEndpoint.from_url(wss_url, provider)
        async with PodSession(endpoint) as s:
            result = await s.run("ls -la")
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
        self._ws_ctx: ws_connect | None = None
        self._wss_schema: WssSchema | None = None
        self._state = ConnectionState.DISCONNECTED
        self._reconnect_count = 0
        self._log = logger.getChild(endpoint.label)
        self._lock = asyncio.Lock()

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
        """Construct a ``PodSession`` by parsing *url* with *provider*.

        Args:
            url:      Provider-specific WebSocket URL.
            provider: The ``ProviderSpec`` that owns this URL schema.
            auto_reconnect: Whether to automatically reconnect on disconnect.
            connect_timeout: Timeout for initial connection attempt.
            namespace: Namespace override for the session.
            insecure: Skip TLS certificate verification.
        """
        return cls(
            PodEndpoint.from_url(url, provider),
            namespace=namespace,
            connect_timeout=connect_timeout,
            auto_reconnect=auto_reconnect,
            insecure=insecure,
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def namespace(self) -> str | None:
        return self._namespace

    @property
    def config(self) -> PodConfig | None:
        if self._namespace is None:
            return None
        return PodConfig(endpoint=self.endpoint, namespace=self._namespace)

    @property
    def is_connected(self) -> bool:
        return self._state is ConnectionState.CONNECTED and self._ws is not None

    # ── Connection lifecycle ──────────────────────────────────────────────────

    async def connect(self) -> None:
        async with self._lock:
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        if self._state is ConnectionState.CONNECTED:
            self._log.warning("Already connected — ignoring connect()")
            return
        # CLOSED → CONNECTING only allowed when auto_reconnect=True.
        if self._state is ConnectionState.CLOSED and not self.auto_reconnect:
            raise PodNotConnectedError(self.endpoint.label)

        self._state = ConnectionState.CONNECTING

        # Resolve the WSS schema once per connect attempt.
        schema = self.endpoint.wss_schema
        # Redact any token query-parameter from the logged URL to avoid
        # credential leakage in log files (e.g. PlainTTY ?token=…).
        _safe_url = _re.sub(r"([?&]token=)[^&]+", r"\1***", schema.url)
        self._log.info("Connecting to %s", _safe_url)

        # Build ws_connect kwargs — pass sub-protocols if the provider needs them.
        ws_kwargs: dict[str, Any] = {}
        if schema.subprotocols:
            ws_kwargs["subprotocols"] = list(schema.subprotocols)
        # K8s Bearer token goes in the Authorization header, not the URL.
        bearer = schema.extra.get("bearer_token")
        if bearer:
            ws_kwargs.setdefault("additional_headers", {})["Authorization"] = f"Bearer {bearer}"

        if self.insecure and schema.url.startswith("wss"):
            _ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            _ssl_ctx.check_hostname = False
            _ssl_ctx.verify_mode = ssl.CERT_NONE
            ws_kwargs["ssl"] = _ssl_ctx

        ws_ctx = ws_connect(schema.url, **ws_kwargs)
        ws: ClientConnection | None = None
        provider = self.endpoint.provider

        try:
            async with asyncio.timeout(self.connect_timeout):
                ws = await ws_ctx.__aenter__()

                # Provider-specific shell initialisation.
                await provider.init_shell(ws, schema)

                # Namespace resolution.
                if self._namespace_override is not None:
                    namespace: str = self._namespace_override
                    self._log.debug("Using supplied namespace %r", namespace)
                else:
                    namespace = await provider.detect_namespace(ws, self.endpoint.identity, schema)

        except BaseException as exc:
            if ws is not None:
                try:
                    await ws_ctx.__aexit__(*sys.exc_info())
                except Exception:
                    self._log.debug(
                        "Suppressed secondary error during WS cleanup",
                        exc_info=True,
                    )

            self._state = ConnectionState.CLOSED
            self._ws = None
            self._ws_ctx = None
            self._wss_schema = None
            # Reset namespace to the caller-supplied override so that a stale
            # detected value is never visible on a CLOSED session (issue 5.2).
            self._namespace = self._namespace_override

            if isinstance(exc, NamespaceDetectionError):
                raise
            if isinstance(exc, TimeoutError):
                raise PodConnectionError(
                    self.endpoint.label,
                    f"Connection timed out after {self.connect_timeout}s",
                ) from exc
            if isinstance(exc, (OSError, WebSocketException)):
                raise PodConnectionError(self.endpoint.label, f"Network error: {exc}") from exc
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
        async with self._lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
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

    # ── Reconnection ──────────────────────────────────────────────────────────

    async def _ensure_connected_locked(self) -> None:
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
        self._log.warning("Reconnecting (attempt %d/%d)…", attempt, MAX_RECONNECT_ATTEMPTS)

        if self._reconnect_count > 0:
            await asyncio.sleep(RECONNECT_BACKOFF_BASE**self._reconnect_count)

        # Increment *after* a failed attempt so the count reflects actual
        # network calls made, not calls attempted (fixes off-by-one, issue 2.5).
        try:
            await self._connect_locked()
        except Exception:
            self._reconnect_count += 1
            raise

    # ── Command execution ─────────────────────────────────────────────────────

    async def run(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        check: bool = False,
    ) -> CommandResult:
        async with self._lock:
            await self._ensure_connected_locked()
            pod_label = self.config.label if self.config else self.endpoint.label
            return await self._run_locked(
                command, timeout=timeout, check=check, pod_label=pod_label
            )

    async def _run_locked(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        check: bool = False,
        pod_label: str,
    ) -> CommandResult:
        if not command.strip():
            self._log.warning("Empty command — returning empty result")
            return CommandResult(
                command=command,
                output="",
                exit_code=0,
                pod_label=pod_label,
            )

        if self._ws is None:
            raise PodNotConnectedError(self.endpoint.label)

        out_sentinel, exit_sentinel = _make_sentinels()
        wrapped = f"{command} 2>&1\necho '{out_sentinel}'\necho $?\necho '{exit_sentinel}'\n"

        self._log.debug("run: %r", command)

        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(wrapped)  # send-side timeout covered by outer asyncio.timeout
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
        """Run *commands* sequentially, returning one ``CommandResult`` per command.

        .. note::
            **Non-atomic**: the lock is acquired per command, not for the whole
            batch.  Between commands another coroutine may acquire the lock and
            run its own command, interleaving with this sequence.  Because the
            remote shell is stateful (working directory, environment variables),
            callers must not rely on isolation between commands in a batch when
            concurrent ``run()`` calls are possible.

        Args:
            commands:      Ordered sequence of shell commands to execute.
            timeout_each:  Per-command timeout in seconds.
            check:         If ``True``, raise ``PodCommandError`` on the first
                           non-zero exit code (takes priority over
                           *stop_on_error*).
            stop_on_error: If ``True``, re-raise the first ``PodClientError``
                           and abort the batch.  If ``False`` (default), errors
                           are captured into ``CommandResult.error`` and
                           execution continues.  When *check* is also ``True``
                           a non-zero exit raises immediately regardless of this
                           flag.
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
                            "Stopping run_many at command %d/%d due to error",
                            idx,
                            total,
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

    def __repr__(self) -> str:
        ns = self._namespace or "<unresolved>"
        return (
            f"PodSession(pod={self.endpoint.identity.pod_name!r}, "
            f"provider={self.endpoint.provider.name!r}, "
            f"namespace={ns!r}, "
            f"state={self._state.value}, "
            f"auto_reconnect={self.auto_reconnect})"
        )
