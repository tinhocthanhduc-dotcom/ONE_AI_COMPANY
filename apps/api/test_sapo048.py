"""ONE-048 PR2 (ADR-0006 D4): Sapo source, read only, into the shared biz_* tables."""
import base64
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import egress
import httpx
import match_keys
import pytest
import sapo
import secret_box
import sync
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

KEY, SECRET_PART = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6", "f0e1d2c3b4a5968778695a4b3c2d1e0f"
SECRET = f"{KEY}:{SECRET_PART}"
NOW = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)


def body(entity, **extra):
    return {"kind": "sapo", "entity": entity, "name": f"Sapo {entity}", "config": {"store": "thanhduc"},
            "secret": SECRET} | extra


PRODUCTS = [{"id": 11, "name": "Mực HP 12A", "product_type": "Mực", "variants": [
                {"id": 1101, "title": "Default Title", "sku": "SP01", "price": "250000.0000",
                 "inventory_management": "bizweb", "inventory_quantity": 12}]},
            {"id": 12, "name": "Giấy A4", "product_type": "Giấy", "variants": [
                {"id": 1201, "title": "70gsm", "sku": "A4-70", "price": "65000.0000", "inventory_management": "bizweb",
                 "inventory_quantity": -2},
                {"id": 1202, "title": "80gsm", "sku": "", "price": 72000, "inventory_management": None,
                 "inventory_quantity": 0}]}]
CUSTOMERS = [{"id": 7, "first_name": "An", "last_name": "Nguyễn Văn", "phone": "0909000000", "email": "a@example.com",
              "addresses": [{"address1": "1 Lê Lợi"}]},
             {"id": 8, "first_name": "", "last_name": "Công ty B"}]
ORDERS = [{"id": 9001, "created_on": "2026-12-01T03:20:30Z", "total_price": "500000.0000", "total_discounts": "0.0000",
           "financial_status": "paid", "customer": {"id": 7, "phone": "0909000000"}, "note": "KM-THANG12 gọi 0909000000",
           "line_items": [{"id": 1, "variant_id": 1101, "product_id": 11, "quantity": 2, "price": "250000.0000"}]},
          {"id": 9002, "created_on": "2026-12-02T01:00:00Z", "total_price": "65000", "financial_status": "pending",
           "cancelled_on": "2026-12-02T02:00:00Z", "customer": None,
           "line_items": [{"id": 2, "variant_id": 1201, "quantity": 1, "price": "65000.0000"},
                          {"id": 3, "variant_id": 1202, "quantity": -1, "price": "72000"}]}]


class FakeStore:
    """Sapo Admin API double; pages with since_id like the real API (items in id order)."""

    def __init__(self, status=200, products=PRODUCTS, customers=CUSTOMERS, orders=ORDERS):
        self.status = status
        self.data = {"products": products, "customers": customers, "orders": orders}
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={})
        resource = request.url.path.removeprefix("/admin/").removesuffix(".json")
        since, limit = int(request.url.params["since_id"]), int(request.url.params["limit"])
        items = [i for i in self.data[resource] if i["id"] > since][:limit]
        return httpx.Response(200, json={resource: items})

    def connector(self):
        return sapo.make_connector(lambda name: httpx.Client(transport=httpx.MockTransport(self.handler)), now=NOW)


def add(ctx, data):
    r = ctx["client"].post("/org/data-sources", json=data)
    assert r.status_code == 201, r.text
    return r.json()


def run(ctx, source, store, private):
    assert ctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"sapo": store.connector()}, private)


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    return private


def test_nc_048_s01_source_shape(yctx, keys):  # noqa: F811
    src = add(yctx, body("products", config={"store": " ThanhDuc.mysapo.net "}))
    assert src["config"] == {"store": "thanhduc"} and src["has_secret"] and src["source_ref"] is None
    assert src["mapping"] == {k: k for k in sync.data_sources.SAPO_FIELDS["products"]}
    for bad in (body("receivables"), body("order_lines"), body("search_terms"), body("products", secret=None),
                body("products", secret="short:short"), body("products", config={"store": "evil.com"}),
                body("products", config={"store": "a.b.mysapo.net"}), body("products", config={}),
                body("products", config={"store": "thanhduc", "x": 1}), body("products", source_ref="x"),
                body("products", mapping={"external_id": "A", "name": "B"})):
        assert yctx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": "bad"}).status_code == 422
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": SECRET}).status_code == 200
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="sapo_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'sapo','products','x','{"store":"x"}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": yctx["a"], "code": "ONE-" + uuid4().hex, "o": yctx["owner"]})


