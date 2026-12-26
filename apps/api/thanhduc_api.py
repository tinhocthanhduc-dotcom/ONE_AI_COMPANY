"""Read-only source over a business app's own data API (ONE-123, ADR-0003 D3): the /one/v1 gate of THANHDUC-APP.

The app (Thành Đức's sales software) serves its sales data through a GET-only, keyed API on a private Docker
network that has no database on it (`thanhduc_one_feed`, alias `thanhduc-api`). This replaces reading its database
views (postgres_ro, ONE-067): ONE no longer holds a database role of the app.

- Where: the host:port must be on the operator's allowlist (ONE_APP_API_HOSTS of the sync service, for example
  "thanhduc-api:8000"). Names of ONE's own services, loopback/link-local addresses and ONE's own database are refused
  (pg_source.resolve_target), and the connection goes to the address that was checked, with the allowlisted name in
  the Host header. Plain http is used: the network is internal to the server and carries no other service.
- What: GET only, fixed paths per entity, no redirects, no proxy from the environment, at most 10 MB per page and
  50,000 rows per read. Only the canonical fields listed here leave this module: phone numbers and the tax code go to
  sync only to be hashed (match_keys), and nothing else of the customer (no e-mail, address, note) is kept.
- Proof of control: a working key of the app (`tdai_…`), sealed like every source secret.
- Each read is complete (cursor paging from the start); the app's `updated_since` is not used yet, so a row the app
  deleted simply stops coming and sync removes it after a trustworthy read, like the database views did.
"""
import ipaddress
import json
import os
import re
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from zoneinfo import ZoneInfo

import httpx
import match_keys
import pg_source

ENTITIES = ("products", "customers", "orders", "inventory", "receivables", "quotes", "receipts", "service_tickets",
            "ink_calls", "contracts", "equipment", "pl_months")
PATHS = {"products": "/one/v1/products", "customers": "/one/v1/customers", "orders": "/one/v1/orders",
         "inventory": "/one/v1/inventory", "receivables": "/one/v1/receivables", "quotes": "/one/v1/quotes",
         "receipts": "/one/v1/receipts", "service_tickets": "/one/v1/service-tickets",
         "ink_calls": "/one/v1/ink-calls", "contracts": "/one/v1/contracts", "equipment": "/one/v1/equipment",
         "pl_months": "/one/v1/pl-monthly"}
# ONE-205: the app's P&L is read month by month: this month and the PL_MONTHS - 1 before it (a late cost or a
# payroll closed after the month still reaches ONE); older months stay as last read.
PL_MONTHS = 3
COSTS_PATH = "/one/v1/product-costs"
# ONE-226: read together with the stock by the same (primary) source, so the owner adds no source and pastes no key.
JOBS_PATH = "/one/v1/service-jobs"  # ONE-227: read along with the service tickets
SUPPLIERS_PATH, PURCHASES_PATH, PAYABLES_PATH = "/one/v1/suppliers", "/one/v1/purchase-orders", "/one/v1/payables"
# Purchase orders older than this are left out unless still open: enough for lead times and the last supplier.
PURCHASE_DAYS = 400
PURCHASE_STATUS = {"NHAP": "draft", "DA_DAT": "ordered", "NHAN_MOT_PHAN": "partial", "DA_NHAN": "received",
                   "DA_HUY": "cancelled"}
# tdai_ + the app's token_urlsafe body.
KEY = re.compile(r"^tdai_[A-Za-z0-9_-]{20,200}$")
MODES = ("compare", "primary")
PAGE = 1000
MAX_ROWS = 50_000
MAX_RESPONSE_BYTES = 10_000_000
TIMEOUT = 30.0
# The app allows 120 requests a minute per key; a short wait is fine, a long one ends the run.
MAX_RETRY_AFTER = 30
RETRIES = 2
# The database view read quotes of the last 180 days; the API source keeps the same window.
QUOTE_DAYS = 180
VN = ZoneInfo("Asia/Ho_Chi_Minh")
SCHEME = "http"


