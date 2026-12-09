"""WordPress channel for owner-approved posts (ONE-046, ADR-0006 D2, D3).

Flow: an admin or owner picks a Marketing draft, edits title and text and optionally a publish
time -> POST /org/outbound/wordpress/prepare creates a pending `outbound.wordpress` approval ->
only an owner approves it -> the worker posts it to the organization's own WordPress site, right
away or as a scheduled (`future`) post that WordPress itself publishes at `publish_at`.

Safety rules:
- the site, user and application password are the organization's own (channel_connections); the
  password is sealed with ONE_CHANNEL_PUBLIC_KEY and only the worker holds the private key;
- before every write the worker checks that the WordPress user is not an Administrator (D3);
- text only: title and body are escaped and turned into paragraphs here, so no HTML or script
  written by a model or a person reaches the site; square brackets are escaped too, so no
  WordPress shortcode ([gallery], [embed], plugin forms) runs (review #111 M1);
- an action names the connection it was approved for; if the owner changed the site since, it is
  refused instead of posting to (or withdrawing a post on) the new site (review #111 L1);
- https on port 443 to a public address only (egress.guarded_client), no redirects followed;
- an approved schedule stays valid until publish_at (L2); a post already pushed can be taken
  back with a `withdraw` approval that sets it to draft (never deleted);
- an ambiguous failure while creating a post is checked by the post's unique slug; if the post is
  not found the action needs the owner's reconciliation and is never posted again automatically.
"""
import html
import os
import re
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import campaign
import egress
import httpx
import secret_box
from channels import RejectedDelivery, UnknownDelivery
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

ACTION_TYPE = "outbound.wordpress"
CHANNEL = "wordpress"
MAX_TITLE = 200
MAX_BODY = 20000
MAX_USERNAME = 60
MAX_SITE_URL = 200
# ADR-0006 L2: scheduling window; the approval stays valid until publish_at.
MIN_LEAD = timedelta(minutes=10)
MAX_AHEAD = timedelta(days=30)
# A post whose approved time passed this long ago (worker stopped) is not published late.
LATE_GRACE = timedelta(minutes=15)
DEFAULT_DAILY_LIMIT = 10
MAX_DAILY_LIMIT = 100
TIMEOUT_SECONDS = 20
LIST_STATUSES = "publish,future,draft,pending,private"
_LINE_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_BODY_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SITE_PATH = re.compile(r"^(?:/[A-Za-z0-9._~-]+)*$")
USERNAME = re.compile(r"^[^\x00-\x1f\x7f-\x9f  :]{1,60}$")
PUBLISH_KEYS = {"campaign", "op", "title", "body", "slug", "publish_at", "source", "connection_id"}
WITHDRAW_KEYS = {"op", "post_id", "target_action_id", "connection_id"}
# Review #111 L2: a role by another name can still administer the site; these capabilities are refused.
ADMIN_CAPABILITIES = frozenset({"manage_options", "edit_users", "create_users", "delete_users", "promote_users",
                                "list_users", "install_plugins", "activate_plugins", "edit_plugins", "delete_plugins",
                                "update_plugins", "install_themes", "switch_themes", "edit_themes", "update_core",
                                "import", "export"})
SOURCE_KEYS = {"report_id", "draft_index", "kind", "plan_item_id"}
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ConfigError(ValueError):
    """The site address or user name is not acceptable."""


def check_site(site_url, username):
    """Normalised (site_url, host, username), or ConfigError. https on 443, public name, no secrets in it."""
    if not isinstance(site_url, str) or not isinstance(username, str):
        raise ConfigError("site_url and username are required")
    site_url = site_url.strip()
    if len(site_url) > MAX_SITE_URL:
        raise ConfigError("site_url is too long")
    parts = urlsplit(site_url)
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        port = parts.port
    except ValueError:
        raise ConfigError("invalid port") from None
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        raise ConfigError("site_url must be https on port 443 without credentials")
    if parts.query or parts.fragment or "@" in parts.netloc:
        raise ConfigError("site_url must not have a query or fragment")
    if not host or "." not in host or not re.fullmatch(r"[a-z0-9.-]{3,253}", host):
        raise ConfigError("site_url needs a public host name")
    try:
        egress.public_ip(host)
    except ValueError:
        pass
    else:
        raise ConfigError("literal IP addresses are not allowed")
    path = parts.path.rstrip("/")
    if not SITE_PATH.fullmatch(path):
        raise ConfigError("invalid site path")
    username = username.strip()
    if not USERNAME.fullmatch(username):
        raise ConfigError("invalid username")
    return f"https://{host}{path}", host, username


def slugify(title):
    """ASCII slug for a Vietnamese title plus a random suffix that makes the post findable later."""
    folded = unicodedata.normalize("NFKD", title.replace("đ", "d").replace("Đ", "D"))
    ascii_text = folded.encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")[:60].strip("-") or "bai-viet"
    return f"{base}-{secrets.token_hex(3)}"


