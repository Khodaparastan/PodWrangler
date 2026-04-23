"""Transport — framing + auth + shell-init, the one real seam per provider.

A :class:`Transport` owns:

* a :class:`~.codec.FrameCodec` (how bytes flow on the socket),
* an :class:`Authenticator` (how credentials are injected at dial time),
* an optional :class:`ShellInit` routine (no-op for K8s, PTY dance for
  raw-text proxies),
* an optional namespace-detection strategy.

Transports know nothing about URL shape — that is :mod:`.schema`'s job.

Concurrency:
    None of the :class:`ShellInit` / :class:`NamespaceDetector` routines are
    reentrant.  Callers MUST NOT interleave other reads or writes on the
    same ``ClientConnection`` while ``init()`` / ``detect()`` is running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from dataclasses import dataclass, field

from websockets import ClientConnection

from podwrangler.core.constants import (
    BANNER_IDLE_TIMEOUT,
    DEFAULT_TERMINAL_COLS,
    K8S_NAMESPACE_FILE,
)
from podwrangler.core.credentials import Credentials
from podwrangler.core.exceptions import NamespaceDetectionError, PodClientError
from podwrangler.core.identity import PodIdentity
from podwrangler.providers.types import (
    Authenticator,
    NamespaceDetector,
    ShellInit,
    VerifyMode,
)
from podwrangler.wire.codec import Channel, FrameCodec, K8sChannelCodec, RawPTYCodec
from podwrangler.wire.utils import (
    drain_idle,
    make_sentinels,
    parse_command_output,
    recv_until,
    shell_quote,
)

from .constants import K8S_EXEC_SUBPROTOCOL, SENTINEL_MAX_BYTES

logger = logging.getLogger(__name__)


# ── Dial request ──────────────────────────────────────────────────────────────


@dataclass(slots=True)
class DialRequest:
    """Mutable carrier passed to :meth:`Authenticator.apply`.

    Authenticators mutate ``headers`` / ``subprotocols`` in place.  The
    transport hands the final object to the WebSocket client.
    """

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    subprotocols: tuple[str, ...] = ()
    verify: VerifyMode = True


# ── Authenticator ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NoAuth:
    """Pass-through authenticator.  Useful for tests and anonymous providers."""

    def apply(self, request: DialRequest, creds: Credentials) -> None:
        """No-op."""


@dataclass(frozen=True, slots=True)
class BearerHeaderAuth:
    """Sets ``Authorization: Bearer <token>`` from :attr:`Credentials.bearer_token`."""

    header: str = "Authorization"

    def apply(self, request: DialRequest, creds: Credentials) -> None:
        if creds.bearer_token is None:
            return
        existing = {k.lower() for k in request.headers}
        if self.header.lower() in existing:
            raise ValueError(
                f"{self.header!r} header already set on DialRequest; "
                "refusing to overwrite — check for duplicate authenticators"
            )
        request.headers[self.header] = f"Bearer {creds.bearer_token.get_secret_value()}"


@dataclass(frozen=True, slots=True)
class QueryTokenAuth:
    """No-op at dial time.

    Query-token authentication is handled by the :class:`~.schema.SchemaMapping`
    (the token is embedded in the URL at :meth:`build` time).
    """

    param: str = "token"

    def apply(self, request: DialRequest, creds: Credentials) -> None:
        """No-op — token lives in the URL query string."""


@dataclass(frozen=True, slots=True)
class CustomHeadersAuth:
    """Applies :attr:`Credentials.headers` verbatim to the dial request."""

    def apply(self, request: DialRequest, creds: Credentials) -> None:
        for name, secret in creds.headers.items():
            request.headers[name] = secret.get_secret_value()


# ── ShellInit ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NoShellInit:
    """No-op — the K8s kubelet delivers an already-usable pipe."""

    async def init(self, ws: ClientConnection, identity: PodIdentity) -> None:
        """No-op."""


@dataclass(frozen=True, slots=True)
class PTYShellInit:
    """Raw-PTY readiness dance: drain banner → disable echo + PS1 → probe sentinel.

    The PTY echoes every byte we write until ``stty -echo`` takes effect, so
    the dance MUST be split into two phases with independent sentinels; the
    first sentinel is matched only to confirm that echo-off has landed.

    Note:
        This init is designed for **text-frame** (``RawPTYCodec``) providers.
        Do not use with binary-framed (K8s channel) providers — use
        :class:`K8sShellInit` instead.
    """

    cols: int = DEFAULT_TERMINAL_COLS
    banner_timeout: float = BANNER_IDLE_TIMEOUT
    #: Absolute ceiling for the banner-drain phase, independent of idleness.
    banner_ceiling: float = 30.0

    async def init(self, ws: ClientConnection, identity: PodIdentity) -> None:
        ceiling = max(self.banner_ceiling, self.banner_timeout * 20)
        banner = await asyncio.wait_for(
            drain_idle(ws, self.banner_timeout),
            timeout=ceiling,
        )
        logger.debug("PTYShellInit — banner drained (%d chars)", len(banner))

        # Phase 1: quiet the shell.
        stty_sentinel = f"__STTY_{secrets.token_urlsafe(16)}__"
        await ws.send(
            f"stty -echo cols {self.cols}; export PS1=''; "
            f"echo {shell_quote(stty_sentinel)}\n"
        )
        await recv_until(ws, stty_sentinel)
        logger.debug("PTYShellInit — echo off, PS1 suppressed, cols=%d", self.cols)

        # Phase 2: confirm the shell is ready via a fresh sentinel issued
        # *after* echo has been disabled.
        ready_sentinel = f"__READY_{secrets.token_urlsafe(16)}__"
        await ws.send(f"echo {shell_quote(ready_sentinel)}\n")
        await recv_until(ws, ready_sentinel)
        logger.debug("PTYShellInit — shell ready")


@dataclass(frozen=True, slots=True)
class K8sShellInit:
    """Binary-framed readiness: optional resize, drain banner, two-phase sentinel.

    Like :class:`PTYShellInit`, this deliberately splits the quiet-shell step
    from the ready-probe step so the sentinel cannot false-positive on the
    kubelet's input echo before ``stty -echo`` takes effect.
    """

    codec: K8sChannelCodec = field(default_factory=K8sChannelCodec)
    cols: int = DEFAULT_TERMINAL_COLS
    rows: int = 50
    tty: bool = True
    banner_timeout: float = 0.5
    #: Absolute ceiling for the banner-drain phase.
    banner_ceiling: float = 10.0
    ready_timeout: float = 10.0

    async def init(self, ws: ClientConnection, identity: PodIdentity) -> None:
        if self.tty:
            resize = json.dumps({"Width": self.cols, "Height": self.rows}).encode()
            await ws.send(self.codec.encode(Channel.RESIZE, resize))

        await self._drain_banner(ws)

        # Phase 1 — quiet the shell.
        stty_sentinel = f"__K8S_STTY_{secrets.token_urlsafe(16)}__"
        await ws.send(
            self.codec.encode(
                Channel.STDIN,
                (
                    f"stty -echo 2>/dev/null; export PS1=''; "
                    f"printf '%s\\n' '{stty_sentinel}'\n"
                ).encode(),
            )
        )
        await self._await_sentinel(ws, stty_sentinel.encode())

        # Phase 2 — readiness probe, issued only after echo is off.
        ready_sentinel = f"__K8S_READY_{secrets.token_urlsafe(16)}__"
        await ws.send(
            self.codec.encode(
                Channel.STDIN,
                f"printf '%s\\n' '{ready_sentinel}'\n".encode(),
            )
        )
        await self._await_sentinel(ws, ready_sentinel.encode())
        logger.debug("K8sShellInit — shell ready")

    async def _drain_banner(self, ws: ClientConnection) -> None:
        """Drain frames until idle, capped by :attr:`banner_ceiling`."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.banner_ceiling
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.debug(
                    "K8sShellInit banner-drain hit banner_ceiling=%.2fs",
                    self.banner_ceiling,
                )
                return
            try:
                frame = await asyncio.wait_for(
                    ws.recv(), timeout=min(self.banner_timeout, remaining)
                )
            except TimeoutError:
                return
            if isinstance(frame, str):
                continue
            channel, payload = self.codec.decode(frame)
            if channel is Channel.ERROR and payload:
                raise PodClientError(f"K8s exec error on init: {payload!r}")
            logger.debug(
                "K8sShellInit banner: ch=%s, %d bytes", channel.name, len(payload)
            )

    async def _await_sentinel(self, ws: ClientConnection, sentinel: bytes) -> None:
        """Accumulate stdout/stderr frames until *sentinel* is seen.

        Uses a rolling suffix check (O(n) total) rather than a full
        ``in`` scan on the growing buffer (which would be O(n²)).

        Enforces :data:`SENTINEL_MAX_BYTES` to prevent OOM on misbehaving
        kubelets.
        """
        # Keep only the tail needed for cross-frame boundary detection.
        sentinel_len = len(sentinel)
        tail = bytearray()
        total_bytes = 0

        while True:
            if total_bytes > SENTINEL_MAX_BYTES:
                raise PodClientError(
                    f"K8sShellInit: accumulated {total_bytes} bytes "
                    f"without observing sentinel {sentinel!r} — "
                    f"limit is {SENTINEL_MAX_BYTES} bytes"
                )
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=self.ready_timeout)
            except TimeoutError as exc:
                raise PodClientError(
                    f"K8sShellInit: sentinel {sentinel!r} not observed "
                    f"within {self.ready_timeout}s"
                ) from exc
            if isinstance(frame, str):
                continue
            channel, payload = self.codec.decode(frame)
            if channel is Channel.ERROR and payload:
                raise PodClientError(f"K8s exec error during init: {payload!r}")
            if channel in (Channel.STDOUT, Channel.STDERR):
                tail.extend(payload)
                total_bytes += len(payload)
                # Only keep the suffix needed to detect cross-frame sentinels.
                if len(tail) > sentinel_len * 2:
                    tail = tail[-(sentinel_len * 2) :]
                if sentinel in tail:
                    return


