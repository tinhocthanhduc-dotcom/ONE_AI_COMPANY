"""KiotViet connector for the sync service (ONE-048, ADR-0006 D4, ADR-0003 D3).

Reads, never writes: products, stock per branch, customers (code and name only), invoices of the
last 90 days with their lines, and customer debt. The customer creates a KiotViet API connection
(client id and secret) and gives it to ONE; the pair is sealed (ADR-0003 D5) and opened only here.

KiotViet's API keys are not read-only (issue #107 L1): the same key could create orders or change
prices. So this module makes exactly one POST, to the token endpoint, and every other request is a
GET built here; no other method can be sent through the client it returns.

Proof of control: holding a working client id and secret of the shop is the proof (a stranger who
types the shop name gets no token), so a successful read returns the source's own verify code.
"""
import json
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import egress
import httpx

TOKEN_URL = "https://id.kiotviet.vn/connect/token"
API = "https://public.kiotapi.com"
HOSTS = frozenset({"id.kiotviet.vn", "public.kiotapi.com"})
RETAILER = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
CREDENTIALS = re.compile(r"^([A-Za-z0-9-]{8,100}):([A-Za-z0-9._~+/=-]{8,200})$")
PAGE = 100
MAX_ROWS = 50_000
ORDER_DAYS = 90
VN = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_RESPONSE_BYTES = 10_000_000
# KiotViet allows 5,000 GET per hour per shop; one run reads at most MAX_ROWS / PAGE pages.
ENTITIES = ("products", "inventory", "customers", "orders", "receivables")