def _parse_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("publish_at must be YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def format_time(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_payload(payload):
    """Normalised payload of an outbound.wordpress action, or ValueError. Shape only, no clock."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")  # noqa: TRY004 - callers treat any shape error alike
    op = payload.get("op")
    if op == "withdraw":
        if set(payload) != WITHDRAW_KEYS:
            raise ValueError("withdraw needs op, post_id, target_action_id and connection_id")
        post_id, target = payload["post_id"], payload["target_action_id"]
        if type(post_id) is not int or not 1 <= post_id <= 2**53 or not isinstance(target, str) or not UUID.fullmatch(target):
            raise ValueError("invalid withdraw target")
        return {"op": "withdraw", "post_id": post_id, "target_action_id": target,
                "connection_id": _connection_id(payload)}
    if op != "publish" or not set(payload) <= PUBLISH_KEYS or not {"op", "title", "body", "slug", "connection_id"} <= set(payload):
        raise ValueError("publish needs op, title, body, slug and connection_id")
    title, body, slug = payload["title"], payload["body"], payload["slug"]
    if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE or _LINE_CONTROLS.search(title):
        raise ValueError("invalid title")
    if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY or _BODY_CONTROLS.search(body):
        raise ValueError("invalid body")
    if not isinstance(slug, str) or len(slug) > 80 or not SLUG.fullmatch(slug):
        raise ValueError("invalid slug")
    publish_at = payload.get("publish_at")
    if publish_at is not None:
        _parse_time(publish_at)
    source = payload.get("source")
    if source is not None and (not isinstance(source, dict) or not set(source) <= SOURCE_KEYS):
        raise ValueError("invalid source")
    # ONE-050 (ADR-0006 D5): the campaign code the post is measured by; older approvals have none.
    if "campaign" in payload and campaign.check_code(payload["campaign"]) != payload["campaign"]:
        raise ValueError("invalid campaign")
    return {"op": "publish", "title": title.strip(), "body": body, "slug": slug, "publish_at": publish_at,
            "connection_id": _connection_id(payload)}


def _connection_id(payload):
    value = payload.get("connection_id")
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError("invalid connection_id")
    return value


def publish_at(payload):
    value = payload.get("publish_at") if isinstance(payload, dict) else None
    return None if value is None else _parse_time(value)


def check_schedule(payload, now):
    """At prepare and at approval: a scheduled post must be 10 minutes to 30 days ahead."""
    moment = publish_at(payload)
    if moment is not None and not now + MIN_LEAD <= moment <= now + MAX_AHEAD:
        raise ValueError("publish_at must be 10 minutes to 30 days ahead")
    return moment


def approval_ttl_hours(payload, now):
    """ADR-0006 L2: an approval of a scheduled post stays valid until its publish time (at least 24 hours)."""
    moment = publish_at(payload)
    if moment is None:
        return 24
    return max(24.0, (moment - now).total_seconds() / 3600)


def escape_text(value):
    """HTML-escaped text with [ and ] as entities: WordPress runs no shortcode from it."""
    return html.escape(value).replace("[", "&#91;").replace("]", "&#93;")


def render_html(body):
    """Escaped paragraphs; single line breaks become <br />. Nothing from the text is markup."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body.replace("\r\n", "\n")) if p.strip()]
    return "\n".join("<p>" + "<br />\n".join(escape_text(line) for line in p.split("\n")) + "</p>" for p in paragraphs)


def daily_limit(env):
    raw = (env.get("OUTBOUND_WORDPRESS_DAILY_LIMIT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_DAILY_LIMIT
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return min(max(value, 0), MAX_DAILY_LIMIT)


# ---------------------------------------------------------------- worker side

class WordPressChannel:
    """One organization's WordPress. Ambiguous creates are looked up by slug inside send()."""

    name = CHANNEL
    supports_idempotency = False
    supports_lookup = False

    def __init__(self, engine, organization_id, private_key, *, client_factory=None, now=None):
        self.engine = engine
        self.organization_id = organization_id
        self._private_key = private_key
        self._client_factory = client_factory or (lambda host: egress.guarded_client({host}, timeout=TIMEOUT_SECONDS))
        self._now = now or (lambda: datetime.now(UTC))

    def _connection(self, execution_key, connection_id):
        with tenant_transaction(self.engine, TenantContext(self.organization_id)) as c:
            row = c.execute(text("SELECT * FROM outbound_channel_secret(:key)"), {"key": execution_key}).mappings().first()
        if row is None:
            raise RejectedDelivery("not_connected")
        if str(row["connection_id"]) != connection_id:
            raise RejectedDelivery("connection_changed")
        try:
            password = secret_box.open_sealed(self._private_key, row["secret_ciphertext"], self.organization_id,
                                              row["connection_id"], row["secret_key_id"])
            site, host, user = check_site(row["config"].get("site_url"), row["config"].get("username"))
        except (secret_box.SecretError, ConfigError, AttributeError):
            raise RejectedDelivery("secret_unavailable") from None
        return site, host, user, password

    def send(self, execution_key, payload):
        try:
            data = check_payload(payload)
        except ValueError:
            raise RejectedDelivery("invalid_payload") from None
        site, host, user, password = self._connection(execution_key, data["connection_id"])
        api = f"{site}/wp-json/wp/v2"
        with self._client_factory(host) as client:
            client.auth = httpx.BasicAuth(user, password)
            self._check_role(client, api)
            if data["op"] == "withdraw":
                return self._withdraw(client, api, data)
            return self._publish(client, api, data)

    def _check_role(self, client, api):
        """D3: the ONE user must be Author/Editor, never Administrator. Read only, before any write."""
        try:
            r = client.get(f"{api}/users/me", params={"context": "edit"})
        except httpx.HTTPError:
            raise RejectedDelivery("connect_failed") from None
        _refuse_status(r)
        try:
            me = r.json()
            roles, capabilities = me.get("roles"), me.get("capabilities")
        except (ValueError, AttributeError):
            raise RejectedDelivery("rejected") from None
        if not isinstance(roles, list) or not roles or "administrator" in roles:
            raise RejectedDelivery("role_too_broad")
        # context=edit returns the user's capabilities; a missing map is refused like an admin one.
        if not isinstance(capabilities, dict) or any(capabilities.get(c) for c in ADMIN_CAPABILITIES):
            raise RejectedDelivery("role_too_broad")

    def _publish(self, client, api, data):
        body = {"title": escape_text(data["title"]), "content": render_html(data["body"]),
                "slug": data["slug"], "status": "publish"}
        moment = publish_at(data)
        now = self._now()
        if moment is not None:
            if moment < now - LATE_GRACE:
                raise RejectedDelivery("schedule_passed")
            if moment > now + timedelta(minutes=1):
                body |= {"status": "future", "date_gmt": moment.strftime("%Y-%m-%dT%H:%M:%S")}
        try:
            r = client.post(f"{api}/posts", json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol):
            raise RejectedDelivery("connect_failed") from None
        except httpx.HTTPError:
            return self._find_by_slug(client, api, data["slug"])
        if r.status_code >= 500:
            return self._find_by_slug(client, api, data["slug"])
        _refuse_status(r)
        post_id = _post_id(r) if r.status_code == 201 else None
        return post_id or self._find_by_slug(client, api, data["slug"])

    def _find_by_slug(self, client, api, slug):
        try:
            r = client.get(f"{api}/posts", params={"slug": slug, "status": LIST_STATUSES, "context": "edit"})
            found = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            found = None
        matches = [p for p in found if isinstance(p, dict) and p.get("slug") == slug] if isinstance(found, list) else []
        if len(matches) == 1 and type(matches[0].get("id")) is int:
            return str(matches[0]["id"])
        raise UnknownDelivery()

    def _withdraw(self, client, api, data):
        url = f"{api}/posts/{data['post_id']}"
        try:
            r = client.post(url, json={"status": "draft"})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise RejectedDelivery("connect_failed") from None
        except httpx.HTTPError:
            r = None
        if r is not None and r.status_code < 500:
            if r.status_code == 404:
                raise RejectedDelivery("not_found")
            _refuse_status(r)
            if r.status_code == 200:
                return str(data["post_id"])
        # Setting draft is harmless to repeat, but check instead of guessing.
        try:
            check = client.get(url, params={"context": "edit"})
            status = check.json().get("status") if check.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            status = None
        if status == "draft":
            return str(data["post_id"])
        raise UnknownDelivery()


def _refuse_status(r):
    if 300 <= r.status_code < 400:
        raise RejectedDelivery("redirect_refused")
    if r.status_code in (401, 403):
        raise RejectedDelivery("auth_failed")
    if r.status_code == 404:
        raise RejectedDelivery("rest_unavailable")
    if r.status_code == 400:
        raise RejectedDelivery("invalid_payload")
    if 400 <= r.status_code < 500:
        raise RejectedDelivery("rejected")


def _post_id(r):
    try:
        value = r.json().get("id")
    except (ValueError, AttributeError):
        return None
    return str(value) if type(value) is int and value >= 1 else None


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("OUTBOUND_WORDPRESS_ENABLED", "0") == "1"


def private_key(env=None):
    """Worker's channel private key, or None (channel off) if missing or malformed."""
    env = os.environ if env is None else env
    value = env.get("ONE_CHANNEL_PRIVATE_KEY") or ""
    try:
        secret_box._decode(value, "private key")
    except secret_box.SecretError:
        return None
    return value
