"""ONE-048 (ADR-0006 D4): KiotViet source, read only, into the shared biz_* tables."""
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import egress
import httpx
import kiotviet
import match_keys
import pytest
import secret_box
import sync
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

SECRET = "0f1e2d3c-aaaa-bbbb:Sup3rS3cretValue"
NOW = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)


def body(entity, **extra):
    return {"kind": "kiotviet", "entity": entity, "name": f"KiotViet {entity}", "config": {"retailer": "thanhduc"},
            "secret": SECRET} | extra


PRODUCTS = [{"id": 101, "code": "SP01", "fullName": "Mực HP 12A", "categoryName": "Mực", "unit": "hộp",
             "basePrice": 250000.0, "isActive": True,
             "inventories": [{"productId": 101, "branchId": 1, "branchName": "Q1", "onHand": 12.0},
                             {"productId": 101, "branchId": 2, "branchName": "Q7", "onHand": -1}]},
            {"id": 102, "code": "SP02", "fullName": "Máy in cũ", "basePrice": 1500000, "isActive": False, "inventories": []}]
CUSTOMERS = [{"id": 7, "code": "KH07", "name": "Công ty A", "contactNumber": "0909000000", "address": "1 Lê Lợi",
              "email": "a@example.com", "debt": 300000.0},
             {"id": 8, "code": "KH08", "name": "Anh B", "contactNumber": "0911", "debt": 0},
             {"id": 9, "code": "KH09", "name": "Chị C", "debt": -50000}]
INVOICES = [{"id": 5001, "code": "HD5001", "purchaseDate": "2026-12-01T10:20:30.1230000", "total": 500000.0, "discount": 0,
             "customerId": 7, "statusValue": "Hoàn thành", "description": "KM-THANG12 gọi 0909000000",
             "invoiceDetails": [{"productId": 101, "productCode": "SP01", "quantity": 2, "price": 250000, "subTotal": 500000}]},
            {"id": 5002, "purchaseDate": "2026-12-02T08:00:00", "total": 250000, "customerId": None,
             "invoiceDetails": [{"productId": 101, "quantity": 1, "price": 250000},
                                {"productId": 999, "quantity": -1, "price": 250000}]}]


class FakeShop:
    """KiotViet token endpoint and Public API double."""

    def __init__(self, token_status=200, api_status=200, products=PRODUCTS, customers=CUSTOMERS, invoices=INVOICES):
        self.token_status, self.api_status = token_status, api_status
        self.data = {"/products": products, "/customers": customers, "/invoices": invoices}
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        if request.url.host == "id.kiotviet.vn":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400, "token_type": "Bearer"})
        if self.api_status != 200:
            return httpx.Response(self.api_status, json={})
        items = self.data[request.url.path]
        start, size = int(request.url.params["currentItem"]), int(request.url.params["pageSize"])
        return httpx.Response(200, json={"total": len(items), "pageSize": size, "data": items[start:start + size]})

    def connector(self):
        return kiotviet.make_connector(lambda: httpx.Client(transport=httpx.MockTransport(self.handler)), now=NOW)


def add(ctx, data):
    r = ctx["client"].post("/org/data-sources", json=data)
    assert r.status_code == 201, r.text
    return r.json()


def run(ctx, source, shop, private):
    assert ctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"kiotviet": shop.connector()}, private)


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    return private


def test_nc_048_01_source_shape(yctx, keys):  # noqa: F811
    src = add(yctx, body("products", config={"retailer": " ThanhDuc "}))
    assert src["config"] == {"retailer": "thanhduc"} and src["has_secret"] and src["source_ref"] is None
    assert src["mapping"] == {k: k for k in sync.data_sources.KIOTVIET_FIELDS["products"]}
    for bad in (body("order_lines"), body("search_terms"), body("products", secret=None), body("products", secret="nocolon"),
                body("products", config={"retailer": "thanhduc", "x": 1}), body("products", config={"retailer": "a/b"}),
                body("products", config={}), body("products", source_ref="thanhduc"),
                body("products", mapping={"external_id": "A", "name": "B"})):
        assert yctx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    # The key can be rotated, in the same shape only.
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": "bad"}).status_code == 422
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": SECRET}).status_code == 200
    # The database refuses a KiotViet source without its key.
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="kiotviet_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'kiotviet','products','x','{"retailer":"x"}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": yctx["a"], "code": "ONE-" + uuid4().hex, "o": yctx["owner"]})


