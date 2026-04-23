"""Core, transport-agnostic pod identity.

This module deliberately contains *only* the K8s-shaped invariants that every
provider shares.  All variation — URL shape, wire framing, auth injection,
discovery — lives behind the ``schema`` / ``codec`` / ``transport`` /
``discovery`` seams composed by :class:`~podwrangler.providers.Provider`.
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict

from podwrangler.core.types import NonEmptyStr

_DEPLOYMENT_POD_PARTS: Final[int] = 3


def derive_service(pod_name: str) -> tuple[str, str | None]:
    """Strip trailing K8s workload-controller suffixes from a pod name.

    Recognised shapes:

    * **Deployment / ReplicaSet** — ``{service}-{rs_hash}-{pod_hash}``
      (e.g. ``transport-grm-deploy-5f9db84d4-7d4qx``)
      → ``("transport-grm-deploy", "5f9db84d4")``
    * **StatefulSet** — ``{service}-{ordinal}`` with all-digit ordinal
      (e.g. ``postgres-0``)
      → ``("postgres", None)``
    * **Anything else** — returned verbatim with ``deployment=None``.

    Returns:
        ``(service, deployment_hash)`` where *deployment_hash* is ``None``
        unless the pod name matches the Deployment/ReplicaSet convention.
    """
    parts = pod_name.rsplit("-", 2)
    if len(parts) == _DEPLOYMENT_POD_PARTS and parts[0] and parts[1] and parts[2]:
        return parts[0], parts[1]

    head, sep, tail = pod_name.rpartition("-")
    if sep and head and tail.isdigit():
        return head, None

    return pod_name, None


class PodIdentity(BaseModel):
    """Provider-agnostic, K8s-convention pod descriptor.

    Attributes:
        pod_name:   Full Kubernetes pod name (non-empty).
        namespace:  Kubernetes namespace, or ``None`` if not yet resolved.
        service:    Logical service / base deployment name.
        deployment: ReplicaSet hash segment, when applicable.
        container:  Target container for multi-container pods.
        cluster:    Cluster identifier or API-server host.  Providers may
                    encode additional routing info here
                    (e.g. ``"{host}/{service_id}"`` for proxy vendors that
                    multiplex clusters behind a single hostname).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pod_name: NonEmptyStr
    namespace: str | None = None
    service: str | None = None
    deployment: str | None = None
    container: str | None = None
    cluster: str | None = None

    @property
    def label(self) -> str:
        """Human-readable ``{namespace}/{pod_name}`` label for logs/UIs."""
        return f"{self.namespace or '<unknown>'}/{self.pod_name}"
