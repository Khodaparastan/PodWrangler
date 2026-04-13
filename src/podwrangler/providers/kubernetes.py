from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from websockets import ClientConnection

from ..exceptions import NamespaceDetectionError, PodURLParseError
from .base import PodIdentity, WssSchema

logger = logging.getLogger(__name__)

# ── Kubernetes exec WebSocket protocol constants ───────────────────────────────

# Sub-protocol token negotiated during the WebSocket handshake.
K8S_EXEC_SUBPROTOCOL: str = "v4.channel.k8s.io"

# Channel-byte prefixes for the v4.channel.k8s.io binary framing protocol.
# Every WebSocket binary frame is prefixed with a single byte that identifies
# the logical channel:
#
#   0 (stdin)  — client → server: data to feed to the shell's stdin.
#   1 (stdout) — server → client: shell stdout output.
#   2 (stderr) — server → client: shell stderr output.
#                NOTE: when tty=True stdout and stderr are merged into channel 1.
#   3 (error)  — server → client: JSON-encoded status / termination message.
#   4 (resize) — client → server: JSON-encoded terminal resize event
#                e.g. {"Width": 220, "Height": 50}
K8S_CHANNEL_STDIN: int = 0
K8S_CHANNEL_STDOUT: int = 1
K8S_CHANNEL_STDERR: int = 2
K8S_CHANNEL_ERROR: int = 3
K8S_CHANNEL_RESIZE: int = 4


# ── Binary-frame helpers (public for external implementers) ───────────────────


def k8s_encode_frame(channel: int, data: bytes) -> bytes:
    """Encode *data* into a ``v4.channel.k8s.io`` binary frame.

    Args:
        channel: One of the ``K8S_CHANNEL_*`` constants.
        data:    Raw payload bytes (e.g. shell input, resize JSON).

    Returns:
        A ``bytes`` object whose first byte is the channel ID followed by
        the payload.

    Raises:
        ValueError: if *channel* is outside ``[0, 255]``.
    """
    if not 0 <= channel <= 255:
        raise ValueError(f"channel must be 0-255, got {channel!r}")
    return bytes([channel]) + data


def k8s_decode_frame(frame: bytes) -> tuple[int, bytes]:
    """Decode a ``v4.channel.k8s.io`` binary frame into ``(channel_id, payload)``.

    Args:
        frame: Raw bytes as received from the WebSocket.

    Returns:
        ``(channel_id, payload)`` where *channel_id* is one of the
        ``K8S_CHANNEL_*`` constants and *payload* is the stripped content.

    Raises:
        ValueError: if *frame* is empty.
    """
    if not frame:
        raise ValueError("Cannot decode an empty K8s binary frame")
    return frame[0], frame[1:]


# ── Provider ──────────────────────────────────────────────────────────────────


