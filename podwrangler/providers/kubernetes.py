from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from websockets import ClientConnection

from ..exceptions import NamespaceDetectionError, PodURLParseError
from .base import PodIdentity, WssSchema

logger = logging.getLogger(__name__)

# Kubernetes exec WebSocket sub-protocol (RFC-compliant channel multiplexing).
K8S_EXEC_SUBPROTOCOL = "v4.channel.k8s.io"

# Channel byte prefixes used in the Kubernetes binary framing protocol.
# Each WebSocket binary frame is prefixed with a single byte identifying
# the channel: 0=stdin, 1=stdout, 2=stderr, 3=error, 4=resize.
K8S_CHANNEL_STDIN: int = 0
K8S_CHANNEL_STDOUT: int = 1
K8S_CHANNEL_STDERR: int = 2
K8S_CHANNEL_ERROR: int = 3
K8S_CHANNEL_RESIZE: int = 4


class KubernetesProvider:
    """Provider implementation for the native Kubernetes exec API.

    Connects directly to the Kubernetes API server WebSocket exec endpoint::

        wss://{host}/api/v1/namespaces/{namespace}/pods/{pod}/exec
            ?command={cmd}&stdin=true&stdout=true&stderr=true&tty=true
            [&container={container}]

    **Transport characteristics:**

    * Binary-framed — every WebSocket frame is prefixed with a single
      channel-identifier byte (see ``K8S_CHANNEL_*`` constants).
    * Sub-protocol — ``v4.channel.k8s.io`` must be negotiated during the
      WebSocket handshake.
    * Authentication — typically a Bearer token in the ``Authorization``
      header (passed via ``additional_headers`` in ``ws_connect``), or
      client-certificate TLS.

    .. note::
        ``init_shell`` and ``detect_namespace`` are **not yet implemented**.
        The binary channel framing and resize protocol differ substantially
        from the plain-text PTY approach used by RunFlare.  Contributions
        are welcome.

    Args:
        host:      API server hostname (e.g. ``"k8s.example.com:6443"``).
        use_tls:   Use ``wss://`` (True, default) or ``ws://`` (False).
        shell_cmd: Shell command to invoke via exec (default ``["/bin/sh"]``).
    """

    name: str = "kubernetes"

    def __init__(
        self,
        host: str,
        *,
        use_tls: bool = True,
        shell_cmd: list[str] | None = None,
    ) -> None:
        self.host = host
        self.use_tls = use_tls
        self.shell_cmd: list[str] = shell_cmd or ["/bin/sh"]

    # ── URL / schema ──────────────────────────────────────────────────────────

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema:
        """Build the Kubernetes exec WebSocket URL for *identity*.

        The namespace and pod name are taken from *identity*.  The *token*
        is a Bearer token; callers are responsible for passing it as an
        ``Authorization`` header when opening the WebSocket (not in the URL).

        Raises:
            ValueError: if ``identity.namespace`` or ``identity.pod_name``
                        are not set.
        """
        if not identity.namespace:
            raise ValueError(
                "KubernetesProvider requires identity.namespace to build the URL"
            )

        scheme = "wss" if self.use_tls else "ws"
        path = f"/api/v1/namespaces/{identity.namespace}/pods/{identity.pod_name}/exec"

        params: dict[str, str] = {
            "stdin": "true",
            "stdout": "true",
            "stderr": "true",
            "tty": "true",
        }
        for cmd_part in self.shell_cmd:
            params.setdefault("command", cmd_part)  # first part only via setdefault
        # Build multi-value command params properly
        cmd_pairs = [("command", part) for part in self.shell_cmd]
        other_pairs = [(k, v) for k, v in params.items() if k != "command"]
        if identity.container:
            other_pairs.append(("container", identity.container))
        query = urlencode(cmd_pairs + other_pairs)

        url = f"{scheme}://{self.host}{path}?{query}"

        return WssSchema(
            url=url,
            is_binary_framed=True,
            subprotocols=(K8S_EXEC_SUBPROTOCOL,),
            extra={
                "host": self.host,
                "namespace": identity.namespace,
                "pod": identity.pod_name,
                "container": identity.container,
                "shell_cmd": self.shell_cmd,
                # Bearer token is NOT embedded in the URL; pass via header.
                "bearer_token": token,
            },
        )

    def parse_url(self, url: str) -> tuple[PodIdentity, str]:
        """Parse a Kubernetes exec WebSocket URL into ``(PodIdentity, token)``.

        The Bearer token cannot be recovered from the URL (it is passed as a
        header), so the returned token is always an empty string.  Callers
        should supply the token separately.

        Raises:
            PodURLParseError: if the URL does not match the K8s exec path pattern.
        """
        if not isinstance(url, str) or not url.startswith(("wss://", "ws://")):
            raise PodURLParseError(str(url), "URL must start with 'wss://' or 'ws://'")

        try:
            parsed = urlparse(url)
        except ValueError as exc:
            raise PodURLParseError(url, f"Invalid URL: {exc}") from exc

        # Expected path: /api/v1/namespaces/{ns}/pods/{pod}/exec
        parts = parsed.path.strip("/").split("/")
        # parts: ["api", "v1", "namespaces", {ns}, "pods", {pod}, "exec"]
        if (
            len(parts) != 7
            or parts[:3] != ["api", "v1", "namespaces"]
            or parts[4:5] != ["pods"]
            or parts[6] != "exec"
        ):
            raise PodURLParseError(
                url,
                "Path must match /api/v1/namespaces/{namespace}/pods/{pod}/exec",
            )

        namespace = parts[3]
        pod_name = parts[5]

        qp = parse_qs(parsed.query)
        container = (qp.get("container") or [None])[0]

        identity = PodIdentity(
            pod_name=pod_name,
            namespace=namespace,
            container=container,
            cluster=parsed.netloc,  # API server host stored in cluster
        )
        # Token is not in the URL for K8s; return empty string.
        return identity, ""

    # ── Shell lifecycle ───────────────────────────────────────────────────────

    async def init_shell(self, ws: ClientConnection, schema: WssSchema) -> None:
        """Initialise the Kubernetes exec shell.

        .. note::
            Not yet implemented.  The Kubernetes binary channel framing
            (``v4.channel.k8s.io``) requires reading/writing prefixed binary
            frames and handling resize events differently from a plain PTY.
        """
        raise NotImplementedError(
            "KubernetesProvider.init_shell is not yet implemented. "
            "Binary channel framing (v4.channel.k8s.io) support is required."
        )

    async def detect_namespace(
        self, ws: ClientConnection, identity: PodIdentity, schema: WssSchema
    ) -> str:
        """Detect the pod namespace.

        For Kubernetes direct access the namespace is always known at URL
        construction time, so this simply returns ``identity.namespace``.

        Raises:
            NamespaceDetectionError: if ``identity.namespace`` is not set.
        """
        if identity.namespace:
            return identity.namespace
        raise NamespaceDetectionError(
            "KubernetesProvider requires namespace to be set in PodIdentity"
        )

    # ── Pod discovery ─────────────────────────────────────────────────────────

    async def list_pods(self, token: str, **kwargs: Any) -> list[PodIdentity]:
        """Enumerate pods via the Kubernetes API.

        .. note::
            Not yet implemented.  Implement by calling
            ``GET /api/v1/namespaces/{ns}/pods`` with a Bearer *token* and
            returning a ``PodIdentity`` per pod item.

        Keyword Args:
            namespace: Kubernetes namespace to list pods from.
                       If omitted, lists across all namespaces.
        """
        raise NotImplementedError(
            "KubernetesProvider.list_pods is not yet implemented. "
            "Implement by calling the K8s pods list API with the Bearer token."
        )

    def __repr__(self) -> str:
        scheme = "wss" if self.use_tls else "ws"
        return f"KubernetesProvider(host={self.host!r}, scheme={scheme!r})"
