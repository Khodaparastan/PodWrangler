from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence
from typing import Self

from websockets import ClientConnection, WebSocketException, connect

from .consts import (
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    K8S_NAMESPACE_FILE,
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
from .utils import (
    _init_shell,
    _make_sentinels,
    _parse_command_output,
    _recv_until,
)

logger = logging.getLogger(__name__)


class PodSession:
    __slots__ = (
        "endpoint",
        "connect_timeout",
        "auto_reconnect",
        "_namespace_override",
        "_namespace",
        "_ws",
        "_ws_ctx",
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
    ) -> None:
        self.endpoint = endpoint
        self.connect_timeout = connect_timeout
        self.auto_reconnect = auto_reconnect

        self._namespace_override: str | None = namespace
        self._namespace: str | None = namespace
        self._ws: ClientConnection | None = None
        self._ws_ctx = None  # tracks the connect() async context manager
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
        wss_url: str,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        auto_reconnect: bool = False,
    ) -> Self:
        return cls(
            PodEndpoint.from_url(wss_url),
            namespace=namespace,
            connect_timeout=connect_timeout,
            auto_reconnect=auto_reconnect,
        )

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

    async def connect(self) -> None:
        async with self._lock:
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        if self._state is ConnectionState.CONNECTED:
            self._log.warning("Already connected — ignoring connect()")
            return

        self._state = ConnectionState.CONNECTING
        self._log.info("Connecting to %s", self.endpoint.wss_url)

        ws_ctx = connect(self.endpoint.wss_url)
        ws: ClientConnection | None = None

        try:
            async with asyncio.timeout(self.connect_timeout):
                ws = await ws_ctx.__aenter__()
                if ws is not None:
                    await _init_shell(ws, self.endpoint.cols)

                    if self._namespace_override is not None:
                        namespace: str = self._namespace_override
                        self._log.debug("Using supplied namespace %r", namespace)
                    else:
                        namespace = await self._detect_namespace(ws)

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
        self._namespace = namespace
        self._state = ConnectionState.CONNECTED
        self._reconnect_count = 0
        self._log.info(
            "Connected — namespace=%r pod=%s",
            self._namespace,
            self.endpoint.pod_name,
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

        self._state = ConnectionState.CLOSED
        self._log.info("Connection closed")

    async def _detect_namespace(self, ws: ClientConnection) -> str:
        out_sentinel, exit_sentinel = _make_sentinels()
        cmd = (
            f"cat {K8S_NAMESPACE_FILE} 2>&1\n"
            f"echo '{out_sentinel}'\n"
            f"echo $?\n"
            f"echo '{exit_sentinel}'\n"
        )

        self._log.debug("Detecting namespace from %s", K8S_NAMESPACE_FILE)
        await ws.send(cmd)
        raw = await _recv_until(ws, exit_sentinel)

        output, exit_code = _parse_command_output(raw, out_sentinel, exit_sentinel)

        if exit_code != 0:
            raise NamespaceDetectionError(
                f"cat returned exit code {exit_code}: {output!r}"
            )

        namespace = output.strip()
        if not namespace:
            raise NamespaceDetectionError("Namespace file was empty")

        self._log.info("Detected namespace: %r", namespace)
        return namespace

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
        self._log.warning(
            "Reconnecting (attempt %d/%d)…", attempt, MAX_RECONNECT_ATTEMPTS
        )

        if self._reconnect_count > 0:
            await asyncio.sleep(RECONNECT_BACKOFF_BASE**self._reconnect_count)

        self._reconnect_count += 1
        try:
            await self._connect_locked()
        except Exception:
            raise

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

            if not command.strip():
                self._log.warning("Empty command — returning empty result")
                return CommandResult(
                    command=command,
                    output="",
                    exit_code=0,
                    pod_label=pod_label,
                )

            if self._ws is None:
                # Should be unreachable after _ensure_connected_locked,
                # but guard explicitly rather than relying on assert.
                raise PodNotConnectedError(self.endpoint.label)

            out_sentinel, exit_sentinel = _make_sentinels()
            wrapped = (
                f"{command} 2>&1\n"
                f"echo '{out_sentinel}'\n"
                f"echo $?\n"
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
        pod_label = self.config.label if self.config else self.endpoint.label
        results: list[CommandResult] = []
        total = len(commands)

        for idx, cmd in enumerate(commands, 1):
            self._log.debug("run_many [%d/%d]: %r", idx, total, cmd)
            try:
                result = await self.run(cmd, timeout=timeout_each, check=check)
            except PodClientError as exc:
                if stop_on_error:
                    self._log.warning(
                        "Stopping run_many at command %d/%d due to error",
                        idx,
                        total,
                    )
                    raise
                self._log.error(
                    "run_many [%d/%d] failed (captured): %s", idx, total, exc
                )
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
            f"PodSession(pod={self.endpoint.pod_name!r}, "
            f"namespace={ns!r}, "
            f"state={self._state.value}, "
            f"auto_reconnect={self.auto_reconnect})"
        )
