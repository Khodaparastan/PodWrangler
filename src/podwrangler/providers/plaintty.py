from __future__ import annotations

import logging
import secrets
from typing import Any
from urllib.parse import parse_qs, urlparse

from websockets import ClientConnection

from ..consts import (
    _BANNER_IDLE_TIMEOUT,
    DEFAULT_TERMINAL_COLS,
    K8S_NAMESPACE_FILE,
    PLAINTTY_WSS_RE,
)
from ..exceptions import NamespaceDetectionError, PodURLParseError
from ..utils import (
    _drain_idle,
    _make_sentinels,
    _parse_command_output,
    _recv_until,
)
from .base import PodIdentity, WssSchema

logger = logging.getLogger(__name__)


def _derive_service(pod_name: str) -> tuple[str, str | None]:
    """Strip the two trailing Kubernetes random suffixes from a pod name.

    Standard K8s pod names follow the pattern::

        {deployment}-{replicaset_hash}-{pod_hash}

    Example:
        ``transport-grm-deploy-5f9db84d4-7d4qx``
        → service ``"transport-grm-deploy"``, deployment ``"5f9db84d4"``

    Falls back to the full pod name when there are fewer than 3 dash-separated
    parts (i.e. the name does not follow the standard naming convention).

    Returns:
        ``(service, deployment_hash)`` — *deployment_hash* is ``None`` for
        non-standard names.
    """
    parts = pod_name.rsplit("-", 2)
    if len(parts) == 3:
        service, deployment_hash = parts[0], parts[1]
    else:
        service, deployment_hash = pod_name, None
    logger.debug(
        "Derived service %r, deployment %r from pod name %r",
        service,
        deployment_hash,
        pod_name,
    )
    return service, deployment_hash


