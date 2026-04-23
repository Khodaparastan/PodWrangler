"""Pod discovery — the *optional* third seam.

Discovery is a **deviation** from the K8s default, not a first-class axis.
Most providers should reuse :class:`K8sApiDiscovery`; reverse-proxy vendors
that hide the K8s pod-list API provide their own via :class:`RestDiscovery`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from podwrangler.core.credentials import Credentials
from podwrangler.core.exceptions import PodClientError
from podwrangler.core.identity import PodIdentity, derive_service

logger = logging.getLogger(__name__)


# ── No-op discovery ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NullDiscovery:
    """Provider does not support pod enumeration."""

    async def list_pods(self, creds: Credentials, **kwargs: Any) -> list[PodIdentity]:
        del creds, kwargs
        raise NotImplementedError("This provider does not support pod discovery")


# ── K8s API discovery ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class K8sApiDiscovery:
    """Enumerate pods via the Kubernetes ``/api/v1/...`` pods list endpoint.

    Handles chunked pagination via the ``metadata.continue`` token so large
    clusters are never silently truncated.
    """

    host: str
    use_tls: bool = True

    async def list_pods(
        self,
        creds: Credentials,
        *,
        namespace: str | None = None,
        verify: bool | str = True,
        timeout: float = 10.0,
        page_limit: int = 500,
        **_: Any,
    ) -> list[PodIdentity]:
        scheme = "https" if self.use_tls else "http"
        path = f"/api/v1/namespaces/{namespace}/pods" if namespace else "/api/v1/pods"
        url = f"{scheme}://{self.host}{path}"
        headers: dict[str, str] = {}
        if creds.bearer_token is not None:
            headers["Authorization"] = f"Bearer {creds.bearer_token.get_secret_value()}"

        params: dict[str, str] = {"limit": str(page_limit)}
        pods: list[PodIdentity] = []

        try:
            async with httpx.AsyncClient(verify=verify, timeout=timeout) as client:
                while True:
                    resp = await client.get(url, headers=headers, params=params)
                    resp.raise_for_status()
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise PodClientError(
                            "K8sApiDiscovery: unexpected JSON shape "
                            f"{type(data).__name__}"
                        )
                    pods.extend(self._page_to_identities(data, namespace))
                    raw_token = (data.get("metadata") or {}).get("continue")
                    token = raw_token if isinstance(raw_token, str) else ""
                    if not token:
                        break
                    params["continue"] = token
        except (httpx.HTTPError, ValueError) as exc:
            raise PodClientError(f"K8sApiDiscovery.list_pods failed: {exc}") from exc

        logger.debug("K8sApiDiscovery.list_pods: %d pods found", len(pods))
        return pods

    def _page_to_identities(
        self, data: dict[str, Any], namespace: str | None
    ) -> list[PodIdentity]:
        items = data.get("items", [])
        if not isinstance(items, list):
            return []
        result: list[PodIdentity] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            meta = item.get("metadata") or {}
            name: str | None = meta.get("name")
            if not name:
                continue
            ns = meta.get("namespace") or namespace or None
            spec = item.get("spec") or {}
            containers = spec.get("containers") or []
            container = (
                containers[0].get("name")
                if containers and isinstance(containers[0], dict)
                else None
            )
            svc, dep = derive_service(name)
            result.append(
                PodIdentity(
                    pod_name=name,
                    namespace=ns,
                    service=svc,
                    deployment=dep,
                    container=container,
                    cluster=self.host,
                )
            )
        return result


# ── REST discovery (PlainTTY / Runflare style) ──────────────────────────────


@dataclass(frozen=True, slots=True)
class RestDiscovery:
    """Enumerate pods via a provider-specific JSON REST endpoint.

    The response is expected to be either:

    * a dict with a ``"pods"`` (or ``"items"``) list of pod dicts, or
    * a bare list of pod dicts.

    Each pod dict must carry a pod name under one of ``"pod_name"`` /
    ``"name"``.  Additional recognised fields: ``service_id``, ``service``,
    ``deployment``, ``namespace``.

    Pods without a resolvable ``service_id`` are skipped with a warning —
    they cannot be dialled through :class:`TemplatedWssSchema`.

    Auth precedence:
        bearer-token header > query-token param — never both on the same
        request, to avoid ambiguity with vendors that reject dual auth.
    """

    host: str
    path: str = "/api/pods"
    list_keys: tuple[str, ...] = ("pods", "items")
    name_keys: tuple[str, ...] = ("pod_name", "name")

    async def list_pods(
        self,
        creds: Credentials,
        *,
        verify: bool | str = True,
        timeout: float = 10.0,
        host: str | None = None,
        **_: Any,
    ) -> list[PodIdentity]:
        effective_host = host or self.host
        url = f"https://{effective_host}{self.path}"
        headers: dict[str, str] = {}
        params: dict[str, str] | None = None
        if creds.bearer_token is not None:
            headers["Authorization"] = f"Bearer {creds.bearer_token.get_secret_value()}"
        elif creds.query_token is not None:
            params = {"token": creds.query_token.get_secret_value()}

        try:
            async with httpx.AsyncClient(verify=verify, timeout=timeout) as client:
                resp = await client.get(url, headers=headers, params=params)
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PodClientError(f"RestDiscovery.list_pods failed: {exc}") from exc

        items = self._extract_items(data)
        result: list[PodIdentity] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            pod_name = self._first_str(it, self.name_keys)
            if not pod_name:
                continue
            service_id = it.get("service_id") or it.get("service") or ""
            if not service_id:
                logger.warning(
                    "RestDiscovery: pod %r has no service_id — skipping", pod_name
                )
                continue
            svc, dep = derive_service(pod_name)
            result.append(
                PodIdentity(
                    pod_name=pod_name,
                    service=it.get("service") or svc,
                    deployment=it.get("deployment") or dep,
                    namespace=it.get("namespace"),
                    cluster=f"{effective_host}/{service_id}",
                )
            )
        logger.debug("RestDiscovery.list_pods: %d pods found", len(result))
        return result

    def _extract_items(self, data: Any) -> list[Any]:
        if isinstance(data, dict):
            for key in self.list_keys:
                value = data.get(key)
                if isinstance(value, list):
                    return value
            return []
        if isinstance(data, list):
            return data
        raise PodClientError(
            f"RestDiscovery: unexpected JSON shape {type(data).__name__}"
        )

    @staticmethod
    def _first_str(d: dict[str, Any], keys: tuple[str, ...]) -> str | None:
        for k in keys:
            v = d.get(k)
            if isinstance(v, str) and v:
                return v
        return None
