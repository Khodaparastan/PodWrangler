from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Self
from urllib.parse import parse_qs, urlparse

from .consts import DEFAULT_TERMINAL_COLS, RUNFLARE_WSS_RE
from .exceptions import PodCommandError, PodURLParseError
from .utils import (
    _derive_service,
    _validate_non_empty_string,
    _validate_positive_int,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CommandResult:
    command: str
    output: str
    exit_code: int | None
    pod_label: str
    error: BaseException | None = field(default=None, compare=False)

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0

    @property
    def failed(self) -> bool:
        return not self.succeeded

    def raise_on_error(self) -> None:
        if self.failed:
            raise PodCommandError(
                self.pod_label,
                self.command,
                self.exit_code if self.exit_code is not None else -1,
                self.output,
            )

    def __str__(self) -> str:
        return self.output


@dataclass(frozen=True, slots=True)
class PodEndpoint:
    token: str
    pod_name: str
    service_id: int
    service: str
    cols: int = DEFAULT_TERMINAL_COLS

    def __post_init__(self) -> None:
        _validate_non_empty_string(self.token, "token")
        _validate_non_empty_string(self.pod_name, "pod_name")
        _validate_non_empty_string(self.service, "service")
        _validate_positive_int(self.service_id, "service_id")
        _validate_positive_int(self.cols, "cols")

    @classmethod
    def from_url(cls, wss_url: str) -> Self:
        if not isinstance(wss_url, str) or not wss_url.startswith("wss://"):
            raise PodURLParseError(
                str(wss_url), "URL must be a str starting with 'wss://'"
            )

        try:
            parsed = urlparse(wss_url)
        except ValueError as exc:
            raise PodURLParseError(wss_url, f"Invalid URL: {exc}") from exc

        path_match = RUNFLARE_WSS_RE.match(
            f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        )
        if not path_match:
            raise PodURLParseError(
                wss_url,
                "Path must match wss://stream.runflare.com/exec/{service_id}/",
            )
        service_id = int(path_match.group(1))

        qp = parse_qs(parsed.query)

        def _require(key: str) -> str:
            if not (values := qp.get(key)):
                raise PodURLParseError(
                    wss_url, f"Missing required query parameter: {key!r}"
                )
            return values[0]

        token = _require("token")
        pod_name = _require("pod")

        cols_raw = qp.get("cols", [None])[0]
        cols = DEFAULT_TERMINAL_COLS
        if cols_raw is not None:
            try:
                cols = int(cols_raw)
            except ValueError:
                logger.warning(
                    "Invalid cols=%r in URL, using default %d",
                    cols_raw,
                    DEFAULT_TERMINAL_COLS,
                )

        return cls(
            token=token,
            pod_name=pod_name,
            service_id=service_id,
            service=_derive_service(pod_name),
            cols=cols,
        )

    @property
    def wss_url(self) -> str:
        return (
            f"wss://stream.runflare.com/exec/{self.service_id}/"
            f"?token={self.token}&cols={self.cols}&pod={self.pod_name}"
        )

    @property
    def label(self) -> str:
        return f"{self.service_id}/{self.service}/{self.pod_name}"

    def __repr__(self) -> str:
        token_preview = f"{self.token[:8]}…" if len(self.token) > 8 else "***"
        return (
            f"PodEndpoint(label={self.label!r}, "
            f"service_id={self.service_id}, "
            f"token={token_preview!r})"
        )


@dataclass(frozen=True, slots=True)
class PodConfig:
    endpoint: PodEndpoint
    namespace: str

    def __post_init__(self) -> None:
        _validate_non_empty_string(self.namespace, "namespace")

    @property
    def token(self) -> str:
        return self.endpoint.token

    @property
    def pod_name(self) -> str:
        return self.endpoint.pod_name

    @property
    def service_id(self) -> int:
        return self.endpoint.service_id

    @property
    def service(self) -> str:
        return self.endpoint.service

    @property
    def cols(self) -> int:
        return self.endpoint.cols

    @property
    def wss_url(self) -> str:
        return self.endpoint.wss_url

    @property
    def label(self) -> str:
        return f"{self.namespace}/{self.endpoint.service}/{self.endpoint.pod_name}"

    @property
    def project(self) -> str:
        return self.namespace

    def __repr__(self) -> str:
        token_preview = (
            f"{self.endpoint.token[:8]}…" if len(self.endpoint.token) > 8 else "***"
        )
        return (
            f"PodConfig(label={self.label!r}, "
            f"service_id={self.service_id}, "
            f"token={token_preview!r})"
        )