class PlainTTYProvider:
    """Provider implementation for the PlainTTY WebSocket streaming service.

    PlainTTY exposes Kubernetes pod shells as plain-text PTY streams over
    WebSocket at ``wss://k8s.provider.com/exec/{service_id}/``.

    The terminal width (``cols``) is part of PlainTTY's WSS URL schema and
    is therefore owned by this provider, not by the generic
    :class:`~pod_client.models.PodEndpoint`.

    Args:
        cols:           Terminal width sent in the WSS URL and via ``stty``.
                        Defaults to :data:`~pod_client.consts.DEFAULT_TERMINAL_COLS`.
        banner_timeout: Seconds to wait for the login banner to stop streaming
                        before proceeding with shell initialisation.  Increase
                        for slow clusters or high-latency links.
    """

    name: str = "plaintty"

    def __init__(
        self,
        cols: int = DEFAULT_TERMINAL_COLS,
        banner_timeout: float = _BANNER_IDLE_TIMEOUT,
    ) -> None:
        self.cols = cols
        self.banner_timeout = banner_timeout

    # ── URL / schema ───────────────────────────────────────────────────────────

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema:
        """Build the PlainTTY WSS URL and schema for *identity* + *token*.

        The ``service_id`` is read from ``identity.cluster`` which stores
        ``"{host}/{service_id}"`` as populated by :meth:`parse_url`.  When
        *cluster* contains only a bare service ID (legacy format) the default
        host ``k8s.provider.com`` is used.

        The terminal width is taken from ``identity.cols`` when set (populated
        by :meth:`parse_url` from the original URL), falling back to
        ``self.cols``.

        Raises:
            ValueError: if ``identity.cluster`` is ``None``.
        """
        cluster = identity.cluster
        if cluster is None:
            raise ValueError("PlainTTYProvider requires identity.cluster to hold the service_id")
        if "/" in cluster:
            host, service_id = cluster.split("/", 1)
        else:
            host = "k8s.provider.com"
            service_id = cluster
        cols = identity.cols if identity.cols is not None else self.cols
        url = (
            f"wss://{host}/exec/{service_id}/"
            f"?token={token}&cols={cols}&pod={identity.pod_name}"
        )
        return WssSchema(
            url=url,
            is_binary_framed=False,
            subprotocols=(),
            extra={"service_id": service_id, "cols": cols},
        )

    def parse_url(self, url: str) -> tuple[PodIdentity, str]:
        """Parse a PlainTTY WSS URL into ``(PodIdentity, token)``.

        Raises:
            PodURLParseError: if the URL does not match the PlainTTY schema.
        """
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise PodURLParseError(str(url), "URL must be a str starting with 'wss://'")

        try:
            parsed = urlparse(url)
        except ValueError as exc:
            raise PodURLParseError(url, f"Invalid URL: {exc}") from exc

        path_match = PLAINTTY_WSS_RE.match(f"{parsed.scheme}://{parsed.netloc}{parsed.path}")
        if not path_match:
            raise PodURLParseError(url, "Path must match wss://{host}/exec/{service_id}/")

        service_id = path_match.group(1)
        host = parsed.netloc

        qp = parse_qs(parsed.query)

        def _require(key: str) -> str:
            if not (values := qp.get(key)):
                raise PodURLParseError(url, f"Missing required query parameter: {key!r}")
            return values[0]

        token = _require("token")
        pod_name = _require("pod")

        cols_raw = qp.get("cols", [None])[0]
        cols = self.cols
        if cols_raw is not None:
            try:
                cols = int(cols_raw)
            except ValueError:
                logger.warning(
                    "Invalid cols=%r in URL, using default %d", cols_raw, self.cols
                )

        svc, dep = _derive_service(pod_name)
        identity = PodIdentity(
            pod_name=pod_name,
            service=svc,
            deployment=dep,
            cluster=f"{host}/{service_id}",
            cols=cols,
        )
        return identity, token

    # ── Shell lifecycle ────────────────────────────────────────────────────────

    async def init_shell(self, ws: ClientConnection, schema: WssSchema) -> None:
        """Initialise the PlainTTY PTY shell.

        **Phase 1** — drain the login banner (idle timeout).

        **Phase 2** — suppress and export PS1, disable echo, set terminal
        width, then probe for the ready sentinel.

        Args:
            ws:     Open WebSocket connection.
            schema: Resolved :class:`WssSchema` for this endpoint.
        """
        cols = schema.extra.get("cols", self.cols)

        # Phase 1: absorb banner / initial prompt output.
        banner = await _drain_idle(ws, self.banner_timeout)
        logger.debug("PlainTTY Phase 1 — banner drained (%d chars)", len(banner))

        # Phase 2: atomic init payload + ready probe.
        # Use `export PS1=''` so subshells also inherit the suppressed prompt.
        ready_sentinel = f"__READY_{secrets.token_urlsafe(16)}__"
        init_payload = (
            f"export PS1=''; "
            f"stty -echo cols {cols}; "
            f"echo '{ready_sentinel}'\n"
        )
        await ws.send(init_payload)
        await _recv_until(ws, ready_sentinel)
        logger.debug(
            "PlainTTY Phase 2 — shell initialised (PS1 suppressed, echo off, cols=%d)", cols
        )

    async def detect_namespace(
        self, ws: ClientConnection, identity: PodIdentity, schema: WssSchema
    ) -> str:
        """Detect namespace by reading the K8s downward-API file inside the pod.

        Returns ``identity.namespace`` directly if already known, avoiding an
        unnecessary round-trip.

        Raises:
            NamespaceDetectionError: if the file cannot be read or is empty.
        """
        if identity.namespace is not None:
            logger.debug("Namespace already known: %r", identity.namespace)
            return identity.namespace

        out_sentinel, exit_sentinel = _make_sentinels()
        cmd = (
            f"cat {K8S_NAMESPACE_FILE} 2>&1; "
            f"echo '{out_sentinel}'; "
            f"echo $?; "
            f"echo '{exit_sentinel}'\n"
        )

        logger.debug("Detecting namespace from %s", K8S_NAMESPACE_FILE)
        await ws.send(cmd)
        raw = await _recv_until(ws, exit_sentinel)

        output, exit_code = _parse_command_output(raw, out_sentinel, exit_sentinel)

        if exit_code != 0:
            raise NamespaceDetectionError(f"cat returned exit code {exit_code}: {output!r}")

        namespace = output.strip()
        if not namespace:
            raise NamespaceDetectionError("Namespace file was empty")

        logger.info("Detected namespace: %r", namespace)
        return namespace

    # ── Pod discovery ──────────────────────────────────────────────────────────

    async def list_pods(self, token: str, **kwargs: Any) -> list[PodIdentity]:
        """Enumerate pods via the PlainTTY REST API.

        Not yet implemented — raises :exc:`NotImplementedError`.
        Contribute an implementation that calls the PlainTTY management API
        with *token* and returns one :class:`PodIdentity` per pod.
        """
        raise NotImplementedError(
            "PlainTTYProvider.list_pods is not yet implemented. "
            "Contribute an implementation that calls the PlainTTY management API."
        )

    def __repr__(self) -> str:
        return f"PlainTTYProvider(cols={self.cols}, banner_timeout={self.banner_timeout})"
