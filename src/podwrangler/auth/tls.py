"""Mutual-TLS :class:`ssl.SSLContext` builders.

Two entry points are provided:

* :func:`mtls_ssl_context`          — load cert/key from files on disk.
* :func:`mtls_ssl_context_from_pem` — load cert/key from in-memory PEM bytes.

Both produce a hostname-verifying context requiring a valid peer certificate;
pass a custom CA bundle when the API server uses a private CA.
"""

from __future__ import annotations

import os
import ssl
import tempfile
from contextlib import suppress
from pathlib import Path

from pydantic import SecretStr

from podwrangler.core.exceptions import PodConfigValidationError


def _unwrap_password(value: SecretStr | str | None) -> str | None:
    if value is None:
        return None
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _require_file(label: str, path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    if not p.is_file():
        raise PodConfigValidationError(label, str(p), "file does not exist")
    return p


def mtls_ssl_context(
    *,
    certfile: str | os.PathLike[str],
    keyfile: str | os.PathLike[str],
    cafile: str | os.PathLike[str] | None = None,
    keyfile_password: SecretStr | str | None = None,
) -> ssl.SSLContext:
    """Build an :class:`ssl.SSLContext` configured for mutual TLS.

    Server-certificate verification (with hostname check) is always
    enabled.  Pass a *cafile* when the API server uses a private CA.

    Raises:
        PodConfigValidationError: if any of *certfile*, *keyfile*, or
            *cafile* (when given) does not exist.
    """
    cert_path = _require_file("mtls.certfile", certfile)
    key_path = _require_file("mtls.keyfile", keyfile)
    ca_path = _require_file("mtls.cafile", cafile) if cafile is not None else None

    ctx = ssl.create_default_context(cafile=str(ca_path) if ca_path else None)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(
        certfile=str(cert_path),
        keyfile=str(key_path),
        password=_unwrap_password(keyfile_password),
    )
    return ctx


def _best_effort_wipe(path: Path) -> None:
    """Overwrite *path* with zeros before the directory is removed.

    This is a defence-in-depth measure — on journalled or copy-on-write
    filesystems there is no guarantee the original blocks are overwritten,
    but on traditional filesystems this makes casual recovery harder.
    """
    with suppress(OSError):
        size = path.stat().st_size
        with path.open("r+b", buffering=0) as fh:
            fh.write(b"\x00" * size)
            fh.flush()
            with suppress(OSError):
                os.fsync(fh.fileno())


def mtls_ssl_context_from_pem(
    *,
    certdata: bytes,
    keydata: bytes,
    cadata: bytes | None = None,
    keyfile_password: SecretStr | str | None = None,
) -> ssl.SSLContext:
    """Build a mutual-TLS :class:`ssl.SSLContext` from in-memory PEM bytes.

    The cert/key are written to mode-``0o600`` temp files inside a
    mode-``0o700`` directory, then best-effort zero-wiped and unlinked
    before return.

    The resulting context is fully decoupled from the temporary files —
    OpenSSL reads them during ``load_cert_chain`` and retains no handle.
    """
    with tempfile.TemporaryDirectory(prefix="podwrangler-mtls-") as tmpdir:
        tmp = Path(tmpdir)
        with suppress(OSError):
            tmp.chmod(0o700)

        cert_path = tmp / "client.crt"
        key_path = tmp / "client.key"
        cert_path.write_bytes(certdata)
        key_path.write_bytes(keydata)
        with suppress(OSError):
            cert_path.chmod(0o600)
            key_path.chmod(0o600)

        # ``cadata`` accepts bytes directly — no text decode needed.
        ctx = ssl.create_default_context(cadata=cadata) if cadata else ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        try:
            ctx.load_cert_chain(
                certfile=str(cert_path),
                keyfile=str(key_path),
                password=_unwrap_password(keyfile_password),
            )
        finally:
            _best_effort_wipe(key_path)
            _best_effort_wipe(cert_path)
        return ctx
