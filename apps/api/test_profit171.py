"""ONE-171: real profit after marketplace fees (fees from the Shopee order export, cost from the stock book)."""
import pytest
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)
from test_uploads import new_source, run, upload, workbook

HEAD = ["Mã đơn hàng", "Ngày đặt hàng", "Trạng Thái Đơn Hàng", "SKU sản phẩm", "Tên sản phẩm", "SKU phân loại hàng",
        "Giá gốc", "Tổng số tiền được người bán trợ giá", "Số lượng", "Tổng giá trị đơn hàng (VND)",
        "Mã giảm giá của Shop", "Phí cố định", "Phí Dịch Vụ", "Phí xử lý giao dịch", "Người Mua"]
ROWS = [
    # Order 1: two lines (fees and voucher repeated on each line), revenue 300.000 - 20.000 = 280.000, fees 30.000.
    ["261201AAAAAA", "2026-12-01 10:00", "Hoàn thành", "A1", "Áo", "", "100000", "0", "2", "250000", "20000",
     "20000", "3000", "7000", "u1"],
    ["261201AAAAAA", "2026-12-01 10:00", "Hoàn thành", "B1", "Quần", "", "100000", "0", "1", "250000", "20000",
     "20000", "3000", "7000", "u1"],
    # Order 2: B1 x1, revenue 100.000, fees 10.000.
    ["261202BBBBBB", "2026-12-02 10:00", "Đã giao", "B1", "Quần", "", "100000", "0", "1", "100000", "0",
     "6000", "1000", "3000", "u2"],
    # Cancelled: neither revenue nor fees.
    ["261203CCCCCC", "2026-12-03 10:00", "Đã hủy", "A1", "Áo", "", "100000", "0", "5", "500000", "0", "0", "0", "0", "u3"],
    # November: outside the month.
    ["261130DDDDDD", "2026-11-30 10:00", "Hoàn thành", "A1", "Áo", "", "100000", "0", "1", "100000", "0",
     "6000", "1000", "3000", "u4"],
]


@pytest.fixture
def pctx(yctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)
    yield yctx
    with yctx["admin"].begin() as c:
        c.execute(text("DELETE FROM stock_moves WHERE organization_id IN (:a, :b)"), yctx)


def test_profit_after_fees_and_cost_of_goods(pctx):
    source = new_source(pctx, {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
                               "config": {"template": "shopee_orders"}})
    assert upload(pctx, source, workbook([HEAD, *ROWS])).status_code == 201
    assert run(pctx) == {"succeeded": 1}
    with pctx["admin"].connect() as c:
        fees = c.execute(text("""SELECT o.external_id, f.basis, f.fee_minor, f.parts FROM biz_order_fees f
          JOIN biz_orders o ON o.id = f.order_id WHERE f.organization_id = :a ORDER BY 1"""), pctx).all()
    assert [(f[0], f[1], f[2]) for f in fees] == [
        ("261130DDDDDD", "estimate", 10000), ("261201AAAAAA", "estimate", 30000), ("261202BBBBBB", "estimate", 10000),
        ("261203CCCCCC", "estimate", 0)]
    assert fees[1][3] == {"fixed": 20000, "service": 3000, "payment": 7000}
    client = pctx["client"]
    # Cost of A1 from the stock book (weighted 40.000); B1 has no cost yet.
    assert client.post("/org/stock/moves", json={"kind": "count", "moved_on": "2026-11-01", "lines": [
        {"sku": "A1", "quantity": 10, "unit_cost_minor": 40000}]}).status_code == 201
    body = client.get("/org/profit", params={"month": "2026-12"}).json()
    t = body["total"]
    assert (t["orders"], t["revenue_minor"], t["fee_minor"]) == (2, 380000, 40000)
    assert t["cogs_minor"] == 2 * 40000 and t["units"] == 4 and t["units_without_cost"] == 2
    assert t["profit_minor"] == 380000 - 40000 - 80000
    assert (t["orders_estimated"], t["orders_settled"], t["orders_without_fees"]) == (2, 0, 0)
    assert body["fee_parts"] == {"fixed": 26000, "payment": 10000, "service": 4000}
    assert body["channels"][0]["channel"] == "Shopee"
    a1 = next(p for p in body["products"] if p["key"] == "A1")
    # A1 is 2/3 of order 1: revenue 280.000 x 2/3, fees 30.000 x 2/3.
    assert (a1["revenue_minor"], a1["fee_minor"], a1["cogs_minor"]) == (186667, 20000, 80000)
    assert client.get("/org/profit", params={"month": "2026-13"}).status_code == 422
    assert client.get("/org/profit", params={"month": "2026-11"}).json()["total"]["fee_minor"] == 10000


def test_profit_is_admin_only(pctx):
    viewer = sign_in(pctx, "viewer")
    assert viewer.get("/org/profit").status_code == 403
