"""Google Business Profile reviews read source (ONE-055 PR1, ADR-0006 D4, D7).

Reads, never writes: GET accounts/{a}/locations/{l}/reviews (newest updated first, 50 a page, at most
MAX_REVIEWS) with an access token from the customer's own OAuth client and a refresh token of a
manager of the profile (scope business.manage; Google gives the Business Profile API only to an
approved Cloud project of a profile verified for 60+ days, and refuses service accounts).

Reading the location with those credentials is the proof of control: a token that cannot read the
location fails, so the source never verifies, and a verified location is bound to one organization
(source_ref = accounts/<id>/locations/<id>, data_sources_live_ref).

Kept per review: Google's review id, star rating, time, comment (masked by sync), whether the business
replied, when, and Google's moderation state of the reply. The reviewer's name and photo are never
kept. Only oauth2.googleapis.com and mybusiness.googleapis.com, token in the Authorization header,
no redirects (egress guard).
"""
import json
import re
from datetime import UTC, datetime

import egress
import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://mybusiness.googleapis.com/v4"
HOSTS = frozenset({"oauth2.googleapis.com", "mybusiness.googleapis.com"})
SCOPE = "https://www.googleapis.com/auth/business.manage"
LOCATION = re.compile(r"^accounts/([0-9]{1,30})/locations/([0-9]{1,30})$")
ACCOUNT_ID = re.compile(r"^[0-9]{1,30}$")
CLIENT_ID = re.compile(r"^[0-9]{5,30}-[a-z0-9]{10,64}\.apps\.googleusercontent\.com$")
CLIENT_SECRET = re.compile(r"^[A-Za-z0-9_-]{10,100}$")
REFRESH_TOKEN = re.compile(r"^[A-Za-z0-9/._-]{20,512}$")
ACCESS_TOKEN = re.compile(r"^[A-Za-z0-9._-]{20,4096}$")
REVIEW_ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
STARS = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5}
REPLY_STATES = frozenset({"PENDING", "APPROVED", "REJECTED"})
PAGE_SIZE = 50
MAX_REVIEWS = 1000
# Comments are cut before masking; the stored column holds 4096 characters.
MAX_COMMENT = 4000
MAX_RESPONSE_BYTES = 5_000_000


class ReviewsError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def location_ref(account_id, location_id):
    """accounts/<a>/locations/<l> from the two numeric ids, or None."""
    a = account_id.strip() if isinstance(account_id, str) else None
    loc = location_id.strip() if isinstance(location_id, str) else None
    if not a or not loc or not ACCOUNT_ID.fullmatch(a) or not ACCOUNT_ID.fullmatch(loc):
        return None
    return f"accounts/{a}/locations/{loc}"


def check_location(value):
    value = value.strip() if isinstance(value, str) else None
    return value if value and LOCATION.fullmatch(value) else None


def parse_secret(value):
    """{"client_id","client_secret","refresh_token"} from the JSON secret, or None."""
    try:
        data = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"client_id", "client_secret", "refresh_token"}:
        return None
    if not all(isinstance(v, str) for v in data.values()):
        return None
    if not (CLIENT_ID.fullmatch(data["client_id"]) and CLIENT_SECRET.fullmatch(data["client_secret"])
            and REFRESH_TOKEN.fullmatch(data["refresh_token"])):
        return None
    return data


def _read(response):
    raw = b""
    for chunk in response.iter_bytes():
        raw += chunk
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ReviewsError("response_too_large")
    return raw


def _status(code):
    if 300 <= code < 400:
        raise ReviewsError("redirect_refused")
    if code == 429 or code >= 500:
        raise ReviewsError("provider_unavailable")
    if code in (400, 401):
        raise ReviewsError("provider_auth_failed")
    if code in (403, 404):
        # 403 also while Google has not approved the project (quota 0); 404 for an unknown location.
        raise ReviewsError("no_access")
    if code != 200:
        raise ReviewsError("provider_error")


def _json(raw):
    try:
        body = json.loads(raw)
    except ValueError:
        raise ReviewsError("provider_error") from None
    if not isinstance(body, dict):
        raise ReviewsError("provider_error")
    return body


def access_token(client, creds):
    with client.stream("POST", TOKEN_URL, data={"grant_type": "refresh_token", "client_id": creds["client_id"],
                                                "client_secret": creds["client_secret"],
                                                "refresh_token": creds["refresh_token"]}) as response:
        raw = _read(response)
        code = response.status_code
    _status(code)
    body = _json(raw)
    token = body.get("access_token")
    scopes = body.get("scope")
    if not isinstance(token, str) or not ACCESS_TOKEN.fullmatch(token):
        raise ReviewsError("provider_auth_failed")
    if isinstance(scopes, str) and SCOPE not in scopes.split():
        raise ReviewsError("no_access")
    return token


def reviews(client, token, location):
    """Raw review objects, newest updated first, at most MAX_REVIEWS."""
    items, page_token = [], None
    headers = {"Authorization": f"Bearer {token}"}
    while True:
        params = {"pageSize": PAGE_SIZE, "orderBy": "updateTime desc"}
        if page_token:
            params["pageToken"] = page_token
        with client.stream("GET", f"{API}/{location}/reviews", params=params, headers=headers) as response:
            raw = _read(response)
            code = response.status_code
        _status(code)
        body = _json(raw)
        page = body.get("reviews", [])
        if not isinstance(page, list):
            raise ReviewsError("provider_error")
        items.extend(r for r in page if isinstance(r, dict))
        page_token = body.get("nextPageToken")
        if len(items) >= MAX_REVIEWS:
            return items[:MAX_REVIEWS]
        if not page or not isinstance(page_token, str) or not page_token or len(page_token) > 500:
            return items


def _time(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else None


def review_rows(location, items):
    """Rows of canonical values; a review of another location or with a bad id or rating is dropped."""
    rows = []
    for item in items:
        review_id = item.get("reviewId")
        name = item.get("name")
        rating = STARS.get(item.get("starRating"))
        when = _time(item.get("createTime"))
        if not isinstance(review_id, str) or not REVIEW_ID.fullmatch(review_id) or rating is None or when is None:
            continue
        if name is not None and name != f"{location}/reviews/{review_id}":
            continue
        comment = item.get("comment")
        comment = comment[:MAX_COMMENT] if isinstance(comment, str) and comment.strip() else None
        reply = item.get("reviewReply")
        replied = isinstance(reply, dict) and isinstance(reply.get("comment"), str) and bool(reply["comment"].strip())
        state = reply.get("reviewReplyState") if replied else None
        rows.append({"external_id": review_id, "reviewed_at": when, "rating": rating, "comment": comment,
                     "replied": replied, "replied_at": _time(reply.get("updateTime")) if replied else None,
                     "reply_state": state if state in REPLY_STATES else None})
    return rows


def read_location(source, secret, client):
    location = check_location(source.get("source_ref"))
    creds = parse_secret(secret)
    if location is None or source.get("entity") != "reviews":
        raise ReviewsError("bad_config")
    if creds is None:
        raise ReviewsError("secret_error")
    token = access_token(client, creds)
    return review_rows(location, reviews(client, token, location))


def make_connector(client_factory=None):
    """Connector for sync.CONNECTORS; client_factory() is for tests (default: the egress guard)."""
    def connector(source, secret):
        from sync import SourceData, SyncFailed
        if secret is None:
            raise SyncFailed("secret_error")
        try:
            factory = client_factory or (lambda: egress.guarded_client(HOSTS))
            with factory() as client:
                rows = read_location(source, secret, client)
        except ReviewsError as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        # Reading the location with the owner's credentials is the proof of control.
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
