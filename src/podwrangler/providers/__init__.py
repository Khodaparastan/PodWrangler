from __future__ import annotations

from .base import PodIdentity, ProviderSpec, WssSchema
from .kubernetes import (
    K8S_CHANNEL_ERROR,
    K8S_CHANNEL_RESIZE,
    K8S_CHANNEL_STDERR,
    K8S_CHANNEL_STDIN,
    K8S_CHANNEL_STDOUT,
    K8S_EXEC_SUBPROTOCOL,
    KubernetesProvider,
    k8s_decode_frame,
    k8s_encode_frame,
)
from .plaintty import PlainTTYProvider

__all__ = [
    # Base abstractions
    "PodIdentity",
    "WssSchema",
    "ProviderSpec",
    # Providers
    "PlainTTYProvider",
    "KubernetesProvider",
    # Kubernetes binary-frame protocol constants
    "K8S_EXEC_SUBPROTOCOL",
    "K8S_CHANNEL_STDIN",
    "K8S_CHANNEL_STDOUT",
    "K8S_CHANNEL_STDERR",
    "K8S_CHANNEL_ERROR",
    "K8S_CHANNEL_RESIZE",
    # Kubernetes binary-frame helpers
    "k8s_encode_frame",
    "k8s_decode_frame",
]
