"""Owner-approved Messenger replies (ONE-066 PR1, ADR-0006 D2, D3, D7).

Flow: the Customer Care agent drafts a reply to a Messenger conversation waiting for the Page (read by the
facebook_messenger source) -> an admin or owner edits it -> POST /org/outbound/messenger/prepare creates a
pending `outbound.facebook_message` approval -> only an owner approves it -> the worker sends it through
the Page's posting connection (channel `facebook_page`) with the Send API.

Safety rules:
- only a reply to a person who wrote first, inside Messenger's standard 24-hour window from that person's
  last message (`messaging_type=RESPONSE`); the approval expires when the window closes, and the worker
  checks the window again from the latest synced conversation just before sending. No message tags, no
  marketing: a promotional message needs the person's consent (Decree 91/2020), which this flow never has;
- the payload names the conversation row, never the person's id: the worker reads the PSID from
  biz_conversations, so the id is not in approvals, audit or the web;
- the conversation must come from a source of the same Page as the posting connection; an action names
  the connection it was approved for, and a changed connection is refused;
- plain text only, at most 2,000 characters (Messenger's limit for one text message);
- the channel is off unless OUTBOUND_MESSENGER_ENABLED=1 (separate from Facebook posts) and has its own
  daily limit OUTBOUND_MESSENGER_DAILY_LIMIT;
- an ambiguous failure (lost answer, 5xx) is never re-sent: the owner checks Messenger and reconciles.
"""
import os
import re
import secrets
from datetime import timedelta

import facebook_messenger
import httpx
from channels import RejectedDelivery, UnknownDelivery
from sqlalchemy import text

ACTION_TYPE = "outbound.facebook_message"
CHANNEL = "facebook_page"
MAX_MESSAGE = 2000
WINDOW = facebook_messenger.WINDOW
# The owner needs a moment to approve and the worker a moment to send: no prepare this close to the end.
MIN_LEFT = timedelta(minutes=10)
DEFAULT_DAILY_LIMIT = 50
MAX_DAILY_LIMIT = 200
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NONCE = re.compile(r"^[0-9a-f]{8}$")
MESSAGE_ID = re.compile(r"^[A-Za-z0-9_.:=+/-]{1,300}$")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
KEYS = {"op", "conversation_id", "message", "connection_id", "nonce", "source"}
SOURCE_KEYS = {"report_id", "draft_index", "kind"}
# Send API error codes: 551 the person is unavailable; 10 + subcode 2018278 outside the messaging window.
UNAVAILABLE_CODES = {551}
WINDOW_SUBCODES = {2018278, 2018108}


def new_nonce():
    return secrets.token_hex(4)


def _uuid(payload, key):
    value = payload.get(key)
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError(f"invalid {key}")
    return value


def check_payload(payload):
    """Normalised payload of an outbound.facebook_message action, or ValueError. Shape only, no clock."""
    if not isinstance(payload, dict) or payload.get("op") != "message" or not set(payload) <= KEYS \
            or not {"op", "conversation_id", "message", "connection_id", "nonce"} <= set(payload):
        raise ValueError("message needs op, conversation_id, message, connection_id and nonce")
    message = payload["message"]
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE or _CONTROLS.search(message):
        raise ValueError("invalid message")
    if not isinstance(payload["nonce"], str) or not NONCE.fullmatch(payload["nonce"]):
        raise ValueError("invalid nonce")
    source = payload.get("source")
    if source is not None and (not isinstance(source, dict) or not set(source) <= SOURCE_KEYS):
        raise ValueError("invalid source")
    return {"op": "message", "conversation_id": _uuid(payload, "conversation_id"), "message": message,
            "connection_id": _uuid(payload, "connection_id"), "nonce": payload["nonce"]}


def window_closes(last_customer_at):
    return last_customer_at + WINDOW


def approval_ttl_hours(last_customer_at, now):
    """The approval lives until the window closes, minus the margin the worker needs."""
    return max(0.0, (window_closes(last_customer_at) - MIN_LEFT / 2 - now).total_seconds() / 3600)


