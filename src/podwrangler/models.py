from __future__ import annotations

import logging
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .exceptions import PodCommandError, PodConfigValidationError
from .providers.base import PodIdentity, ProviderSpec, WssSchema

logger = logging.getLogger(__name__)

# ── Annotated scalar aliases ──────────────────────────────────────────────────

NonEmptyStr = Annotated[str, Field(min_length=1)]
PositiveInt = Annotated[int, Field(gt=0)]


# ── Models ────────────────────────────────────────────────────────────────────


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
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    command: str
    output: str
    exit_code: int | None
    pod_label: str
    error: BaseException | None = Field(default=None, exclude=True)

    @property
    def succeeded(self) -> bool:
        """``True`` iff ``exit_code == 0``."""
        return self.exit_code == 0

    @property
    def failed(self) -> bool:
        """``True`` iff the command did not exit cleanly."""
        return not self.succeeded

    def raise_on_error(self) -> None:
        """Re-raise the stored exception or raise a new :exc:`PodCommandError`.

        Raises:
            BaseException:   if ``self.error`` is set.
            PodCommandError: if ``exit_code != 0`` and ``error`` is ``None``.
        """
        if self.error is not None:
            raise self.error
        if self.failed:
            raise PodCommandError(
                self.pod_label,
                self.command,
                self.exit_code,  # type: ignore[arg-type]
                self.output,
            )

    def __str__(self) -> str:
        return self.output


class PodEndpoint(BaseModel):
    """Provider-agnostic pod connection endpoint.

    Pairs a canonical :class:`~pod_client.providers.base.PodIdentity` with a
    :class:`~pod_client.providers.base.ProviderSpec` and an auth token.

    The :attr:`wss_schema` property is computed on demand by delegating to
    ``provider.build_wss_schema``.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    identity: PodIdentity
    provider: ProviderSpec
    token: SecretStr

    @field_validator("token", mode="before")
    @classmethod
    def _strip_and_check_token(cls, v: Any) -> str:
        if isinstance(v, SecretStr):
            return v.get_secret_value()
        if not isinstance(v, str):
            raise PodConfigValidationError("token", v, f"must be str, got {type(v).__name__}")
        if not v:
            # Empty tokens are accepted here because some providers (e.g.
            # KubernetesProvider using in-cluster service-account auth) derive
            # credentials independently of the URL token.  Callers that require
            # an explicit token must supply one via the constructor.
            logger.warning(
                "PodEndpoint created with an empty token — "
                "ensure the provider supplies credentials via another mechanism."
            )
        return v

    @classmethod
    def from_url(cls, url: str, provider: ProviderSpec) -> Self:
        """Parse *url* using *provider* and return a :class:`PodEndpoint`.

        Args:
            url:      Provider-specific WebSocket URL.
            provider: The :class:`ProviderSpec` instance that owns this URL.

        Raises:
            PodURLParseError: if the URL cannot be parsed by *provider*.
        """
        identity, token = provider.parse_url(url)
        return cls(identity=identity, provider=provider, token=SecretStr(token))

    @property
    def wss_schema(self) -> WssSchema:
        """Fully-resolved WebSocket connection schema for this endpoint."""
        return self.provider.build_wss_schema(self.identity, self.token.get_secret_value())

    @property
    def label(self) -> str:
        """``{provider}/{namespace}/{service}/{deployment}/{pod_suffix}``."""
        return f"{self.provider.name}/{self.identity.label}"

    def __repr__(self) -> str:
        raw = self.token.get_secret_value()
        token_preview = f"{raw[:8]}…" if len(raw) > 8 else "***"
        return (
            f"PodEndpoint(label={self.label!r}, "
            f"provider={self.provider.name!r}, "
            f"token={token_preview!r})"
        )


class PodConfig(BaseModel):
    """Resolved pod configuration: endpoint + confirmed namespace.

    Built lazily by :class:`~pod_client.session.PodSession` once the
    namespace has been detected or supplied by the caller.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    endpoint: PodEndpoint
    namespace: NonEmptyStr

    @field_validator("namespace", mode="before")
    @classmethod
    def _check_namespace(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise PodConfigValidationError("namespace", v, f"must be str, got {type(v).__name__}")
        if not v.strip():
            raise PodConfigValidationError("namespace", v, "cannot be empty or whitespace")
        return v

    @property
    def label(self) -> str:
        """``{provider}/{namespace}/{service}/{deployment}/{pod_suffix}``."""
        identity = self.endpoint.identity
        # Use the full service name — avoid split("-")[0] which would mangle
        # hyphenated names such as "my-api" → "my".
        svc = identity.service or identity.pod_name
        dep = identity.deployment or "<unknown>"
        pod_short = identity.pod_name.rsplit("-", 1)[-1]
        return f"{self.endpoint.provider.name}/{self.namespace}/{svc}/{dep}/{pod_short}"

    @property
    def project(self) -> str:
        """Alias for :attr:`namespace`.

        Some providers (e.g. PlainTTY) use *project* as a synonym for the
        Kubernetes namespace in their UI and API surface.
        """
        return self.namespace

    def __repr__(self) -> str:
        raw = self.endpoint.token.get_secret_value()
        token_preview = f"{raw[:8]}…" if len(raw) > 8 else "***"
        return (
            f"PodConfig(label={self.label!r}, "
            f"provider={self.endpoint.provider.name!r}, "
            f"token={token_preview!r})"
        )