def test_nc_048_s02_get_only_basic_auth_store_host(yctx, keys):  # noqa: F811
    store = FakeStore()
    src = add(yctx, body("products"))
    assert run(yctx, src, store, keys) == {"succeeded": 1}
    assert store.requests and all(r.method == "GET" for r in store.requests)
    assert all(r.url.host == "thanhduc.mysapo.net" and r.url.path == "/admin/products.json" for r in store.requests)
    expected = "Basic " + base64.b64encode(SECRET.encode()).decode()
    assert all(r.headers["authorization"] == expected for r in store.requests)
    with yctx["admin"].connect() as c:
        rows = c.execute(text("SELECT external_id, code, name, category, price_minor FROM biz_products WHERE source_id=:s ORDER BY 1"),
                         {"s": src["id"]}).all()
    assert rows == [("1101", "SP01", "Mực HP 12A", "Mực", 250000), ("1201", "A4-70", "Giấy A4 - 70gsm", "Giấy", 65000),
                    ("1202", None, "Giấy A4 - 80gsm", "Giấy", 72000)]


def test_nc_048_s03_wrong_key_and_errors(yctx, keys):  # noqa: F811
    src = add(yctx, body("customers"))
    for status, code in ((401, "provider_auth_failed"), (403, "no_access"), (429, "provider_unavailable"),
                         (503, "provider_unavailable"), (302, "redirect_refused")):
        assert run(yctx, src, FakeStore(status=status), keys) == {"failed": 1}
        assert runs(yctx, src["id"])[-1]["error_code"] == code
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT verified_at FROM data_sources WHERE id=:s"), {"s": src["id"]}) is None


def test_nc_048_s04_customers_name_only(yctx, keys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)  # ONE-099: phone kept only as a keyed hash
    store = FakeStore()
    src = add(yctx, body("customers"))
    assert run(yctx, src, store, keys) == {"succeeded": 1}
    assert store.requests[0].url.params["fields"] == "id,first_name,last_name,phone"
    with yctx["admin"].connect() as c:
        rows = c.execute(text("SELECT to_jsonb(t) - 'id' - 'organization_id' - 'source_id' - 'synced_at' - 'phone_hash' - 'tax_hash' FROM biz_customers t "
                              "WHERE source_id=:s ORDER BY external_id"), {"s": src["id"]}).scalars().all()
    assert [r["display_name"] for r in rows] == ["Nguyễn Văn An", "Công ty B"]
    dump = repr(rows)
    assert "0909" not in dump and "Lê Lợi" not in dump and "@" not in dump
    with yctx["admin"].connect() as c:
        hashed = c.scalar(text("SELECT phone_hash FROM biz_customers WHERE source_id=:s AND external_id='7'"), {"s": src["id"]})
    assert bytes(hashed) == match_keys.digest("phone", "0909000000", yctx["a"])