def daily_limit(env):
    raw = (env.get("OUTBOUND_MESSENGER_DAILY_LIMIT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_DAILY_LIMIT
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return min(max(value, 0), MAX_DAILY_LIMIT)


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("OUTBOUND_MESSENGER_ENABLED", "0") == "1"


# Review #156 L1: last_page_at only moves on the next sync, so until then these say the Page has answered
# (or is about to). SQL fragments over a biz_conversations row aliased `c`.
LIVE_SOURCE = "d.kind = 'facebook_messenger' AND d.deleted_at IS NULL"
REPLIED = f"""EXISTS (SELECT 1 FROM outbound_actions o JOIN approvals ap ON ap.id = o.approval_id
    WHERE ap.action_type = '{ACTION_TYPE}' AND ap.action_payload->>'conversation_id' = c.id::text
      AND o.status <> 'failed' AND o.created_at >= c.last_customer_at)"""
PENDING = f"""EXISTS (SELECT 1 FROM approvals ap WHERE ap.action_type = '{ACTION_TYPE}'
    AND ap.status = 'pending' AND ap.expires_at > now() AND ap.action_payload->>'conversation_id' = c.id::text)"""


def lock(conn, conversation_id):
    """Serialise prepare/approve of one conversation so two replies cannot both pass the checks."""
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('messenger-reply:' || :id, 0))"),
                 {"id": conversation_id})


def conversation(conn, conversation_id):
    """The conversation with the Page id of its live source, or None. Current tenant only (RLS).
    `replied`: a reply not failed since the customer's last message; `pending`: a reply waiting for approval."""
    return conn.execute(text(f"""SELECT c.id, c.customer_ref, c.last_customer_at, c.last_page_at,
        d.config->>'page_id' AS page_id, {REPLIED} AS replied, {PENDING} AS pending
      FROM biz_conversations c JOIN data_sources d ON d.id = c.source_id
      WHERE c.id = :id AND {LIVE_SOURCE}"""),
      {"id": conversation_id}).mappings().first()


# ---------------------------------------------------------------- worker side

def _codes(response):
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None, None
    if not isinstance(error, dict):
        return None, None
    code, sub = error.get("code"), error.get("error_subcode")
    return (code if type(code) is int else None), (sub if type(sub) is int else None)


def send(client, page_id, row, data, now, refuse):
    """POST one text message to the conversation's person. `row` comes from conversation() just before;
    `refuse` raises RejectedDelivery for a definite Graph refusal (outbound_facebook._refuse)."""
    if row is None:
        raise RejectedDelivery("not_found")
    if row["page_id"] != page_id:
        raise RejectedDelivery("connection_changed")
    if now >= window_closes(row["last_customer_at"]):
        raise RejectedDelivery("window_closed")
    psid = facebook_messenger.check_psid(row["customer_ref"])
    if psid is None:
        raise RejectedDelivery("not_found")
    body = {"recipient": {"id": psid}, "messaging_type": "RESPONSE", "message": {"text": data["message"]}}
    try:
        r = client.post(f"{_graph()}/{page_id}/messages", json=body)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol):
        raise RejectedDelivery("connect_failed") from None
    except httpx.HTTPError:
        raise UnknownDelivery() from None
    if r.status_code >= 500:
        raise UnknownDelivery()
    if r.status_code != 200:
        code, sub = _codes(r)
        if code in UNAVAILABLE_CODES:
            raise RejectedDelivery("recipient_refused")
        if sub in WINDOW_SUBCODES:
            raise RejectedDelivery("window_closed")
        refuse(r)
        raise RejectedDelivery("rejected")
    try:
        answer = r.json()
        message_id, recipient = answer.get("message_id"), answer.get("recipient_id")
    except (ValueError, AttributeError):
        raise UnknownDelivery() from None
    if not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id) or recipient != psid:
        raise UnknownDelivery()
    return message_id


def _graph():
    from outbound_facebook import GRAPH  # same Graph version as posts
    return GRAPH