class AppApiError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def allowlist(raw=None):
    """{(host, port)} the operator allows (ONE_APP_API_HOSTS="host:port,..."); same rules as ONE_PG_SOURCE_HOSTS."""
    return pg_source.allowlist(os.environ.get("ONE_APP_API_HOSTS", "") if raw is None else raw)


def check_mode(value):
    return value if value in MODES else None


# ---------------------------------------------------------------- reading

class Reader:
    """GET-only access to the app's /one/v1 with the key; no other method can be sent through it."""

    def __init__(self, client, host, address, port, key, sleep=time.sleep):
        ip = ipaddress.ip_address(address)
        self._base = f"{SCHEME}://{f'[{address}]' if ip.version == 6 else address}:{port}"
        self._headers = {"Host": f"{host}:{port}", "Authorization": f"Bearer {key}", "Accept": "application/json"}
        self._client, self._sleep = client, sleep

    def _get(self, path, params):
        for attempt in range(RETRIES + 1):
            with self._client.stream("GET", self._base + path, params=params, headers=self._headers) as response:
                status = response.status_code
                if status == 429 and attempt < RETRIES:
                    wait = _retry_after(response.headers.get("retry-after"))
                    if wait is not None:
                        self._sleep(wait)
                        continue
                if status == 401:
                    raise AppApiError("provider_auth_failed")
                if status in (403, 423):
                    raise AppApiError("no_access")
                if status == 429 or status >= 500:
                    raise AppApiError("provider_unavailable")
                if status != 200:
                    raise AppApiError("provider_error")
                return _json(response)
        raise AppApiError("provider_unavailable")

    def page(self, path, params):
        body = self._get(path, params)
        items = body.get("items") if isinstance(body, dict) else None
        nxt = body.get("next_cursor") if isinstance(body, dict) else None
        if not isinstance(items, list) or not (nxt is None or isinstance(nxt, str)):
            raise AppApiError("provider_error")
        return items, nxt

    def one(self, path, params=None):
        """ONE-205: a single object (not a page of items), with the same status handling."""
        body = self._get(path, params)
        if not isinstance(body, dict):
            raise AppApiError("provider_error")
        return body

    def all(self, path, params=None):
        items, cursor, seen = [], None, set()
        while True:
            page, cursor = self.page(path, {**(params or {}), "limit": PAGE} | ({"cursor": cursor} if cursor else {}))
            items.extend(page)
            if len(items) > MAX_ROWS:
                raise AppApiError("too_many_rows")
            if cursor is None:
                return items
            # Review #264 L1: an empty page that still points on, or a cursor seen before, would never end.
            if not page or cursor in seen:
                raise AppApiError("provider_error")
            seen.add(cursor)


def _retry_after(value):
    try:
        seconds = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return seconds if 0 <= seconds <= MAX_RETRY_AFTER else None


def _json(response):
    raw = b""
    for chunk in response.iter_bytes():
        raw += chunk
        if len(raw) > MAX_RESPONSE_BYTES:
            raise AppApiError("response_too_large")
    try:
        return json.loads(raw)
    except ValueError:
        raise AppApiError("provider_error") from None


# ---------------------------------------------------------------- values

def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _money(value):
    """Whole đồng; anything else is left for sync to refuse."""
    return value if isinstance(value, int) and not isinstance(value, bool) else (None if value is None else str(value))


