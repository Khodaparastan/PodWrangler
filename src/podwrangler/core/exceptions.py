"""Typed exception hierarchy for the pod-client.

All exceptions derive from :class:`PodClientError` so upstream handlers can
catch the whole family with one ``except``.  Structured attributes are kept
on each subclass so HTTP handlers and CLIs can render actionable diagnostics
without re-parsing the message.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Final


class PodClientError(Exception):
    """Base exception for all pod-client errors."""


class PodNotFoundError(PodClientError):
    """Raised when a requested pod alias is not registered."""

    def __init__(self, alias: str, available: Sequence[str]) -> None:
        self.alias: Final[str] = alias
        self.available: Final[tuple[str, ...]] = tuple(available)
        super().__init__(
            f"Pod alias {alias!r} not found. Available: {list(self.available)}"
        )


class PodConnectionError(PodClientError):
    """Raised when a WebSocket connection fails or is lost."""

    def __init__(self, pod_label: str, reason: str) -> None:
        self.pod_label: Final[str] = pod_label
        self.reason: Final[str] = reason
        super().__init__(f"[{pod_label}] Connection error: {reason}")


class PodAuthenticationError(PodConnectionError):
    """Raised when a dial fails due to invalid or expired credentials.

    Subclass of :class:`PodConnectionError` so existing ``except
    PodConnectionError`` blocks still catch it; REST handlers can narrow
    to this class to emit a 401/403 response.
    """

    def __init__(self, pod_label: str, reason: str, status: int | None = None) -> None:
        self.status: Final[int | None] = status
        super().__init__(pod_label, reason)


class PodNotConnectedError(PodClientError):
    """Raised when an operation is attempted on a disconnected session."""

    def __init__(self, pod_label: str) -> None:
        self.pod_label: Final[str] = pod_label
        super().__init__(
            f"[{pod_label}] Session not connected. "
            "Use async context manager or call connect() first."
        )


class PodCommandError(PodClientError):
    """Raised when a command exits with a non-zero status.

    The full combined stdout+stderr is retained on :attr:`output` for
    programmatic inspection; only a short prefix is included in the
    stringified message to keep logs readable.
    """

    _OUTPUT_PREVIEW: ClassVar[int] = 200

    def __init__(
        self,
        pod_label: str,
        command: str,
        exit_code: int | None,
        output: str,
    ) -> None:
        self.pod_label: Final[str] = pod_label
        self.command: Final[str] = command
        self.exit_code: Final[int | None] = exit_code
        self.output: Final[str] = output
        preview = output[: self._OUTPUT_PREVIEW]
        suffix = "…" if len(output) > self._OUTPUT_PREVIEW else ""
        super().__init__(
            f"[{pod_label}] Command exited {exit_code}: {command!r}"
            + (f" — {preview!r}{suffix}" if preview else "")
        )


class PodCommandTimeoutError(PodClientError):
    """Raised when a command exceeds its timeout."""

    def __init__(self, pod_label: str, command: str, timeout: float) -> None:
        self.pod_label: Final[str] = pod_label
        self.command: Final[str] = command
        self.timeout: Final[float] = timeout
        super().__init__(
            f"[{pod_label}] Command timed out after {timeout}s: {command!r}"
        )


class PodConfigValidationError(PodClientError):
    """Raised when pod configuration contains invalid parameters."""

    def __init__(self, field: str, value: object, reason: str) -> None:
        self.field: Final[str] = field
        self.value: Final[object] = value
        self.reason: Final[str] = reason
        super().__init__(f"Invalid {field}={value!r}: {reason}")


class PodURLParseError(PodClientError):
    """Raised when a provider WebSocket URL cannot be parsed."""

    def __init__(self, url: str, reason: str) -> None:
        self.url: Final[str] = url
        self.reason: Final[str] = reason
        super().__init__(f"Failed to parse URL {url!r}: {reason}")


class NamespaceDetectionError(PodClientError):
    """Raised when namespace auto-detection fails."""

    def __init__(self, reason: str) -> None:
        self.reason: Final[str] = reason
        super().__init__(f"Failed to auto-detect namespace: {reason}")