class KiotVietError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_retailer(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if RETAILER.fullmatch(value) else None


def split_credentials(secret):
    match = CREDENTIALS.fullmatch(secret or "")
    if match is None:
        raise KiotVietError("secret_error")
    return match.group(1), match.group(2)


def _json(response):
    raw = b""
    for chunk in response.iter_bytes():
        raw += chunk
        if len(raw) > MAX_RESPONSE_BYTES:
            raise KiotVietError("response_too_large")
    try:
        return json.loads(raw)
    except ValueError:
        raise KiotVietError("provider_error") from None


def get_token(client, client_id, client_secret):
    data = {"scopes": "PublicApi.Access", "grant_type": "client_credentials",
            "client_id": client_id, "client_secret": client_secret}
    with client.stream("POST", TOKEN_URL, data=data) as response:
        if response.status_code in (400, 401, 403):
            raise KiotVietError("provider_auth_failed")
        if response.status_code == 429 or response.status_code >= 500:
            raise KiotVietError("provider_unavailable")
        if response.status_code != 200:
            raise KiotVietError("provider_error")
        body = _json(response)
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise KiotVietError("provider_auth_failed")
    return token


class Reader:
    """GET-only access to one shop with a bearer token."""

    def __init__(self, client, retailer, token):
        self._client, self._headers = client, {"Retailer": retailer, "Authorization": f"Bearer {token}"}

    def page(self, path, params):
        with self._client.stream("GET", f"{API}{path}", params=params, headers=self._headers) as response:
            if response.status_code in (401, 403):
                raise KiotVietError("no_access")
            if response.status_code == 429 or response.status_code >= 500:
                raise KiotVietError("provider_unavailable")
            if response.status_code != 200:
                raise KiotVietError("provider_error")
            body = _json(response)
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise KiotVietError("provider_error")
        return data

    def all(self, path, params=None):
        items = []
        while len(items) < MAX_ROWS:
            page = self.page(path, {**(params or {}), "pageSize": PAGE, "currentItem": len(items)})
            items.extend(page)
            if len(page) < PAGE:
                break
        if len(items) > MAX_ROWS:
            raise KiotVietError("too_many_rows")
        return items


def _id(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        return value
    return None


def _money(value):
    """Whole đồng; KiotViet sends numbers that may carry .0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def vn_timestamp(value):
    """KiotViet time as VN local 'YYYY-MM-DD HH:MM:SS'. Without a zone it is already VN time; with Z
    or an offset it is converted (#115 L4)."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?", value)
    if match is None:
        return None
    if match.group(3) is None:
        return f"{match.group(1)} {match.group(2)}"
    zone = "+00:00" if match.group(3) == "Z" else match.group(3)
    try:
        moment = datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}{zone}")
    except ValueError:
        return None
    return moment.astimezone(VN).strftime("%Y-%m-%d %H:%M:%S")


def product_rows(items):
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        active = item.get("isActive")
        rows.append({"external_id": _id(item.get("id")), "code": item.get("code"), "name": item.get("fullName") or item.get("name"),
                     "category": item.get("categoryName"), "unit": item.get("unit"), "price": _money(item.get("basePrice")),
                     "status": None if not isinstance(active, bool) else ("active" if active else "inactive")})
    return rows


def inventory_rows(items, now):
    rows = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("inventories"), list):
            continue
        for stock in item["inventories"]:
            if not isinstance(stock, dict):
                continue
            product, branch = _id(stock.get("productId") or item.get("id")), _id(stock.get("branchId"))
            if product is None or branch is None:
                continue
            rows.append({"external_id": f"{product}:{branch}", "product_external_id": product,
                         "warehouse": stock.get("branchName"), "quantity": _number(stock.get("onHand")),
                         "snapshot_at": now})
    return rows


def customer_rows(items):
    # Only the code and the name: no email, address or birthday (ADR-0003 point 1). ONE-099: the phone and tax code
    # go to sync only to be hashed for matching inquiries (match_keys); the numbers are not stored.
    return [{"external_id": _id(i.get("id")), "code": i.get("code"), "display_name": i.get("name"),
             "phone": i.get("contactNumber"), "tax_code": i.get("taxCode")}
            for i in items if isinstance(i, dict)]


def receivable_rows(items):
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        debt = _money(item.get("debt"))
        if debt is None or debt <= 0:
            continue
        customer = _id(item.get("id"))
        rows.append({"external_id": customer, "customer_external_id": customer, "amount": debt, "status": "open"})
    return rows


def order_rows(items):
    """Invoices; each row carries its lines under 'lines' (written by sync with the order)."""
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        order = _id(item.get("id"))
        lines = []
        for n, line in enumerate(item.get("invoiceDetails") or []):
            if not isinstance(line, dict) or order is None:
                continue
            quantity, price = _number(line.get("quantity")), _money(line.get("price"))
            total = _money(line.get("subTotal"))
            if total is None and quantity is not None and price is not None:
                total = round(quantity * price)
            lines.append({"external_id": f"{order}:{n + 1}", "order_external_id": order,
                          "product_external_id": _id(line.get("productId")), "quantity": quantity,
                          "unit_price": price, "line_total": total})
        status = item.get("statusValue")
        rows.append({"external_id": order, "ordered_at": vn_timestamp(item.get("purchaseDate")),
                     "total": _money(item.get("total")), "discount": _money(item.get("discount")),
                     "customer_external_id": _id(item.get("customerId")),
                     "status": status if isinstance(status, str) else None, "channel": "kiotviet", "lines": lines,
                     # ONE-050: the invoice note, reduced to a campaign code by sync.map_row (never stored).
                     "campaign": item.get("description")})
    return rows


def read_shop(source, secret, client, now=None):
    """(rows) for the source's entity. Raises KiotVietError."""
    retailer = check_retailer((source.get("config") or {}).get("retailer"))
    if retailer is None:
        raise KiotVietError("bad_config")
    entity = source["entity"]
    if entity not in ENTITIES:
        raise KiotVietError("bad_config")
    client_id, client_secret = split_credentials(secret)
    reader = Reader(client, retailer, get_token(client, client_id, client_secret))
    now = now or datetime.now(UTC)
    if entity == "products":
        return product_rows(reader.all("/products"))
    if entity == "inventory":
        local = (now + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")
        return inventory_rows(reader.all("/products", {"includeInventory": "true"}), local)
    if entity == "customers":
        return customer_rows(reader.all("/customers"))
    if entity == "receivables":
        return receivable_rows(reader.all("/customers"))
    start = (now + timedelta(hours=7) - timedelta(days=ORDER_DAYS)).strftime("%Y-%m-%d")
    end = (now + timedelta(hours=7) + timedelta(days=1)).strftime("%Y-%m-%d")
    return order_rows(reader.all("/invoices", {"fromPurchaseDate": start, "toPurchaseDate": end}))


def make_connector(client_factory=None, now=None):
    """Connector for sync.CONNECTORS; client_factory is for tests (default: the egress guard)."""
    def connector(source, secret):
        from sync import SourceData, SyncFailed
        if secret is None:
            raise SyncFailed("secret_error")
        try:
            factory = client_factory or (lambda: egress.guarded_client(HOSTS))
            with factory() as client:
                rows = read_shop(source, secret, client, now)
        except KiotVietError as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        # A token was granted for the shop's own key: that is the proof of control.
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
