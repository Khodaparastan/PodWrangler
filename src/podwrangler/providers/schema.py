"""Schema mappings — bidirectional ``PodIdentity`` ↔ WSS URL translation.

A :class:`SchemaMapping` is the *only* place provider-specific URL shape
lives.  It is a pure function on strings: no sockets, no framing, no auth
side-effects, no shell lifecycle.

Credentials never appear in a *stored* URL.  The URL is produced at dial
time from ``(identity, credentials)`` and discarded after; secrets are
owned by :class:`~.transport.Transport`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import ParseResult, parse_qs, urlencode, urlparse

from pydantic import SecretStr

from podwrangler.core.credentials import Credentials
from podwrangler.core.exceptions import PodURLParseError
from podwrangler.core.identity import PodIdentity, derive_service


def _parse_url_or_raise(
    url: str,
    *,
    allowed_schemes: tuple[str, ...],
    message: str,
) -> ParseResult:
    if not isinstance(url, str) or not url.startswith(
        tuple(f"{s}://" for s in allowed_schemes)
    ):
        raise PodURLParseError(str(url), message)
    try:
        return urlparse(url)
    except ValueError as exc:
        raise PodURLParseError(url, f"Invalid URL: {exc}") from exc


def _compile_path_template(template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[A-Za-z_]\w*\})", template)
    pattern_parts: list[str] = []
    for part in parts:
        m = re.fullmatch(r"\{([A-Za-z_]\w*)\}", part)
        if m:
            pattern_parts.append(f"(?P<{m.group(1)}>[^/]+)")
        else:
            pattern_parts.append(re.escape(part))
    pattern = "".join(pattern_parts)
    if pattern.endswith("/"):
        pattern = pattern[:-1] + "/?"
    return re.compile(f"^{pattern}$")


# ── K8s native exec schema ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class K8sExecSchema:
    """Native Kubernetes exec URL schema.

    Builds and parses URLs of the form::

        {scheme}://{host}/api/v1/namespaces/{ns}/pods/{pod}/exec
            ?command=...&stdin=true&stdout=true&stderr=true&tty=true[&container=...]
    """

    name: ClassVar[str] = "k8s-exec"
    _PATH_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^/api/v1/namespaces/(?P<ns>[^/]+)/pods/(?P<pod>[^/]+)/exec$"
    )

    host: str = ""
    use_tls: bool = True
    tty: bool = True
    shell_cmd: tuple[str, ...] = ("/bin/sh",)

    def build(self, identity: PodIdentity, creds: Credentials) -> str:
        del creds  # K8s auth lives in headers, not the URL.
        missing: list[str] = []
        if not identity.namespace:
            missing.append("identity.namespace")
        host = self.host or (identity.cluster or "")
        if not host:
            missing.append("host (schema.host or identity.cluster)")
        if missing:
            raise ValueError(
                f"K8sExecSchema.build missing required fields: {', '.join(missing)}"
            )

        scheme = "wss" if self.use_tls else "ws"
        path = f"/api/v1/namespaces/{identity.namespace}/pods/{identity.pod_name}/exec"
        pairs: list[tuple[str, str]] = [("command", p) for p in self.shell_cmd]
        pairs += [
            ("stdin", "true"),
            ("stdout", "true"),
            ("stderr", "true"),
            ("tty", "true" if self.tty else "false"),
        ]
        if identity.container:
            pairs.append(("container", identity.container))
        return f"{scheme}://{host}{path}?{urlencode(pairs)}"

    def parse(self, url: str) -> tuple[PodIdentity, Credentials]:
        parsed = _parse_url_or_raise(
            url,
            allowed_schemes=("wss", "ws"),
            message="URL must start with 'wss://' or 'ws://'",
        )

        if self.host and parsed.netloc != self.host:
            raise PodURLParseError(
                url,
                f"Host {parsed.netloc!r} does not match schema host {self.host!r}",
            )

        m = self._PATH_RE.match(parsed.path)
        if not m:
            raise PodURLParseError(
                url,
                "Path must match /api/v1/namespaces/{namespace}/pods/{pod}/exec",
            )

        qp = parse_qs(parsed.query, keep_blank_values=True)
        container = (qp.get("container") or [None])[0]
        identity = PodIdentity(
            pod_name=m["pod"],
            namespace=m["ns"],
            container=container or None,
            cluster=parsed.netloc,
        )
        return identity, Credentials()

    def matches(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        if parsed.scheme not in ("wss", "ws"):
            return False
        if self.host and parsed.netloc != self.host:
            return False
        return self._PATH_RE.match(parsed.path) is not None


# ── Templated WSS schema (reverse-proxy vendors) ──────────────────────────────


@dataclass(frozen=True, slots=True)
class TemplatedWssSchema:
    """Parameterised WSS URL schema for reverse-proxy providers.

    Canonical shape::

        wss://{host}/exec/{service_id}/?token=...&cols=...&pod={pod_name}
    """

    name: ClassVar[str] = "templated-wss"

    host: str = ""
    path_template: str = "/exec/{service_id}/"
    cols: int = 220

    _path_re: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_path_re", _compile_path_template(self.path_template))

    def build(self, identity: PodIdentity, creds: Credentials) -> str:
        cluster = identity.cluster
        if not cluster:
            raise ValueError(
                "TemplatedWssSchema requires identity.cluster (service_id)"
            )
        if "/" in cluster:
            host, service_id = cluster.split("/", 1)
        else:
            host = self.host
            service_id = cluster
        if not host:
            raise ValueError(
                "TemplatedWssSchema: no host available (set schema.host or "
                "identity.cluster='{host}/{service_id}')"
            )
        if not service_id:
            raise ValueError("TemplatedWssSchema: empty service_id")

        path = self.path_template.format(service_id=service_id)
        pairs: list[tuple[str, str]] = []
        if creds.query_token is not None:
            pairs.append(("token", creds.query_token.get_secret_value()))
        pairs.append(("cols", str(self.cols)))
        pairs.append(("pod", identity.pod_name))
        return f"wss://{host}{path}?{urlencode(pairs)}"

    def parse(self, url: str) -> tuple[PodIdentity, Credentials]:
        parsed = _parse_url_or_raise(
            url,
            allowed_schemes=("wss",),
            message="URL must start with 'wss://'",
        )

        if self.host and parsed.netloc != self.host:
            raise PodURLParseError(
                url,
                f"Host {parsed.netloc!r} does not match schema host {self.host!r}",
            )

        m = self._path_re.match(parsed.path)
        if not m:
            raise PodURLParseError(
                url, f"Path does not match template {self.path_template!r}"
            )
        service_id = m.groupdict().get("service_id")
        if not service_id:
            raise PodURLParseError(url, "Template did not capture a service_id")

        qp = parse_qs(parsed.query, keep_blank_values=True)

        def _require(key: str) -> str:
            values = qp.get(key)
            if values is None:
                raise PodURLParseError(
                    url, f"Missing required query parameter: {key!r}"
                )
            return values[0]

        raw_token_values = qp.get("token")
        token: str | None = raw_token_values[0] if raw_token_values else None

        pod_name = _require("pod")
        if not pod_name:
            raise PodURLParseError(url, "Query parameter 'pod' must not be empty")

        svc, dep = derive_service(pod_name)
        identity = PodIdentity(
            pod_name=pod_name,
            service=svc,
            deployment=dep,
            cluster=f"{parsed.netloc}/{service_id}",
        )
        creds = Credentials(query_token=SecretStr(token) if token else None)
        return identity, creds

    def matches(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        if parsed.scheme != "wss":
            return False
        if self.host and parsed.netloc != self.host:
            return False
        return self._path_re.match(parsed.path) is not None