def _moment(value):
    """ISO 8601 with a zone (the app sends +07:00) → aware datetime; None when empty or not a time."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=VN)


def _first_phone(phones):
    """The first number that is a valid phone (the app lists them as the view did: non-contact first)."""
    for value in phones if isinstance(phones, list) else []:
        try:
            if match_keys.phone(value) is not None:
                return value
        except match_keys.Invalid:
            continue
    return None


def product_rows(items, costs):
    return [{"external_id": i.get("external_id"), "code": i.get("code"), "name": i.get("name"),
             "category": i.get("category"), "unit": i.get("unit"), "price": _money(i.get("price")),
             "cost": _money(costs.get(i.get("external_id"))), "status": i.get("status")}
            for i in items if isinstance(i, dict)]


def customer_rows(items):
    rows = []
    for i in items:
        if not isinstance(i, dict):
            continue
        keys = i.get("match_keys") if isinstance(i.get("match_keys"), dict) else {}
        rows.append({"external_id": i.get("external_id"), "code": i.get("code"), "display_name": i.get("display_name"),
                     "segment": i.get("segment"),
                     # Only to be hashed by sync (match_keys); the numbers are not stored.
                     "phone": _first_phone(keys.get("phones")), "tax_code": keys.get("tax_code")})
    return rows


def _ref(value):
    """lead_ref of the app → the ONE inquiry code when it is one (sync keeps only ONE-XXXXXXXX)."""
    return value.strip().upper() if isinstance(value, str) else None


def order_rows(items):
    """Orders the view showed: drafts are left out (the API also serves them). Lines travel with their order."""
    rows = []
    for i in items:
        if not isinstance(i, dict) or i.get("status") == "draft":
            continue
        order = i.get("external_id")
        lines = [{"external_id": ln.get("external_id") or f"{order}:{ln.get('line_no')}", "order_external_id": order,
                  "product_external_id": ln.get("product_external_id"), "quantity": ln.get("quantity"),
                  "unit_price": _money(ln.get("unit_price")), "line_total": _money(ln.get("line_total"))}
                 for ln in (i.get("lines") if isinstance(i.get("lines"), list) else []) if isinstance(ln, dict)]
        source = _text(i.get("lead_source"))
        rows.append({"external_id": order, "ordered_at": _moment(i.get("ordered_at")),
                     # Revenue before VAT, after discount (= the sum of the lines), as the view's total.
                     "total": _money(i.get("subtotal")), "discount": _money(i.get("discount")),
                     "customer_external_id": i.get("customer_external_id"), "status": i.get("status"),
                     "channel": source.lower() if source else None, "campaign": i.get("campaign_code"),
                     "one_ref": _ref(i.get("lead_ref")), "seller": i.get("staff_external_id"), "lines": lines})
    return rows


def quote_rows(items, now):
    since = now - timedelta(days=QUOTE_DAYS)
    rows = []
    for i in items:
        if not isinstance(i, dict):
            continue
        created = _moment(i.get("created_at"))
        if created is not None and created < since:
            continue
        rows.append({"external_id": i.get("external_id"), "number": i.get("number"), "quoted_at": created,
                     "customer_external_id": i.get("customer_external_id"), "status": i.get("status"),
                     "total": _money(i.get("subtotal")), "one_ref": _ref(i.get("lead_ref"))})
    return rows


def inventory_rows(items, as_of):
    return [{"external_id": i.get("external_id"), "product_external_id": i.get("product_external_id"),
             "warehouse": i.get("warehouse"), "quantity": i.get("quantity"), "reserved": i.get("reserved"),
             "min_level": i.get("min_level"), "snapshot_at": as_of}
            for i in items if isinstance(i, dict)]


def purchase_rows(items, names, now):
    """ONE-226: purchase orders with their lines; no note, staff name or tax code. first_receipt_on = the first
    receipt that was not voided."""
    since = now.astimezone(VN).date() - timedelta(days=PURCHASE_DAYS)
    rows = []
    for i in items:
        if not isinstance(i, dict):
            continue
        status = PURCHASE_STATUS.get(i.get("status_raw"))
        ordered = i.get("order_date")
        if status not in ("ordered", "partial") and isinstance(ordered, str) and ordered < since.isoformat():
            continue
        receipts = i.get("receipts") if isinstance(i.get("receipts"), list) else []
        days = [r["date"] for r in receipts if isinstance(r, dict) and isinstance(r.get("date"), str) and not r.get("voided_at")]
        supplier = i.get("supplier_external_id")
        rows.append({"external_id": i.get("external_id"), "number": i.get("number"), "supplier_ref": supplier,
                     "supplier_name": names.get(supplier), "ordered_on": ordered, "expected_on": i.get("expected_date"),
                     "first_receipt_on": min(days) if days else None, "created_at": _moment(i.get("created_at")),
                     "status": status, "total": _money(i.get("total_with_vat")),
                     "lines": [{"external_id": ln.get("external_id") or f"{i.get('external_id')}:{ln.get('line_no')}",
                                "product_external_id": ln.get("product_external_id"), "quantity": ln.get("quantity"),
                                "received": ln.get("received_qty"), "unit_cost": _money(ln.get("unit_cost"))}
                               for ln in (i.get("lines") if isinstance(i.get("lines"), list) else []) if isinstance(ln, dict)]})
    return rows


def payable_rows(items, names):
    """ONE-226: what is still owed to each supplier (the app's own balance; negative = paid ahead)."""
    return [{"external_id": i.get("external_id"), "supplier_name": names.get(i.get("supplier_external_id")),
             "remaining": _signed(i.get("remaining"))} for i in items if isinstance(i, dict)]


def read_purchasing(reader, now):
    """{"purchases": rows, "payables": rows}; a part the key or this version of the app does not serve is None, and the
    rows ONE already holds stay. The stock itself is never lost to a purchasing problem."""
    listed = _part(lambda: reader.all(SUPPLIERS_PATH)) or []
    names = {s.get("external_id"): _text(s.get("name")) for s in listed if isinstance(s, dict)}
    return {"purchases": _part(lambda: purchase_rows(reader.all(PURCHASES_PATH), names, now)),
            "payables": _part(lambda: payable_rows(reader.all(PAYABLES_PATH), names))}


def receivable_rows(items):
    """Documents still owed, as the view listed them (paid ones are left out)."""
    return [{"external_id": i.get("external_id"), "customer_external_id": i.get("customer_external_id"),
             "amount": _money(i.get("amount")), "paid": _money(i.get("paid")), "due_date": i.get("due_date"),
             "status": i.get("status"), "source_type": i.get("source_type"), "source_external_id": i.get("source_external_id")}
            for i in items if isinstance(i, dict) and i.get("status") != "paid"]


def receipt_rows(items):
    return [{"external_id": i.get("external_id"), "number": i.get("number"), "date": i.get("received_at"),
             "amount": _money(i.get("amount")), "customer_external_id": i.get("customer_external_id"),
             "status": i.get("status"), "method": i.get("method"), "source_type": i.get("source_type"),
             "source_external_id": i.get("source_external_id"), "decided_at": _moment(i.get("decided_at"))}
            for i in items if isinstance(i, dict)]


def ticket_rows(items):
    return [{"external_id": i.get("external_id"), "number": i.get("number"), "opened_at": _moment(i.get("created_at")),
             "customer_external_id": i.get("customer_external_id"), "kind": i.get("kind"), "status": i.get("status"),
             "priced_at": _moment(i.get("priced_at")), "completed_at": _moment(i.get("completed_at")),
             "total": _money(i.get("subtotal")), "vat_total": _money(i.get("vat_total")),
             "receivable": _money(i.get("receivable")),
             # ONE-226: goods used on the ticket (they leave the stock like a sale does); labour lines carry no product.
             "lines": [{"external_id": f"{i.get('external_id')}:{ln.get('line_no')}", "quantity": ln.get("quantity"),
                        "product_external_id": ln.get("product_external_id")}
                       for ln in (i.get("lines") if isinstance(i.get("lines"), list) else [])
                       if isinstance(ln, dict) and ln.get("product_external_id")]}
            for i in items if isinstance(i, dict)]


def _end_of_day(value):
    """A promised day (YYYY-MM-DD) is kept until 18:00 in Vietnam."""
    try:
        return datetime.combine(date.fromisoformat(value), dt_time(18), VN) if isinstance(value, str) else None
    except ValueError:
        return None


def job_rows(items):
    """ONE-227: open service tickets. `ready` = done (or declined) and waiting for its owner; `waiting_customer` = a quote
    was sent, or the technician waits for a yes; anything else is `open` and has a time to keep: the day promised to the
    customer, or the app's own deadline for the step."""
    out = []
    for i in items:
        if not isinstance(i, dict):
            continue
        quote = i.get("quote") if isinstance(i.get("quote"), dict) else {}
        if i.get("ready") is True:
            stage, since = "ready", i.get("ready_since")
        elif quote:
            stage, since = "waiting_customer", quote.get("sent_at")
        elif i.get("hold_reason") == "CHO_KHACH_DUYET":
            stage, since = "waiting_customer", i.get("updated_at")
        else:
            stage, since = "open", None
        due = _end_of_day(i.get("promised_return_on")) or _moment(i.get("due_at"))
        out.append({"external_id": i.get("external_id"), "number": i.get("number"),
                    "customer_external_id": i.get("customer_external_id"), "kind": _text(i.get("kind")), "stage": stage,
                    "waiting_since": _moment(since), "due_at": due if stage == "open" else None,
                    "opened_at": _moment(i.get("created_at")), "quote_no": quote.get("no"),
                    "quote_total": _money(quote.get("total_with_vat")), "quote_valid_until": quote.get("valid_until"),
                    "quote_opened": quote.get("opened"), "approved": i.get("quote_approved_at") is not None,
                    "repaired": i.get("repaired")})
    return out


def _part(read):
    """What is read beside an entity: None when the key or this version of the app does not serve it."""
    try:
        return read()
    except AppApiError as exc:
        if exc.code == "provider_auth_failed":
            raise
        return None
    except httpx.HTTPError:  # a slow purchase history must not stop the stock (review #472 M1)
        return None


def ink_call_rows(items):
    """ONE-154: who called which customer about ink, when, and the result (no note, no staff name)."""
    return [{"external_id": i.get("external_id"), "customer_external_id": i.get("customer_external_id"),
             "called_at": _moment(i.get("called_at")), "result": _text(i.get("result"))}
            for i in items if isinstance(i, dict)]


def contract_rows(items):
    """ONE-154: periodic ink contracts (no contact person, content or link token)."""
    return [{"external_id": i.get("external_id"), "number": i.get("number"),
             "customer_external_id": i.get("customer_external_id"), "status": _text(i.get("status")),
             "signed_on": i.get("signed_on"), "apply_until": i.get("apply_until"), "valid_until": i.get("valid_until"),
             "stopped_at": _moment(i.get("stopped_at"))}
            for i in items if isinstance(i, dict)]


def equipment_rows(items):
    """ONE-154: printers at customers (serial as id; no note, place or keeper)."""
    return [{"external_id": i.get("external_id"), "customer_external_id": i.get("customer_external_id"),
             "product_external_id": i.get("product_external_id"), "model_name": _text(i.get("model_name")),
             "warranty_until": i.get("warranty_until"), "support_until": i.get("support_until"),
             "active": i.get("active") if isinstance(i.get("active"), bool) else None}
            for i in items if isinstance(i, dict)]


def _amount(value):
    """ONE-205: an amount of a section ({"amount": n}) or a plain number."""
    return _money(value.get("amount")) if isinstance(value, dict) else _money(value)


def _signed(value):
    """Whole đồng that may be negative (a loss); sync checks the range."""
    return value if isinstance(value, int) and not isinstance(value, bool) else (None if value is None else str(value))


def pl_month_row(body, month):
    """One month of /one/v1/pl-monthly as canonical names; only totals leave this module (no expense group names,
    no per-person pay). other = damaged goods - stock count result + adjustments, as the app subtracts them."""
    if body.get("month") != month:
        raise AppApiError("provider_error")
    parts = [body.get("damage"), _amount(body.get("stock_count")), _amount(body.get("adjustments"))]
    other = None
    if all(isinstance(x, int) and not isinstance(x, bool) for x in parts):
        other = parts[0] - parts[1] + parts[2]
    cash = body.get("cash") if isinstance(body.get("cash"), dict) else {}
    return {"external_id": month, "month": month + "-01", "revenue": _money(body.get("revenue")),
            "cost": _money(body.get("cost")), "gross": _signed(body.get("gross")),
            "payroll": _amount(body.get("payroll")), "expenses": _amount(body.get("expenses")), "other": other,
            "before_owner": _signed(body.get("before_director")), "owner_salary": _money(body.get("director_salary")),
            "net": _signed(body.get("net_profit")), "cash_net": _signed(cash.get("net")),
            "as_of": _moment(body.get("as_of"))}


def pl_months(now):
    """"YYYY-MM" of this month (Vietnam) and the PL_MONTHS - 1 before it, newest first."""
    day = now.astimezone(VN).date().replace(day=1)
    out = []
    for _ in range(PL_MONTHS):
        out.append(day.strftime("%Y-%m"))
        day = (day - timedelta(days=1)).replace(day=1)
    return out


ROWS = {"ink_calls": ink_call_rows, "contracts": contract_rows, "equipment": equipment_rows}


def read_entity(reader, entity, now=None):
    """Canonical rows of one entity. Raises AppApiError."""
    now = now or datetime.now(UTC)
    if entity not in ENTITIES:
        raise AppApiError("bad_config")
    if entity == "products":
        items = reader.all(PATHS["products"])
        try:
            costs = {c.get("product_external_id"): c.get("avg_cost") for c in reader.all(COSTS_PATH) if isinstance(c, dict)}
        except AppApiError as exc:
            if exc.code != "no_access":  # a key without the one_cost scope: products without cost
                raise
            costs = {}
        return product_rows(items, costs)
    if entity == "customers":
        return customer_rows(reader.all(PATHS["customers"]))
    if entity == "orders":
        return order_rows(reader.all(PATHS["orders"]))
    if entity == "quotes":
        return quote_rows(reader.all(PATHS["quotes"]), now)
    if entity == "inventory":
        # Sales warehouses only, as the view (repair and faulty stock are not stock for sale).
        return inventory_rows(reader.all(PATHS["inventory"], {"warehouse_kind": "KHO"}), now)
    if entity == "receivables":
        return receivable_rows(reader.all(PATHS["receivables"]))
    if entity == "receipts":
        return receipt_rows(reader.all(PATHS["receipts"]))
    if entity in ROWS:
        return ROWS[entity](reader.all(PATHS[entity]))
    if entity == "pl_months":
        return [pl_month_row(reader.one(PATHS["pl_months"], {"month": m}), m) for m in pl_months(now)]
    return ticket_rows(reader.all(PATHS["service_tickets"]))


def client():
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False)


