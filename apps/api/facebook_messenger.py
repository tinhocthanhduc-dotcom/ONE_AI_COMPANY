"""Facebook Messenger read source (ONE-066 PR1, ADR-0006 D4, D7): conversations waiting for the Page's reply.

Reads, never writes:
- GET /me must answer the configured Page ID before anything else (a person's token is refused);
- GET /{page}/conversations?platform=messenger with the latest messages of each conversation, for
  conversations updated in the last CONVERSATION_DAYS days (at most MAX_CONVERSATIONS).

Kept per conversation (biz_conversations): Graph's conversation id, the customer's page-scoped id (PSID,
needed to answer; never shown, never sent to a model), when the customer and the Page last wrote, and the
customer's messages since the Page's last reply (sync masks e-mail addresses and phone numbers before
storing). The customer's name and e-mail are never kept. Attachments are not read.

The token is the Page's own (pages_messaging, pages_read_engagement, pages_manage_metadata; Meta grants
reading messages of people without a role on the Page only with Advanced Access), sealed with the source
key: only the sync service opens it. Only graph.facebook.com, token in the Authorization header (never in
a URL), no redirects (egress guard).
"""
from datetime import UTC, datetime, timedelta

import egress
import httpx
from facebook_insights import TOKEN, FacebookReadError, Reader, check_page_id

HOSTS = frozenset({"graph.facebook.com"})
CONVERSATION_DAYS = 7
PAGE_SIZE = 25
MAX_CONVERSATIONS = 200
MESSAGES_PER_CONVERSATION = 10
# Customer messages kept per conversation (the newest ones since the Page last wrote), and their total size.
MAX_PENDING = 5
MAX_MESSAGE = 2000
# Messenger's standard messaging window: a Page may answer within 24 hours of the person's last message.
WINDOW = timedelta(hours=24)
FIELDS = f"id,updated_time,messages.limit({MESSAGES_PER_CONVERSATION}){{id,created_time,from,message}}"
__all__ = ["TOKEN", "check_page_id", "make_connector", "read_page"]


def _time(value):
    """Graph answers 2026-12-09T03:04:05+0000 (or, for some fields, a UNIX timestamp)."""
    if type(value) is int and 0 < value < 2**33:
        return datetime.fromtimestamp(value, UTC)
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(UTC)
    except ValueError:
        return None


def check_psid(value):
    return value if isinstance(value, str) and value.isascii() and value.isdigit() and 5 <= len(value) <= 25 else None


def check_conversation_id(value):
    """Graph conversation ids look like t_123456789 (letters, digits, _ and - only)."""
    if not isinstance(value, str) or not 3 <= len(value) <= 200 or not value.isascii():
        return None
    return value if all(c.isalnum() or c in "_-" for c in value) else None


def conversations(reader, page_id, since):
    """Conversations updated since `since`, newest first, paged by the `after` cursor."""
    items, after = [], None
    while True:
        params = {"platform": "messenger", "fields": FIELDS, "limit": PAGE_SIZE}
        if after:
            params["after"] = after
        body = reader.get(f"{page_id}/conversations", params)
        page = body.get("data")
        if not isinstance(page, list):
            raise FacebookReadError("provider_error")
        fresh = [c for c in page if isinstance(c, dict) and (_time(c.get("updated_time")) or since) >= since]
        items.extend(fresh)
        paging = body.get("paging") if isinstance(body.get("paging"), dict) else {}
        cursors = paging.get("cursors") if isinstance(paging.get("cursors"), dict) else {}
        after = cursors.get("after")
        # Newest first: once a page holds an older conversation, the rest are older still.
        if (len(items) >= MAX_CONVERSATIONS or len(fresh) < len(page) or not page or not paging.get("next")
                or not isinstance(after, str) or len(after) > 500):
            return items[:MAX_CONVERSATIONS]


def conversation_row(page_id, conversation):
    """Canonical values of one conversation, or None when it has nothing usable from a customer."""
    external_id = check_conversation_id(conversation.get("id"))
    box = conversation.get("messages")
    messages = box.get("data") if isinstance(box, dict) else None
    if external_id is None or not isinstance(messages, list):
        return None
    customers, last_customer, last_page, texts = set(), None, None, []
    for m in messages:  # newest first
        if not isinstance(m, dict):
            continue
        sender = m.get("from") if isinstance(m.get("from"), dict) else {}
        when = _time(m.get("created_time"))
        if when is None:
            continue
        if sender.get("id") == page_id:
            last_page = max(last_page or when, when)
            continue
        psid = check_psid(sender.get("id"))
        if psid is None:
            continue
        customers.add(psid)
        last_customer = max(last_customer or when, when)
        if (last_page is None or when > last_page) and isinstance(m.get("message"), str) and m["message"].strip():
            texts.append((when, m["message"].strip()))
    # One person per conversation; anything else (a group, a changed id) is not answered from here.
    if len(customers) != 1 or last_customer is None:
        return None
    pending = [t for when, t in sorted(texts[:MAX_PENDING]) if last_page is None or when > last_page]
    message = "\n".join(pending)[-MAX_MESSAGE:] or None
    return {"external_id": external_id, "customer_ref": customers.pop(), "last_customer_at": last_customer,
            "last_page_at": last_page, "message": message}


def read_page(source, secret, client, now=None):
    page_id = check_page_id((source.get("config") or {}).get("page_id"))
    if page_id is None or source.get("entity") != "conversations":
        raise FacebookReadError("bad_config")
    reader = Reader(client, secret)
    reader.check_page(page_id)
    since = (now or datetime.now(UTC)) - timedelta(days=CONVERSATION_DAYS)
    rows = (conversation_row(page_id, c) for c in conversations(reader, page_id, since))
    return [r for r in rows if r is not None]


def make_connector(client_factory=None, now=None):
    """Connector for sync.CONNECTORS; client_factory() is for tests (default: the egress guard)."""
    def connector(source, secret):
        from sync import SourceData, SyncFailed
        if secret is None:
            raise SyncFailed("secret_error")
        try:
            factory = client_factory or (lambda: egress.guarded_client(HOSTS))
            with factory() as client:
                rows = read_page(source, secret, client, now)
        except FacebookReadError as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        # GET /me answering the configured Page with this token is the proof of control.
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
