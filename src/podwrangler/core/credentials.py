"""Provider-agnostic authentication material.

Credentials are a *value object*: immutable, opaque to URL shape, and
consumed only by the :class:`~podwrangler.providers.transport.Authenticator`
at dial time.  They never appear in a stored URL.

Secrets are wrapped in :class:`~pydantic.SecretStr`, which redacts them
automatically in ``repr``/``str``/``model_dump_json`` output.
"""

from __future__ import annotations

import hashlib

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Credentials(BaseModel):
    """Authentication material for any provider.

    Only the fields relevant to the chosen transport need to be populated:

    * ``bearer_token`` — used by :class:`BearerHeaderAuth`.
    * ``query_token``  — baked into the URL by a :class:`SchemaMapping`.
    * ``client_cert`` / ``client_key`` / ``ca_cert`` — mTLS material.
    * ``headers``      — arbitrary per-vendor headers applied by
      :class:`CustomHeadersAuth`.

    Note:
        ``client_cert`` and ``ca_cert`` are public PEM material and stored
        as plain :class:`str`.  Only the private key (``client_key``) is
        wrapped in :class:`SecretStr`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    bearer_token: SecretStr | None = None
    query_token: SecretStr | None = None
    client_cert: str | None = None
    client_key: SecretStr | None = None
    ca_cert: str | None = None
    headers: dict[str, SecretStr] = Field(default_factory=dict)

    def fingerprint(self) -> str:
        """Return a deterministic SHA-256 fingerprint of the secret material.

        Useful as a session-pool key without exposing the underlying secrets.
        The fingerprint is stable across runs and invariant under dict
        insertion order.
        """
        hasher = hashlib.sha256()

        def feed(label: str, value: str | None) -> None:
            hasher.update(label.encode("utf-8"))
            hasher.update(b"\x00")
            hasher.update((value or "").encode("utf-8"))
            hasher.update(b"\x1e")

        feed("bearer_token", self.bearer_token.get_secret_value() if self.bearer_token else None)
        feed("query_token", self.query_token.get_secret_value() if self.query_token else None)
        feed("client_cert", self.client_cert)
        feed("client_key", self.client_key.get_secret_value() if self.client_key else None)
        feed("ca_cert", self.ca_cert)
        for key in sorted(self.headers):
            feed(f"header:{key}", self.headers[key].get_secret_value())

        return hasher.hexdigest()
