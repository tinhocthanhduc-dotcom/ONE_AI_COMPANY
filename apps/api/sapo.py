"""Sapo connector for the sync service (ONE-048 PR2, ADR-0006 D4, ADR-0003 D3).

Reads, never writes: product variants, their stock, customers (name only), and orders of the last
90 days with their lines, from a Sapo store's Admin API (https://<store>.mysapo.net/admin/...).

The customer creates a Sapo private app ("Ứng dụng riêng") for ONE and gives it read-only access
("Chỉ đọc") to Products, Orders and Customers; its API key and secret are sealed (ADR-0003 D5) and
opened only here. Unlike KiotViet, Sapo lets the owner choose read-only, so the web asks for that.
Every request is a GET built here, with HTTP Basic auth; no other method is ever sent.

Sapo has no customer debt in its API, so there is no receivables entity for it.
Proof of control: a working key of the store (a stranger who types the store name gets 401).
"""
import json
import re
from datetime import UTC, datetime, timedelta

import egress
import httpx
from kiotviet import vn_timestamp

STORE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
CREDENTIALS = re.compile(r"^([A-Za-z0-9]{16,64}):([A-Za-z0-9]{16,64})$")
DOMAIN = "mysapo.net"
PAGE = 250
MAX_ROWS = 50_000
ORDER_DAYS = 90
MAX_RESPONSE_BYTES = 20_000_000
ENTITIES = ("products", "inventory", "customers", "orders")
MONEY = re.compile(r"^\d{1,13}(?:\.\d{1,4})?$")


class SapoError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_store(value):
    """The store's sub-domain ('thanhduc' or 'thanhduc.mysapo.net'), lower case, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if value.endswith("." + DOMAIN):
        value = value[: -len(DOMAIN) - 1]
    return value if STORE.fullmatch(value) else None


def host(store):
    return f"{store}.{DOMAIN}"


def split_credentials(secret):
    match = CREDENTIALS.fullmatch(secret or "")
    if match is None:
        raise SapoError("secret_error")
    return match.group(1), match.group(2)


class Reader:
    """GET-only access to one store."""

    def __init__(self, client, store, api_key, api_secret):
        self._client, self._base = client, f"https://{host(store)}/admin"
        self._auth = httpx.BasicAuth(api_key, api_secret)

    def page(self, resource, params):
        with self._client.stream("GET", f"{self._base}/{resource}.json", params=params, auth=self._auth) as response:
            if response.status_code == 401:
                raise SapoError("provider_auth_failed")
            if response.status_code in (402, 403, 404, 423):
                raise SapoError("no_access")
            if response.status_code == 429 or response.status_code >= 500:
                raise SapoError("provider_unavailable")
            if 300 <= response.status_code < 400:
                raise SapoError("redirect_refused")
            if response.status_code != 200:
                raise SapoError("provider_error")
            raw = b""
            for chunk in response.iter_bytes():
                raw += chunk
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise SapoError("response_too_large")
        try:
            body = json.loads(raw)
        except ValueError:
            raise SapoError("provider_error") from None
        items = body.get(resource) if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise SapoError("provider_error")
        return items

    def all(self, resource, params=None):
        """Every item, in id order, paged with since_id (stable while the shop keeps selling)."""
        items, since = [], 0
        while len(items) <= MAX_ROWS:
            page = self.page(resource, {**(params or {}), "limit": PAGE, "since_id": since})
            items.extend(page)
            ids = [i.get("id") for i in page if isinstance(i, dict) and type(i.get("id")) is int]
            if len(page) < PAGE or not ids or max(ids) <= since:
                break
            since = max(ids)
        if len(items) > MAX_ROWS:
            raise SapoError("too_many_rows")
        return items


def _id(value):
    return str(value) if type(value) is int and value > 0 else None


def _money(value):
    """Whole đồng from Sapo's decimal strings ('250000.0000') or numbers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(value)
    if isinstance(value, str) and MONEY.fullmatch(value.strip()):
        return round(float(value))
    return None


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _variant_name(product, variant):
    name, title = product.get("name"), variant.get("title")
    if isinstance(title, str) and title.strip() and title.strip().lower() not in ("default title", "mặc định"):
        return f"{name} - {title.strip()}" if isinstance(name, str) else title
    return name


