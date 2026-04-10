from __future__ import annotations

import logging
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .exceptions import PodCommandError, PodConfigValidationError
from .providers.base import PodIdentity, ProviderSpec, WssSchema

logger = logging.getLogger(__name__)

# ── Annotated types ──────────────────────────────────────────────────────────

NonEmptyStr = Annotated[str, Field(min_length=1)]
PositiveInt = Annotated[int, Field(gt=0)]


# ── Models ───────────────────────────────────────────────────────────────────


class CommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    command: str
    output: str
    exit_code: int | None
    pod_label: str
    error: BaseException | None = Field(default=None, exclude=True)

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0

    @property
    def failed(self) -> bool:
        return not self.succeeded

    def raise_on_error(self) -> None:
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

    Pairs a canonical ``PodIdentity`` with a ``ProviderSpec`` and an auth
    token.  All provider-specific details (URL schema, cols, service_id, …)
    are encapsulated inside the provider; ``PodEndpoint`` itself stays clean.

    The ``wss_schema`` property is computed on demand by delegating to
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
            # Already validated — pass through as-is (Pydantic will wrap again).
            return v.get_secret_value()
        if not isinstance(v, str):
            raise PodConfigValidationError(
                "token", v, f"must be str, got {type(v).__name__}"
            )
        # Allow empty string only when the provider cannot supply a token from
        # the URL (e.g. KubernetesProvider.parse_url returns "").  Callers that
        # need a token must supply one explicitly via the constructor.
        return v

    @classmethod
    def from_url(cls, url: str, provider: ProviderSpec) -> Self:
        """Parse *url* using *provider* and return a ``PodEndpoint``.

        Args:
            url:      Provider-specific WebSocket URL.
            provider: The ``ProviderSpec`` instance that owns this URL schema.

        Raises:
            PodURLParseError: if the URL cannot be parsed by *provider*.
        """
        identity, token = provider.parse_url(url)
        return cls(identity=identity, provider=provider, token=token)

    @property
    def wss_schema(self) -> WssSchema:
        """Fully-resolved WebSocket connection schema for this endpoint."""
        return self.provider.build_wss_schema(
            self.identity, self.token.get_secret_value()
        )

    @property
    def label(self) -> str:
        """Human-readable label: ``{provider}/{namespace}/{service}/{deployment}/{pod}``."""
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

    Built lazily by ``PodSession`` once the namespace has been detected or
    supplied by the caller.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    endpoint: PodEndpoint
    namespace: NonEmptyStr

    @field_validator("namespace", mode="before")
    @classmethod
    def _check_namespace(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise PodConfigValidationError(
                "namespace", v, f"must be str, got {type(v).__name__}"
            )
        if not v.strip():
            raise PodConfigValidationError(
                "namespace", v, "cannot be empty or whitespace"
            )
        return v

    @property
    def label(self) -> str:
        identity = self.endpoint.identity
        svc = (identity.service or identity.pod_name).split("-")[0]
        dep = identity.deployment or "<unknown>"
        pod_short = identity.pod_name.rsplit("-", 1)[-1]
        return f"{self.endpoint.provider.name}/{self.namespace}/{svc}/{dep}/{pod_short}"

    @property
    def project(self) -> str:
        """Alias for ``namespace``.

        Some providers (e.g. RunFlare) use 'project' as a synonym for the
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
