"""Approval of one concrete action, bound to its content hash and the current policy."""
import hashlib
import json
from uuid import uuid4

from sqlalchemy import text

OUTBOUND_CHANNELS = {"outbound.email": "email", "outbound.zalo": "zalo", "outbound.post": "post",
                     "outbound.wordpress": "wordpress", "outbound.facebook_page": "facebook_page",
                     "outbound.email_bulk": "brevo",
                     # ONE-066: Messenger replies go out through the Page's posting connection.
                     "outbound.facebook_message": "facebook_page"}


def json_size_ok(value, limit=32768):
    """Use the same UTF-8 JSON limit for API and model-proposed payloads."""
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) <= limit
    except (TypeError, ValueError):
        return False


def action_hash(action_type, payload):
    canonical = json.dumps({"action_type": action_type, "payload": payload}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ChannelHeld(Exception):
    """ONE-203: an active connected app holds this public channel (scope channels.public); ONE does not post there."""


def channel_held(conn, action_type, payload):
    """ONE-203 (ADR-0009 D2.3): True when the action would go out on a public channel an app holds. Withdrawing a post
    ONE published before stays possible (op "withdraw")."""
    channel = OUTBOUND_CHANNELS.get(action_type)
    if channel is None or (isinstance(payload, dict) and payload.get("op") == "withdraw"):
        return False
    import connected_apps  # late import: connected_apps imports cases, which may reach approvals
    return connected_apps.holds_channel(conn, channel)


def current_policy(conn):
    return conn.execute(text("SELECT id, version FROM policy_versions ORDER BY version DESC LIMIT 1")).mappings().first()


def create_approval(conn, organization_id, task_id, action_type, payload, *, requested_by_type,
                    requested_by, ttl_hours):
    """Create a pending approval. requested_by must be the real principal that proposed the action."""
    policy = current_policy(conn)
    if policy is None:
        return None
    if channel_held(conn, action_type, payload):
        raise ChannelHeld(action_type)
    return conn.execute(text("""INSERT INTO approvals(id,organization_id,task_id,action_type,action_payload,action_hash,
          policy_version_id,requested_by_type,requested_by,expires_at)
        VALUES (:id,:org,:task,:type,CAST(:payload AS jsonb),:hash,:policy,:rtype,:rby,now() + (:ttl * interval '1 hour'))
        RETURNING *"""),
        {"id": uuid4(), "org": organization_id, "task": task_id, "type": action_type,
         "payload": json.dumps(payload, ensure_ascii=False), "hash": action_hash(action_type, payload),
         "policy": policy["id"], "rtype": requested_by_type, "rby": requested_by, "ttl": ttl_hours}).mappings().one()


def is_valid(conn, approval, action_type, payload):
    """True only if approved, unexpired, content unchanged and policy still current."""
    if approval is None or approval["status"] != "approved" or approval["action_type"] != action_type:
        return False
    # Defence in depth: never trust a row that lacks a complete decision.
    if approval["decision"] != "approved" or approval["decided_by"] is None or approval["decided_at"] is None:
        return False
    if approval["action_hash"] != action_hash(action_type, payload):
        return False
    if not conn.scalar(text("SELECT :expires > now()"), {"expires": approval["expires_at"]}):
        return False
    policy = current_policy(conn)
    return policy is not None and policy["id"] == approval["policy_version_id"]


def check_approval(conn, approval_id, action_type, payload):
    approval = conn.execute(text("SELECT * FROM approvals WHERE id=:id"), {"id": approval_id}).mappings().first()
    return is_valid(conn, approval, action_type, payload)
