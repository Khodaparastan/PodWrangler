"""Exec-plugin bearer-token provider.

Invokes a kubeconfig ``exec``-style credential helper (AWS ``aws-iam-authenticator``,
GCP ``gke-gcloud-auth-plugin``, Azure ``kubelogin``, ...) as a subprocess,
parses its :class:`ExecCredential` JSON, and caches the token in-process
until it is close to expiry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import weakref
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr

from podwrangler.auth.constants import DEFAULT_PLUGIN_TIMEOUT, EXP_SKEW_SECONDS
from podwrangler.auth.types import TokenProvider
from podwrangler.core.exceptions import PodConfigValidationError

logger = logging.getLogger(__name__)


def _parse_iso8601(value: str) -> datetime | None:
    """Parse an RFC 3339 timestamp.  Returns ``None`` on parse failure.

    A ``None`` return means the timestamp was unparseable — the caller
    should treat the token as having no expiry (cached for process lifetime).
    This is distinct from a token that intentionally has no expiry field.
    """
    try:
        normalised = value[:-1] + "+00:00" if value.endswith("Z") else value
        return datetime.fromisoformat(normalised)
    except (TypeError, ValueError):
        logger.warning(
            "Unparseable ExecCredential expirationTimestamp %r — "
            "token will be cached for process lifetime (no expiry tracking).",
            value,
        )
        return None


@dataclass(slots=True)
class _TokenCache:
    """In-process cache for a single exec-plugin token.

    A distinct :class:`asyncio.Lock` is maintained per running event loop,
    keyed in a :class:`weakref.WeakKeyDictionary` so the lock is released
    automatically when the loop is garbage-collected.  This avoids the
    classic "lock bound to a dead loop" bug seen in test suites that
    recreate the event loop between tests.
    """

    token: str | None = None
    expires_at: datetime | None = None
    _locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = field(
        default_factory=weakref.WeakKeyDictionary, init=False, repr=False
    )

    def get_fresh(self, *, skew: float = EXP_SKEW_SECONDS) -> str | None:
        """Return the cached token iff still fresh, else ``None``."""
        if self.token is None:
            return None
        if self.expires_at is None:
            # No expiry information — cache for process lifetime.
            return self.token
        if datetime.now(UTC) < self.expires_at - timedelta(seconds=skew):
            return self.token
        return None

    def get_lock(self) -> asyncio.Lock:
        """Return the per-loop :class:`asyncio.Lock`, creating it if necessary.

        Must be called from inside a running event loop.
        """
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock


def exec_plugin_token_provider(
    command: str,
    *,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    api_version: str = "client.authentication.k8s.io/v1",
    timeout: float = DEFAULT_PLUGIN_TIMEOUT,
) -> TokenProvider:
    """Return a token provider backed by a kubeconfig ``exec``-style plugin.

    The plugin is invoked as a subprocess with the standard
    ``KUBERNETES_EXEC_INFO`` environment contract.  Its stdout must contain
    a JSON ``ExecCredential`` object; ``status.token`` is returned.

    Tokens are cached in memory until ``status.expirationTimestamp`` minus
    a 30-second skew.  If the plugin returns no expiry, the token is
    cached for the lifetime of the process.

    Args:
        command:     Executable name / path of the credential plugin.
        args:        Arguments passed to the plugin.
        env:         Additional environment variables (overlaid on
                     :data:`os.environ`; caller-supplied values win).
        api_version: ``ExecCredential`` API version stamped into the
                     generated ``KUBERNETES_EXEC_INFO`` spec.
        timeout:     Wall-clock cap on one plugin invocation (seconds).

    Raises:
        PodConfigValidationError: on non-zero exit, malformed output,
            timeout, or if ``timeout`` is not positive.
    """
    if timeout <= 0:
        raise PodConfigValidationError(
            "exec_plugin.timeout", timeout, "timeout must be positive"
        )

    argv = [command, *(args or [])]
    cache = _TokenCache()

    async def _run_plugin() -> tuple[str, datetime | None]:
        merged_env = {**os.environ, **(env or {})}
        merged_env.setdefault(
            "KUBERNETES_EXEC_INFO",
            json.dumps({
                "apiVersion": api_version,
                "kind": "ExecCredential",
                "spec": {},
            }),
        )
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged_env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
        except TimeoutError as exc:
            with suppress(ProcessLookupError):
                proc.terminate()
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                with suppress(Exception):
                    await proc.wait()
            raise PodConfigValidationError(
                "exec_plugin",
                command,
                f"plugin did not complete within {timeout}s",
            ) from exc

        if proc.returncode != 0:
            raise PodConfigValidationError(
                "exec_plugin",
                command,
                f"exited {proc.returncode}: "
                f"{stderr.decode(errors='replace').strip()}",
            )

        try:
            payload = json.loads(stdout.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PodConfigValidationError(
                "exec_plugin.output",
                command,
                f"invalid ExecCredential JSON: {exc}",
            ) from exc

        try:
            status = payload["status"]
        except (KeyError, TypeError) as exc:
            raise PodConfigValidationError(
                "exec_plugin.output",
                command,
                "ExecCredential missing 'status' field",
            ) from exc

        raw_token = status.get("token") if isinstance(status, dict) else None
        if not raw_token:
            raise PodConfigValidationError(
                "exec_plugin.output",
                command,
                "ExecCredential.status.token is missing or empty — "
                "mTLS-style ExecCredentials are not supported by this provider",
            )

        exp_raw = status.get("expirationTimestamp")
        exp = _parse_iso8601(exp_raw) if isinstance(exp_raw, str) else None
        return str(raw_token), exp

    async def _provider() -> SecretStr:
        lock = cache.get_lock()
        async with lock:
            cached = cache.get_fresh()
            if cached is not None:
                return SecretStr(cached)
            logger.debug("Refreshing exec-plugin token via %r", command)
            token, exp = await _run_plugin()
            cache.token = token
            cache.expires_at = exp
            return SecretStr(token)

    return _provider
