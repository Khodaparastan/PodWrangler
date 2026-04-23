from __future__ import annotations

__version__ = "0.4.0"

from podwrangler.auth.exec_plugin import exec_plugin_token_provider
from podwrangler.auth.kubeconfig import kubeconfig_token_provider
from podwrangler.auth.tls import mtls_ssl_context
from podwrangler.core.enums import ConnectionState
from podwrangler.core.exceptions import (
    NamespaceDetectionError,
    PodClientError,
    PodCommandError,
    PodCommandTimeoutError,
    PodConfigValidationError,
    PodConnectionError,
    PodNotConnectedError,
    PodNotFoundError,
    PodURLParseError,
)
from podwrangler.core.models import CommandResult
from podwrangler.integrations.http.status import error_payload, http_status_for
from podwrangler.providers import (
    K8S_EXEC_SUBPROTOCOL,
    Authenticator,
    BaseTransport,
    BearerHeaderAuth,
    Channel,
    Credentials,
    DialRequest,
    Discovery,
    FrameCodec,
    K8sApiDiscovery,
    K8sChannelCodec,
    NoAuth,
    NullDiscovery,
    PodIdentity,
    Provider,
    QueryTokenAuth,
    RawPTYCodec,
    RestDiscovery,
    StrippedBinaryCodec,
    kubeconfig_provider,
    plaintty,
    proxy_provider,
    runflare,
)
from podwrangler.providers.schema import (
    K8sExecSchema,
    TemplatedWssSchema,
)
from podwrangler.providers.types import Discovery, SchemaMapping
from podwrangler.registry.registry import PodEntry, PodRegistry
from podwrangler.session.pool import PodSessionManager, default_key_for
from podwrangler.session.session import PodSession

__all__ = [
    # Core session & registry & pool
    "PodSession",
    "PodSessionManager",
    "default_key_for",
    "PodRegistry",
    "PodEntry",
    # Data models
    "CommandResult",
    # Core identity + credentials
    "PodIdentity",
    "Credentials",
    # Provider composition
    "Provider",
    "K8sExecSchema",
    "TemplatedWssSchema",
    "BaseTransport",
    "Authenticator",
    "NoAuth",
    "BearerHeaderAuth",
    "QueryTokenAuth",
    "DialRequest",
    "K8S_EXEC_SUBPROTOCOL",
    "Channel",
    "FrameCodec",
    "K8sChannelCodec",
    "RawPTYCodec",
    "StrippedBinaryCodec",
    "NullDiscovery",
    "K8sApiDiscovery",
    "RestDiscovery",
    # Provider factories
    "kubeconfig_provider",
    "proxy_provider",
    "plaintty",
    "runflare",
    # Enums
    "ConnectionState",
    # Exceptions
    "PodClientError",
    "PodNotFoundError",
    "PodConnectionError",
    "PodNotConnectedError",
    "PodCommandError",
    "PodCommandTimeoutError",
    "PodConfigValidationError",
    "PodURLParseError",
    "NamespaceDetectionError",
    # Auth loaders
    "kubeconfig_token_provider",
    "exec_plugin_token_provider",
    "mtls_ssl_context",
    # L2 (FastAPI) integration helpers
    "http_status_for",
    "error_payload",
    # Types
    "Discovery",
    "SchemaMapping",

]