def test_nc_048_02_only_get_after_the_token_and_headers(yctx, keys):  # noqa: F811
    shop = FakeShop()
    src = add(yctx, body("products"))
    assert run(yctx, src, shop, keys) == {"succeeded": 1}
    token, *rest = shop.requests
    assert token.method == "POST" and str(token.url) == kiotviet.TOKEN_URL
    form = parse_qs(token.content.decode())
    assert form == {"scopes": ["PublicApi.Access"], "grant_type": ["client_credentials"],
                    "client_id": ["0f1e2d3c-aaaa-bbbb"], "client_secret": ["Sup3rS3cretValue"]}
    assert rest and all(r.method == "GET" and r.url.host == "public.kiotapi.com" for r in rest)
    assert all(r.headers["retailer"] == "thanhduc" and r.headers["authorization"] == "Bearer tok" for r in rest)
    with yctx["admin"].connect() as c:
        rows = c.execute(text("SELECT external_id, code, name, price_minor, status FROM biz_products WHERE source_id=:s ORDER BY 1"),
                         {"s": src["id"]}).all()
    assert rows == [("101", "SP01", "Mực HP 12A", 250000, "active"), ("102", "SP02", "Máy in cũ", 1500000, "inactive")]
    assert runs(yctx, src["id"])[-1]["status"] == "succeeded"


def test_nc_048_03_wrong_key_reads_nothing_and_never_verifies(yctx, keys):  # noqa: F811
    shop = FakeShop(token_status=400)
    src = add(yctx, body("customers"))
    assert run(yctx, src, shop, keys) == {"failed": 1}
    assert [r.url.host for r in shop.requests] == ["id.kiotviet.vn"]
    assert runs(yctx, src["id"])[-1]["error_code"] == "provider_auth_failed"
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT verified_at FROM data_sources WHERE id=:s"), {"s": src["id"]}) is None
    for status, code in ((429, "provider_unavailable"), (403, "no_access"), (500, "provider_unavailable")):
        assert run(yctx, src, FakeShop(api_status=status), keys) == {"failed": 1}
        assert runs(yctx, src["id"])[-1]["error_code"] == code


