"""Durable, redacted audit events written inside the caller's tenant transaction."""
import hashlib
import hmac
import json
import os
import re
import unicodedata
from uuid import uuid4

from client_ip import client_ip
from sqlalchemy import text

SENSITIVE_KEY = re.compile(r"pass|secret|token|authorization|cookie|api[_-]?key|credential|email|session", re.IGNORECASE)
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Secrets anywhere inside a string: known key prefixes, bearer/basic credentials,
# key=value pairs with sensitive names, and long opaque runs (no hyphen, so UUIDs survive).
SECRET_PATTERNS = (
    re.compile(r"(?:sk-|ghp_|gho_|ghs_|ghu_|github_pat_|xox[abposr]-|AKIA)[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9_\-.~+/=]+", re.IGNORECASE),
    re.compile(r"((?:pass(?:word)?|secret|token|access_token|refresh_token|api[_-]?key|session|auth|code|key)\s*[=:]\s*)[^\s&;,'\"]+", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    # Same label/separator as model_input.PASSWORD_LABEL; kept here so audit has no model imports.
    re.compile(r"((?<!\w)(?:mật\s*khẩu|mat\s*khau|password|passwd|pwd|pass|mk)(?!\w)"
               r"(?:\s+(?:là|la|is)(?!\w)\s*[=:]?\s*|\s*[=:]\s*))\S+", re.IGNORECASE),
    re.compile(r"[A-Za-z0-9_+/=]{32,}"),
)
UUID_VALUE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
REDACTED = "[REDACTED]"
MAX_METADATA = 8192


def redact_text(value):
    value = unicodedata.normalize("NFC", value)
    value = EMAIL.sub(REDACTED, value)
    for pattern in SECRET_PATTERNS:
        value = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + REDACTED, value)
    return value


def redact(value, key=""):
    if key and SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        if UUID_VALUE.match(value):
            return value
        return redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))


def ip_hash(ip):
    key = os.environ.get("AUDIT_HMAC_KEY")
    if not key or not ip:
        return None
    return hmac.new(key.encode(), ip.encode(), hashlib.sha256).hexdigest()


def record(conn, organization_id, action, *, actor_type="user", actor_id=None,
           target_type=None, target_id=None, request=None, metadata=None):
    """Insert one audit event. Must run on a connection whose tenant matches organization_id."""
    clean = redact(metadata or {})
    body = json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)
    if len(body.encode()) > MAX_METADATA:
        body = json.dumps({"truncated": True})
    request_id = getattr(getattr(request, "state", None), "request_id", None) if request else None
    client = client_ip(request) if request is not None else None
    conn.execute(text("""INSERT INTO audit_events(id,organization_id,actor_type,actor_id,action,target_type,target_id,request_id,ip_hash,metadata)
        VALUES (:id,:org,:actor_type,:actor_id,:action,:target_type,:target_id,:request_id,:ip_hash,CAST(:metadata AS jsonb))"""),
        {"id": uuid4(), "org": organization_id, "actor_type": actor_type, "actor_id": actor_id,
         "action": action, "target_type": target_type, "target_id": target_id,
         "request_id": request_id, "ip_hash": ip_hash(client), "metadata": body})
