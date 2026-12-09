"""Facebook Page read source (ONE-050 PR2, ADR-0006 D3, D4, D5): engagement of the Page's own posts.

Reads, never writes:
- GET /me must answer the configured Page ID before anything else (a person's token is refused);
- GET /{page}/published_posts for the last 90 days: reactions, comments, shares (summary counts);
- GET /{post}/insights for views (post_media_view) and clicks (post_clicks) of the newest posts.
  Meta retires metrics from time to time (post_impressions ended 15 November 2025); a metric Graph no
  longer serves is stored as unknown (NULL), never as zero.

The token is the Page's own, given by the owner for reading and sealed with the source key: only the
sync service opens it, apart from the posting token of the channel (D3). Only graph.facebook.com,
token in the Authorization header (never in a URL), no redirects (egress guard).
"""
import json
import re
from datetime import UTC, datetime, timedelta

import egress
import httpx

GRAPH = "https://graph.facebook.com/v25.0"
HOSTS = frozenset({"graph.facebook.com"})
PAGE_ID = re.compile(r"^\d{5,25}$")
POST_ID = re.compile(r"^(\d{5,25})_(\d{1,25})$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,500}$")
POST_DAYS = 90
PAGE_SIZE = 100
MAX_POSTS = 500
# Insights cost one request per post: only the newest posts get views and clicks.
MAX_INSIGHT_POSTS = 60
METRICS = ("post_media_view", "post_clicks")
MAX_RESPONSE_BYTES = 5_000_000
AUTH = {102, 190}
PERMISSION = {10, *range(200, 300)}
RATE = {4, 17, 32, 613}
POST_FIELDS = "id,created_time,shares,reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0)"


class FacebookReadError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_page_id(value):
    value = value.strip() if isinstance(value, str) else None
    return value if value and PAGE_ID.fullmatch(value) else None


def _error_code(response):
    try:
        error = response.json().get("error")
        return error.get("code") if isinstance(error, dict) else None
    except (ValueError, AttributeError):
        return None


class Reader:
    """GET-only access to one Page with its token."""

    def __init__(self, client, token):
        if not TOKEN.fullmatch(token or ""):
            raise FacebookReadError("secret_error")
        self._client, self._headers = client, {"Authorization": f"Bearer {token}"}

    def get(self, path, params=None, soft=False):
        """JSON object of one GET. soft=True returns None for a Graph 'invalid parameter' (code 100)."""
        with self._client.stream("GET", f"{GRAPH}/{path}", params=params or {}, headers=self._headers) as response:
            raw = b""
            for chunk in response.iter_bytes():
                raw += chunk
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise FacebookReadError("response_too_large")
        response = httpx.Response(response.status_code, content=raw)
        if 300 <= response.status_code < 400:
            raise FacebookReadError("redirect_refused")
        if response.status_code == 429 or response.status_code >= 500:
            raise FacebookReadError("provider_unavailable")
        if response.status_code != 200:
            code = _error_code(response)
            if code in AUTH or response.status_code == 401:
                raise FacebookReadError("provider_auth_failed")
            if code in PERMISSION:
                raise FacebookReadError("no_access")
            if code in RATE:
                raise FacebookReadError("provider_unavailable")
            if soft and code == 100:
                return None
            raise FacebookReadError("provider_error")
        try:
            body = json.loads(raw)
        except ValueError:
            raise FacebookReadError("provider_error") from None
        if not isinstance(body, dict):
            raise FacebookReadError("provider_error")
        return body

    def check_page(self, page_id):
        if self.get("me", {"fields": "id"}).get("id") != page_id:
            raise FacebookReadError("token_not_page")

    def posts(self, page_id, since):
        """The Page's published posts since `since`, newest first, paged by the `after` cursor."""
        items, after = [], None
        while True:
            params = {"fields": POST_FIELDS, "limit": PAGE_SIZE, "since": int(since.timestamp())}
            if after:
                params["after"] = after
            body = self.get(f"{page_id}/published_posts", params)
            page = body.get("data")
            if not isinstance(page, list):
                raise FacebookReadError("provider_error")
            items.extend(p for p in page if isinstance(p, dict))
            if len(items) > MAX_POSTS:
                raise FacebookReadError("too_many_rows")
            cursors = (body.get("paging") or {}).get("cursors") if isinstance(body.get("paging"), dict) else None
            nxt = (body.get("paging") or {}).get("next") if isinstance(body.get("paging"), dict) else None
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not page or not nxt or not isinstance(after, str) or len(after) > 500:
                return items

    def insights(self, post_id):
        """{metric: value or None}; a metric Graph refuses is None, never 0."""
        values = dict.fromkeys(METRICS)
        body = self.get(f"{post_id}/insights", {"metric": ",".join(METRICS), "period": "lifetime"}, soft=True)
        for item in (body or {}).get("data") or []:
            if not isinstance(item, dict) or item.get("name") not in values:
                continue
            series = item.get("values")
            value = series[0].get("value") if isinstance(series, list) and series and isinstance(series[0], dict) else None
            values[item["name"]] = value if type(value) is int and value >= 0 else None
        return values


def _count(post, key):
    """Summary total_count of reactions/comments, or shares.count; 0 when Facebook omits it (none yet)."""
    value = post.get(key)
    if not isinstance(value, dict):
        return 0
    if key == "shares":
        count = value.get("count")
    else:
        summary = value.get("summary")
        count = summary.get("total_count") if isinstance(summary, dict) else None
    return count if type(count) is int and count >= 0 else 0


def _time(value):
    """Graph times look like 2026-12-09T03:04:05+0000."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None
    return moment.astimezone(UTC)


def post_rows(reader, page_id, posts):
    rows = []
    for n, post in enumerate(posts):
        match = POST_ID.fullmatch(post.get("id") or "") if isinstance(post.get("id"), str) else None
        posted = _time(post.get("created_time"))
        if match is None or match.group(1) != page_id or posted is None:
            continue  # not this Page's post: never stored
        metrics = reader.insights(post["id"]) if n < MAX_INSIGHT_POSTS else dict.fromkeys(METRICS)
        rows.append({"external_id": post["id"], "posted_at": posted, "reactions": _count(post, "reactions"),
                     "comments": _count(post, "comments"), "shares": _count(post, "shares"),
                     "views": metrics["post_media_view"], "clicks": metrics["post_clicks"]})
    return rows


def read_page(source, secret, client, now=None):
    page_id = check_page_id((source.get("config") or {}).get("page_id"))
    if page_id is None or source.get("entity") != "post_metrics":
        raise FacebookReadError("bad_config")
    reader = Reader(client, secret)
    reader.check_page(page_id)
    since = (now or datetime.now(UTC)) - timedelta(days=POST_DAYS)
    return post_rows(reader, page_id, reader.posts(page_id, since))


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
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
