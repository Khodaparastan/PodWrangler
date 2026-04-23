"""Keyed pool of shared :class:`PodSession` instances."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any, Self

from podwrangler.providers import Credentials, PodIdentity, Provider
from podwrangler.session.session import PodSession
from podwrangler.session.types import KeyFn, SessionFactory, SessionKey

logger = logging.getLogger(__name__)


def default_key_for(
    provider: Provider,
    identity: PodIdentity,
    credentials: Credentials,  # noqa: ARG001
) -> SessionKey:
    """Default pool key: ``{provider.name}/{identity.label}``."""
    return f"{provider.name}/{identity.label}"


def _default_session_factory(
    provider: Provider, identity: PodIdentity, credentials: Credentials
) -> PodSession:
    return PodSession(provider, identity, credentials, auto_reconnect=True)


@dataclass(slots=True)
class _Entry:
    session: PodSession
    # refcount tracks active acquires (incremented on acquire, decremented on release)
    refcount: int = 0
    created_at: float = field(default_factory=time.monotonic)
    last_acquired_at: float = field(default_factory=time.monotonic)
    last_released_at: float = field(default_factory=time.monotonic)
    # use_count tracks completed acquisitions (incremented on release when refcount→0)
    use_count: int = 0


class PodSessionManager:
    """Pool manager for shared :class:`PodSession` instances."""

    __slots__ = (
        "idle_ttl",
        "max_sessions",
        "_closed",
        "_entries",
        "_key_fn",
        "_lock",
        "_reaper_task",
        "_session_factory",
    )

    def __init__(
        self,
        *,
        idle_ttl: float = 30.0,
        max_sessions: int = 128,
        session_factory: SessionFactory | None = None,
        key_fn: KeyFn = default_key_for,
    ) -> None:
        if max_sessions <= 0:
            raise ValueError("max_sessions must be > 0")
        self.idle_ttl = idle_ttl
        self.max_sessions = max_sessions
        self._session_factory: SessionFactory = (
            session_factory or _default_session_factory
        )
        self._key_fn = key_fn
        self._entries: dict[SessionKey, _Entry] = {}
        self._lock = asyncio.Lock()
        self._reaper_task: asyncio.Task[None] | None = None
        self._closed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    @asynccontextmanager
    async def acquire(
        self,
        provider: Provider,
        identity: PodIdentity,
        credentials: Credentials,
    ) -> AsyncIterator[PodSession]:
        """Acquire a pooled :class:`PodSession` for the given triple.

        The session is reference-counted for the duration of the ``async
        with`` block.  When the refcount drops to zero the session enters
        the idle pool and is evicted after ``idle_ttl`` seconds.

        Raises:
            RuntimeError: if the manager is closed, or the pool is full
                          and no idle entry is available for eviction.
        """
        if self._closed:
            raise RuntimeError("PodSessionManager is closed")

        key = self._key_fn(provider, identity, credentials)
        entry = await self._acquire_entry(key, provider, identity, credentials)

        connect_failed = False
        try:
            if not entry.session.is_connected:
                await entry.session.connect()
        except BaseException:
            connect_failed = True
            async with self._lock:
                entry.refcount -= 1
                entry.last_released_at = time.monotonic()
                if entry.refcount == 0:
                    self._entries.pop(key, None)
            raise

        try:
            yield entry.session
        finally:
            if not connect_failed:
                async with self._lock:
                    entry.refcount -= 1
                    entry.last_released_at = time.monotonic()
                    evict_now = entry.refcount == 0 and self.idle_ttl <= 0
                    if entry.refcount == 0:
                        # Increment use_count on completed acquisition cycle.
                        entry.use_count += 1
                if evict_now:
                    await self._evict(key)

    async def close(self) -> None:
        """Close every pooled session and stop the reaper.  Idempotent."""
        if self._closed:
            return
        self._closed = True

        if self._reaper_task is not None:
            self._reaper_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._reaper_task
            self._reaper_task = None

        async with self._lock:
            sessions = [e.session for e in self._entries.values()]
            self._entries.clear()

        for session in sessions:
            with suppress(Exception):
                await session.close()

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        return key in self._entries

    @property
    def keys(self) -> list[SessionKey]:
        """Sorted list of pool keys currently held."""
        return sorted(self._entries)

    async def stats(self) -> dict[SessionKey, dict[str, Any]]:
        """Snapshot of the pool keyed by pool key."""
        now = time.monotonic()
        async with self._lock:
            return {
                key: {
                    "refcount": e.refcount,
                    "connected": e.session.is_connected,
                    "use_count": e.use_count,
                    "created_at": e.created_at,
                    "last_acquired_at": e.last_acquired_at,
                    "last_released_at": e.last_released_at,
                    "idle_seconds": (
                        (now - e.last_released_at) if e.refcount == 0 else 0.0
                    ),
                }
                for key, e in self._entries.items()
            }

    async def _acquire_entry(
        self,
        key: SessionKey,
        provider: Provider,
        identity: PodIdentity,
        credentials: Credentials,
    ) -> _Entry:
        """Return (or create) an entry and atomically bump its refcount."""
        victim_session: PodSession | None = None
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= self.max_sessions:
                    victim_key, victim = self._pick_victim_locked()
                    logger.info("Evicting idle session %r (pool full)", victim_key)
                    del self._entries[victim_key]
                    victim_session = victim.session

                session = self._session_factory(provider, identity, credentials)
                entry = _Entry(session=session)
                self._entries[key] = entry
                self._ensure_reaper()

            entry.refcount += 1
            entry.last_acquired_at = time.monotonic()

        if victim_session is not None:
            with suppress(Exception):
                await victim_session.close()

        return entry

    def _pick_victim_locked(self) -> tuple[SessionKey, _Entry]:
        """Select the least-recently-released idle entry.  Lock must be held.

        Raises:
            RuntimeError: if every entry is currently in use.
        """
        idle = [(k, e) for k, e in self._entries.items() if e.refcount == 0]
        if not idle:
            raise RuntimeError(
                f"PodSessionManager full ({self.max_sessions}); "
                "no idle entries to evict"
            )
        idle.sort(key=lambda kv: kv[1].last_released_at)
        return idle[0]

    async def _evict(self, key: SessionKey) -> None:
        async with self._lock:
            entry = self._entries.pop(key, None)
        if entry is not None:
            with suppress(Exception):
                await entry.session.close()

    def _ensure_reaper(self) -> None:
        if self.idle_ttl <= 0 or self._reaper_task is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reaper_task = loop.create_task(
            self._reaper_loop(), name="podwrangler.pool.reaper"
        )

    async def _reaper_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(max(self.idle_ttl / 2, 0.5))
                now = time.monotonic()
                victims: list[tuple[SessionKey, PodSession]] = []
                async with self._lock:
                    for k in list(self._entries):
                        e = self._entries[k]
                        if (
                            e.refcount == 0
                            and (now - e.last_released_at) >= self.idle_ttl
                        ):
                            victims.append((k, e.session))
                            del self._entries[k]
                for k, sess in victims:
                    logger.debug("Reaping idle session %r", k)
                    with suppress(Exception):
                        await sess.close()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("PodSessionManager reaper crashed")
