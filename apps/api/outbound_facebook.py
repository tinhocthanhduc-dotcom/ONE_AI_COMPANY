"""Facebook Page channel for owner-approved posts (ONE-049, ADR-0006 D2, D3, decision 3).

Flow: an admin or owner picks a Marketing draft, edits the text and optionally a publish time ->
POST /org/outbound/facebook/prepare creates a pending `outbound.facebook_page` approval -> only an
owner approves it -> the worker posts it to the organization's own Facebook Page, right away or as
a scheduled post (`scheduled_publish_time`) that Facebook publishes itself.

Safety rules:
- the Page id and a Page access token from the customer's own Meta app (decision 3a) are kept in
  channel_connections; the token is sealed with ONE_CHANNEL_PUBLIC_KEY and only the worker opens it;
- before every write the worker asks Graph who the token is (`GET /me`): it must be that Page, so
  a broad user token (which could act on every Page and group of the person) is refused (D3);
- an action names the connection it was approved for; a changed connection is refused;
- plain text only (Facebook renders no HTML), at most 5,000 characters;
- https to graph.facebook.com only (egress.guarded_client), no redirects followed;
- an approved schedule stays valid until publish_at (L2); a post can be taken back with a
  `withdraw` approval, which deletes it from the Page (Facebook has no draft state);
- an ambiguous failure while creating a post is checked by reading the Page's scheduled posts or
  feed for that exact text; if exactly one is not found, the owner reconciles; never re-posted.
"""
import os
import re
import secrets
from datetime import UTC, datetime, timedelta

import campaign
import egress
import httpx
import outbound_messenger
import secret_box
from channels import RejectedDelivery, UnknownDelivery
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

ACTION_TYPE = "outbound.facebook_page"
CHANNEL = "facebook_page"
GRAPH = "https://graph.facebook.com/v25.0"
HOSTS = frozenset({"graph.facebook.com"})
MAX_MESSAGE = 5000
# Facebook accepts 10 minutes to 30 days; keep a margin for the owner's approval and the worker.
MIN_LEAD = timedelta(minutes=20)
MAX_AHEAD = timedelta(days=29)
FB_MIN_LEAD = timedelta(minutes=11)
LATE_GRACE = timedelta(minutes=15)
DEFAULT_DAILY_LIMIT = 10
MAX_DAILY_LIMIT = 50
TIMEOUT_SECONDS = 20
PAGE_ID = re.compile(r"^\d{5,25}$")
POST_ID = re.compile(r"^\d{5,25}_\d{1,25}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,500}$")
NONCE = re.compile(r"^[0-9a-f]{8}$")
PAGE_NAME = re.compile(r"^[^\x00-\x1f\x7f-\x9f<>]{1,100}$")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
PUBLISH_KEYS = {"campaign", "op", "message", "publish_at", "source", "connection_id", "nonce"}
WITHDRAW_KEYS = {"op", "post_id", "target_action_id", "connection_id"}
SOURCE_KEYS = {"report_id", "draft_index", "kind", "plan_item_id"}
# Graph error codes: 190 expired/revoked token; 10 and 200-299 missing permission; rate limits.
AUTH_CODES = {102, 190}
PERMISSION_CODES = {10, *range(200, 300)}
RATE_CODES = {4, 17, 32, 613}


class ConfigError(ValueError):
    """The Page id or token is not acceptable."""


def check_connection(page_id, token):
    page_id = page_id.strip() if isinstance(page_id, str) else ""
    token = token.strip() if isinstance(token, str) else ""
    if not PAGE_ID.fullmatch(page_id):
        raise ConfigError("page_id must be the numeric Page id")
    if not TOKEN.fullmatch(token):
        raise ConfigError("invalid access token")
    return page_id, token


def new_nonce():
    return secrets.token_hex(4)


