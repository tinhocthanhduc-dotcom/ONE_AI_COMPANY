"""Durable, redacted audit events written inside the caller's tenant transaction."""
import hashlib
import hmac
import json
import os
import re
from uuid import uuid4

from sqlalchemy import text

SENSITIVE_KEY = re.compile(r"pass|secret|token|authorization|cookie|api[_-]?key|credential|email|session", re.IGNORECASE)
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Long opaque strings (bearer tokens, keys) and common key prefixes.
SECRET_VALUE = re.compile(r"^(?:sk-|ghp_|github_pat_|xox[bp]-|Bearer\s)|^[A-Za-z0-9_\-+/=.]{32,}$")
UUID_VALUE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
REDACTED = "[REDACTED]"
MAX_METADATA = 8192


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
        if SECRET_VALUE.search(value):
            return REDACTED
        return EMAIL.sub(REDACTED, value)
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
    client = request.client.host if request is not None and request.client else None
    conn.execute(text("""INSERT INTO audit_events(id,organization_id,actor_type,actor_id,action,target_type,target_id,request_id,ip_hash,metadata)
        VALUES (:id,:org,:actor_type,:actor_id,:action,:target_type,:target_id,:request_id,:ip_hash,CAST(:metadata AS jsonb))"""),
        {"id": uuid4(), "org": organization_id, "actor_type": actor_type, "actor_id": actor_id,
         "action": action, "target_type": target_type, "target_id": target_id,
         "request_id": request_id, "ip_hash": ip_hash(client), "metadata": body})
