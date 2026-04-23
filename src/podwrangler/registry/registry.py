"""Alias-based catalogue of ``(Provider, PodIdentity, Credentials)`` triples.

Concurrency:
    The registry is **not** thread-safe in the multi-event-loop sense.  It
    is safe for concurrent use from tasks on a single asyncio event loop
    because it performs no awaits between its read-modify-write dict
    operations.  For multi-process or multi-loop deployments, wrap access
    in your own lock.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from podwrangler.core.constants import DEFAULT_CONNECT_TIMEOUT
from podwrangler.core.exceptions import PodClientError, PodNotFoundError
from podwrangler.providers import Credentials, PodIdentity, Provider
from podwrangler.session.session import PodSession

__all__ = ["PodEntry", "PodRegistry"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PodEntry:
    """One registered pod: a provider + identity + credentials triple."""

    provider: Provider
    identity: PodIdentity
    credentials: Credentials

    @property
    def label(self) -> str:
        """``{provider}/{namespace}/{pod_name}`` label."""
        return f"{self.provider.name}/{self.identity.label}"


class PodRegistry:
    """Alias catalogue of registered pods and a :class:`PodSession` factory."""

    __slots__ = ("_entries",)

    def __init__(self) -> None:
        self._entries: dict[str, PodEntry] = {}

    # ── Registration ─────────────────────────────────────────────────────────

    def register(
        self,
        alias: str,
        provider: Provider,
        identity: PodIdentity,
        credentials: Credentials,
    ) -> None:
        """Register *(provider, identity, credentials)* under *alias*.

        Raises:
            ValueError: if *alias* is empty or whitespace-only.
        """
        if not isinstance(alias, str) or not alias.strip():
            raise ValueError(f"alias must be a non-empty string, got {alias!r}")
        if alias in self._entries:
            logger.warning("Overwriting existing pod alias %r", alias)
        entry = PodEntry(provider=provider, identity=identity, credentials=credentials)
        self._entries[alias] = entry
        logger.info("Registered pod %r → %s", alias, entry.label)

    def register_from_url(self, alias: str, url: str, provider: Provider) -> None:
        """Parse *url* via ``provider.schema`` and register the result."""
        identity, credentials = provider.schema.parse(url)
        self.register(alias, provider, identity, credentials)

    def unregister(self, alias: str) -> None:
        """Remove the entry registered under *alias*.

        Raises:
            PodNotFoundError: if *alias* is not registered.
        """
        if alias not in self._entries:
            raise PodNotFoundError(alias, self.aliases)
        entry = self._entries.pop(alias)
        logger.info("Unregistered pod %r (%s)", alias, entry.label)

    def clear(self) -> None:
        """Remove every registered entry.  Does not touch live sessions."""
        self._entries.clear()

    # ── Lookup ───────────────────────────────────────────────────────────────

    def get(self, alias: str) -> PodEntry:
        """Return the entry registered under *alias*.

        Raises:
            PodNotFoundError: if *alias* is not registered.
        """
        entry = self._entries.get(alias)
        if entry is None:
            raise PodNotFoundError(alias, self.aliases)
        return entry

    def get_by_service(self, service: str) -> dict[str, PodEntry]:
        """Return all entries whose ``identity.service`` matches *service*."""
        return {a: e for a, e in self._entries.items() if e.identity.service == service}

    def get_by_provider(self, provider_name: str) -> dict[str, PodEntry]:
        """Return all entries belonging to the named provider."""
        return {
            a: e for a, e in self._entries.items() if e.provider.name == provider_name
        }

    # ── Session factory ──────────────────────────────────────────────────────

    def session(
        self,
        alias: str,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        command_timeout: float | None = None,
        auto_reconnect: bool = False,
        insecure: bool | None = None,
    ) -> PodSession:
        """Create a fresh :class:`PodSession` for *alias*.

        ``insecure=None`` (default) defers to :class:`PodSession`'s own
        default (currently ``False``).  Pass ``True`` to skip TLS
        verification (development / reverse-proxy use only).

        Raises:
            PodNotFoundError: if *alias* is not registered.
        """
        entry = self.get(alias)
        session_kwargs: dict[str, Any] = {
            "namespace": namespace,
            "connect_timeout": connect_timeout,
            "command_timeout": command_timeout,
            "auto_reconnect": auto_reconnect,
        }
        if insecure is not None:
            session_kwargs["insecure"] = insecure
        return PodSession(
            entry.provider,
            entry.identity,
            entry.credentials,
            **session_kwargs,
        )

    # ── Discovery → registration ─────────────────────────────────────────────

    async def list_pods(
        self,
        provider: Provider,
        credentials: Credentials,
        *,
        alias_prefix: str | None = None,
        replace_prefix: bool = False,
        **kwargs: Any,
    ) -> list[PodIdentity]:
        """Enumerate pods via ``provider.discovery`` and register each.

        ``**kwargs`` are forwarded verbatim to
        :meth:`Discovery.list_pods` (e.g. ``namespace``, ``verify``,
        ``timeout``, ``page_limit``).

        Raises:
            PodClientError: if discovery fails (wraps ``NotImplementedError``
                            from :class:`NullDiscovery` into the exception
                            hierarchy).
        """
        try:
            identities = await provider.discovery.list_pods(credentials, **kwargs)
        except NotImplementedError as exc:
            raise PodClientError(
                f"Provider {provider.name!r} does not support pod discovery"
            ) from exc

        prefix = alias_prefix or provider.name

        if replace_prefix:
            stale = [a for a in self._entries if a.startswith(f"{prefix}/")]
            for a in stale:
                self._entries.pop(a, None)
            if stale:
                logger.info(
                    "Cleared %d stale alias(es) under prefix %r",
                    len(stale),
                    prefix,
                )

        for identity in identities:
            alias = f"{prefix}/{identity.pod_name}"
            self.register(alias, provider, identity, credentials)
        logger.info(
            "Discovered and registered %d pod(s) from provider %r",
            len(identities),
            provider.name,
        )
        return identities

    # ── Collection views ─────────────────────────────────────────────────────

    @property
    def aliases(self) -> list[str]:
        return sorted(self._entries)

    @property
    def services(self) -> list[str]:
        return sorted({
            e.identity.service for e in self._entries.values() if e.identity.service
        })

    @property
    def providers(self) -> list[str]:
        return sorted({e.provider.name for e in self._entries.values()})

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, alias: object) -> bool:
        return alias in self._entries

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._entries))

    def __repr__(self) -> str:
        return (
            f"PodRegistry("
            f"pods={len(self)}, "
            f"services={len(self.services)}, "
            f"providers={self.providers})"
        )