def _variants(items):
    for product in items:
        if not isinstance(product, dict) or not isinstance(product.get("variants"), list):
            continue
        for variant in product["variants"]:
            if isinstance(variant, dict) and _id(variant.get("id")):
                yield product, variant


def product_rows(items):
    """One row per variant: order lines point at variants."""
    return [{"external_id": _id(v["id"]), "code": v.get("sku") or None, "name": _variant_name(p, v),
             "category": p.get("product_type") or None, "price": _money(v.get("price"))} for p, v in _variants(items)]


def inventory_rows(items, now):
    rows = []
    for _product, variant in _variants(items):
        # Only variants whose stock Sapo tracks have a meaningful quantity.
        if variant.get("inventory_management") in (None, "", False):
            continue
        rows.append({"external_id": _id(variant["id"]), "product_external_id": _id(variant["id"]),
                     "warehouse": "Sapo", "quantity": _number(variant.get("inventory_quantity")), "snapshot_at": now})
    return rows


def customer_rows(items):
    # Only the name: no email or address (ADR-0003 point 1). ONE-099: the phone only to be hashed (match_keys).
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        parts = [p.strip() for p in (item.get("last_name"), item.get("first_name")) if isinstance(p, str) and p.strip()]
        rows.append({"external_id": _id(item.get("id")), "display_name": " ".join(parts) or None,
                     "phone": item.get("phone")})
    return rows


def order_rows(items):
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        order = _id(item.get("id"))
        lines = []
        for n, line in enumerate(item.get("line_items") or []):
            if not isinstance(line, dict) or order is None:
                continue
            quantity, price = _number(line.get("quantity")), _money(line.get("price"))
            total = round(quantity * price) if quantity is not None and price is not None else None
            lines.append({"external_id": f"{order}:{_id(line.get('id')) or n + 1}", "order_external_id": order,
                          "product_external_id": _id(line.get("variant_id")), "quantity": quantity,
                          "unit_price": price, "line_total": total})
        customer = item.get("customer")
        status = "cancelled" if item.get("cancelled_on") else item.get("financial_status")
        rows.append({"external_id": order, "ordered_at": vn_timestamp(item.get("created_on")),
                     "total": _money(item.get("total_price")), "discount": _money(item.get("total_discounts")),
                     "customer_external_id": _id(customer.get("id")) if isinstance(customer, dict) else None,
                     "status": status if isinstance(status, str) else None, "channel": "sapo", "lines": lines,
                     # ONE-050: the order note, reduced to a campaign code by sync.map_row (never stored).
                     "campaign": item.get("note")})
    return rows


def read_store(source, secret, client, now=None):
    store = check_store((source.get("config") or {}).get("store"))
    entity = source["entity"]
    if store is None or entity not in ENTITIES:
        raise SapoError("bad_config")
    reader = Reader(client, store, *split_credentials(secret))
    now = now or datetime.now(UTC)
    local = now + timedelta(hours=7)
    if entity == "products":
        return product_rows(reader.all("products"))
    if entity == "inventory":
        return inventory_rows(reader.all("products"), local.strftime("%Y-%m-%d %H:%M:%S"))
    if entity == "customers":
        return customer_rows(reader.all("customers", {"fields": "id,first_name,last_name,phone"}))
    start = (now - timedelta(days=ORDER_DAYS)).strftime("%Y-%m-%d %H:%M")
    return order_rows(reader.all("orders", {"status": "any", "created_on_min": start}))


def make_connector(client_factory=None, now=None):
    """Connector for sync.CONNECTORS; client_factory(host) is for tests (default: the egress guard)."""
    def connector(source, secret):
        from sync import SourceData, SyncFailed
        if secret is None:
            raise SyncFailed("secret_error")
        store = check_store((source.get("config") or {}).get("store"))
        if store is None:
            raise SyncFailed("bad_config")
        try:
            factory = client_factory or (lambda name: egress.guarded_client({name}))
            with factory(host(store)) as client:
                rows = read_store(source, secret, client, now)
        except SapoError as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
