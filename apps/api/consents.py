"""Consent register for marketing messages (ONE-052, ADR-0006 D6; Law 91/2025 on personal data).

- Only people who agreed are stored, with how/when they agreed and evidence (required).
- The address is sealed with ONE_CHANNEL_PUBLIC_KEY: the API cannot open it and does not read it back;
  only the worker sending an approved batch will (ONE-053).
- address_hash = HMAC-SHA256(ONE_CONTACT_HASH_KEY, channel:normalized address): de-duplication and the
  suppression list. Withdrawn, bounced, complained or erased addresses are never contacted again.
- Unsubscribe links carry org, consent id and an HMAC of both; no token is stored.
Nothing here sends anything.
"""
import hashlib
import hmac
import os
import re
import unicodedata
from datetime import UTC, datetime, time
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import secret_box
from sqlalchemy import text

KEY_ENV = "ONE_CONTACT_HASH_KEY"
SEAL_ENV = "ONE_CHANNEL_PUBLIC_KEY"
CHANNELS = ("email", "phone")
SOURCES = ("form", "in_person", "phone_call", "website", "import", "other")
MAX_IMPORT = 500
MAX_LIST = 500
# Review #132 L1: free-text evidence may name the person; erasure replaces it with this fixed text.
ERASED_EVIDENCE = "Đã xóa theo yêu cầu của người được ghi"
VN = ZoneInfo("Asia/Ho_Chi_Minh")
EMAIL = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
PHONE = re.compile(r"^0[35789][0-9]{8}$")


class NotConfigured(RuntimeError):
    """Hash key or channel public key missing: the register is off."""


class Invalid(ValueError):
    """The address is not a valid e-mail address or Vietnamese mobile number."""


def hash_key(env=None):
    env = os.environ if env is None else env
    value = env.get(KEY_ENV, "")
    if len(value) < 32:
        raise NotConfigured(f"{KEY_ENV} must be at least 32 characters")
    return value.encode()


def normalize(channel, address):
    """Canonical form: lower-case e-mail; phone as 0XXXXXXXXX (from +84/84/0 and separators)."""
    if not isinstance(address, str):
        raise Invalid("address")
    value = unicodedata.normalize("NFKC", address).strip()
    if channel == "email":
        value = value.lower()
        if len(value) > 254 or not EMAIL.fullmatch(value) or ".." in value:
            raise Invalid("email")
        return value
    if channel == "phone":
        digits = re.sub(r"[\s.\-()]", "", value)
        if digits.startswith("+84"):
            digits = "0" + digits[3:]
        elif digits.startswith("84") and len(digits) == 11:
            digits = "0" + digits[2:]
        if not PHONE.fullmatch(digits):
            raise Invalid("phone")
        return digits
    raise Invalid("channel")


def address_hash(channel, normalized, env=None):
    return hmac.new(hash_key(env), f"{channel}:{normalized}".encode(), hashlib.sha256).digest()


def hint(channel, normalized):
    """Masked form for screens: t***@gmail.com, 090****123."""
    if channel == "email":
        local, domain = normalized.split("@", 1)
        return f"{local[0]}***@{domain}"[:80]
    return f"{normalized[:3]}****{normalized[-3:]}"


def unsubscribe_mac(org, consent_id, env=None):
    message = f"unsubscribe:{org}:{consent_id}".encode()
    return hmac.new(hash_key(env), message, hashlib.sha256).hexdigest()[:32]


def unsubscribe_path(org, consent_id, env=None):
    """Path of the one-click unsubscribe link for one consent (ONE-053 puts it in each message)."""
    return f"/unsubscribe/{org}/{consent_id}/{unsubscribe_mac(org, consent_id, env)}"


def check_unsubscribe(org, consent_id, mac, env=None):
    try:
        expected = unsubscribe_mac(org, consent_id, env)
    except NotConfigured:
        return False
    return isinstance(mac, str) and hmac.compare_digest(expected, mac.lower())


def consent_time(day):
    """A consent date (VN calendar day) -> timestamptz at noon VN; never in the future."""
    moment = datetime.combine(day, time(12, 0), tzinfo=VN)
    now = datetime.now(UTC)
    return min(moment, now)


def clean(value, limit):
    value = unicodedata.normalize("NFC", value if isinstance(value, str) else "")
    value = "".join(" " if (ord(ch) < 32 or ch in "  \u007f") else ch for ch in value)
    return " ".join(value.split())[:limit]


def insert(conn, org, user, channel, address, label, source, consent_at, evidence, env=None):
    """Store one consent. Returns (id, hint), or (None, hint) when the address is already in the register
    (granted or suppressed). Raises Invalid / NotConfigured."""
    normalized = normalize(channel, address)
    digest = address_hash(channel, normalized, env)
    consent_id = uuid4()
    try:
        sealed, key_id = secret_box.seal(secret_box.public_key_from_env(SEAL_ENV), org, consent_id, normalized)
    except secret_box.SecretError as exc:
        raise NotConfigured("channel public key") from exc
    masked = hint(channel, normalized)
    row = conn.scalar(text("""INSERT INTO contact_consents(id, organization_id, channel, address_hash, address_sealed,
        address_key_id, address_hint, label, source, consent_at, evidence, recorded_by)
      VALUES (:id, :org, :channel, :hash, :sealed, :kid, :hint, :label, :source, :at, :evidence, :user)
      ON CONFLICT (organization_id, channel, address_hash, purpose) DO NOTHING RETURNING id"""),
                      {"id": consent_id, "org": org, "channel": channel, "hash": digest, "sealed": sealed, "kid": key_id,
                       "hint": masked, "label": clean(label, 200), "source": source, "at": consent_at,
                       "evidence": clean(evidence, 500), "user": user})
    return row, masked


def withdraw(conn, org, consent_id, via, actor=None, request=None):
    """granted -> withdrawn. True when it changed now, False when it was not granted (already suppressed)."""
    changed = conn.execute(text("""UPDATE contact_consents SET status='withdrawn', status_at=now(), status_via=:via
      WHERE id=:id AND status='granted' RETURNING id"""), {"via": via, "id": consent_id}).first() is not None
    if changed:
        audit.record(conn, org, "consent.withdraw", actor_type="user" if actor else "system", actor_id=actor,
                     target_type="contact_consent", target_id=consent_id, request=request, metadata={"via": via})
    return changed


def parse_uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None
