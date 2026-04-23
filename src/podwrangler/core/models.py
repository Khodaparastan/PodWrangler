"""Core, transport-agnostic value objects.

Only :class:`CommandResult` lives here; aggregate payloads (REST DTOs,
persistence rows, etc.) belong in the API layer.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from podwrangler.core.exceptions import PodClientError, PodCommandError


class CommandResult(BaseModel):
    """Immutable result returned by :meth:`PodSession.run`.

    Attributes:
        command:   The shell command that was executed.
        output:    Combined stdout + stderr (ANSI-stripped, LF-normalised).
        exit_code: Exit status reported by the shell, or ``None`` if it could
                   not be parsed (e.g. the connection dropped mid-command).
        pod_label: Human-readable label of the pod that ran the command.
        error:     If the command raised a :exc:`PodClientError` it is stored
                   here rather than re-raised (used by ``run_many``).

    Note:
        ``__str__`` returns :attr:`output` verbatim for ergonomic use in
        f-strings and logging — use ``repr()`` for debugging.

        The ``error`` field is excluded from serialisation because
        :exc:`PodClientError` is not JSON-serialisable.  Persist
        ``str(result.error)`` manually if needed.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    command: str
    output: str
    exit_code: int | None
    pod_label: str
    error: PodClientError | None = Field(
        default=None,
        exclude=True,
        description=(
            "Captured PodClientError, excluded from JSON serialisation. "
            "Inspect programmatically; do not rely on it surviving round-trips."
        ),
    )

    @property
    def succeeded(self) -> bool:
        """``True`` iff ``exit_code == 0`` and no captured error is set."""
        return self.error is None and self.exit_code == 0

    @property
    def failed(self) -> bool:
        """``True`` iff the command did not exit cleanly."""
        return not self.succeeded

    def raise_on_error(self) -> None:
        """Re-raise any stored error, otherwise raise :exc:`PodCommandError`
        when ``exit_code != 0``.

        Raises:
            PodClientError:  if :attr:`error` is set.
            PodCommandError: if ``exit_code != 0`` (including ``None``) and
                             :attr:`error` is ``None``.
        """
        if self.error is not None:
            raise self.error
        if self.exit_code != 0:
            raise PodCommandError(
                self.pod_label,
                self.command,
                self.exit_code,
                self.output,
            )

    def __str__(self) -> str:
        return self.output

    def __repr__(self) -> str:
        error_name = type(self.error).__name__ if self.error is not None else None
        return (
            f"CommandResult(pod_label={self.pod_label!r}, "
            f"command={self.command!r}, exit_code={self.exit_code!r}, "
            f"output_len={len(self.output)}, "
            f"error={error_name})"
        )