# ── NamespaceDetector ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class IdentityNamespaceDetector:
    """K8s default — the namespace is embedded in the URL / identity."""

    async def detect(self, ws: ClientConnection, identity: PodIdentity) -> str:
        if identity.namespace:
            return identity.namespace
        raise NamespaceDetectionError(
            "Namespace not set on PodIdentity; construct it via the schema's "
            "parse() or set identity.namespace explicitly."
        )


@dataclass(frozen=True, slots=True)
class DownwardAPIFileNamespaceDetector:
    """Reads the K8s downward-API namespace file from inside the pod via the shell.

    Used by raw-PTY proxies that don't expose the K8s API.

    Note:
        This detector sends a plain-text command and reads plain-text frames.
        It is designed for use with :class:`~.codec.RawPTYCodec` providers.
        For binary-framed (K8s channel) providers, the namespace is always
        available from the identity and :class:`IdentityNamespaceDetector`
        should be used instead.
    """

    path: str = K8S_NAMESPACE_FILE

    async def detect(self, ws: ClientConnection, identity: PodIdentity) -> str:
        if identity.namespace:
            return identity.namespace

        out_sentinel, exit_sentinel = make_sentinels()
        quoted_path = shell_quote(self.path)
        cmd = (
            f"cat {quoted_path} 2>&1; __pw_rc=$?; "
            f"echo {shell_quote(out_sentinel)}; "
            f'echo "$__pw_rc"; '
            f"echo {shell_quote(exit_sentinel)}\n"
        )
        # Send as plain text — this detector is only used with RawPTYCodec.
        await ws.send(cmd)
        raw = await recv_until(ws, exit_sentinel)
        output, exit_code = parse_command_output(raw, out_sentinel, exit_sentinel)
        if exit_code != 0:
            raise NamespaceDetectionError(
                f"cat returned exit code {exit_code}: {output!r}"
            )
        namespace = output.strip()
        if not namespace:
            raise NamespaceDetectionError("Namespace file was empty")
        return namespace