def _parse_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("publish_at must be YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def format_time(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _uuid(payload, key):
    value = payload.get(key)
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError(f"invalid {key}")
    return value


def check_payload(payload):
    """Normalised payload of an outbound.facebook_page action, or ValueError. Shape only, no clock."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")  # noqa: TRY004 - callers treat any shape error alike
    if payload.get("op") == "withdraw":
        if set(payload) != WITHDRAW_KEYS:
            raise ValueError("withdraw needs op, post_id, target_action_id and connection_id")
        post_id = payload["post_id"]
        if not isinstance(post_id, str) or not POST_ID.fullmatch(post_id):
            raise ValueError("invalid post_id")
        return {"op": "withdraw", "post_id": post_id, "target_action_id": _uuid(payload, "target_action_id"),
                "connection_id": _uuid(payload, "connection_id")}
    if payload.get("op") != "publish" or not set(payload) <= PUBLISH_KEYS \
            or not {"op", "message", "connection_id", "nonce"} <= set(payload):
        raise ValueError("publish needs op, message, connection_id and nonce")
    message = payload["message"]
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE or _CONTROLS.search(message):
        raise ValueError("invalid message")
    if not isinstance(payload["nonce"], str) or not NONCE.fullmatch(payload["nonce"]):
        raise ValueError("invalid nonce")
    if payload.get("publish_at") is not None:
        _parse_time(payload["publish_at"])
    source = payload.get("source")
    if source is not None and (not isinstance(source, dict) or not set(source) <= SOURCE_KEYS):
        raise ValueError("invalid source")
    # ONE-050 (ADR-0006 D5): the campaign code the post is measured by; older approvals have none.
    if "campaign" in payload and campaign.check_code(payload["campaign"]) != payload["campaign"]:
        raise ValueError("invalid campaign")
    return {"op": "publish", "message": message, "publish_at": payload.get("publish_at"),
            "connection_id": _uuid(payload, "connection_id"), "nonce": payload["nonce"]}


def publish_at(payload):
    value = payload.get("publish_at") if isinstance(payload, dict) else None
    return None if value is None else _parse_time(value)


def check_schedule(payload, now):
    moment = publish_at(payload)
    if moment is not None and not now + MIN_LEAD <= moment <= now + MAX_AHEAD:
        raise ValueError("publish_at must be 20 minutes to 29 days ahead")
    return moment


def approval_ttl_hours(payload, now):
    """L2: an approval of a scheduled post stays valid until its publish time (at least 24 hours)."""
    moment = publish_at(payload)
    return 24 if moment is None else max(24.0, (moment - now).total_seconds() / 3600)


def daily_limit(env):
    raw = (env.get("OUTBOUND_FACEBOOK_DAILY_LIMIT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_DAILY_LIMIT
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return min(max(value, 0), MAX_DAILY_LIMIT)


# ---------------------------------------------------------------- worker side

def _error_code(response):
    try:
        error = response.json().get("error")
        code = error.get("code") if isinstance(error, dict) else None
    except (ValueError, AttributeError):
        return None
    return code if type(code) is int else None


def _refuse(response):
    """Raise RejectedDelivery for a definite refusal (Graph answered and did nothing)."""
    if 300 <= response.status_code < 400:
        raise RejectedDelivery("redirect_refused")
    code = _error_code(response)
    if code in AUTH_CODES or response.status_code == 401:
        raise RejectedDelivery("auth_failed")
    if code in PERMISSION_CODES or response.status_code == 403:
        raise RejectedDelivery("permission_missing")
    if code in RATE_CODES:
        raise RejectedDelivery("rate_limited")
    if response.status_code == 404:
        raise RejectedDelivery("not_found")
    if 400 <= response.status_code < 500:
        raise RejectedDelivery("rejected")


class FacebookPageChannel:
    """One organization's Facebook Page. Ambiguous creates are looked up inside send()."""

    name = CHANNEL
    supports_idempotency = False
    supports_lookup = False

    def __init__(self, engine, organization_id, private_key, *, client_factory=None, now=None, posts=True,
                 messages=False):
        # ONE-066: posts and Messenger replies share the Page connection but are switched on separately.
        self.posts, self.messages = posts, messages
        self.engine = engine
        self.organization_id = organization_id
        self._private_key = private_key
        self._client_factory = client_factory or (lambda: egress.guarded_client(HOSTS, timeout=TIMEOUT_SECONDS))
        self._now = now or (lambda: datetime.now(UTC))

    def _connection(self, execution_key, connection_id):
        with tenant_transaction(self.engine, TenantContext(self.organization_id)) as c:
            row = c.execute(text("SELECT * FROM outbound_channel_secret(:key)"), {"key": execution_key}).mappings().first()
        if row is None:
            raise RejectedDelivery("not_connected")
        if str(row["connection_id"]) != connection_id:
            raise RejectedDelivery("connection_changed")
        try:
            token = secret_box.open_sealed(self._private_key, row["secret_ciphertext"], self.organization_id,
                                           row["connection_id"], row["secret_key_id"])
            page_id, token = check_connection(row["config"].get("page_id"), token)
        except (secret_box.SecretError, ConfigError, AttributeError):
            raise RejectedDelivery("secret_unavailable") from None
        return page_id, token

    def send(self, execution_key, payload):
        messenger = isinstance(payload, dict) and payload.get("op") == "message"
        if not (self.messages if messenger else self.posts):
            raise RejectedDelivery("channel_disabled")
        try:
            data = outbound_messenger.check_payload(payload) if messenger else check_payload(payload)
        except ValueError:
            raise RejectedDelivery("invalid_payload") from None
        page_id, token = self._connection(execution_key, data["connection_id"])
        with self._client_factory() as client:
            client.headers["authorization"] = f"Bearer {token}"
            self._check_page(client, page_id)
            if messenger:
                with tenant_transaction(self.engine, TenantContext(self.organization_id)) as c:
                    row = outbound_messenger.conversation(c, data["conversation_id"])
                return outbound_messenger.send(client, page_id, row, data, self._now(), _refuse)
            if data["op"] == "withdraw":
                return self._withdraw(client, page_id, data)
            return self._publish(client, page_id, data)

    def _check_page(self, client, page_id):
        """D3: the token must be the Page's own token, not a person's token. Read only, before any write."""
        try:
            r = client.get(f"{GRAPH}/me", params={"fields": "id"})
        except httpx.HTTPError:
            raise RejectedDelivery("connect_failed") from None
        _refuse(r)
        try:
            who = r.json().get("id")
        except (ValueError, AttributeError):
            raise RejectedDelivery("rejected") from None
        if who != page_id:
            raise RejectedDelivery("token_not_page")

    def _publish(self, client, page_id, data):
        form = {"message": data["message"]}
        moment = publish_at(data)
        now = self._now()
        if moment is not None:
            if moment < now - LATE_GRACE:
                raise RejectedDelivery("schedule_passed")
            if moment >= now + FB_MIN_LEAD:
                form |= {"published": "false", "scheduled_publish_time": str(int(moment.timestamp()))}
            # Closer than Facebook's 10 minutes: post now, a few minutes early rather than late.
        started = now
        try:
            r = client.post(f"{GRAPH}/{page_id}/feed", data=form)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol):
            raise RejectedDelivery("connect_failed") from None
        except httpx.HTTPError:
            return self._find(client, page_id, data["message"], "scheduled_publish_time" in form, started)
        if r.status_code >= 500:
            return self._find(client, page_id, data["message"], "scheduled_publish_time" in form, started)
        _refuse(r)
        try:
            post_id = r.json().get("id")
        except (ValueError, AttributeError):
            post_id = None
        if isinstance(post_id, str) and POST_ID.fullmatch(post_id):
            return post_id
        return self._find(client, page_id, data["message"], "scheduled_publish_time" in form, started)

    def _find(self, client, page_id, message, scheduled, started):
        edge = "scheduled_posts" if scheduled else "feed"
        try:
            r = client.get(f"{GRAPH}/{page_id}/{edge}", params={"fields": "id,message,created_time", "limit": 25})
            items = r.json().get("data") if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            items = None
        matches = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("message") != message or not isinstance(item.get("id"), str):
                continue
            created = item.get("created_time")
            try:
                when = datetime.strptime(created, "%Y-%m-%dT%H:%M:%S%z") if isinstance(created, str) else None
            except ValueError:
                when = None
            if when is None or when >= started - timedelta(minutes=2):
                matches.append(item["id"])
        if len(matches) == 1 and POST_ID.fullmatch(matches[0]):
            return matches[0]
        raise UnknownDelivery()

    def _withdraw(self, client, page_id, data):
        # A Page post id is "<page id>_<post id>": never delete anything that is not this Page's post.
        if not data["post_id"].startswith(page_id + "_"):
            raise RejectedDelivery("connection_changed")
        url = f"{GRAPH}/{data['post_id']}"
        try:
            r = client.delete(url)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise RejectedDelivery("connect_failed") from None
        except httpx.HTTPError:
            r = None
        if r is not None and r.status_code < 500:
            _refuse(r)
            return data["post_id"]
        # Deleting twice is harmless, but check instead of guessing.
        try:
            check = client.get(url, params={"fields": "id"})
        except httpx.HTTPError:
            raise UnknownDelivery() from None
        # Graph answers code 100 both for a deleted post and for one the token can no longer read
        # (review #120 L3): only call it gone when the same token can still read this Page's posts.
        if check.status_code not in (400, 404) or _error_code(check) != 100:
            raise UnknownDelivery()
        try:
            readable = client.get(f"{GRAPH}/{page_id}/feed", params={"fields": "id", "limit": "1"})
        except httpx.HTTPError:
            raise UnknownDelivery() from None
        if readable.status_code == 200:
            return data["post_id"]
        raise UnknownDelivery()


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("OUTBOUND_FACEBOOK_ENABLED", "0") == "1"
