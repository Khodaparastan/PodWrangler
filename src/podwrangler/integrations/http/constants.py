"""HTTP integration layer constants."""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "MAX_ATTR_LEN",
    "MAX_LIST_LEN",
    "PAYLOAD_ATTRS",
    "URL_SECRET_RE",
]

#: Cap on any single string attribute surfaced in an error payload.
MAX_ATTR_LEN: Final[int] = 2_000

#: Cap on list-valued attributes in an error payload.
MAX_LIST_LEN: Final[int] = 100

#: Attributes copied from exceptions into the HTTP error body.
PAYLOAD_ATTRS: Final[tuple[str, ...]] = (
    "pod_label",
    "alias",
    "available",
    "command",
    "exit_code",
    "timeout",
    "field",
    "reason",
    "url",
    "output",
)

#: Redacts sensitive query parameters from URLs before surfacing in responses.
URL_SECRET_RE: Final[re.Pattern[str]] = re.compile(
    r"([?&](?:token|access_token|apikey|api_key)=)[^&]+",
    re.IGNORECASE,
)
