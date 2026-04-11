"""Thin httpx wrapper around the PodWrangler REST API."""

from __future__ import annotations

from typing import Any

import httpx

from .config import get_api_key, get_api_url

_TIMEOUT = 60.0


def _headers() -> dict[str, str]:
    key = get_api_key()
    if key:
        return {"Authorization": f"Bearer {key}"}
    return {}


def _client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, headers=_headers(), timeout=_TIMEOUT)


# ── helpers ───────────────────────────────────────────────────────────────────


def _raise(resp: httpx.Response) -> httpx.Response:
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", exc.response.text)
        except Exception:
            detail = exc.response.text
        raise RuntimeError(detail) from exc
    return resp


# ── Pod operations ────────────────────────────────────────────────────────────


def list_pods(base_url: str | None = None) -> list[dict]:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.get("/api/v1/pods/")).json()


def get_pod(alias: str, base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.get(f"/api/v1/pods/{alias}")).json()


def create_pod(payload: dict[str, Any], base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.post("/api/v1/pods/", json=payload)).json()


def update_pod(alias: str, payload: dict[str, Any], base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.patch(f"/api/v1/pods/{alias}", json=payload)).json()


def get_pod_url(alias: str, base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.get(f"/api/v1/pods/{alias}/url")).json()


def delete_pod(alias: str, base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.delete(f"/api/v1/pods/{alias}")).json()


# ── Command operations ────────────────────────────────────────────────────────


def exec_pod(
    alias: str,
    command: str,
    timeout: float = 60.0,
    check: bool = False,
    base_url: str | None = None,
) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(
            c.post(
                f"/api/v1/pods/{alias}/exec",
                json={"command": command, "timeout": timeout, "check": check},
                timeout=timeout + 5,
            )
        ).json()


def exec_multi(
    aliases: list[str],
    command: str,
    timeout: float = 60.0,
    check: bool = False,
    base_url: str | None = None,
) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(
            c.post(
                "/api/v1/exec",
                json={"aliases": aliases, "command": command, "timeout": timeout, "check": check},
                timeout=timeout + 5,
            )
        ).json()


def list_commands(alias: str | None = None, base_url: str | None = None) -> list[dict]:
    url = base_url or get_api_url()
    with _client(url) as c:
        if alias:
            return _raise(c.get(f"/api/v1/pods/{alias}/commands")).json()
        return _raise(c.get("/api/v1/commands")).json()


# ── Health ────────────────────────────────────────────────────────────────────


def health(base_url: str | None = None) -> dict:
    url = base_url or get_api_url()
    with _client(url) as c:
        return _raise(c.get("/health")).json()
