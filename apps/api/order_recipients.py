"""ONE-167: the recipient of a marketplace order (name, phone, address as the export showed them).

The sync service seals it with ONE_RECIPIENT_PUBLIC_KEY (sync.write_recipient). Only this module opens it, with
ONE_RECIPIENT_PRIVATE_KEY from the API environment: one order at a time, for the owner, audited by the caller and capped
at VIEWS_PER_DAY per user. An erased recipient keeps its row as a marker (erased_at) so the sync never brings it back.
This key pair is separate from data source secrets (ONE_SECRETS_*) and channel secrets (ONE_CHANNEL_*): the API still
cannot open those. Nothing here is ever given to a model.
"""
import json
import os

import secret_box
from sqlalchemy import text

KEY_ENV = "ONE_RECIPIENT_PRIVATE_KEY"
LIMITS = (("name", 100), ("phone", 30), ("address", 500))
VIEWS_PER_DAY = 100


class NotFound(LookupError):
    """No recipient kept for this order (none in the file, erased, or not this organization's)."""


class Unavailable(RuntimeError):
    """The private key is missing or does not open this recipient."""


def row(conn, order_id):
    found = conn.execute(text("""SELECT r.sealed, r.key_id, o.external_id FROM biz_order_recipients r
      JOIN biz_orders o ON o.organization_id = r.organization_id AND o.id = r.order_id
      WHERE r.order_id = :id AND r.erased_at IS NULL"""),
                         {"id": order_id}).mappings().first()
    if found is None:
        raise NotFound(str(order_id))
    return found


def open_one(conn, org, order_id, env=None):
    """(order external id, {name, phone, address}) of one order of the connection's tenant."""
    found = row(conn, order_id)
    key = (os.environ if env is None else env).get(KEY_ENV) or ""
    try:
        body = json.loads(secret_box.open_sealed(key, found["sealed"], org, order_id, found["key_id"]))
    except (secret_box.SecretError, ValueError) as exc:
        raise Unavailable("recipient cannot be opened") from exc
    if not isinstance(body, dict):
        raise Unavailable("recipient cannot be opened")
    return found["external_id"], {k: str(body.get(k) or "")[:limit] for k, limit in LIMITS}


def views_left(conn, user_id):
    """How many more recipients this user may open in the next 24 hours (counted from the audit log)."""
    seen = conn.scalar(text("""SELECT count(*) FROM audit_events WHERE action = 'order.recipient_view'
      AND actor_id = :u AND created_at > now() - interval '24 hours'"""), {"u": user_id})
    return VIEWS_PER_DAY - int(seen or 0)


def erase(conn, order_id):
    """Drop the sealed body; the row stays as a marker so uploading the same file again does not restore it."""
    row(conn, order_id)
    conn.execute(text("""UPDATE biz_order_recipients SET sealed = NULL, key_id = NULL, erased_at = now()
      WHERE order_id = :id AND erased_at IS NULL"""), {"id": order_id})
