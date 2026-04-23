"""Auth-layer type aliases."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pydantic import SecretStr

__all__ = ["TokenProvider"]

#: Async callable that returns a fresh bearer token on every call.
type TokenProvider = Callable[[], Awaitable[SecretStr]]