class KubernetesProvider:
    """Provider implementation for the native Kubernetes exec API.

    Connects directly to the Kubernetes API server WebSocket exec endpoint::

        wss://{host}/api/v1/namespaces/{namespace}/pods/{pod}/exec
            ?command={part}&...&stdin=true&stdout=true&stderr=true&tty={tty}
            [&container={container}]

    **Transport characteristics:**

    * **Binary-framed** — every WebSocket frame is prefixed with a single
      channel-identifier byte (see ``K8S_CHANNEL_*`` constants and
      :func:`k8s_encode_frame` / :func:`k8s_decode_frame`).
    * **Sub-protocol** — ``v4.channel.k8s.io`` is negotiated during the
      WebSocket handshake.
    * **Authentication** — Bearer token is passed as an ``Authorization``
      header (never embedded in the URL), or via client-certificate TLS.

    .. note::
        ``init_shell`` and ``list_pods`` are **not yet implemented**.
        Binary channel framing and resize-event handling differ substantially
        from the plain-text PTY approach used by :class:`PlainTTYProvider`.
        Use :func:`k8s_encode_frame` and :func:`k8s_decode_frame` as building
        blocks when contributing an implementation.

    .. important::
        When ``tty=True`` (default) the Kubernetes runtime **merges** stdout
        and stderr into channel ``K8S_CHANNEL_STDOUT`` (1).  Set ``tty=False``
        to receive them on separate channels — at the cost of losing PTY
        semantics (interactive programs may behave differently).

    Args:
        host:      API server host[:port] (e.g. ``"k8s.example.com:6443"``).
        use_tls:   Use ``wss://`` when ``True`` (default) or ``ws://`` when
                   ``False`` (insecure / in-cluster loopback only).
        tty:       Request a PTY on the remote shell.  When ``True`` stdout
                   and stderr are merged into channel 1.
        shell_cmd: Shell executable + arguments invoked via exec.
                   Defaults to ``["/bin/sh"]``.
    """

    __slots__ = ("host", "use_tls", "tty", "shell_cmd")

    name: str = "kubernetes"

    def __init__(
        self,
        host: str,
        *,
        use_tls: bool = True,
        tty: bool = True,
        shell_cmd: list[str] | None = None,
    ) -> None:
        self.host: str = host
        self.use_tls: bool = use_tls
        self.tty: bool = tty
        self.shell_cmd: list[str] = shell_cmd or ["/bin/sh"]

    # ── URL / schema ───────────────────────────────────────────────────────────

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema:
        """Build the Kubernetes exec WebSocket URL for *identity*.

        The namespace and pod name are read from *identity*.  The *token* is
        a Bearer token stored in ``extra["bearer_token"]``; :class:`WssSchema`
        redacts it automatically in all serialised / ``repr`` output.
        Callers are responsible for injecting it as an ``Authorization`` header
        when opening the WebSocket (see :class:`~pod_client.session.PodSession`).

        Args:
            identity: Resolved pod identity.  Must have ``namespace`` set.
            token:    Bearer token for API-server authentication.

        Returns:
            A fully-resolved :class:`WssSchema` with
            ``is_binary_framed=True`` and the ``v4.channel.k8s.io``
            sub-protocol.

        Raises:
            ValueError: if ``identity.namespace`` is not set.
        """
        if not identity.namespace:
            raise ValueError(
                "KubernetesProvider requires identity.namespace to build the URL"
            )

        scheme = "wss" if self.use_tls else "ws"
        path = (
            f"/api/v1/namespaces/{identity.namespace}"
            f"/pods/{identity.pod_name}/exec"
        )

        # K8s exec API uses repeated `command` query params — one per argument.
        # urlencode with a list of (key, value) tuples preserves duplicates.
        cmd_pairs: list[tuple[str, str]] = [
            ("command", part) for part in self.shell_cmd
        ]
        exec_params: list[tuple[str, str]] = [
            ("stdin", "true"),
            ("stdout", "true"),
            ("stderr", "true"),
            ("tty", "true" if self.tty else "false"),
        ]
        if identity.container:
            exec_params.append(("container", identity.container))

        query = urlencode(cmd_pairs + exec_params)
        url = f"{scheme}://{self.host}{path}?{query}"

        # Only include container in extra when explicitly specified to avoid
        # cluttering serialised output / logs with null values.
        extra: dict[str, Any] = {
            "host": self.host,
            "namespace": identity.namespace,
            "pod": identity.pod_name,
            "tty": self.tty,
            # bearer_token is redacted by WssSchema._redact_serializer.
            "bearer_token": token,
        }
        if identity.container:
            extra["container"] = identity.container

        return WssSchema(
            url=url,
            is_binary_framed=True,
            subprotocols=(K8S_EXEC_SUBPROTOCOL,),
            extra=extra,
        )

    def parse_url(self, url: str) -> tuple[PodIdentity, str]:
        """Parse a Kubernetes exec WebSocket URL into ``(PodIdentity, token)``.

        The Bearer token cannot be recovered from the URL (it is transmitted
        as a header), so the returned token is always an empty string.
        Callers should supply the token separately via the :class:`PodEndpoint`
        constructor or :meth:`PodRegistry.register`.

        Args:
            url: A ``wss://`` or ``ws://`` Kubernetes exec URL.

        Returns:
            ``(PodIdentity, "")`` — token is always empty for this provider.

        Raises:
            PodURLParseError: if the URL does not match the K8s exec path
                ``/api/v1/namespaces/{namespace}/pods/{pod}/exec``.
        """
        if not isinstance(url, str) or not url.startswith(("wss://", "ws://")):
            raise PodURLParseError(str(url), "URL must start with 'wss://' or 'ws://'")

        try:
            parsed = urlparse(url)
        except ValueError as exc:
            raise PodURLParseError(url, f"Invalid URL: {exc}") from exc

        # Expected path: /api/v1/namespaces/{ns}/pods/{pod}/exec
        # Normalise by stripping leading/trailing slashes before splitting.
        parts = parsed.path.strip("/").split("/")
        if (
            len(parts) != 7
            or parts[0] != "api"
            or parts[1] != "v1"
            or parts[2] != "namespaces"
            or parts[4] != "pods"
            or parts[6] != "exec"
        ):
            raise PodURLParseError(
                url,
                "Path must match /api/v1/namespaces/{namespace}/pods/{pod}/exec",
            )

        namespace = parts[3]
        pod_name = parts[5]

        if not namespace:
            raise PodURLParseError(url, "Namespace segment is empty")
        if not pod_name:
            raise PodURLParseError(url, "Pod name segment is empty")

        qp = parse_qs(parsed.query)
        container = (qp.get("container") or [None])[0]

        identity = PodIdentity(
            pod_name=pod_name,
            namespace=namespace,
            container=container or None,   # normalise empty string → None
            cluster=parsed.netloc,          # API server host stored in cluster
        )
        # Token is transmitted as a header for K8s; not recoverable from URL.
        return identity, ""

    # ── Shell lifecycle ────────────────────────────────────────────────────────

    async def init_shell(self, ws: ClientConnection, schema: WssSchema) -> None:
        """Initialise the Kubernetes exec shell.

        **Not yet implemented.**

        Implementation guide
        --------------------
        Kubernetes ``v4.channel.k8s.io`` frames require binary read/write via
        :func:`k8s_encode_frame` and :func:`k8s_decode_frame`.  A minimal
        implementation should:

        1. Optionally send a resize frame on ``K8S_CHANNEL_RESIZE``::

               import json
               resize = json.dumps({"Width": 220, "Height": 50}).encode()
               await ws.send(k8s_encode_frame(K8S_CHANNEL_RESIZE, resize))

        2. Drain any initial stdout/stderr frames (banner, prompt) until idle.

        3. Suppress the shell prompt and disable echo by sending to stdin::

               cmd = b"export PS1=''; stty -echo\\n"
               await ws.send(k8s_encode_frame(K8S_CHANNEL_STDIN, cmd))

        4. Wait for a ready sentinel on channel ``K8S_CHANNEL_STDOUT``.

        .. note::
            When ``tty=True`` (the default) stdout and stderr arrive merged
            on channel ``K8S_CHANNEL_STDOUT``.  When ``tty=False`` they are
            delivered on separate channels.

        Raises:
            NotImplementedError: always — pending implementation.
        """
        raise NotImplementedError(
            "KubernetesProvider.init_shell is not yet implemented. "
            "See the docstring for an implementation guide using "
            "k8s_encode_frame / k8s_decode_frame."
        )

    async def detect_namespace(
        self, ws: ClientConnection, identity: PodIdentity, schema: WssSchema
    ) -> str:
        """Return the pod's Kubernetes namespace.

        For the native Kubernetes provider the namespace is always embedded
        in the exec URL and therefore always present in ``identity.namespace``
        at construction time.  No round-trip to the pod is required.

        Args:
            ws:       Open WebSocket connection (unused by this provider).
            identity: Resolved pod identity carrying the namespace.
            schema:   Resolved WSS schema (unused by this provider).

        Returns:
            The namespace string from *identity*.

        Raises:
            NamespaceDetectionError: if ``identity.namespace`` is not set
                (should not occur when :meth:`build_wss_schema` was used to
                construct the session).
        """
        if identity.namespace:
            logger.debug("KubernetesProvider namespace: %r", identity.namespace)
            return identity.namespace
        raise NamespaceDetectionError(
            "KubernetesProvider requires namespace to be set in PodIdentity. "
            "Ensure PodEndpoint was constructed via build_wss_schema or "
            "parse_url with a fully-qualified exec URL."
        )

    # ── Pod discovery ──────────────────────────────────────────────────────────

    async def list_pods(
        self,
        token: str,
        *,
        namespace: str | None = None,
        **kwargs: Any,
    ) -> list[PodIdentity]:
        """Enumerate pods via the Kubernetes pods list API.

        **Not yet implemented.**

        Implementation guide
        --------------------
        Issue ``GET /api/v1/namespaces/{ns}/pods`` (or
        ``/api/v1/pods`` for cluster-wide scope) with a Bearer *token*
        and return one :class:`~pod_client.providers.base.PodIdentity`
        per pod item in ``items[]``.  Example sketch::

            async with httpx.AsyncClient() as client:
                path = (
                    f"/api/v1/namespaces/{namespace}/pods"
                    if namespace
                    else "/api/v1/pods"
                )
                resp = await client.get(
                    f"https://{self.host}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                for item in resp.json()["items"]:
                    meta = item["metadata"]
                    yield PodIdentity(
                        pod_name=meta["name"],
                        namespace=meta["namespace"],
                        cluster=self.host,
                    )

        Args:
            token:     Bearer token for API-server authentication.
            namespace: Kubernetes namespace to list pods from.
                       If ``None``, lists across all namespaces
                       (requires cluster-wide ``get pods`` permission).

        Raises:
            NotImplementedError: always — pending implementation.
        """
        raise NotImplementedError(
            "KubernetesProvider.list_pods is not yet implemented. "
            "See the docstring for an implementation guide."
        )

    # ── Dunder ─────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        scheme = "wss" if self.use_tls else "ws"
        return (
            f"KubernetesProvider("
            f"host={self.host!r}, "
            f"scheme={scheme!r}, "
            f"tty={self.tty!r}, "
            f"shell_cmd={self.shell_cmd!r})"
        )
