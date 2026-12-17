"""Platform administrator credentials (ONE-168, ADR-0008 D1): TOTP codes and the sealed TOTP secret.

TOTP is RFC 6238 (HMAC-SHA1, 30 s, 6 digits), what Google Authenticator and Authy use. The 20-byte secret is stored
only encrypted (libsodium secretbox) with ONE_PLATFORM_TOTP_KEY, which only the admin service and the operator's
`python -m platform_admin` hold; the admin id is sealed with it, so a ciphertext copied to another admin is refused.
"""
import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote
from uuid import UUID

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

STEP, DIGITS, SECRET_BYTES = 30, 6, 20
KEY_ENV = "ONE_PLATFORM_TOTP_KEY"


class PlatformAuthError(ValueError):
    """Missing or wrong key, tampered ciphertext or binding mismatch. Never carries the secret."""


def new_secret():
    return secrets.token_bytes(SECRET_BYTES)


def code_at(secret, counter):
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def matched_step(secret, code, *, now=None, window=1):
    """The 30-second step whose code this is (current step or one either side, for clock drift), else None.

    ONE-169: the step goes to platform_session_issue, which refuses a step not newer than the last one used."""
    if not isinstance(code, str) or len(code) != DIGITS or not code.isdigit():
        return None
    counter = int((time.time() if now is None else now) // STEP)
    found = None
    for d in range(-window, window + 1):  # check every step, no early exit
        if hmac.compare_digest(code_at(secret, counter + d), code) and found is None:
            found = counter + d
    return found


def verify(secret, code, *, now=None, window=1):
    """True when code matches the current 30-second step or one step either side (clock drift)."""
    return matched_step(secret, code, now=now, window=window) is not None


def otpauth_uri(secret, email, issuer="Office AI ONE"):
    label = quote(f"{issuer}:{email}")
    b32 = base64.b32encode(secret).decode().rstrip("=")
    return f"otpauth://totp/{label}?secret={b32}&issuer={quote(issuer)}&digits={DIGITS}&period={STEP}"


def key_from_env(env=None):
    raw = (env if env is not None else os.environ).get(KEY_ENV, "")
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError:
        key = b""
    if len(key) != SecretBox.KEY_SIZE:
        raise PlatformAuthError(f"{KEY_ENV} must be 32 bytes, base64")
    return key


def new_key():
    return base64.b64encode(secrets.token_bytes(SecretBox.KEY_SIZE)).decode()


def seal_secret(key, admin_id, secret):
    if len(secret) != SECRET_BYTES:
        raise PlatformAuthError("secret size")
    return bytes(SecretBox(key).encrypt(secret + UUID(str(admin_id)).bytes))


def open_secret(key, admin_id, ciphertext):
    try:
        body = SecretBox(key).decrypt(bytes(ciphertext))
    except CryptoError:
        raise PlatformAuthError("cannot open TOTP secret") from None
    if len(body) != SECRET_BYTES + 16 or not hmac.compare_digest(body[SECRET_BYTES:], UUID(str(admin_id)).bytes):
        raise PlatformAuthError("TOTP secret bound to another admin")
    return body[:SECRET_BYTES]
