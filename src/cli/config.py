"""CLI configuration — reads from env vars or ~/.podwrangler.toml."""

from __future__ import annotations

import os
import tomllib  # Python 3.11+; falls back gracefully
from pathlib import Path


def _load_toml() -> dict:
    cfg_file = Path.home() / ".podwrangler.toml"
    if cfg_file.exists():
        with cfg_file.open("rb") as f:
            return tomllib.load(f)
    return {}


_toml = _load_toml()


def get_api_url() -> str:
    """Return the base API URL, resolved from env → toml → default."""
    return os.environ.get("PODWRANGLER_API_URL") or _toml.get("api_url") or "http://127.0.0.1:8000"


def get_api_key() -> str | None:
    """Return optional API key for Authorization header."""
    return os.environ.get("PODWRANGLER_API_KEY") or _toml.get("api_key")