def test_nc_048_s05_inventory_tracked_variants(yctx, keys):  # noqa: F811
    products, stock = add(yctx, body("products")), add(yctx, body("inventory"))
    store = FakeStore()
    assert run(yctx, products, store, keys) == {"succeeded": 1}
    assert run(yctx, stock, store, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        rows = c.execute(text("""SELECT i.external_id, i.quantity, p.code FROM biz_inventory i
          LEFT JOIN biz_products p ON p.id = i.product_id WHERE i.source_id=:s ORDER BY 1"""), {"s": stock["id"]}).all()
    assert [(r[0], float(r[1]), r[2]) for r in rows] == [("1101", 12.0, "SP01"), ("1201", -2.0, "A4-70")]


def test_nc_048_s06_orders_with_lines_window_no_notes(yctx, keys):  # noqa: F811
    products, orders = add(yctx, body("products")), add(yctx, body("orders"))
    store = FakeStore()
    assert run(yctx, products, store, keys) == {"succeeded": 1}
    assert run(yctx, orders, store, keys) == {"succeeded": 1}
    call = next(r for r in store.requests if r.url.path == "/admin/orders.json")
    assert call.url.params["status"] == "any" and call.url.params["created_on_min"] == "2026-09-09 03:00"
    with yctx["admin"].connect() as c:
        got = c.execute(text("SELECT external_id, total_minor, status, channel, ordered_at FROM biz_orders WHERE source_id=:s ORDER BY 1"),
                        {"s": orders["id"]}).all()
        lines = c.execute(text("""SELECT l.external_id, l.quantity, l.line_total_minor, p.code FROM biz_order_lines l
          LEFT JOIN biz_products p ON p.id = l.product_id WHERE l.source_id=:s ORDER BY 1"""), {"s": orders["id"]}).all()
        everything = c.execute(text("SELECT to_jsonb(o)::text FROM biz_orders o WHERE source_id=:s"), {"s": orders["id"]}).scalars().all()
    assert [g[:4] for g in got] == [("9001", 500000, "paid", "sapo"), ("9002", 65000, "cancelled", "sapo")]
    assert got[0][4] == datetime(2026, 12, 1, 3, 20, 30, tzinfo=UTC)
    assert [(x[0], float(x[1]), x[2], x[3]) for x in lines] == [("9001:1", 2.0, 500000, "SP01"), ("9002:2", 1.0, 65000, "A4-70")]
    assert runs(yctx, orders["id"])[-1]["skip_reasons"] == {"line_bad_number": 1}
    assert not any("KM-THANG12" in e or "0909" in e for e in everything)
    # A later read covers a window: older orders stay.
    assert run(yctx, orders, FakeStore(orders=[ORDERS[0]]), keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_orders WHERE source_id=:s"), {"s": orders["id"]}) == 2


def test_nc_048_s07_since_id_paging_and_cap(monkeypatch):
    many = [{"id": i, "first_name": f"K{i}"} for i in range(1, 601)]
    store = FakeStore(customers=many)
    rows = store.connector()({"entity": "customers", "config": {"store": "thanhduc"}, "verify_code": "x"}, SECRET).rows
    assert len(rows) == 600 and [r.url.params["since_id"] for r in store.requests] == ["0", "250", "500"]
    monkeypatch.setattr(sapo, "MAX_ROWS", 300)
    with pytest.raises(sync.SyncFailed) as exc:
        FakeStore(customers=many).connector()({"entity": "customers", "config": {"store": "thanhduc"}, "verify_code": "x"}, SECRET)
    assert exc.value.code == "too_many_rows"


def test_nc_048_s08_only_the_store_host_over_the_guard(monkeypatch):
    assert sapo.host("thanhduc") == "thanhduc.mysapo.net"
    for bad in ("evil.com", "x.mysapo.net.evil.com", "a/b", "", None, "thanhduc.mysapo.net/x"):
        assert sapo.check_store(bad) is None, bad
    monkeypatch.setattr(egress.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(sync.SyncFailed) as exc:
        sapo.make_connector()({"entity": "products", "config": {"store": "thanhduc"}, "verify_code": "x"}, SECRET)
    assert exc.value.code in ("egress_refused", "provider_unavailable")
    with pytest.raises(sync.SyncFailed) as exc:
        sapo.make_connector()({"entity": "products", "config": {"store": "thanhduc"}, "verify_code": "x"}, None)
    assert exc.value.code == "secret_error"


def test_nc_048_s09_no_write_method():
    assert {n for n in vars(sapo.Reader) if not n.startswith("_")} == {"page", "all"}
    source = Path(sapo.__file__).read_text(encoding="utf-8")
    assert '"GET"' in source and not any(m in source for m in ('"POST"', '"PUT"', '"DELETE"', '"PATCH"'))
