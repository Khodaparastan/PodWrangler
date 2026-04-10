from __future__ import annotations

import logging
from typing import Any

from .consts import DEFAULT_CONNECT_TIMEOUT
from .exceptions import PodNotFoundError
from .models import PodEndpoint
from .providers.base import PodIdentity, ProviderSpec
from .session import PodSession

logger = logging.getLogger(__name__)


class PodRegistry:
    """Alias-based pod catalogue and session factory.

    Stores ``PodEndpoint`` objects under user-defined aliases and provides
    convenience methods for session creation and pod discovery.

    The registry is **provider-agnostic**: endpoints from any provider can
    coexist in the same registry instance.

    The registry does **not** own or track sessions — callers manage session
    lifetimes explicitly via context managers or manual ``connect``/``close``.
    """

    def __init__(self) -> None:
        self._endpoints: dict[str, PodEndpoint] = {}

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, alias: str, endpoint: PodEndpoint) -> None:
        """Register *endpoint* under *alias*.

        Overwrites any existing registration for the same alias (with a
        warning).
        """
        if not isinstance(alias, str) or not alias.strip():
            raise ValueError(f"alias must be a non-empty string, got {alias!r}")
        if alias in self._endpoints:
            logger.warning("Overwriting existing pod alias %r", alias)
        self._endpoints[alias] = endpoint
        logger.info("Registered pod %r → %s", alias, endpoint.label)

    def register_from_url(self, alias: str, url: str, provider: ProviderSpec) -> None:
        """Parse *url* with *provider* and register the resulting endpoint.

        Args:
            alias:    Human-readable name for this pod.
            url:      Provider-specific WebSocket URL.
            provider: The ``ProviderSpec`` that owns this URL schema.
        """
        self.register(alias, PodEndpoint.from_url(url, provider))

    def unregister(self, alias: str) -> None:
        """Remove the endpoint registered under *alias*.

        Raises:
            PodNotFoundError: if *alias* is not registered.
        """
        if alias not in self._endpoints:
            raise PodNotFoundError(alias, self.aliases)
        ep = self._endpoints.pop(alias)
        logger.info("Unregistered pod %r (%s)", alias, ep.label)

    # ── Lookup ────────────────────────────────────────────────────────────────

    def get_endpoint(self, alias: str) -> PodEndpoint:
        """Return the endpoint registered under *alias*.

        Raises:
            PodNotFoundError: if *alias* is not registered.
        """
        if alias not in self._endpoints:
            raise PodNotFoundError(alias, self.aliases)
        return self._endpoints[alias]

    def get_by_service(self, service: str) -> dict[str, PodEndpoint]:
        """Return all endpoints whose identity service matches *service*."""
        return {
            a: ep for a, ep in self._endpoints.items() if ep.identity.service == service
        }

    def get_by_provider(self, provider_name: str) -> dict[str, PodEndpoint]:
        """Return all endpoints belonging to the named provider."""
        return {
            a: ep
            for a, ep in self._endpoints.items()
            if ep.provider.name == provider_name
        }

    # ── Session factory ───────────────────────────────────────────────────────

    def session(
        self,
        alias: str,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        auto_reconnect: bool = False,
    ) -> PodSession:
        """Create a fresh ``PodSession`` for the endpoint registered as *alias*.

        The registry does not retain a reference to the returned session.
        """
        return PodSession(
            self.get_endpoint(alias),
            namespace=namespace,
            connect_timeout=connect_timeout,
            auto_reconnect=auto_reconnect,
        )

    # ── Pod discovery ─────────────────────────────────────────────────────────

    async def list_pods(
        self, provider: ProviderSpec, token: str, **kwargs: Any
    ) -> list[PodIdentity]:
        """Enumerate pods available via *provider* and register them.

        Calls ``provider.list_pods(token, **kwargs)`` to obtain a list of
        ``PodIdentity`` objects, then registers each one under the alias
        ``"{provider.name}/{identity.pod_name}"``.

        Returns the list of discovered ``PodIdentity`` objects.

        Raises:
            NotImplementedError: if the provider does not support discovery.
        """
        identities = await provider.list_pods(token, **kwargs)
        for identity in identities:
            alias = f"{provider.name}/{identity.pod_name}"
            endpoint = PodEndpoint(identity=identity, provider=provider, token=token)
            self.register(alias, endpoint)
        logger.info(
            "Discovered and registered %d pod(s) from provider %r",
            len(identities),
            provider.name,
        )
        return identities

    # ── Introspection ─────────────────────────────────────────────────────────

    @property
    def aliases(self) -> list[str]:
        return sorted(self._endpoints)

    @property
    def services(self) -> list[str]:
        return sorted(
            {
                ep.identity.service
                for ep in self._endpoints.values()
                if ep.identity.service
            }
        )

    @property
    def providers(self) -> list[str]:
        """Sorted list of distinct provider names present in the registry."""
        return sorted({ep.provider.name for ep in self._endpoints.values()})

    def __len__(self) -> int:
        return len(self._endpoints)

    def __contains__(self, alias: str) -> bool:
        return alias in self._endpoints

    def __repr__(self) -> str:
        return (
            f"PodRegistry(pods={len(self)}, "
            f"services={len(self.services)}, "
            f"providers={self.providers})"
        )
