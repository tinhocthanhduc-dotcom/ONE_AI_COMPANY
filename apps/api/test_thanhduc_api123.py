"""ONE-123: source over the app's own read-only data API (/one/v1 of THANHDUC-APP), compare mode, receipts, tickets."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import match_keys
import pg_source
import pytest
import secret_box
import sync
import thanhduc_api
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_sync import runs, sync_engine, yctx  # noqa: F401

KEY = "tdai_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
HOST, PORT, ADDRESS = "thanhduc-api", 8000, "172.30.0.5"
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
HASH_KEY = "h" * 40


def body(entity, mode=None, **extra):
    config = {"host": HOST, "port": PORT} | ({"mode": mode} if mode else {})
    return {"kind": "thanhduc_api", "entity": entity, "name": f"API {entity}", "config": config, "secret": KEY} | extra


PRODUCTS = [{"external_id": "SP01", "code": "SP01", "name": "Mực HP 12A", "category": "Mực", "unit": "hộp", "price": 250000,
             "warranty_months": 0, "track_serial": False, "status": "dang_ban", "created_at": "2026-01-01T08:00:00+07:00",
             "updated_at": "2026-12-01T08:00:00+07:00"},
            {"external_id": "SP02", "code": "SP02", "name": "Máy in cũ", "category": None, "unit": "cái", "price": 1500000,
             "status": "ngung_ban"}]
COSTS = [{"product_external_id": "SP01", "avg_cost": 180000, "updated_at": "2026-12-01T08:00:00+07:00"}]
CUSTOMERS = [{"external_id": "KTD001", "code": "KTD001", "display_name": "Công ty A", "segment": "cong_ty", "status": "active",
              "status_raw": "DANG_DUNG", "allow_debt": True, "credit_limit": 0, "due_days": 30,
              "match_keys": {"phones": ["12345", "0909 000 000"], "tax_code": "0312345678"}, "old_codes": [],
              "first_order_at": None, "last_order_at": None, "site_count": 1},
             {"external_id": "KTD002", "code": "KTD002", "display_name": "Anh B", "segment": "ca_nhan",
              "match_keys": {"phones": [], "tax_code": None}}]
LINE = {"line_no": 1, "kind": "HANG", "product_external_id": "SP01", "warehouse_code": "K1", "quantity": "2",
        "closed_qty": "0", "unit": "hộp", "unit_price": 250000, "vat_rate": 8, "line_total": 500000, "vat_amount": 40000}
ORDERS = [{"external_id": "101", "number": "DB-101", "customer_external_id": "KTD001", "quote_external_id": "11",
           "status": "confirmed", "status_raw": "DA_CHOT", "ordered_at": "2026-12-10T09:30:00+07:00", "subtotal": 500000,
           "discount": 0, "vat_total": 40000, "total_with_vat": 540000, "lead_source": "WEBSITE", "campaign_code": "one-abcd2345",
           "lead_ref": "one-abcdef12", "staff_external_id": "7", "lines": [LINE | {"external_id": "101:1"}],
           "returns": [], "refunds": []},
          {"external_id": "102", "status": "draft", "status_raw": "NHAP", "ordered_at": "2026-12-11T09:00:00+07:00",
           "subtotal": 900000, "customer_external_id": "KTD002", "lines": [LINE | {"external_id": "102:1"}]},
          {"external_id": "103", "status": "cancelled", "status_raw": "DA_HUY", "ordered_at": "2026-12-09T09:00:00+07:00",
           "subtotal": 300000, "customer_external_id": "KTD002", "lead_ref": "web-123",
           "lines": [LINE | {"external_id": "103:1", "quantity": "1", "line_total": 300000}]}]
QUOTES = [{"external_id": "11", "number": "BG-11", "customer_external_id": "KTD001", "status": "accepted", "subtotal": 500000,
           "lead_ref": "ONE-ABCDEF12", "created_at": "2026-12-08T10:00:00+07:00", "contact_name": "never kept"},
          {"external_id": "9", "number": "BG-9", "customer_external_id": "KTD001", "status": "sent", "subtotal": 100000,
           "created_at": "2026-01-02T10:00:00+07:00"}]
INVENTORY = [{"external_id": "SP01@K1", "product_external_id": "SP01", "warehouse_code": "K1", "warehouse": "Kho chính",
              "warehouse_kind": "KHO", "quantity": "12", "reserved": "2", "available": "10", "min_level": "0"},
             {"external_id": "SP02@K1", "product_external_id": "SP02", "warehouse": "Kho chính", "quantity": "-1.5"}]
RECEIVABLES = [{"external_id": "DB-101", "source_type": "order", "source_external_id": "101", "customer_external_id": "KTD001",
                "amount": 540000, "paid": 40000, "due_date": "2027-01-09", "days_overdue": 0, "status": "open"},
               {"external_id": "DK-5", "customer_external_id": "KTD002", "amount": 100000, "paid": 100000, "status": "paid"}]
RECEIPTS = [{"external_id": "77", "number": "BT-77", "source_type": "order", "source_external_id": "101",
             "customer_external_id": "KTD001", "method": "bank_transfer", "amount": 40000, "received_at": "2026-12-10",
             "status": "confirmed", "status_raw": "DA_XAC_NHAN", "decided_at": "2026-12-10T15:00:00+07:00", "note": "x"},
            {"external_id": "78", "source_type": "opening_debt", "source_external_id": "DK-5", "customer_external_id": "KTD002",
             "method": "cash", "amount": 100000, "received_at": "2026-12-11", "status": "weird"}]
TICKETS = [{"external_id": "501", "number": "DV-501", "customer_external_id": "KTD001", "kind": "SUA_CHUA",
            "status": "completed", "status_raw": "HOAN_THANH", "priced_at": "2026-12-05T10:00:00+07:00",
            "completed_at": "2026-12-06T10:00:00+07:00", "subtotal": 350000, "vat_total": 28000, "receivable": 378000,
            "created_at": "2026-12-04T08:00:00+07:00", "lines": []}]


class FakeApp:
    """The /one/v1 gate: GET only, Bearer key, cursor pages of `limit` items."""

    def __init__(self, status=None, cost_status=200, retry_after=None, data=None):
        self.status, self.cost_status, self.retry_after = status or {}, cost_status, retry_after
        self.data = {"/one/v1/products": PRODUCTS, "/one/v1/product-costs": COSTS, "/one/v1/customers": CUSTOMERS,
                     "/one/v1/orders": ORDERS, "/one/v1/quotes": QUOTES, "/one/v1/inventory": INVENTORY,
                     "/one/v1/receivables": RECEIVABLES, "/one/v1/receipts": RECEIPTS,
                     "/one/v1/service-tickets": TICKETS} | (data or {})
        self.requests = []
        self.page_size = None

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"error": "UNAUTHENTICATED"})
        if path == "/one/v1/product-costs" and self.cost_status != 200:
            return httpx.Response(self.cost_status, json={"error": "AI_SCOPE"})
        if self.retry_after is not None:
            wait, self.retry_after = self.retry_after, None
            return httpx.Response(429, headers={"Retry-After": str(wait)}, json={"error": "ONE_RATE_LIMIT"})
        if path in self.status:
            return httpx.Response(self.status[path], json={"error": "X"})
        if path not in self.data:  # a version of the app that does not serve this part (ONE-226)
            return httpx.Response(404, json={"error": "NOT_FOUND"})
        items = self.data[path]
        size = self.page_size or int(request.url.params["limit"])
        start = int(request.url.params.get("cursor", "0"))
        nxt = str(start + size) if start + size < len(items) else None
        return httpx.Response(200, json={"as_of": "2026-12-12T10:00:00+07:00", "items": items[start:start + size],
                                         "next_cursor": nxt})

    def connector(self, allowed=None, sleeps=None):
        return thanhduc_api.make_connector(lambda: httpx.Client(transport=httpx.MockTransport(self.handler)),
                                           allowed={(HOST, PORT)} if allowed is None else allowed, own=set(), now=NOW,
                                           sleep=(sleeps.append if sleeps is not None else lambda _s: None))


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", HASH_KEY)
    real = pg_source._addresses
    monkeypatch.setattr(pg_source, "_addresses", lambda host, port: [ADDRESS] if host == HOST else real(host, port))
    return private


@pytest.fixture
def actx(yctx):
    yield yctx
    with yctx["admin"].begin() as c:
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a,:b) AND action LIKE 'sync.%'"), yctx)


def add(ctx, data):
    r = ctx["client"].post("/org/data-sources", json=data)
    assert r.status_code == 201, r.text
    return r.json()


def run(ctx, source, app, private, connector=None):
    with ctx["admin"].begin() as c:  # the hourly cap on manual syncs is not what these tests check
        c.execute(text("UPDATE sync_runs SET created_at = created_at - interval '2 hours' WHERE source_id=:s"),
                  {"s": source["id"]})
    app = app or FakeApp()
    assert ctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"thanhduc_api": connector or app.connector(), "fake": sync.fake_connector},
                            private)


def rows(ctx, sql, **params):
    with ctx["admin"].connect() as c:
        return c.execute(text(sql), params).all()


def test_nc_123_01_source_shape(actx, keys):
    src = add(actx, body("orders"))
    assert src["config"] == {"host": HOST, "port": PORT, "mode": "compare"} and src["has_secret"]
    assert src["mapping"] == {k: k for k in sync.data_sources.THANHDUC_API_FIELDS["orders"]}
    assert add(actx, body("receipts", mode="primary"))["config"]["mode"] == "primary"
    for bad in (body("order_lines"), body("search_terms"), body("orders", secret=None), body("orders", secret="tdai_short"),
                body("orders", secret="sk-" + "x" * 30), body("orders", mode="live"),
                body("orders", config={"host": HOST, "port": PORT, "x": 1}), body("orders", config={"host": "api", "port": 8000}),
                body("orders", config={"host": HOST}), body("orders", source_ref="x"),
                body("orders", mapping={"external_id": "A", "ordered_at": "B", "total": "C"})):
        assert actx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    # Another kind cannot fill the new entities through a fixed view, and the key rotates in the same shape only.
    assert actx["client"].post("/org/data-sources", json={"kind": "postgres_ro", "entity": "receipts", "name": "x",
                               "config": {"host": "db2", "port": 5432, "database": "x"}, "secret": "r:pppppppp"}).status_code == 422
    assert actx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": "role:password1"}).status_code == 422
    assert actx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": KEY}).status_code == 200
    with actx["admin"].begin() as c, pytest.raises(Exception, match="thanhduc_api_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'thanhduc_api','orders','x','{"host":"h","port": 1,"mode":"compare"}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": actx["a"], "code": "ONE-" + uuid4().hex, "o": actx["owner"]})
    info = actx["client"].get("/org/data-sources/connectors").json()["thanhduc_api"]
    assert info["modes"] == ["compare", "primary"] and "receipts" in info["entities"]


def test_nc_123_02_get_only_pinned_address_key_and_cursor(actx, keys):
    app = FakeApp()
    app.page_size = 1
    src = add(actx, body("products", mode="primary"))
    assert run(actx, src, app, keys) == {"succeeded": 1}
    assert app.requests and all(r.method == "GET" for r in app.requests)
    # Connected to the checked address; the allowlisted name only travels in the Host header.
    assert {r.url.host for r in app.requests} == {ADDRESS} and {r.url.port for r in app.requests} == {PORT}
    assert {r.headers["host"] for r in app.requests} == {f"{HOST}:{PORT}"}
    paths = [(r.url.path, r.url.params.get("cursor")) for r in app.requests]
    assert paths == [("/one/v1/products", None), ("/one/v1/products", "1"), ("/one/v1/product-costs", None)]
    assert all(r.url.params["limit"] == "1000" for r in app.requests)
    got = rows(actx, "SELECT external_id, name, price_minor, cost_minor, status FROM biz_products WHERE source_id=:s ORDER BY 1",
               s=src["id"])
    assert got == [("SP01", "Mực HP 12A", 250000, 180000, "dang_ban"), ("SP02", "Máy in cũ", 1500000, None, "ngung_ban")]
    # A key without the cost scope still reads products, without cost.
    assert run(actx, src, FakeApp(cost_status=403), keys) == {"succeeded": 1}
    assert rows(actx, "SELECT count(cost_minor) FROM biz_products WHERE source_id=:s", s=src["id"]) == [(0,)]


def test_nc_123_03_errors_and_allowlist(actx, keys):
    src = add(actx, body("customers", mode="primary"))
    for status, code in ((401, "provider_auth_failed"), (403, "no_access"), (423, "no_access"), (500, "provider_unavailable"),
                         (404, "provider_error")):
        assert run(actx, src, FakeApp(status={"/one/v1/customers": status}), keys) == {"failed": 1}
        assert runs(actx, src["id"])[-1]["error_code"] == code
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT verified_at FROM data_sources WHERE id=:s"), {"s": src["id"]}) is None
    app = FakeApp()
    assert run(actx, src, app, keys, app.connector(allowed=set())) == {"failed": 1}
    assert runs(actx, src["id"])[-1]["error_code"] == "host_not_allowed" and app.requests == []
    # A short Retry-After is waited for once; a long one ends the run.
    sleeps = []
    assert run(actx, src, FakeApp(retry_after=3), keys, FakeApp(retry_after=3).connector(sleeps=sleeps)) == {"succeeded": 1}
    assert sleeps == [3]
    assert run(actx, src, FakeApp(retry_after=600), keys, FakeApp(retry_after=600).connector()) == {"failed": 1}
    assert runs(actx, src["id"])[-1]["error_code"] == "provider_unavailable"
    # The key's shape is checked before anything is sent.
    with pytest.raises(sync.SyncFailed, match="secret_error"):
        app.connector()({"entity": "customers", "config": {"host": HOST, "port": PORT}, "verify_code": "ONE-x"}, "bad")
    # ONE's own service names stay refused even when allowlisted.
    assert thanhduc_api.allowlist("api:8000,thanhduc-api:8000, bad") == {(HOST, PORT)}


def test_nc_123_04_customers_keep_only_hashes(actx, keys):
    src = add(actx, body("customers", mode="primary"))
    assert run(actx, src, FakeApp(), keys) == {"succeeded": 1}
    got = rows(actx, """SELECT external_id, display_name, segment, phone_hash, tax_hash,
      -- ids and hashes are random hex: "0909" can show up in them by chance, so only the other columns are searched.
      (to_jsonb(t) - ARRAY['id', 'organization_id', 'source_id', 'phone_hash', 'tax_hash'])::text FROM biz_customers t
      WHERE source_id=:s ORDER BY 1""", s=src["id"])
    assert [g[:3] for g in got] == [("KTD001", "Công ty A", "cong_ty"), ("KTD002", "Anh B", "ca_nhan")]
    # The first valid number of the list is hashed; no number is stored.
    assert bytes(got[0][3]) == match_keys.digest("phone", "0909000000", actx["a"])
    assert bytes(got[0][4]) == match_keys.digest("tax", "0312345678", actx["a"])
    assert got[1][3] is None and got[1][4] is None
    assert not any("0909" in g[5] or "0312345678" in g[5] for g in got)


def test_nc_123_05_orders_lines_drafts_codes(actx, keys):
    customers, orders = add(actx, body("customers", mode="primary")), add(actx, body("orders", mode="primary"))
    assert run(actx, customers, FakeApp(), keys) == {"succeeded": 1}
    assert run(actx, orders, FakeApp(), keys) == {"succeeded": 1}
    got = rows(actx, """SELECT o.external_id, o.total_minor, o.status, o.channel, o.extra, cu.code, o.ordered_at
      FROM biz_orders o LEFT JOIN biz_customers cu ON cu.id = o.customer_id WHERE o.source_id=:s ORDER BY 1""", s=orders["id"])
    # The draft is left out (the view never showed drafts); revenue is before VAT; the inquiry code becomes one_ref.
    assert [g[:4] for g in got] == [("101", 500000, "confirmed", "website"), ("103", 300000, "cancelled", None)]
    assert got[0][4] == {"campaign": "ONE-ABCD2345", "one_ref": "ONE-ABCDEF12", "seller": "7"} and got[1][4] == {}
    assert got[0][5] == "KTD001" and got[0][6] == datetime(2026, 12, 10, 2, 30, tzinfo=UTC)
    lines = rows(actx, """SELECT l.external_id, l.quantity, l.line_total_minor, o.external_id FROM biz_order_lines l
      JOIN biz_orders o ON o.id = l.order_id WHERE l.source_id=:s ORDER BY 1""", s=orders["id"])
    assert [(x[0], float(x[1]), x[2], x[3]) for x in lines] == [("101:1", 2.0, 500000, "101"), ("103:1", 1.0, 300000, "103")]
    # Every read is complete: an order gone from the app goes, with its lines.
    assert run(actx, orders, FakeApp(data={"/one/v1/orders": ORDERS[:1]}), keys) == {"succeeded": 1}
    assert rows(actx, "SELECT external_id FROM biz_order_lines WHERE source_id=:s", s=orders["id"]) == [("101:1",)]


def test_nc_123_06_quotes_inventory_receivables(actx, keys):
    quotes, stock, debts = (add(actx, body(e, mode="primary")) for e in ("quotes", "inventory", "receivables"))
    app = FakeApp()
    for src in (quotes, stock, debts):
        assert run(actx, src, app, keys) == {"succeeded": 1}
    assert rows(actx, "SELECT external_id, number, status, total_minor, one_ref FROM biz_quotes WHERE source_id=:s",
                s=quotes["id"]) == [("11", "BG-11", "accepted", 500000, "ONE-ABCDEF12")]  # BG-9 is older than 180 days
    assert {r.url.params.get("warehouse_kind") for r in app.requests if r.url.path == "/one/v1/inventory"} == {"KHO"}
    inv = rows(actx, "SELECT external_id, warehouse, quantity FROM biz_inventory WHERE source_id=:s ORDER BY 1", s=stock["id"])
    assert [(i[0], i[1], float(i[2])) for i in inv] == [("SP01@K1", "Kho chính", 12.0), ("SP02@K1", "Kho chính", -1.5)]
    assert rows(actx, "SELECT external_id, amount_minor, paid_minor, due_date::text FROM biz_receivables WHERE source_id=:s",
                s=debts["id"]) == [("DB-101", 540000, 40000, "2027-01-09")]


def test_nc_123_07_receipts_and_service_tickets(actx, keys):
    customers = add(actx, body("customers", mode="primary"))
    receipts, tickets = add(actx, body("receipts", mode="primary")), add(actx, body("service_tickets", mode="primary"))
    for src in (customers, receipts, tickets):
        assert run(actx, src, FakeApp(), keys) == {"succeeded": 1}
    got = rows(actx, """SELECT r.external_id, r.number, r.received_on::text, r.amount_minor, r.status, r.method, r.source_type,
        r.source_external_id, cu.code, r.decided_at FROM biz_receipts r LEFT JOIN biz_customers cu ON cu.id = r.customer_id
      WHERE r.source_id=:s ORDER BY 1""", s=receipts["id"])
    assert got[0][:9] == ("77", "BT-77", "2026-12-10", 40000, "confirmed", "bank_transfer", "order", "101", "KTD001")
    assert got[0][9] == datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    assert got[1][:9] == ("78", None, "2026-12-11", 100000, None, "cash", "opening_debt", "DK-5", "KTD002")  # unknown status → NULL
    assert rows(actx, """SELECT external_id, number, kind, status, total_minor, vat_minor, receivable_minor,
        completed_at - priced_at FROM biz_service_tickets WHERE source_id=:s""", s=tickets["id"]) == [
        ("501", "DV-501", "SUA_CHUA", "completed", 350000, 28000, 378000, timedelta(days=1))]
    # Free text of the app never lands in ONE.
    dump = rows(actx, "SELECT to_jsonb(r)::text FROM biz_receipts r WHERE source_id=:s", s=receipts["id"])
    assert not any('"note"' in d[0] for d in dump)


def fake_primary(ctx, entity, mapping, data, private):
    src = add(ctx, {"kind": "fake", "entity": entity, "name": f"Cũ {entity}", "config": {}, "mapping": mapping})
    sync.FAKE_DATA[src["id"]] = sync.SourceData(verify_value=src["verify_code"], rows=data)
    assert run(ctx, src, None, private) == {"succeeded": 1}
    return src


def test_nc_123_08_compare_mode_writes_nothing_and_records_differences(actx, keys):
    ident = {k: k for k in ("external_id", "ordered_at", "total", "status", "one_ref")}
    fake_primary(actx, "orders", ident, [
        {"external_id": "101", "ordered_at": "2026-12-10", "total": "500000", "status": "da_chot", "one_ref": "ONE-ABCDEF12"},
        {"external_id": "103", "ordered_at": "2026-12-09", "total": "250000", "status": "cancelled"},
        {"external_id": "99", "ordered_at": "2026-12-01", "total": "70000", "status": "da_giao"}], keys)
    fake_primary(actx, "order_lines", {k: k for k in ("external_id", "order_external_id", "quantity", "unit_price", "line_total")},
                 [{"external_id": "101:1", "order_external_id": "101", "quantity": "2", "unit_price": "250000",
                   "line_total": "500000"}], keys)
    api = add(actx, body("orders"))
    with actx["admin"].connect() as c:
        before = c.scalar(text("SELECT count(*) FROM biz_orders WHERE organization_id=:a"), actx)
    assert run(actx, api, FakeApp(), keys) == {"succeeded": 1}
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_orders WHERE organization_id=:a"), actx) == before
        assert c.scalar(text("SELECT count(*) FROM biz_order_lines WHERE source_id=:s"), {"s": api["id"]}) == 0
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": api["id"]}) == "active"
    out = {r["entity"]: r for r in actx["client"].get(f"/org/data-sources/{api['id']}/comparisons").json()}
    o = out["orders"]
    assert (o["api_rows"], o["primary_rows"], o["only_api"], o["only_primary"], o["mismatched"]) == (2, 3, 0, 1, 2)
    assert (o["api_sum"], o["primary_sum"]) == ("800000.000", "820000.000")
    # Only names of fields, never values: the old rows had no customer, and order 103 differs in total.
    assert o["samples"] == {"only_api": [], "only_primary": ["99"], "mismatched": ["101", "103"],
                            "fields": {"customer_external_id": 2, "total": 1}}
    lines = out["order_lines"]
    assert (lines["api_rows"], lines["primary_rows"], lines["only_api"], lines["mismatched"]) == (2, 1, 1, 0)
    assert lines["samples"]["only_api"] == ["103:1"]
    assert runs(actx, api["id"])[-1]["rows_written"] == 0
    # An entity with no primary source is counted only.
    receipts = add(actx, body("receipts"))
    assert run(actx, receipts, FakeApp(), keys) == {"succeeded": 1}
    r = actx["client"].get(f"/org/data-sources/{receipts['id']}/comparisons").json()[0]
    assert (r["entity"], r["api_rows"], r["primary_rows"], r["api_sum"], r["primary_sum"]) == ("receipts", 2, None, "140000.000", None)
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_receipts WHERE organization_id=:a"), actx) == 0


def test_nc_123_09_compare_customers_by_hash(actx, keys):
    fake_primary(actx, "customers", {k: k for k in ("external_id", "display_name", "phone", "tax_code")}, [
        {"external_id": "KTD001", "display_name": "Công ty A", "phone": "0909000000", "tax_code": "0312345678"},
        {"external_id": "KTD002", "display_name": "Anh B (cũ)"}], keys)
    api = add(actx, body("customers"))
    assert run(actx, api, FakeApp(), keys) == {"succeeded": 1}
    r = actx["client"].get(f"/org/data-sources/{api['id']}/comparisons").json()[0]
    assert (r["api_rows"], r["primary_rows"], r["mismatched"]) == (2, 2, 1)
    assert r["samples"]["fields"] == {"display_name": 1} and "0909" not in str(r)


def test_nc_123_10_purge_and_downgrade(actx, keys):
    api = add(actx, body("receipts"))
    assert run(actx, api, FakeApp(), keys) == {"succeeded": 1}
    result = subprocess.run(["alembic", "downgrade", "067_staff_targets"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "app API sources or receipts/service ticket sources would be lost" in result.stderr
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "136_more_process_switches"
    assert actx["client"].delete(f"/org/data-sources/{api['id']}").status_code == 200
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET deleted_at = now() - interval '31 days' WHERE id=:s"), {"s": api["id"]})
    sync.purge(actx["sync"], actx["a"])
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM source_comparisons WHERE source_id=:s"), {"s": api["id"]}) == 0


def test_nc_123_11_reader_sends_only_get():
    assert not any(hasattr(thanhduc_api.Reader, m) for m in ("post", "put", "patch", "delete"))
    app = FakeApp()
    with httpx.Client(transport=httpx.MockTransport(app.handler)) as client:
        reader = thanhduc_api.Reader(client, HOST, ADDRESS, PORT, KEY)
        assert len(reader.all("/one/v1/orders")) == 3
    many = FakeApp(data={"/one/v1/orders": [{"external_id": str(i)} for i in range(thanhduc_api.MAX_ROWS + 1)]})
    with httpx.Client(transport=httpx.MockTransport(many.handler)) as client, pytest.raises(thanhduc_api.AppApiError):
        thanhduc_api.Reader(client, HOST, ADDRESS, PORT, KEY).all("/one/v1/orders")
