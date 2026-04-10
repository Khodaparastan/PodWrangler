from __future__ import annotations

from .enums import ConnectionState
from .exceptions import (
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
from .models import CommandResult, PodConfig, PodEndpoint
from .providers import (
    KubernetesProvider,
    PodIdentity,
    ProviderSpec,
    RunFlareProvider,
    WssSchema,
)
from .registry import PodRegistry
from .session import PodSession

# ══════════════════════════════════════════════════════════════════════════════
# PUBLIC API
# ══════════════════════════════════════════════════════════════════════════════
__all__ = [
    # Core session & registry
    "PodSession",
    "PodRegistry",
    # Data models
    "PodEndpoint",
    "PodConfig",
    "CommandResult",
    # Provider abstractions
    "PodIdentity",
    "WssSchema",
    "ProviderSpec",
    # Built-in providers
    "RunFlareProvider",
    "KubernetesProvider",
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
]
