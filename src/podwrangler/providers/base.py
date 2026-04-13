from __future__ import annotations

import re
from typing import Any, ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_serializer
from websockets import ClientConnection

# ── Canonical pod identity (K8s-standard) ────────────────────────────────────


class PodIdentity(BaseModel):
    """Provider-agnostic, K8s-convention pod descriptor.

    This is the canonical representation of a pod across all providers.
    Each provider maps its own URL / API schema to and from this structure.

    Attributes:
        pod_name:   Full Kubernetes pod name
                    (e.g. ``transport-grm-deploy-5f9db84d4-7d4qx``).
        namespace:  Kubernetes namespace, or ``None`` if not yet resolved.
        service:    Logical service / base deployment name
                    (e.g. ``transport-grm-deploy``).
        deployment: ReplicaSet hash segment
                    (e.g. ``5f9db84d4``).
        container:  Target container name for multi-container pods.
        cluster:    Cluster identifier or API-server host.  PlainTTY uses
                    this field to store ``"{host}/{service_id}"``.
        cols:       Terminal width hint passed down from the provider URL.
    """

    model_config = ConfigDict(frozen=True)

    pod_name: str
    namespace: str | None = None
    service: str | None = None
    deployment: str | None = None
    container: str | None = None
    cluster: str | None = None
    cols: int | None = None

    @property
    def label(self) -> str:
        """Human-readable ``{ns}/{service}/{deployment}/{pod_suffix}`` label."""
        ns = self.namespace or "<unknown>"
        svc = self.service or self.pod_name
        dep = self.deployment or "<unknown>"
        pod_short = self.pod_name.rsplit("-", 1)[-1]
        return f"{ns}/{svc}/{dep}/{pod_short}"


# ── Provider WebSocket connection schema ──────────────────────────────────────


class WssSchema(BaseModel):
    """Fully-resolved WebSocket connection specification for a single pod.

    Produced by :meth:`ProviderSpec.build_wss_schema` and consumed by
    :class:`~pod_client.session.PodSession` to open the WebSocket and drive
    the shell protocol.

    Attributes:
        url:              Fully-qualified ``wss://`` URL ready to connect.
        is_binary_framed: ``True`` when the provider uses binary channel
                          framing (e.g. Kubernetes ``v4.channel.k8s.io``);
                          ``False`` for plain-text PTY streams (e.g. PlainTTY).
        subprotocols:     WebSocket sub-protocol negotiation list.
        extra:            Provider-specific connection metadata.  Treat as
                          opaque unless you know the concrete provider type.
                          ``bearer_token`` is redacted in all serialised output.
    """

    model_config = ConfigDict(frozen=True)

    # ClassVar so Pydantic v2 does not treat this as a model field or
    # PrivateAttr — annotated class attributes without ClassVar inside a
    # BaseModel subclass are interpreted as model fields in Pydantic v2.
    _TOKEN_RE: ClassVar[re.Pattern[str]] = re.compile(r"(?<=[?&])token=[^&]*")

    url: str
    is_binary_framed: bool = False
    subprotocols: tuple[str, ...] = Field(default=())
    extra: dict[str, Any] = Field(default_factory=dict)

    def _safe_url(self) -> str:
        """Return the URL with the ``token`` query parameter redacted."""
        return self._TOKEN_RE.sub("token=***", self.url)

    @model_serializer
    def _redact_serializer(self) -> dict[str, Any]:
        """Redact ``bearer_token`` and URL ``token`` from serialised output.

        Prevents credential leakage when :class:`WssSchema` is serialised
        for logging, caching, or audit trails.
        """
        safe_extra = {k: ("***" if k == "bearer_token" else v) for k, v in self.extra.items()}
        return {
            "url": self._safe_url(),
            "is_binary_framed": self.is_binary_framed,
            "subprotocols": self.subprotocols,
            "extra": safe_extra,
        }

    def __repr__(self) -> str:
        safe_extra = {k: ("***" if k == "bearer_token" else v) for k, v in self.extra.items()}
        return (
            f"WssSchema(url={self._safe_url()!r}, "
            f"is_binary_framed={self.is_binary_framed!r}, "
            f"subprotocols={self.subprotocols!r}, "
            f"extra={safe_extra!r})"
        )


# ── Provider protocol ─────────────────────────────────────────────────────────


@runtime_checkable
class ProviderSpec(Protocol):
    """Structural protocol every provider must satisfy.

    A *provider* encapsulates all knowledge about a specific Kubernetes
    access layer:

    * How to build and parse WebSocket URLs for that layer.
    * What WebSocket framing / sub-protocol the layer uses.
    * How to initialise the remote shell after the socket opens.
    * How to detect the pod's namespace from inside the shell.
    * Optionally, how to enumerate available pods via the provider's API.

    Implement this protocol (no inheritance required) to add a new provider.

    .. warning::
        ``isinstance(x, ProviderSpec)`` only verifies that *x* has the
        required **attribute names** at runtime — it does **not** check
        argument types, return types, or ``async`` qualifiers.  This is a
        known limitation of :func:`typing.runtime_checkable` protocols.
    """

    #: Short, stable identifier used in labels and logs (e.g. ``"plaintty"``).
    name: str

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema:
        """Build the fully-resolved :class:`WssSchema` for *identity* + *token*.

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

    async def list_pods(self, token: str, **kwargs: Any) -> list[PodIdentity]:
        """Enumerate pods accessible via this provider.

        Providers that do not support discovery should raise
        :exc:`NotImplementedError`.
        """
        ...