def make_connector(client_factory=None, allowed=None, own=None, now=None, sleep=time.sleep):
    """Connector for sync.CONNECTORS; client_factory/allowed/own/now/sleep are for tests."""
    def connector(source, secret):
        from sync import SourceData, SyncFailed
        if secret is None or not KEY.fullmatch(secret):
            raise SyncFailed("secret_error")
        config = source.get("config") or {}
        try:
            host, port = pg_source.check_host(config.get("host")), pg_source.check_port(config.get("port"))
            address = pg_source.resolve_target(host, port, allowlist() if allowed is None else allowed, own)
            with (client_factory or client)() as http:
                reader = Reader(http, host, address, port, secret, sleep)
                rows = read_entity(reader, source.get("entity"), now)
                extra = {}
                if source.get("entity") == "inventory" and config.get("mode") == "primary":
                    extra = read_purchasing(reader, now or datetime.now(UTC))
                elif source.get("entity") == "service_tickets" and config.get("mode") == "primary":
                    extra = {"jobs": _part(lambda: job_rows(reader.all(JOBS_PATH)))}
        except pg_source.PgSourceError as exc:
            raise SyncFailed(exc.code) from None
        except AppApiError as exc:
            raise SyncFailed(exc.code) from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        # A key the app accepted is the proof of control.
        return SourceData(verify_value=source["verify_code"], rows=rows, extra=extra)
    return connector