def test_nc_048_04_customers_keep_no_contact_details(yctx, keys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)  # ONE-099: phone kept only as a keyed hash
    customers, debts = add(yctx, body("customers")), add(yctx, body("receivables"))
    shop = FakeShop()
    assert run(yctx, customers, shop, keys) == {"succeeded": 1}
    assert run(yctx, debts, shop, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        rows = c.execute(text("SELECT to_jsonb(t) - 'id' - 'organization_id' - 'source_id' - 'synced_at' - 'phone_hash' - 'tax_hash' FROM biz_customers t "
                              "WHERE source_id=:s ORDER BY external_id"), {"s": customers["id"]}).scalars().all()
        debt = c.execute(text("""SELECT r.external_id, r.amount_minor, cu.code FROM biz_receivables r
          LEFT JOIN biz_customers cu ON cu.id = r.customer_id WHERE r.source_id=:s"""), {"s": debts["id"]}).all()
    assert [r["display_name"] for r in rows] == ["Công ty A", "Anh B", "Chị C"]
    dump = repr(rows)
    assert "0909" not in dump and "Lê Lợi" not in dump and "@" not in dump
    with yctx["admin"].connect() as c:
        hashed = c.scalar(text("SELECT phone_hash FROM biz_customers WHERE source_id=:s AND external_id='7'"), {"s": customers["id"]})
    assert bytes(hashed) == match_keys.digest("phone", "0909000000", yctx["a"])
    # Only positive debt is a receivable.
    assert debt == [("7", 300000, "KH07")]


def test_nc_048_05_inventory_per_branch(yctx, keys):  # noqa: F811
    products, stock = add(yctx, body("products")), add(yctx, body("inventory"))
    shop = FakeShop()
    assert run(yctx, products, shop, keys) == {"succeeded": 1}
    assert run(yctx, stock, shop, keys) == {"succeeded": 1}
    assert any(r.url.params.get("includeInventory") == "true" for r in shop.requests)
    with yctx["admin"].connect() as c:
        rows = c.execute(text("""SELECT i.external_id, i.warehouse, i.quantity, p.code FROM biz_inventory i
          LEFT JOIN biz_products p ON p.id = i.product_id WHERE i.source_id=:s ORDER BY 1"""), {"s": stock["id"]}).all()
    assert [(r[0], r[1], float(r[2]), r[3]) for r in rows] == [("101:1", "Q1", 12.0, "SP01"), ("101:2", "Q7", -1.0, "SP01")]


def test_nc_048_06_invoices_with_lines_window_and_no_notes(yctx, keys):  # noqa: F811
    orders = add(yctx, body("orders"))
    shop = FakeShop()
    assert run(yctx, orders, shop, keys) == {"succeeded": 1}
    call = next(r for r in shop.requests if r.url.path == "/invoices")
    # 90 days back from today in Vietnam (08/12 10:00), through tomorrow.
    assert (call.url.params["fromPurchaseDate"], call.url.params["toPurchaseDate"]) == ("2026-09-09", "2026-12-09")
    with yctx["admin"].connect() as c:
        got = c.execute(text("SELECT external_id, total_minor, status, channel, ordered_at FROM biz_orders WHERE source_id=:s ORDER BY 1"),
                        {"s": orders["id"]}).all()
        lines = c.execute(text("""SELECT l.external_id, l.quantity, l.line_total_minor, o.external_id FROM biz_order_lines l
          JOIN biz_orders o ON o.id = l.order_id WHERE l.source_id=:s ORDER BY 1"""), {"s": orders["id"]}).all()
        everything = c.execute(text("SELECT to_jsonb(o)::text FROM biz_orders o WHERE source_id=:s"), {"s": orders["id"]}).scalars().all()
    assert [g[:4] for g in got] == [("5001", 500000, "Hoàn thành", "kiotviet"), ("5002", 250000, None, "kiotviet")]
    assert got[0][4] == datetime(2026, 12, 1, 3, 20, 30, tzinfo=UTC)
    # Line totals computed when KiotViet omits them; the negative line is skipped and counted.
    assert [(x[0], float(x[1]), x[2], x[3]) for x in lines] == [("5001:1", 2.0, 500000, "5001"), ("5002:1", 1.0, 250000, "5002")]
    assert runs(yctx, orders["id"])[-1]["skip_reasons"] == {"line_bad_number": 1}
    # The invoice note (may hold a phone number or a campaign code) is not stored (I2 → ONE-050).
    assert not any("KM-THANG12" in e or "0909" in e for e in everything)
    # A later read covers a window: older orders stay; a line gone from an invoice goes.
    shop2 = FakeShop(invoices=[INVOICES[0] | {"invoiceDetails": []}])
    assert run(yctx, orders, shop2, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_orders WHERE source_id=:s"), {"s": orders["id"]}) == 2
        assert c.execute(text("SELECT external_id FROM biz_order_lines WHERE source_id=:s"), {"s": orders["id"]}).scalars().all() == ["5002:1"]


def test_nc_048_07_paging_and_row_cap(monkeypatch):
    many = [{"id": i, "fullName": f"SP {i}", "isActive": True} for i in range(250)]
    shop = FakeShop(products=many)
    rows = shop.connector()({"entity": "products", "config": {"retailer": "thanhduc"}, "verify_code": "ONE-x"}, SECRET).rows
    assert len(rows) == 250 and [r.url.params["currentItem"] for r in shop.requests[1:]] == ["0", "100", "200"]
    monkeypatch.setattr(kiotviet, "MAX_ROWS", 150)
    with pytest.raises(sync.SyncFailed) as exc:
        FakeShop(products=many).connector()({"entity": "products", "config": {"retailer": "thanhduc"}, "verify_code": "x"}, SECRET)
    assert exc.value.code == "too_many_rows"


def test_nc_048_08_only_kiotviet_hosts_over_the_guard(monkeypatch):
    assert frozenset({"id.kiotviet.vn", "public.kiotapi.com"}) == kiotviet.HOSTS
    for url in ("https://evil.invalid/x", "https://public.kiotapi.com:8443/x", "http://public.kiotapi.com/x"):
        with pytest.raises(egress.EgressError):
            egress.check_url(url, kiotviet.HOSTS)
    monkeypatch.setattr(egress.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(sync.SyncFailed) as exc:
        kiotviet.make_connector()({"entity": "products", "config": {"retailer": "thanhduc"}, "verify_code": "x"}, SECRET)
    assert exc.value.code in ("egress_refused", "provider_unavailable")
    with pytest.raises(sync.SyncFailed) as exc:
        kiotviet.make_connector()({"entity": "products", "config": {"retailer": "thanhduc"}, "verify_code": "x"}, None)
    assert exc.value.code == "secret_error"


def test_nc_048_09_reader_has_no_write_method():
    # Only the token request is a POST; the reader object exposes GET paging and nothing else.
    assert {n for n in vars(kiotviet.Reader) if not n.startswith("_")} == {"page", "all"}
    source = Path(kiotviet.__file__).read_text(encoding="utf-8")
    assert source.count('"POST"') == 1 and '"PUT"' not in source and '"DELETE"' not in source and '"PATCH"' not in source


def test_nc_048_10_times_with_a_zone_become_vietnam_time():
    assert kiotviet.vn_timestamp("2026-12-01T10:20:30.1230000") == "2026-12-01 10:20:30"
    assert kiotviet.vn_timestamp("2026-12-01T10:20:30Z") == "2026-12-01 17:20:30"
    assert kiotviet.vn_timestamp("2026-12-01T10:20:30+07:00") == "2026-12-01 10:20:30"
    assert kiotviet.vn_timestamp("2026-12-01T23:00:00-01:00") == "2026-12-02 07:00:00"
    for bad in ("01/12/2026", "2026-12-01", "2026-12-01T25:00:00Z", None, 5):
        assert kiotviet.vn_timestamp(bad) is None


def test_nc_048_11_references_stay_within_kiotviet(yctx, keys):  # noqa: F811
    """#115 L1/L2: another source with the same small ids is never linked to KiotViet rows."""
    other_products = add(yctx, {"kind": "fake", "entity": "products", "name": "Excel SP",
                                "mapping": {"external_id": "Mã", "name": "Tên"}})
    other_orders = add(yctx, {"kind": "fake", "entity": "orders", "name": "Excel HĐ",
                              "mapping": {"external_id": "Mã", "ordered_at": "Ngày", "total": "Tổng"}})
    sync.FAKE_DATA[other_products["id"]] = sync.SourceData(other_products["verify_code"], [{"Mã": "101", "Tên": "Giấy A4"}])
    sync.FAKE_DATA[other_orders["id"]] = sync.SourceData(other_orders["verify_code"],
                                                         [{"Mã": "5001", "Ngày": "2026-12-01", "Tổng": "1"}])
    for src in (other_products, other_orders):
        assert yctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), {"fake": sync.fake_connector}) == {"succeeded": 2}
    shop = FakeShop()
    stock, orders = add(yctx, body("inventory")), add(yctx, body("orders"))
    # KiotViet products not read yet: the stock row must not link to the Excel product "101".
    assert run(yctx, stock, shop, keys) == {"succeeded": 1}
    assert run(yctx, orders, shop, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_inventory WHERE source_id=:s AND product_id IS NOT NULL"),
                        {"s": stock["id"]}) == 0
        # Lines of invoice 5001 hang on the KiotViet order, never on the Excel order with the same id.
        owners = c.execute(text("""SELECT DISTINCT o.source_id FROM biz_order_lines l JOIN biz_orders o ON o.id=l.order_id
          WHERE l.source_id=:s"""), {"s": orders["id"]}).scalars().all()
        excel_lines = c.scalar(text("""SELECT count(*) FROM biz_order_lines l JOIN biz_orders o ON o.id=l.order_id
          WHERE o.source_id=:s"""), {"s": other_orders["id"]})
    assert [str(x) for x in owners] == [orders["id"]] and excel_lines == 0
    products = add(yctx, body("products"))
    assert run(yctx, products, shop, keys) == {"succeeded": 1}
    assert run(yctx, stock, shop, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        linked = c.execute(text("""SELECT DISTINCT p.source_id FROM biz_inventory i JOIN biz_products p ON p.id=i.product_id
          WHERE i.source_id=:s"""), {"s": stock["id"]}).scalars().all()
    assert [str(x) for x in linked] == [products["id"]]
