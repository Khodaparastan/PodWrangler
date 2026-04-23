"""Typed-exception → HTTP status-code mapping for the L2 FastAPI layer.

This module is a pure helper: it has no FastAPI dependency and emits plain
:class:`http.HTTPStatus` values plus a structured error body.  L2 wires it
into a single exception handler so the mapping is defined once and stays
consistent across routes.

Typical use::

    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from podwrangler import PodClientError
    from podwrangler.integrations.http import error_payload, http_status_for

    app = FastAPI()

    @app.exception_handler(PodClientError)
    async def _podclient_handler(request: Request, exc: PodClientError):
        return JSONResponse(
            status_code=int(http_status_for(exc)),
            content=error_payload(exc),
        )

The mapping is **part of the public API** (covered by semver).

Security:
    :func:`error_payload` redacts ``token`` / ``access_token`` / ``apikey``
    / ``api_key`` query parameters from any URL it surfaces (e.g. on
    :class:`PodURLParseError`) so a 4xx body never leaks a bearer token
    through a proxy access log.  :class:`PodCommandError.output` is
    truncated but **not** content-scrubbed — the caller is responsible for
    deciding whether to expose it externally.

Status mapping notes:
    * :class:`PodCommandError` maps to **500** by default.  This is a
      judgment call: a non-zero exit code is not strictly a server fault.
      If your API semantics treat it as an unprocessable input, remap to
      422 in your own handler before delegating here.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any, Final

from podwrangler.core.exceptions import (
    NamespaceDetectionError,
    PodAuthenticationError,
    PodClientError,
    PodCommandError,
    PodCommandTimeoutError,
    PodConfigValidationError,
    PodConnectionError,
    PodNotConnectedError,
    PodNotFoundError,
    PodURLParseError,
)

from .constants import MAX_ATTR_LEN, MAX_LIST_LEN, PAYLOAD_ATTRS, URL_SECRET_RE


# Exception → HTTPStatus.  Subclass-walk order matters: lookup picks the
# first ``isinstance`` hit, so more-specific types must precede ancestors.
# PodAuthenticationError must come before PodConnectionError (its parent).
_STATUS_MAP: Final[tuple[tuple[type[PodClientError], HTTPStatus], ...]] = (
    (PodNotFoundError, HTTPStatus.NOT_FOUND),
    (PodConfigValidationError, HTTPStatus.BAD_REQUEST),
    (PodURLParseError, HTTPStatus.BAD_REQUEST),
    (PodNotConnectedError, HTTPStatus.CONFLICT),
    (NamespaceDetectionError, HTTPStatus.CONFLICT),
    (PodCommandTimeoutError, HTTPStatus.GATEWAY_TIMEOUT),
    (PodAuthenticationError, HTTPStatus.UNAUTHORIZED),
    (PodConnectionError, HTTPStatus.BAD_GATEWAY),
    (PodCommandError, HTTPStatus.INTERNAL_SERVER_ERROR),
    (PodClientError, HTTPStatus.INTERNAL_SERVER_ERROR),
)


def http_status_for(exc: BaseException) -> HTTPStatus:
    """Return the :class:`HTTPStatus` L2 should emit for *exc*.

    Unknown / non-:class:`PodClientError` exceptions map to ``500``.
    """
    for exc_type, status in _STATUS_MAP:
        if isinstance(exc, exc_type):
            return status
    return HTTPStatus.INTERNAL_SERVER_ERROR


def _redact_url(value: str) -> str:
    return URL_SECRET_RE.sub(r"\1***", value)


def _sanitise(attr: str, value: Any) -> Any:
    """Apply length caps and secret-redaction to a single payload field."""
    if attr == "url" and isinstance(value, str):
        value = _redact_url(value)
    if isinstance(value, str) and len(value) > MAX_ATTR_LEN:
        return value[:MAX_ATTR_LEN] + "…"
    if isinstance(value, (list, tuple)) and len(value) > MAX_LIST_LEN:
        return list(value[:MAX_LIST_LEN]) + [f"… ({len(value) - MAX_LIST_LEN} more)"]
    return value


def error_payload(exc: BaseException) -> dict[str, Any]:
    """Return a JSON-serialisable error body for *exc*.

    * ``url`` is redacted to strip ``token=…`` / ``access_token=…`` /
      ``apikey=…`` / ``api_key=…`` query parameters.
    * String attributes are truncated to :data:`MAX_ATTR_LEN` chars.
    * List/tuple attributes are truncated to :data:`MAX_LIST_LEN` items
      with a synthetic ``"… (N more)"`` tail entry.
    * Tokens / secrets from :class:`Credentials` never appear here because
      the exception hierarchy never stores them; callers who extend
      :class:`PodClientError` with new secret-bearing attributes must
      exclude them from :data:`PAYLOAD_ATTRS` at their own module.
    """
    body: dict[str, Any] = {
        "error": type(exc).__name__,
        "message": str(exc),
    }
    for attr in PAYLOAD_ATTRS:
        val = getattr(exc, attr, None)
        if val is None:
            continue
        body[attr] = _sanitise(attr, val)
    return body
