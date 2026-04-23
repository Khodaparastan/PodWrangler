"""Provider-layer protocols, type aliases, and TypedDicts.

All ``Protocol`` definitions that were previously scattered across
``schema.py``, ``transport.py``, and ``discovery.py`` are centralised
here so that:

* Concrete implementations import the protocol from one place.
* External code that only needs the protocol does not pull in the
  full implementation module.
* ``mypy``/``pyright`` structural checks work from a single source.
"""

from __future__ import annotations

import ssl
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, TypedDict, runtime_checkable

from websockets import ClientConnection

from podwrangler.core.credentials import Credentials
from podwrangler.core.identity import PodIdentity
from podwrangler.wire.codec import FrameCodec

if TYPE_CHECKING:
    from podwrangler.providers.transport import DialRequest

__all__ = [
    "Authenticator",
    "Discovery",
    "NamespaceDetector",
    "ProxyOptions",
    "SchemaMapping",
    "ShellInit",
    "Transport",
    "VerifyMode",
]

# ── Type aliases ──────────────────────────────────────────────────────────────

#: TLS verification modes accepted by transports and session factories.
type VerifyMode = bool | str | ssl.SSLContext


# ── TypedDicts ────────────────────────────────────────────────────────────────


class ProxyOptions(TypedDict, total=False):
    """Keyword options accepted by :func:`proxy_provider` and vendor helpers."""

    path_template: str
    discovery_path: str
    cols: int
    banner_timeout: float
    verify: VerifyMode


# ── Protocols ─────────────────────────────────────────────────────────────────


@runtime_checkable
class SchemaMapping(Protocol):
    """Bidirectional ``PodIdentity`` ↔ WSS URL mapping.

    Implementations must be pure: no I/O, no global state.
    """

    name: ClassVar[str]

    def build(self, identity: PodIdentity, creds: Credentials) -> str: ...
    def parse(self, url: str) -> tuple[PodIdentity, Credentials]: ...
    def matches(self, url: str) -> bool: ...


@runtime_checkable
class Authenticator(Protocol):
    """Injects credentials into a :class:`DialRequest`.  Pure on its inputs."""

    def apply(self, request: DialRequest, creds: Credentials) -> None: ...


@runtime_checkable
class ShellInit(Protocol):
    """Drives the remote shell to a known-ready state after the socket opens."""

    async def init(self, ws: ClientConnection, identity: PodIdentity) -> None: ...


@runtime_checkable
class NamespaceDetector(Protocol):
    """Resolves a pod's namespace."""

    async def detect(self, ws: ClientConnection, identity: PodIdentity) -> str: ...


@runtime_checkable
class Transport(Protocol):
    """The one real seam: how bytes flow on the socket, and how to reach ready."""

    codec: FrameCodec
    subprotocols: tuple[str, ...]
    authenticator: Authenticator
    shell_init: ShellInit
    namespace_detector: NamespaceDetector

    def prepare_dial(self, url: str, creds: Credentials) -> DialRequest: ...


@runtime_checkable
class Discovery(Protocol):
    """Enumerate pods reachable through a given provider."""

    async def list_pods(
        self, creds: Credentials, **kwargs: Any
    ) -> list[PodIdentity]: ...
