"""Interactive streaming session — bidirectional WebSocket proxy over a PodSession.

:class:`StreamSession` wraps a live :class:`PodSession` and provides a
fully-managed bidirectional pipe between an external consumer (a browser
terminal, a CLI, a REST WebSocket endpoint) and the remote pod shell.

Architecture
────────────
                    ┌─────────────────────────────────┐
  client WS  ──────►│  StreamSession                  │
  (browser / CLI)   │                                 │
                    │  _pump_pod_to_client  (task)    │──► pod frames → client
                    │  _pump_client_to_pod  (task)    │◄── client input → pod
                    │  _heartbeat           (task)    │    keep-alive pings
                    │                                 │
                    │  AuditLog             (inline)  │──► structured log
                    └─────────────────────────────────┘

Backpressure
────────────
An :class:`asyncio.Queue` sits between the pod reader and the client writer.
The pod reader is paused (queue.put with a bounded queue) when the client
is slow, preventing unbounded memory growth.

Concurrency
────────────
Three tasks run concurrently inside :meth:`StreamSession.run`:
  1. ``_pump_pod_to_client``  — reads pod frames, enqueues them.
  2. ``_pump_client_to_pod``  — reads client input, writes to pod stdin.
  3. ``_heartbeat``           — sends periodic pings to keep the pod WS alive.

Any task failure cancels the other two and tears down cleanly.

Audit log
─────────
Every frame (direction, channel, size, timestamp) is written to an
:class:`AuditLog`.  The default implementation writes structured JSON
lines to a :class:`logging.Logger`.  Replace it with a database writer,
a Kafka producer, or a no-op for tests.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import weakref
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from podwrangler.core.exceptions import PodConnectionError, PodNotConnectedError
from podwrangler.providers import Channel
from podwrangler.session.constants import (
    DEFAULT_CLIENT_RECV_TIMEOUT,
    DEFAULT_HEARTBEAT_INTERVAL,
    DEFAULT_MAX_FRAME_BYTES,
    DEFAULT_QUEUE_MAXSIZE,
    STREAM_LOCK_TIMEOUT,
)
from podwrangler.session.session import PodSession
from podwrangler.session.types import (
    AuditEvent,
    AuditLog,
    Direction,
    StreamClient,
)

logger = logging.getLogger(__name__)



# Per-session exclusivity: WeakValueDictionary keyed by PodSession id so
# the lock is automatically released when the PodSession is GC'd.
_SESSION_STREAM_LOCKS: weakref.WeakValueDictionary[int, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _get_stream_lock(pod_session: PodSession) -> asyncio.Lock:
    key = id(pod_session)
    lock = _SESSION_STREAM_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_STREAM_LOCKS[key] = lock
    return lock


# ── Audit sinks ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NullAuditLog:
    """No-op audit log for tests and development."""

    def write(self, event: AuditEvent) -> None:  # noqa: ARG002
        pass

    async def flush(self) -> None:
        pass


@dataclass(slots=True)
class JsonLineAuditLog:
    """Writes one JSON line per event to a :class:`logging.Logger`."""

    logger_name: str = "podwrangler.audit"
    level: int = logging.INFO
    _log: logging.Logger = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._log = logging.getLogger(self.logger_name)

    def write(self, event: AuditEvent) -> None:
        self._log.log(
            self.level,
            json.dumps({
                "session_id": event.session_id,
                "pod_label": event.pod_label,
                "direction": event.direction,
                "channel": event.channel.name,
                "size_bytes": event.size_bytes,
                "wall_ts": event.wall_ts,
            }),
        )

    async def flush(self) -> None:
        pass


# ── Config + stats ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StreamConfig:
    """Tuning parameters for a :class:`StreamSession`."""

    queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL
    client_recv_timeout: float = DEFAULT_CLIENT_RECV_TIMEOUT
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
    resize_on_connect: tuple[int, int] | None = None
    stream_lock_timeout: float = STREAM_LOCK_TIMEOUT


@dataclass(slots=True)
class StreamStats:
    """Live counters for one :class:`StreamSession`."""

    session_id: str
    pod_label: str
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    frames_pod_to_client: int = 0
    bytes_pod_to_client: int = 0
    frames_client_to_pod: int = 0
    bytes_client_to_pod: int = 0
    frames_dropped: int = 0
    heartbeats_sent: int = 0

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
            "heartbeats_sent": self.heartbeats_sent,
        }


# ── StreamClient adapters ────────────────────────────────────────────────────


@dataclass(slots=True)
class QueueStreamClient:
    """In-process client backed by two asyncio queues."""

    inbound: asyncio.Queue[bytes | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=DEFAULT_QUEUE_MAXSIZE)
    )
    outbound: asyncio.Queue[bytes | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=DEFAULT_QUEUE_MAXSIZE)
    )
    _closed: bool = field(default=False, init=False)

    async def send(self, data: bytes) -> None:
        if not self._closed:
            await self.outbound.put(data)

    async def recv(self) -> bytes | None:
        return await asyncio.wait_for(self.inbound.get(), timeout=1.0)

    async def close(self) -> None:
        self._closed = True
        with suppress(asyncio.QueueFull):
            self.outbound.put_nowait(None)

    async def write_input(self, data: bytes) -> None:
        await self.inbound.put(data)

    async def read_output(self, timeout: float = 5.0) -> bytes:
        item = await asyncio.wait_for(self.outbound.get(), timeout=timeout)
        return item or b""

    async def drain_output(self, duration: float = 2.0) -> bytes:
        chunks: list[bytes] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + duration
        while loop.time() < deadline:
            try:
                chunk = await asyncio.wait_for(
                    self.outbound.get(),
                    timeout=max(0.05, deadline - loop.time()),
                )
                if chunk is None:
                    break
                chunks.append(chunk)
            except TimeoutError:
                break
        return b"".join(chunks)


class StdioStreamClient:
    """StreamClient backed by process stdin/stdout — POSIX only.

    Raises:
        RuntimeError: if instantiated on a non-POSIX platform.
    """

    def __init__(self) -> None:
        if sys.platform == "win32":
            raise RuntimeError(
                "StdioStreamClient is POSIX-only (requires termios/tty). "
                "Use QueueStreamClient or a platform-specific adapter on Windows."
            )
        import termios  # noqa: PLC0415 — POSIX-only, deferred to runtime
        import tty  # noqa: PLC0415

        self._stdin_fd = sys.stdin.fileno()
        self._stdout = sys.stdout.buffer
        self._old_settings = termios.tcgetattr(self._stdin_fd)
        tty.setraw(self._stdin_fd)
        self._closed = False

    async def send(self, data: bytes) -> None:
        if self._closed:
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._stdout.write, data)
        await loop.run_in_executor(None, self._stdout.flush)

    async def recv(self) -> bytes | None:
        if self._closed:
            return None
        loop = asyncio.get_running_loop()
        data = await asyncio.wait_for(
            loop.run_in_executor(None, self._read_stdin),
            timeout=1.0,
        )
        return data or None

    def _read_stdin(self) -> bytes:
        return sys.stdin.buffer.read1(1024)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        import termios  # noqa: PLC0415

        with suppress(Exception):
            termios.tcsetattr(self._stdin_fd, termios.TCSADRAIN, self._old_settings)


# ── StreamSession ────────────────────────────────────────────────────────────


class StreamSession:
    """Bidirectional interactive stream between a client and a pod shell.

    Exclusivity
    -----------
    Only **one** :class:`StreamSession` may be active on a given
    :class:`PodSession` at a time.  Attempting to start a second one raises
    :exc:`RuntimeError` after :attr:`StreamConfig.stream_lock_timeout` seconds.
    """

    __slots__ = (
        "_audit",
        "_client",
        "_config",
        "_pod_session",
        "_session_id",
        "_stats",
    )

    def __init__(
        self,
        *,
        session_id: str,
        pod_session: PodSession,
        client: StreamClient,
        config: StreamConfig | None = None,
        audit_log: AuditLog | None = None,
    ) -> None:
        self._session_id = session_id
        self._pod_session = pod_session
        self._client = client
        self._config = config or StreamConfig()
        self._audit: AuditLog = audit_log or NullAuditLog()
        self._stats = StreamStats(
            session_id=session_id,
            pod_label=pod_session.label,
        )

    @property
    def stats(self) -> StreamStats:
        return self._stats

    @property
    def session_id(self) -> str:
        return self._session_id

    async def run(self) -> StreamStats:
        """Start the bidirectional stream and block until it ends."""
        if not self._pod_session.is_connected:
            raise PodNotConnectedError(self._pod_session.label)

        lock = _get_stream_lock(self._pod_session)
        try:
            await asyncio.wait_for(
                lock.acquire(), timeout=self._config.stream_lock_timeout
            )
        except TimeoutError as exc:
            raise RuntimeError(
                f"Another StreamSession is already active on pod session "
                f"{self._pod_session.label!r}. "
                "Use a separate PodSession instance for concurrent streams."
            ) from exc

        log = logging.LoggerAdapter(
            logger,
            {"session_id": self._session_id, "pod": self._pod_session.label},
        )
        try:
            return await self._run_inner(log)
        finally:
            lock.release()

    async def _run_inner(
        self, log: logging.LoggerAdapter[logging.Logger]
    ) -> StreamStats:
        cfg = self._config
        log.info("Stream started")

        if cfg.resize_on_connect is not None:
            cols, rows = cfg.resize_on_connect
            with suppress(Exception):
                await self._pod_session.resize(cols, rows)
            log.debug("Resize sent: %dx%d", cols, rows)

        queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=cfg.queue_maxsize)

        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(
                self._pump_pod_to_queue(queue, log),
                name=f"stream.{self._session_id}.pod_reader",
            ),
            asyncio.create_task(
                self._pump_queue_to_client(queue, log),
                name=f"stream.{self._session_id}.client_writer",
            ),
            asyncio.create_task(
                self._pump_client_to_pod(log),
                name=f"stream.{self._session_id}.client_reader",
            ),
        ]
        if cfg.heartbeat_interval > 0:
            tasks.append(
                asyncio.create_task(
                    self._heartbeat(log),
                    name=f"stream.{self._session_id}.heartbeat",
                )
            )

        try:
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for t in done:
                exc = t.exception() if not t.cancelled() else None
                if exc is not None:
                    log.debug("Task %r ended with: %s", t.get_name(), exc)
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
                "Stream ended — duration=%.2fs  "
                "pod→client: %d frames / %d bytes  "
                "client→pod: %d frames / %d bytes  "
                "heartbeats: %d  dropped: %d",
                self._stats.duration_s,
                self._stats.frames_pod_to_client,
                self._stats.bytes_pod_to_client,
                self._stats.frames_client_to_pod,
                self._stats.bytes_client_to_pod,
                self._stats.heartbeats_sent,
                self._stats.frames_dropped,
            )

        return self._stats

    async def __aenter__(self) -> StreamSession:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def _pump_pod_to_queue(
        self,
        queue: asyncio.Queue[bytes | None],
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        gen = self._pod_session.attach()
        try:
            async for channel, payload in gen:
                if not payload:
                    continue
                self._stats.frames_pod_to_client += 1
                self._stats.bytes_pod_to_client += len(payload)
                self._audit.write(
                    AuditEvent(
                        session_id=self._session_id,
                        pod_label=self._pod_session.label,
                        direction=Direction.POD_TO_CLIENT,
                        channel=channel,
                        size_bytes=len(payload),
                    )
                )
                await queue.put(payload)
        except (PodConnectionError, PodNotConnectedError) as exc:
            log.debug("Pod disconnected during stream: %s", exc)
        finally:
            await gen.aclose()
            with suppress(Exception):
                await queue.put(None)

    async def _pump_queue_to_client(
        self,
        queue: asyncio.Queue[bytes | None],
        log: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        while True:
            payload = await queue.get()
            if payload is None:
                return
            try:
                await self._client.send(payload)
            except Exception as exc:
                log.debug("Client send failed — closing stream: %s", exc)
                return

    async def _pump_client_to_pod(
        self, log: logging.LoggerAdapter[logging.Logger]
    ) -> None:
        cfg = self._config
        while True:
            try:
                data = await asyncio.wait_for(
                    self._client.recv(),
                    timeout=cfg.client_recv_timeout,
                )
            except TimeoutError:
                if not self._pod_session.is_connected:
                    log.debug("Pod disconnected — stopping client reader")
                    return
                continue
            except Exception as exc:
                log.debug("Client recv failed: %s", exc)
                return

            if data is None:
                log.debug("Client closed connection")
                return

            if cfg.max_frame_bytes > 0 and len(data) > cfg.max_frame_bytes:
                self._stats.frames_dropped += 1
                log.warning(
                    "Client frame %d bytes > max_frame_bytes=%d — dropped",
                    len(data),
                    cfg.max_frame_bytes,
                )
                continue

            if await self._try_handle_resize(data, log):
                continue

            self._stats.frames_client_to_pod += 1
            self._stats.bytes_client_to_pod += len(data)
            self._audit.write(
                AuditEvent(
                    session_id=self._session_id,
                    pod_label=self._pod_session.label,
                    direction=Direction.CLIENT_TO_POD,
                    channel=Channel.STDIN,
                    size_bytes=len(data),
                )
            )

            try:
                await self._pod_session.send_stdin(data)
            except (PodConnectionError, PodNotConnectedError) as exc:
                log.debug("Pod send_stdin failed: %s", exc)
                return

    async def _heartbeat(self, log: logging.LoggerAdapter[logging.Logger]) -> None:
        interval = self._config.heartbeat_interval
        while True:
            await asyncio.sleep(interval)
            if not self._pod_session.is_connected:
                return
            try:
                await self._pod_session.send_stdin(b"\n")
                self._stats.heartbeats_sent += 1
                log.debug("Heartbeat sent")
            except Exception as exc:
                log.debug("Heartbeat failed: %s", exc)
                return

    async def _try_handle_resize(
        self,
        data: bytes,
        log: logging.LoggerAdapter[logging.Logger],
    ) -> bool:
        if not data.startswith(b"{"):
            return False
        try:
            msg = json.loads(data.decode("utf-8", errors="replace"))
            if not isinstance(msg, dict) or msg.get("type") != "resize":
                return False
            cols = max(1, int(msg.get("cols", 80)))
            rows = max(1, int(msg.get("rows", 24)))
        except (json.JSONDecodeError, ValueError, TypeError):
            return False
        try:
            await self._pod_session.resize(cols, rows)
            log.debug("Resize applied: %dx%d", cols, rows)
        except Exception as exc:
            log.debug("Resize failed: %s", exc)
        return True


# ── Convenience: read-only async generator ───────────────────────────────────


async def stream_pod_output(
    pod_session: PodSession,
    *,
    channels: frozenset[Channel] = frozenset({Channel.STDOUT, Channel.STDERR}),
    lock_timeout: float = STREAM_LOCK_TIMEOUT,
) -> AsyncGenerator[bytes]:
    """Async generator yielding raw pod output bytes.

    Holds the per-session stream lock for its lifetime, preventing a
    concurrent :class:`StreamSession` from attaching to the same pod
    session simultaneously.
    """
    lock = _get_stream_lock(pod_session)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=lock_timeout)
    except TimeoutError as exc:
        raise RuntimeError(
            f"Cannot attach stream_pod_output: another stream is active on "
            f"{pod_session.label!r}"
        ) from exc

    gen = pod_session.attach()
    try:
        async for channel, payload in gen:
            if channel in channels and payload:
                yield payload
    finally:
        await gen.aclose()
        lock.release()
