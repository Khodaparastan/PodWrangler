from __future__ import annotations

from collections.abc import Sequence


class PodClientError(Exception):
    """Base exception for all pod-client errors."""


class PodNotFoundError(PodClientError):
    """Raised when a requested pod alias is not registered."""

    def __init__(self, alias: str, available: Sequence[str]) -> None:
        self.alias = alias
        self.available = list(available)
        super().__init__(f"Pod alias {alias!r} not found. Available: {self.available}")


class PodConnectionError(PodClientError):
    """Raised when a WebSocket connection fails or is lost."""

    def __init__(self, pod_label: str, reason: str) -> None:
        self.pod_label = pod_label
        self.reason = reason
        super().__init__(f"[{pod_label}] Connection error: {reason}")


class PodNotConnectedError(PodClientError):
    """Raised when an operation is attempted on a disconnected session."""

    def __init__(self, pod_label: str) -> None:
        self.pod_label = pod_label
        super().__init__(
            f"[{pod_label}] Session not connected. "
            "Use async context manager or call connect() first."
        )


class PodCommandError(PodClientError):
    """Raised when a command exits with a non-zero status."""

    def __init__(
        self, pod_label: str, command: str, exit_code: int | None, output: str
    ) -> None:
        self.pod_label = pod_label
        self.command = command
        self.exit_code = exit_code
        self.output = output
        super().__init__(f"[{pod_label}] Command exited {exit_code}: {command!r}")


class PodCommandTimeoutError(PodClientError):
    """Raised when a command exceeds its timeout."""

    def __init__(self, pod_label: str, command: str, timeout: float) -> None:
        self.pod_label = pod_label
        self.command = command
        self.timeout = timeout
        super().__init__(
            f"[{pod_label}] Command timed out after {timeout}s: {command!r}"
        )


class PodConfigValidationError(PodClientError):
    """Raised when pod configuration contains invalid parameters."""

    def __init__(self, field: str, value: object, reason: str) -> None:
        self.field = field
        self.value = value
        self.reason = reason
        super().__init__(f"Invalid {field}={value!r}: {reason}")


class PodURLParseError(PodClientError):
    """Raised when a provider WebSocket URL cannot be parsed."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"Failed to parse URL {url!r}: {reason}")


class NamespaceDetectionError(PodClientError):
    """Raised when namespace auto-detection fails."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Failed to auto-detect namespace: {reason}")
