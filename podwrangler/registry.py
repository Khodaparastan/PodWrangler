from __future__ import annotations

import logging

from .consts import DEFAULT_CONNECT_TIMEOUT
from .exceptions import PodNotFoundError
from .models import PodEndpoint
from .session import PodSession
from .utils import _validate_non_empty_string

logger = logging.getLogger(__name__)


class PodRegistry:
    def __init__(self) -> None:
        self._endpoints: dict[str, PodEndpoint] = {}

    def register(self, alias: str, endpoint: PodEndpoint) -> None:
        _validate_non_empty_string(alias, "alias")
        if alias in self._endpoints:
            logger.warning("Overwriting existing pod alias %r", alias)
        self._endpoints[alias] = endpoint
        logger.info("Registered pod %r → %s", alias, endpoint.label)

    def register_from_url(self, alias: str, wss_url: str) -> None:
        self.register(alias, PodEndpoint.from_url(wss_url))

    def unregister(self, alias: str) -> None:
        if alias not in self._endpoints:
            raise PodNotFoundError(alias, self.aliases)
        ep = self._endpoints.pop(alias)
        logger.info("Unregistered pod %r (%s)", alias, ep.label)

    def get_endpoint(self, alias: str) -> PodEndpoint:
        if alias not in self._endpoints:
            raise PodNotFoundError(alias, self.aliases)
        return self._endpoints[alias]

    def get_by_service(self, service: str) -> dict[str, PodEndpoint]:
        return {a: ep for a, ep in self._endpoints.items() if ep.service == service}

    def session(
        self,
        alias: str,
        *,
        namespace: str | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        auto_reconnect: bool = False,
    ) -> PodSession:
        return PodSession(
            self.get_endpoint(alias),
            namespace=namespace,
            connect_timeout=connect_timeout,
            auto_reconnect=auto_reconnect,
        )

    @property
    def aliases(self) -> list[str]:
        return sorted(self._endpoints)

    @property
    def services(self) -> list[str]:
        return sorted({ep.service for ep in self._endpoints.values()})

    def __len__(self) -> int:
        return len(self._endpoints)

    def __contains__(self, alias: str) -> bool:
        return alias in self._endpoints

    def __repr__(self) -> str:
        return f"PodRegistry(pods={len(self)}, services={len(self.services)})"