# ── Transport protocol + concrete composition ─────────────────────────────────


@dataclass(frozen=True, slots=True)
class BaseTransport:
    """Concrete :class:`Transport` assembled by composition.

    All variation is expressed by choosing the components below; subclasses
    are unnecessary.
    """

    codec: FrameCodec
    authenticator: Authenticator = field(default_factory=NoAuth)
    shell_init: ShellInit = field(default_factory=NoShellInit)
    namespace_detector: NamespaceDetector = field(
        default_factory=IdentityNamespaceDetector
    )
    subprotocols: tuple[str, ...] = ()
    verify: VerifyMode = True

    def prepare_dial(self, url: str, creds: Credentials) -> DialRequest:
        req = DialRequest(
            url=url,
            subprotocols=self.subprotocols,
            verify=self.verify,
        )
        self.authenticator.apply(req, creds)
        return req


# ── Ready-made transports for the two canonical shapes ────────────────────────


def build_k8s_transport(
    *,
    tty: bool = True,
    cols: int = DEFAULT_TERMINAL_COLS,
    rows: int = 50,
    verify: VerifyMode = True,
) -> BaseTransport:
    """Native K8s exec transport: binary channel framing + bearer-header auth."""
    codec = K8sChannelCodec()
    return BaseTransport(
        codec=codec,
        authenticator=BearerHeaderAuth(),
        shell_init=K8sShellInit(codec=codec, cols=cols, rows=rows, tty=tty),
        namespace_detector=IdentityNamespaceDetector(),
        subprotocols=(K8S_EXEC_SUBPROTOCOL,),
        verify=verify,
    )


def build_raw_pty_transport(
    *,
    cols: int = DEFAULT_TERMINAL_COLS,
    banner_timeout: float = BANNER_IDLE_TIMEOUT,
    verify: VerifyMode = True,
) -> BaseTransport:
    """Raw-PTY transport for reverse-proxy providers (PlainTTY, Runflare)."""
    return BaseTransport(
        codec=RawPTYCodec(),
        authenticator=QueryTokenAuth(),
        shell_init=PTYShellInit(cols=cols, banner_timeout=banner_timeout),
        namespace_detector=DownwardAPIFileNamespaceDetector(),
        subprotocols=(),
        verify=verify,
    )
