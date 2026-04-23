"""Kubeconfig-backed bearer-token provider.

Reads ``user.token`` or ``user.tokenFile`` from a standard kubeconfig file
and returns a :data:`TokenProvider` that re-reads the file on every
invocation so rotated tokens (e.g. projected service-account tokens whose
kubelet refresh happens every hour) take effect without restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from podwrangler.auth.types import TokenProvider
from podwrangler.core.exceptions import PodConfigValidationError

logger = logging.getLogger(__name__)


def _parse_document(text: str, path: Path) -> dict[str, Any]:
    """Parse *text* as YAML (preferred) or JSON (fallback).

    PyYAML is an optional dependency; when it is not installed we still
    accept JSON kubeconfigs (kubectl emits JSON when asked).
    """
    try:
        import yaml as _yaml  # noqa: PLC0415 — optional dependency
    except ImportError:
        try:
            return json.loads(text)  # type: ignore[no-any-return]
        except json.JSONDecodeError as exc:
            raise PodConfigValidationError(
                "kubeconfig",
                str(path),
                "PyYAML not installed and file is not valid JSON — "
                "install 'pyyaml' or provide a JSON kubeconfig",
            ) from exc

    try:
        return _yaml.safe_load(text)  # type: ignore[no-any-return]
    except _yaml.YAMLError as exc:
        raise PodConfigValidationError(
            "kubeconfig", str(path), f"invalid YAML: {exc}"
        ) from exc


def _load_kubeconfig(path: Path) -> dict[str, Any]:
    """Load a kubeconfig file as a dict, raising if the shape is wrong."""
    text = path.read_text(encoding="utf-8")
    data = _parse_document(text, path)
    if not isinstance(data, dict):
        raise PodConfigValidationError(
            "kubeconfig", str(path), "top-level document must be a mapping"
        )
    return data


def _resolve_current_user(cfg: dict[str, Any], context: str | None) -> dict[str, Any]:
    """Return the ``user`` block referenced by *context* (or ``current-context``)."""
    ctx_name = context or cfg.get("current-context")
    if not ctx_name:
        raise PodConfigValidationError(
            "kubeconfig.current-context",
            None,
            "no context specified and no current-context set",
        )

    contexts = {
        c["name"]: c.get("context") or {}
        for c in (cfg.get("contexts") or [])
        if isinstance(c, dict) and "name" in c
    }
    ctx = contexts.get(ctx_name)
    if ctx is None:
        raise PodConfigValidationError(
            "kubeconfig.context",
            ctx_name,
            f"context not found; available: {sorted(contexts)}",
        )

    user_name = ctx.get("user")
    if not user_name:
        raise PodConfigValidationError(
            "kubeconfig.context.user",
            ctx_name,
            f"context {ctx_name!r} has no 'user' field",
        )

    users = {
        u["name"]: u.get("user") or {}
        for u in (cfg.get("users") or [])
        if isinstance(u, dict) and "name" in u
    }
    user = users.get(user_name)
    if user is None:
        raise PodConfigValidationError(
            "kubeconfig.user",
            user_name,
            f"user not found; available: {sorted(users)}",
        )
    return user


def kubeconfig_token_provider(
    path: str | os.PathLike[str] = "~/.kube/config",
    *,
    context: str | None = None,
) -> TokenProvider:
    """Return a token provider that reads a bearer token from a kubeconfig.

    Supports both ``user.token`` (inline) and ``user.tokenFile`` (path
    re-read on every call — suitable for in-cluster service-account tokens
    that the kubelet rotates).

    Note:
        The kubeconfig itself is re-read on every provider invocation so
        ``tokenFile`` rotations take effect without restart.  This is
        intentionally uncached; pair with a session-level cache if you need
        to amortise the I/O cost.

    Raises:
        PodConfigValidationError: if the kubeconfig does not contain a
            usable token / tokenFile for the selected user.
    """
    kcfg_path = Path(path).expanduser()

    async def _provider() -> SecretStr:
        logger.debug("Loading kubeconfig from %s", kcfg_path)
        cfg = await asyncio.to_thread(_load_kubeconfig, kcfg_path)
        user = _resolve_current_user(cfg, context)

        if user.get("token"):
            return SecretStr(str(user["token"]))

        token_file = user.get("tokenFile")
        if token_file:
            token_path = Path(str(token_file)).expanduser()
            token = await asyncio.to_thread(
                token_path.read_text, encoding="utf-8"
            )
            return SecretStr(token.strip())

        raise PodConfigValidationError(
            "kubeconfig.user",
            None,
            "user has neither 'token' nor 'tokenFile' — "
            "use exec_plugin_token_provider() instead",
        )

    return _provider
