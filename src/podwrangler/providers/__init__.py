"""Public surface of the providers package.

The library models a K8s pod as the first-class object.  Provider variation
is factored along two orthogonal seams — :class:`SchemaMapping` (URL ↔
identity) and :class:`Transport` (framing + auth + shell-init) — composed
by a single :class:`Provider` dataclass.  Vendors like PlainTTY and Runflare
are *instances*, not subclasses.
"""

from __future__ import annotations

from podwrangler.core.credentials import Credentials
from podwrangler.core.identity import PodIdentity, derive_service
from podwrangler.wire.codec import (
    Channel,
    FrameCodec,
    K8sChannelCodec,
    RawPTYCodec,
    StrippedBinaryCodec,
)

from .discovery import K8sApiDiscovery, NullDiscovery, RestDiscovery
from .factory import (
    Provider,
    kubeconfig_provider,
    plaintty,
    proxy_provider,
    runflare,
)
from .schema import K8sExecSchema, TemplatedWssSchema
from .transport import (
    K8S_EXEC_SUBPROTOCOL,
    BaseTransport,
    BearerHeaderAuth,
    CustomHeadersAuth,
    DialRequest,
    DownwardAPIFileNamespaceDetector,
    IdentityNamespaceDetector,
    K8sShellInit,
    NoAuth,
    NoShellInit,
    PTYShellInit,
    QueryTokenAuth,
    build_k8s_transport,
    build_raw_pty_transport,
)
from .types import (
    Authenticator,
    Discovery,
    NamespaceDetector,
    ProxyOptions,
    SchemaMapping,
    ShellInit,
    Transport,
    VerifyMode,
)

__all__ = [
    # Core identity
    "Credentials",
    "PodIdentity",
    "derive_service",
    # Codec seam
    "Channel",
    "FrameCodec",
    "K8sChannelCodec",
    "RawPTYCodec",
    "StrippedBinaryCodec",
    # Schema seam
    "K8sExecSchema",
    "SchemaMapping",
    "TemplatedWssSchema",
    # Transport seam — protocols
    "Authenticator",
    "NamespaceDetector",
    "ShellInit",
    "Transport",
    # Transport seam — concrete pieces
    "BaseTransport",
    "BearerHeaderAuth",
    "CustomHeadersAuth",
    "DialRequest",
    "DownwardAPIFileNamespaceDetector",
    "IdentityNamespaceDetector",
    "K8S_EXEC_SUBPROTOCOL",
    "K8sShellInit",
    "NoAuth",
    "NoShellInit",
    "PTYShellInit",
    "QueryTokenAuth",
    "VerifyMode",
    # Transport factories
    "build_k8s_transport",
    "build_raw_pty_transport",
    # Discovery seam
    "Discovery",
    "K8sApiDiscovery",
    "NullDiscovery",
    "RestDiscovery",
    # Unified provider + factories
    "Provider",
    "ProxyOptions",
    "kubeconfig_provider",
    "plaintty",
    "proxy_provider",
    "runflare",
]
