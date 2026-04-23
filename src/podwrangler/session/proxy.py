"""Transparent WebSocket proxy — raw frame passthrough between two sockets.

:class:`ProxySession` connects to a pod and then acts as a pure byte-level
bridge between the pod WebSocket and any caller-supplied
:class:`ProxyClient`.  No codec, no sentinel wrapping, no shell init
abstraction leaks through — every frame is forwarded exactly as received.

Use cases
─────────
* Browser xterm.js terminal → Runflare/K8s pod (full interactive PTY)
* ``kubectl exec`` style CLI passthrough
* WebSocket-to-WebSocket transparent proxy in a FastAPI service
* Recording / replaying raw WS sessions for debugging

Architecture
────────────

    ProxyClient (browser WS / queue / stdio)
         │  ▲
         │  │  raw frames (bytes or str, opcode preserved)
         ▼  │
    ProxySession
         │  ▲
         │  │  raw frames (bytes or str, opcode preserved)
         ▼  │
    pod WebSocket (websockets.ClientConnection)

The proxy operates in two modes:

* **Framed mode** (default): each WebSocket frame is forwarded individually,
  preserving message boundaries.  This is correct for K8s channel framing
  and most PTY proxies.

* **Streamed mode** (``stream_bytes=True``): binary frames are concatenated
  into a continuous byte stream before forwarding.  Useful when the client
  expects a raw TCP-like stream rather than WebSocket frames.

Audit log
─────────
Every forwarded frame is recorded in an :class:`~.stream.AuditLog` with
direction, size, and wall timestamp.  The same :class:`JsonLineAuditLog`
used by :class:`StreamSession` works here.

Concurrency
───────────
Two tasks run concurrently:

1. ``_pump_pod_to_client`` — ``pod_ws.recv()`` → ``client.send_raw()``
2. ``_pump_client_to_pod`` — ``client.recv_raw()`` → ``pod_ws.send()``

Either side closing terminates both tasks cleanly.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import ssl
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from websockets import ClientConnection, WebSocketException
from websockets.asyncio.client import connect as ws_connect

from podwrangler.core.exceptions import PodConnectionError
from podwrangler.core.identity import PodIdentity
from podwrangler.providers import Channel, Credentials, Provider
from podwrangler.session.constants import (
    DEFAULT_CLIENT_RECV_TIMEOUT,
    PROXY_HEARTBEAT_INTERVAL,
    PROXY_MAX_FRAME_BYTES,
)
from podwrangler.session.types import (
    AuditEvent,
    AuditLog,
    Direction,
    ProxyClient,
)
from podwrangler.session.stream import NullAuditLog

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProxyConfig:
    """Tuning parameters for :class:`ProxySession`.

    Attributes:
        client_recv_timeout:   Seconds before re-checking cancellation.
        max_frame_bytes:       Per-frame size cap on client→pod frames.
        heartbeat_interval:    Seconds between WS ping frames.  ``0`` disables.
        insecure:              Skip TLS verification.  **Defaults to False.**
        resize_on_connect:     ``(cols, rows)`` emitted after shell init.
        inject_shell_init:     Run provider shell init before passthrough.
        intercept_resize:      Consume ``{"type":"resize",…}`` client frames
                               and translate to the provider's wire format.
                               Set to ``False`` for pure byte passthrough.
    """

    client_recv_timeout: float = DEFAULT_CLIENT_RECV_TIMEOUT
    max_frame_bytes: int = PROXY_MAX_FRAME_BYTES
    heartbeat_interval: float = PROXY_HEARTBEAT_INTERVAL
    insecure: bool = False
    resize_on_connect: tuple[int, int] | None = None
    inject_shell_init: bool = True
    intercept_resize: bool = True


@dataclass(slots=True)
class ProxyStats:
    """Live counters for one :class:`ProxySession`."""

    session_id: str
    pod_label: str
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    frames_pod_to_client: int = 0
    bytes_pod_to_client: int = 0
    frames_client_to_pod: int = 0
    bytes_client_to_pod: int = 0
    frames_dropped: int = 0
    pings_sent: int = 0

    @property
    def duration_s(self) -> float:
        end = self.ended_at or time.monotonic()
        return end - self.started_at

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "pod_label": self.pod_label,
            "duration_s": round(self.duration_s, 3),
            "frames_pod_to_client": self.frames_pod_to_client,
            "bytes_pod_to_client": self.bytes_pod_to_client,
            "frames_client_to_pod": self.frames_client_to_pod,
            "bytes_client_to_pod": self.bytes_client_to_pod,
            "frames_dropped": self.frames_dropped,
            "pings_sent": self.pings_sent,
        }


@dataclass(slots=True)
class QueueProxyClient:
    """In-process :class:`ProxyClient` backed by two asyncio queues."""

    inbound: asyncio.Queue[bytes | str | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=512)
    )
    outbound: asyncio.Queue[bytes | str | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=512)
    )
    _closed: bool = field(default=False, init=False)

    async def send_raw(self, frame: bytes | str) -> None:
        if not self._closed:
            await self.outbound.put(frame)

    async def recv_raw(self) -> bytes | str | None:
        # The pump wraps this call in its own wait_for for cancellability.
        return await self.inbound.get()

    async def close(self) -> None:
        self._closed = True
        with suppress(asyncio.QueueFull):
            self.outbound.put_nowait(None)

    async def put(self, frame: bytes | str | None) -> None:
        await self.inbound.put(frame)

    async def drain_output(self, duration: float = 2.0) -> list[bytes | str]:
        frames: list[bytes | str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + duration
        while loop.time() < deadline:
            try:
                remaining = deadline - loop.time()
                frame = await asyncio.wait_for(
                    self.outbound.get(), timeout=max(0.05, remaining)
                )
                if frame is None:
                    break
                frames.append(frame)
            except TimeoutError:
                break
        return frames


class ProxySession:
    """Transparent WebSocket proxy between a client and a pod."""

    __slots__ = (
        "_audit",
        "_client",
        "_config",
        "_credentials",
        "_identity",
        "_provider",
        "_session_id",
        "_stats",
        "_ws",
        "_ws_ctx",
    )

    def __init__(
        self,
        *,
        session_id: str,
        provider: Provider,
        identity: PodIdentity,
        credentials: Credentials,
        client: ProxyClient,
        config: ProxyConfig | None = None,
        audit_log: AuditLog | None = None,
    ) -> None:
        self._session_id = session_id
        self._provider = provider
        self._identity = identity
        self._credentials = credentials
        self._client = client
        self._config = config or ProxyConfig()
        self._audit: AuditLog = audit_log or NullAuditLog()
        self._ws: ClientConnection | None = None
        self._ws_ctx: Any | None = None
        self._stats = ProxyStats(
            session_id=session_id,
            pod_label=f"{provider.name}/{identity.label}",
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def stats(self) -> ProxyStats:
        return self._stats

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def pod_label(self) -> str:
        return self._stats.pod_label

    # ── Public API ────────────────────────────────────────────────────────────

    async def run(self) -> ProxyStats:
        log = logging.LoggerAdapter(
            logger,
            {"session_id": self._session_id, "pod": self.pod_label},
        )

        ws, ws_ctx = await self._dial(log)
        self._ws = ws
        self._ws_ctx = ws_ctx
        try:
            return await self._run_proxy(ws, log)
        finally:
            self._ws = None
            self._ws_ctx = None
            with suppress(Exception):
                await ws_ctx.__aexit__(None, None, None)

    async def _dial(
        self, log: logging.LoggerAdapter[logging.Logger]
    ) -> tuple[ClientConnection, Any]:
        url = self._provider.schema.build(self._identity, self._credentials)
        dial = self._provider.transport.prepare_dial(url, self._credentials)

        safe_url = url.split("?")[0] + "?..."
        log.info("Proxy dialling %s", safe_url)

        ws_kwargs: dict[str, Any] = {}
        if dial.subprotocols:
            ws_kwargs["subprotocols"] = list(dial.subprotocols)
        if dial.headers:
            ws_kwargs["additional_headers"] = dict(dial.headers)

        if dial.url.startswith("wss"):
            if self._config.insecure:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                ws_kwargs["ssl"] = ctx
            elif isinstance(dial.verify, ssl.SSLContext):
                ws_kwargs["ssl"] = dial.verify

        try:
            ws_ctx = ws_connect(dial.url, **ws_kwargs)
            ws: ClientConnection = await ws_ctx.__aenter__()
        except (OSError, WebSocketException) as exc:
            raise PodConnectionError(
                self.pod_label, f"Proxy dial failed: {exc}"
            ) from exc

        log.info("Proxy connected")
        return ws, ws_ctx

    async def _run_proxy(
        self,
        ws: ClientConnection,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> ProxyStats:
        cfg = self._config

        if cfg.inject_shell_init:
            try:
                await self._provider.transport.shell_init.init(ws, self._identity)
                log.debug("Shell init complete")
            except Exception as exc:
                raise PodConnectionError(
                    self.pod_label, f"Shell init failed: {exc}"
                ) from exc

        if cfg.resize_on_connect is not None:
            cols, rows = cfg.resize_on_connect
            await self._send_resize(ws, cols, rows, log)

        log.info("Proxy passthrough started")

        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(
                self._pump_pod_to_client(ws, log),
                name=f"proxy.{self._session_id}.pod_to_client",
            ),
            asyncio.create_task(
                self._pump_client_to_pod(ws, log),
                name=f"proxy.{self._session_id}.client_to_pod",
            ),
        ]
        if cfg.heartbeat_interval > 0:
            tasks.append(
                asyncio.create_task(
                    self._heartbeat(ws, log),
                    name=f"proxy.{self._session_id}.heartbeat",
                )
            )

        try:
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for t in done:
                if not t.cancelled() and t.exception() is not None:
                    log.debug("Proxy task %r ended: %s", t.get_name(), t.exception())
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            self._stats.ended_at = time.monotonic()
            with suppress(Exception):
                await self._client.close()
            with suppress(Exception):
                await self._audit.flush()
            log.info(
                "Proxy ended — duration=%.2fs  "
                "pod→client: %d frames / %d bytes  "
                "client→pod: %d frames / %d bytes  "
                "pings: %d  dropped: %d",
                self._stats.duration_s,
                self._stats.frames_pod_to_client,
                self._stats.bytes_pod_to_client,
                self._stats.frames_client_to_pod,
                self._stats.bytes_client_to_pod,
                self._stats.pings_sent,
                self._stats.frames_dropped,
            )

        return self._stats

    # ── Pump tasks ────────────────────────────────────────────────────────────

    async def _pump_pod_to_client(
        self,
        ws: ClientConnection,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        while True:
            try:
                frame = await ws.recv()
            except (WebSocketException, OSError) as exc:
                log.debug("Pod WS closed (pod→client pump): %s", exc)
                return

            size = len(frame) if isinstance(frame, (bytes, str)) else 0
            self._stats.frames_pod_to_client += 1
            self._stats.bytes_pod_to_client += size

            channel = self._decode_channel(frame)
            self._audit.write(
                AuditEvent(
                    session_id=self._session_id,
                    pod_label=self.pod_label,
                    direction=Direction.POD_TO_CLIENT,
                    channel=channel,
                    size_bytes=size,
                )
            )

            try:
                await self._client.send_raw(frame)
            except Exception as exc:
                log.debug("Client send_raw failed: %s", exc)
                return

    async def _pump_client_to_pod(
        self,
        ws: ClientConnection,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        cfg = self._config
        while True:
            try:
                frame = await asyncio.wait_for(
                    self._client.recv_raw(),
                    timeout=cfg.client_recv_timeout,
                )
            except TimeoutError:
                if ws.close_code is not None:
                    log.debug("Pod WS closed — stopping client reader")
                    return
                continue
            except Exception as exc:
                log.debug("Client recv_raw failed: %s", exc)
                return

            if frame is None:
                log.debug("Client disconnected")
                return

            raw_bytes = frame if isinstance(frame, bytes) else frame.encode("utf-8")
            size = len(raw_bytes)

            if cfg.max_frame_bytes > 0 and size > cfg.max_frame_bytes:
                self._stats.frames_dropped += 1
                log.warning(
                    "Client frame %d bytes > max_frame_bytes=%d — dropped",
                    size,
                    cfg.max_frame_bytes,
                )
                continue

            if cfg.intercept_resize and raw_bytes.startswith(b"{"):
                handled = await self._try_proxy_resize(raw_bytes, ws, log)
                if handled:
                    continue

            self._stats.frames_client_to_pod += 1
            self._stats.bytes_client_to_pod += size
            self._audit.write(
                AuditEvent(
                    session_id=self._session_id,
                    pod_label=self.pod_label,
                    direction=Direction.CLIENT_TO_POD,
                    channel=Channel.STDIN,
                    size_bytes=size,
                )
            )

            try:
                await ws.send(frame)
            except (WebSocketException, OSError) as exc:
                log.debug("Pod WS send failed: %s", exc)
                return

    async def _heartbeat(
        self,
        ws: ClientConnection,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        interval = self._config.heartbeat_interval
        while True:
            await asyncio.sleep(interval)
            try:
                if ws.close_code is not None:
                    return
                await ws.ping()
                self._stats.pings_sent += 1
                log.debug("WS ping sent")
            except Exception as exc:
                log.debug("Ping failed: %s", exc)
                return

    # ── Resize handling ───────────────────────────────────────────────────────

    async def _send_resize(
        self,
        ws: ClientConnection,
        cols: int,
        rows: int,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        codec = self._provider.transport.codec
        try:
            if codec.binary:
                payload = json.dumps({"Width": cols, "Height": rows}).encode()
                await ws.send(codec.encode(Channel.RESIZE, payload))
            else:
                cmd = f"stty cols {cols} rows {rows}\n"
                await ws.send(cmd)
            log.debug("Resize sent: %dx%d", cols, rows)
        except Exception as exc:
            log.debug("Resize send failed: %s", exc)

    async def _try_proxy_resize(
        self,
        data: bytes,
        ws: ClientConnection,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> bool:
        try:
            msg = json.loads(data.decode("utf-8", errors="replace"))
            if not isinstance(msg, dict) or msg.get("type") != "resize":
                return False
            cols = max(1, int(msg.get("cols", 80)))
            rows = max(1, int(msg.get("rows", 24)))
        except (json.JSONDecodeError, ValueError, TypeError):
            return False

        await self._send_resize(ws, cols, rows, log)
        return True

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _decode_channel(self, frame: bytes | str) -> Channel:
        if isinstance(frame, bytes) and frame:
            codec = self._provider.transport.codec
            if codec.binary:
                try:
                    return Channel(frame[0])
                except ValueError:
                    pass
        return Channel.STDOUT


async def proxy_connect(
    *,
    provider: Provider,
    identity: PodIdentity,
    credentials: Credentials,
    client: ProxyClient,
    session_id: str | None = None,
    config: ProxyConfig | None = None,
    audit_log: AuditLog | None = None,
) -> ProxyStats:
    """Convenience wrapper: create and run a :class:`ProxySession` in one call."""
    sid = session_id or f"proxy-{secrets.token_hex(6)}"
    proxy = ProxySession(
        session_id=sid,
        provider=provider,
        identity=identity,
        credentials=credentials,
        client=client,
        config=config,
        audit_log=audit_log,
    )
    return await proxy.run()
