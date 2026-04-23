"""Unified :class:`Provider` — composition of a schema, a transport, and discovery.

There are no ``PlainTTYProvider`` / ``RunflareProvider`` / ``KubernetesProvider``
subclasses.  A provider is **data**: a :class:`SchemaMapping` + a
:class:`Transport` (+ optionally a :class:`Discovery` deviation).  Adding a
new reverse-proxy vendor is a one-liner.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Unpack

from podwrangler.core.constants import (
    BANNER_IDLE_TIMEOUT,
    DEFAULT_TERMINAL_COLS,
    DEFAULT_TERMINAL_ROWS,
)

from .discovery import K8sApiDiscovery, NullDiscovery, RestDiscovery
from .schema import K8sExecSchema, TemplatedWssSchema
from .transport import (
    BaseTransport,
    build_k8s_transport,
    build_raw_pty_transport,
)
from .types import Discovery, ProxyOptions, SchemaMapping, VerifyMode

logger = logging.getLogger(__name__)

__all__ = [
    "Provider",
    "kubeconfig_provider",
    "plaintty",
    "proxy_provider",
    "runflare",
]


@dataclass(frozen=True, slots=True)
class Provider:
    """A named composition of the two orthogonal seams.

    Attributes:
        name:      Stable short identifier for labels / logs / registry keys.
        schema:    URL ↔ PodIdentity mapping.
        transport: Framing + auth + shell-init.
        discovery: Pod enumeration strategy.  Defaults to :class:`NullDiscovery`;
                   set to :class:`K8sApiDiscovery` / :class:`RestDiscovery`
                   (or a custom implementation) when the provider supports it.
    """

    name: str
    schema: SchemaMapping
    transport: BaseTransport
    discovery: Discovery = field(default_factory=NullDiscovery)

    def __post_init__(self) -> None:
        schema_host = getattr(self.schema, "host", "") or ""
        discovery_host = getattr(self.discovery, "host", "") or ""
        if schema_host and discovery_host and schema_host != discovery_host:
            logger.warning(
                "Provider %r schema.host=%r ≠ discovery.host=%r — pods "
                "discovered here may not be dialable through this provider.",
                self.name,
                schema_host,
                discovery_host,
            )


# ── Factory helpers for the three canonical shapes ──────────────────────────


def kubeconfig_provider(
    host: str,
    *,
    use_tls: bool = True,
    tty: bool = True,
    cols: int = DEFAULT_TERMINAL_COLS,
    rows: int = DEFAULT_TERMINAL_ROWS,
    verify: VerifyMode = True,
    shell_cmd: tuple[str, ...] = ("/bin/sh",),
) -> Provider:
    """Native-K8s provider: direct API-server exec + pods-list discovery."""
    return Provider(
        name="k8s",
        schema=K8sExecSchema(host=host, use_tls=use_tls, tty=tty, shell_cmd=shell_cmd),
        transport=build_k8s_transport(tty=tty, cols=cols, rows=rows, verify=verify),
        discovery=K8sApiDiscovery(host=host, use_tls=use_tls),
    )


def proxy_provider(
    name: str,
    host: str,
    *,
    path_template: str = "/exec/{service_id}/",
    discovery_path: str = "/api/pods",
    cols: int = DEFAULT_TERMINAL_COLS,
    banner_timeout: float = BANNER_IDLE_TIMEOUT,
    verify: VerifyMode = True,
) -> Provider:
    """Reverse-proxy / raw-PTY provider (PlainTTY, Runflare, etc.).

    The only distinction between vendors is ``host`` + ``path_template`` +
    ``discovery_path``.  No subclass is needed — a different call = a
    different provider instance.
    """
    return Provider(
        name=name,
        schema=TemplatedWssSchema(host=host, path_template=path_template, cols=cols),
        transport=build_raw_pty_transport(
            cols=cols, banner_timeout=banner_timeout, verify=verify
        ),
        discovery=RestDiscovery(host=host, path=discovery_path),
    )


# ── Module-level vendor convenience wrappers ────────────────────────────────


def plaintty(host: str, **kwargs: Unpack[ProxyOptions]) -> Provider:
    """PlainTTY vendor: ``wss://{host}/exec/{service_id}/``."""
    return proxy_provider(name="plaintty", host=host, **kwargs)


def runflare(**kwargs: Unpack[ProxyOptions]) -> Provider:
    """Runflare vendor: pinned to ``stream.runflare.com``."""
    return proxy_provider(name="runflare", host="stream.runflare.com", **kwargs)
