"""Provider-agnostic authentication helpers.

Exposes the callable factories that produce :data:`TokenProvider` instances
and the mutual-TLS :class:`ssl.SSLContext` builders.  Nothing here performs
I/O at import time.
"""

from __future__ import annotations

from .constants import DEFAULT_PLUGIN_TIMEOUT, EXP_SKEW_SECONDS
from .exec_plugin import exec_plugin_token_provider
from .kubeconfig import kubeconfig_token_provider
from .tls import mtls_ssl_context, mtls_ssl_context_from_pem
from .types import TokenProvider

__all__ = [
    "DEFAULT_PLUGIN_TIMEOUT",
    "EXP_SKEW_SECONDS",
    "TokenProvider",
    "exec_plugin_token_provider",
    "kubeconfig_token_provider",
    "mtls_ssl_context",
    "mtls_ssl_context_from_pem",
]
