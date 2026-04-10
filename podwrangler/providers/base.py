from __future__ import annotations

import re
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_serializer
from websockets import ClientConnection


# ── Canonical pod identity (K8s-standard) ────────────────────────────────────


class PodIdentity(BaseModel):
    """Provider-agnostic, K8s-convention pod descriptor.

    This is the canonical representation of a pod across all providers.
    Each provider maps its own URL/API schema to and from this structure.
    """

    model_config = ConfigDict(frozen=True)

    pod_name: str
    namespace: str | None = None
    service: str | None = None  # logical service / deployment name
    deployment: str | None = None  # ReplicaSet / StatefulSet hash segment
    container: str | None = None  # target container (multi-container pods)
    cluster: str | None = None  # cluster identifier / API server host
    cols: int | None = None  # terminal width hint (provider-specific, e.g. RunFlare)

    @property
    def label(self) -> str:
        ns = self.namespace or "<unknown>"
        svc = (self.service or self.pod_name).split("-")[0]
        dep = self.deployment or "<unknown>"
        pod_short = self.pod_name.rsplit("-", 1)[-1]
        return f"{ns}/{svc}/{dep}/{pod_short}"


# ── Provider WebSocket connection schema ─────────────────────────────────────


class WssSchema(BaseModel):
    """Fully-resolved WebSocket connection specification for a single pod.

    Produced by ``ProviderSpec.build_wss_schema`` and consumed by
    ``PodSession`` to open the WebSocket and drive the shell protocol.

    Attributes:
        url:              Fully-qualified ``wss://`` URL ready to connect.
        is_binary_framed: ``True`` when the provider uses binary channel
                          framing (e.g. Kubernetes ``v4.channel.k8s.io``);
                          ``False`` for plain-text PTY streams (e.g. RunFlare).
        subprotocols:     WebSocket sub-protocol negotiation list.  Empty for
                          plain-text providers.
        extra:            Provider-specific connection metadata (e.g.
                          ``{"service_id": 42, "cols": 220}`` for RunFlare).
                          Consumers should treat this as opaque unless they
                          know the concrete provider type.
    """

    model_config = ConfigDict(frozen=True)

    _TOKEN_RE: re.Pattern[str] = re.compile(r"(?<=[?&])token=[^&]*")

    url: str
    is_binary_framed: bool = False
    subprotocols: tuple[str, ...] = Field(default_factory=tuple)
    extra: dict[str, Any] = Field(default_factory=dict)

    def _safe_url(self) -> str:
        """Return the URL with ``token=<value>`` query parameter redacted."""
        return self._TOKEN_RE.sub("token=***", self.url)

    @model_serializer
    def _redact_serializer(self) -> dict[str, Any]:
        """Redact ``bearer_token`` and URL token from serialised output.

        Prevents credential leakage when ``WssSchema`` is serialised for
        logging, caching, or audit trails.
        """
        safe_extra = {
            k: ("***" if k == "bearer_token" else v) for k, v in self.extra.items()
        }
        return {
            "url": self._safe_url(),
            "is_binary_framed": self.is_binary_framed,
            "subprotocols": self.subprotocols,
            "extra": safe_extra,
        }

    def __repr__(self) -> str:
        # Redact ?token=... from URL and bearer_token from extra.
        safe_extra = {
            k: ("***" if k == "bearer_token" else v) for k, v in self.extra.items()
        }
        return (
            f"WssSchema(url={self._safe_url()!r}, "
            f"is_binary_framed={self.is_binary_framed!r}, "
            f"subprotocols={self.subprotocols!r}, "
            f"extra={safe_extra!r})"
        )


# ── Provider protocol ─────────────────────────────────────────────────────────


@runtime_checkable
class ProviderSpec(Protocol):
    """Structural protocol that every provider must satisfy.

    A *provider* encapsulates all knowledge about a specific Kubernetes
    access layer:

    * How to build and parse WebSocket URLs for that layer.
    * What WebSocket framing / sub-protocol the layer uses.
    * How to initialise the remote shell after the socket opens.
    * How to detect the pod's namespace from inside the shell.
    * Optionally, how to enumerate available pods via the provider's API.

    Implement this protocol (no inheritance required) to add a new provider.

    .. note::
        ``isinstance(x, ProviderSpec)`` only verifies that *x* has the
        required attribute names — it does **not** check signatures or return
        types.  This is a known limitation of ``@runtime_checkable`` protocols
        in Python.
    """

    #: Short, stable identifier used in labels and logs (e.g. ``"runflare"``).
    name: str

    # ── URL / schema ─────────────────────────────────────────────────────────

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema:
        """Build the fully-resolved ``WssSchema`` for *identity* + *token*.

        All provider-specific URL construction logic (path, query params,
        cols, sub-protocols, framing flag) lives here.
        """
        ...

    def parse_url(self, url: str) -> tuple[PodIdentity, str]:
        """Parse a provider-specific WSS URL into ``(PodIdentity, token)``.

        Raises:
            PodURLParseError: if the URL does not match this provider's schema.
        """
        ...

    # ── Shell lifecycle ───────────────────────────────────────────────────────

    async def init_shell(self, ws: ClientConnection, schema: WssSchema) -> None:
        """Initialise the remote shell after the WebSocket opens.

        For plain-text PTY providers this typically suppresses the prompt,
        disables echo, and sets the terminal width.  For binary-framed
        providers this may be a no-op or involve channel negotiation.
        """
        ...

    async def detect_namespace(
        self, ws: ClientConnection, identity: PodIdentity, schema: WssSchema
    ) -> str:
        """Detect and return the pod's Kubernetes namespace.

        May read the K8s downward-API file, query the provider's REST API,
        or return ``identity.namespace`` directly if already known.

        Raises:
            NamespaceDetectionError: if the namespace cannot be determined.
        """
        ...

    # ── Pod discovery (optional) ──────────────────────────────────────────────

    async def list_pods(self, token: str, **kwargs: Any) -> list[PodIdentity]:
        """Enumerate pods accessible via this provider.

        Providers that do not support discovery should raise
        ``NotImplementedError``.
        """
        ...
