"""Sealed secrets for data source connections (ONE-034, ADR-0003 D5).

Public-key encryption (libsodium sealed box): the API holds only ONE_SECRETS_PUBLIC_KEY and can
seal, never open. ONE_SECRETS_PRIVATE_KEY lives only in the sync service's environment. The
organization and source ids are sealed together with the secret and checked on open, so a
ciphertext copied to another organization or source is refused.

Operator: `python -m secret_box keygen` writes a new key pair to a file only the current user can
read; put the public key in the api environment and the private key in the sync environment.
"""
import base64
import hashlib
import json
import os
import sys

from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox

MAX_SECRET_CHARS = 4096
# data_sources.secret_ciphertext CHECK allows 8192 bytes; a sealed box adds 48 bytes.
MAX_CIPHERTEXT_BYTES = 8192
SEAL_OVERHEAD = 48


class SecretError(ValueError):
    """Missing key, wrong key, tampered ciphertext or binding mismatch. Never carries the secret."""


def _decode(value, name):
    try:
        raw = base64.b64decode(value or "", validate=True)
    except (ValueError, TypeError) as exc:
        raise SecretError(f"{name} is not valid base64") from exc
    if len(raw) != 32:
        raise SecretError(f"{name} must be 32 bytes")
    return raw


def key_id(public_key_b64):
    return hashlib.sha256(_decode(public_key_b64, "public key")).hexdigest()[:16]


def public_key_from_env(name="ONE_SECRETS_PUBLIC_KEY"):
    """Public key from the environment. ONE-046: channel secrets use ONE_CHANNEL_PUBLIC_KEY, a separate
    pair whose private half lives only in the worker (ADR-0006 D3)."""
    value = os.environ.get(name)
    if not value:
        raise SecretError(f"{name} is not set")
    _decode(value, "public key")
    return value


class SecretRejected(SecretError):
    """The secret itself is unacceptable (length, characters); the caller should answer 422."""


def _body(organization_id, source_id, secret):
    return json.dumps({"o": str(organization_id), "s": str(source_id), "v": secret},
                      separators=(",", ":"), ensure_ascii=False).encode()


def check_secret(secret):
    """Raise SecretRejected unless the secret can be sealed within the stored size limit."""
    if not isinstance(secret, str) or not 1 <= len(secret) <= MAX_SECRET_CHARS:
        raise SecretRejected(f"secret must be 1 to {MAX_SECRET_CHARS} characters")
    if any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in secret):
        raise SecretRejected("secret must not contain control characters")
    # Ids are fixed-length UUIDs, so the size check does not depend on which source it is.
    if len(_body("0" * 36, "0" * 36, secret)) + SEAL_OVERHEAD > MAX_CIPHERTEXT_BYTES:
        raise SecretRejected("secret is too long once encoded")


def seal(public_key_b64, organization_id, source_id, secret):
    """Return (ciphertext, key_id) binding the secret to one organization and source."""
    check_secret(secret)
    body = _body(organization_id, source_id, secret)
    box = SealedBox(PublicKey(_decode(public_key_b64, "public key")))
    return box.encrypt(body), key_id(public_key_b64)


def open_sealed(private_key_b64, ciphertext, organization_id, source_id, expected_key_id):
    """Plaintext secret, or SecretError if the key, ciphertext or binding does not match."""
    private = PrivateKey(_decode(private_key_b64, "private key"))
    public_b64 = base64.b64encode(bytes(private.public_key)).decode()
    if key_id(public_b64) != expected_key_id:
        raise SecretError("ciphertext was sealed with another key")
    try:
        body = json.loads(SealedBox(private).decrypt(bytes(ciphertext)))
    except (CryptoError, ValueError, TypeError) as exc:
        raise SecretError("ciphertext cannot be opened") from exc
    if not isinstance(body, dict) or body.get("o") != str(organization_id) or body.get("s") != str(source_id):
        raise SecretError("ciphertext belongs to another organization or source")
    value = body.get("v")
    if not isinstance(value, str):
        raise SecretError("ciphertext has no secret")
    return value


def generate_keypair():
    private = PrivateKey.generate()
    return (base64.b64encode(bytes(private.public_key)).decode(), base64.b64encode(bytes(private)).decode())


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # keygen: data source secrets (api seals, sync opens). keygen-channel (ONE-046): outbound channel
    # secrets (api seals, worker opens). Two pairs, so one leaked private key opens only one side.
    # keygen-recipient (ONE-167): marketplace order recipients (sync seals, api opens for the owner).
    names = {"keygen": ("ONE_SECRETS", "api", "sync"), "keygen-channel": ("ONE_CHANNEL", "api", "worker"),
             "keygen-recipient": ("ONE_RECIPIENT", "sync", "api")}
    if len(argv) != 2 or argv[0] not in names:
        print("usage: python -m secret_box keygen|keygen-channel|keygen-recipient <output-file>", file=sys.stderr)
        return 2
    prefix, sealer, holder = names[argv[0]]
    public, private = generate_keypair()
    fd = os.open(argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{prefix}_PUBLIC_KEY={public}\n{prefix}_PRIVATE_KEY={private}\n")
    print(f"Key pair written to {argv[1]} (key id {key_id(public)}). "
          f"Public key: {sealer} environment. Private key: {holder} environment only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
