"""Google Search Console connector for the sync service (ONE-047, ADR-0006 D4).

Reads search analytics (query, page, clicks, impressions, position per day) of one Search Console
property with the ONE service account (scope webmasters.readonly). The customer adds the service
account's email as a (Restricted) user of the property.

A service account that many customers grant access to must not let one organization read another's
property by typing its address. So before any data is read, the connector proves that the
organization controls the website: the verification code ONE issued for this source must be served
at https://<host>/one-verify.txt or in a `<meta name="one-verify" content="...">` tag of the home
page (a tag in the page head, which visitors' comments cannot add: WordPress escapes them). Every
failure there is the same error, verify_failed. Only one organization can hold a property (the
data_sources_live_ref index, set when the code is first found).

Requests go through egress.guarded_client: Google's token and Search Console hosts, and the
customer's own host for the code, https on 443, public addresses, no redirects.
"""
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import egress
import httpx
import sheets

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
API = "https://searchconsole.googleapis.com/webmasters/v3/sites"
HOSTS = frozenset({"oauth2.googleapis.com", "searchconsole.googleapis.com"})
PROPERTY = re.compile(r"^(?:https?://(?P<host>[a-z0-9.-]{3,253})/(?:[A-Za-z0-9._~-]+/)*|sc-domain:(?P<domain>[a-z0-9.-]{3,253}))$")
VERIFY_PATH = "/one-verify.txt"
META = re.compile(r"""<meta\s+name=["']one-verify["']\s+content=["']([A-Za-z0-9_-]{1,80})["']\s*/?>""", re.IGNORECASE)
WINDOW_DAYS = 28
# Search Console data of the last two days is not final yet.
LAG_DAYS = 2
PAGE_ROWS = 25_000
MAX_ROWS = 50_000
MAX_VERIFY_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 40_000_000
TOKENS = sheets.TokenCache(SCOPE)


class GscError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def normalise_property(value):
    """Canonical property string, or None. Url-prefix properties end with '/'."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith(("http://", "https://")) and not value.endswith("/"):
        value += "/"
    lowered = value
    if value.startswith(("http://", "https://")):
        parts = urlsplit(value)
        lowered = f"{parts.scheme}://{(parts.hostname or '').lower()}{parts.path}"
        if parts.port or parts.username or parts.password or parts.query or parts.fragment:
            return None
    elif value.lower().startswith("sc-domain:"):
        lowered = value.lower()
    match = PROPERTY.fullmatch(lowered)
    if match is None or len(lowered) > 200:
        return None
    host = match.group("host") or match.group("domain")
    # A public name with a letter top-level domain: no literal IP, no single-label internal name.
    if "." not in host or host.startswith((".", "-")) or ".." in host or not host.rsplit(".", 1)[1].isalpha():
        return None
    return lowered


def verify_hosts(prop):
    match = PROPERTY.fullmatch(prop)
    if match.group("host"):
        return [match.group("host")]
    domain = match.group("domain")
    return [domain] if domain.startswith("www.") else [domain, f"www.{domain}"]


def _read_limited(response, limit):
    chunks, size = [], 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > limit:
            break
        chunks.append(chunk)
    return b"".join(chunks)[:limit].decode("utf-8", "replace")


def find_code(host, code, client):
    """True when the code is served by the site; any error is simply 'not found'."""
    for path, check in ((VERIFY_PATH, lambda body: code in body.split()),
                        ("/", lambda body: any(m == code for m in META.findall(body)))):
        try:
            with client.stream("GET", f"https://{host}{path}") as response:
                if response.status_code != 200:
                    continue
                if check(_read_limited(response, MAX_VERIFY_BYTES)):
                    return True
        except (httpx.HTTPError, egress.EgressError):
            continue
    return False


def date_window(today=None):
    today = today or datetime.now(UTC).date()
    end = today - timedelta(days=LAG_DAYS)
    return end - timedelta(days=WINDOW_DAYS - 1), end


def external_id(day, query, page):
    digest = hashlib.sha256(f"{query}\n{page}".encode()).hexdigest()[:40]
    return f"{day}|{digest}"


def _query(client, token, prop, start, end, start_row):
    url = f"{API}/{quote(prop, safe='')}/searchAnalytics/query"
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["date", "query", "page"],
            "type": "web", "rowLimit": PAGE_ROWS, "startRow": start_row}
    with client.stream("POST", url, json=body, headers={"authorization": f"Bearer {token}"}) as response:
        if response.status_code == 429 or response.status_code >= 500:
            raise GscError("provider_unavailable")
        if response.status_code in (401, 403, 404):
            raise GscError("no_access")
        if response.status_code != 200:
            raise GscError("provider_error")
        raw = _read_limited(response, MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise GscError("response_too_large")
    try:
        rows = json.loads(raw).get("rows", [])
    except (ValueError, AttributeError):
        raise GscError("provider_error") from None
    return rows if isinstance(rows, list) else []


def to_row(item):
    """Canonical row for sync.map_row (identity mapping), or None for a malformed item."""
    if not isinstance(item, dict):
        return None
    keys = item.get("keys")
    if not isinstance(keys, list) or len(keys) != 3 or not all(isinstance(k, str) for k in keys):
        return None
    day, query, page = keys
    clicks, impressions, position = item.get("clicks"), item.get("impressions"), item.get("position")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (clicks, impressions, position)):
        return None
    return {"external_id": external_id(day, query, page), "date": day, "query": query, "page": page,
            "clicks": round(clicks), "impressions": round(impressions), "position": f"{float(position):.2f}"}


def read_property(source, account, gsc_client, site_client_factory, tokens=TOKENS, today=None):
    """(verify_value, rows). Raises GscError; verify_failed is uniform."""
    if account is None:
        raise GscError("kind_disabled")
    prop = normalise_property(source["source_ref"])
    if prop is None:
        raise GscError("verify_failed")
    code = source["verify_code"]
    verified = False
    for host in verify_hosts(prop):
        try:
            with site_client_factory(host) as site:
                if find_code(host, code, site):
                    verified = True
                    break
        except (httpx.HTTPError, egress.EgressError):
            continue
    if not verified:
        raise GscError("verify_failed")
    token = tokens.get(gsc_client, account)
    start, end = date_window(today)
    rows = []
    while len(rows) < MAX_ROWS:
        page = _query(gsc_client, token, prop, start, end, len(rows))
        rows.extend(r for r in (to_row(i) for i in page) if r is not None)
        if len(page) < PAGE_ROWS:
            break
    return code, rows[:MAX_ROWS]


def make_connector(account_loader=sheets.load_service_account, client_factory=None, site_client_factory=None,
                   tokens=TOKENS, today=None):
    """Connector for sync.CONNECTORS; factories are for tests (default: the egress guard)."""
    def connector(source, _secret):
        from sync import SourceData, SyncFailed
        try:
            account = account_loader()
            factory = client_factory or (lambda: egress.guarded_client(HOSTS))
            sites = site_client_factory or (lambda host: egress.guarded_client({host}, timeout=10.0))
            with factory() as client:
                code, rows = read_property(source, account, client, sites, tokens, today)
        except (GscError, sheets.SheetsError) as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        return SourceData(verify_value=code, rows=rows)
    return connector
