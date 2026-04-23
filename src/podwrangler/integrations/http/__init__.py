"""HTTP integration helpers.

Public entry points for mapping :class:`podwrangler.PodClientError`
subclasses onto HTTP responses, without depending on a specific web
framework.
"""

from __future__ import annotations

from .constants import MAX_ATTR_LEN, MAX_LIST_LEN, PAYLOAD_ATTRS, URL_SECRET_RE
from .status import error_payload, http_status_for

__all__ = [
    "MAX_ATTR_LEN",
    "MAX_LIST_LEN",
    "PAYLOAD_ATTRS",
    "URL_SECRET_RE",
    "error_payload",
    "http_status_for",
]
