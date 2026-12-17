"""ONE-166: Shopee / TikTok Shop order exports uploaded as they come, and the marketplace sales model."""
import marketplace_files as mf
import pytest
from sqlalchemy import text
from test_auth import context  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_repurchase085 import rctx  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)
from test_uploads import new_source, run, upload, workbook

KEY = {"ONE_CONTACT_HASH_KEY": "k" * 40}
SHOPEE_HEAD = ["Mã đơn hàng", "Ngày đặt hàng", "Trạng Thái Đơn Hàng", "Lý do hủy", "SKU sản phẩm", "Tên sản phẩm",
               "SKU phân loại hàng", "Tên phân loại hàng", "Giá gốc", "Giá ưu đãi", "Số lượng", "Tổng giá bán (sản phẩm)",
               "Tổng giá trị đơn hàng (VND)", "Người Mua", "Tên Người nhận", "Số điện thoại", "Tỉnh/Thành phố",
               "Địa chỉ nhận hàng"]
SHOPEE_ROWS = [
    ["2412170ABCDEF", "2026-12-01 10:23", "Hoàn thành", "", "M1", "Mực in 12A", "M1-DEN", "Đen", "200.000", "180.000", 2,
     "360.000", "395.000", "buyer_one", "Nguyễn Văn A", "******89", "TP. Hồ Chí Minh", "12 Đường X"],
    ["2412170ABCDEF", "2026-12-01 10:23", "Hoàn thành", "", "G1", "Giấy A4", "", "", "70.000", "35.000", 1,
     "35.000", "395.000", "buyer_one", "Nguyễn Văn A", "******89", "TP. Hồ Chí Minh", "12 Đường X"],
    ["2412180XYZ123", "2026-12-02 08:00", "Đã hủy", "Người mua hủy", "M1", "Mực in 12A", "M1-DEN", "Đen", "200.000",
     "180.000", 1, "180.000", "180.000", "buyer_two", "B", "******11", "Hà Nội", "Y"],
    ["2412190QWE456", "2026-12-03 09:00", "Đang vận chuyển", "", "M1", "Mực in 12A", "M1-DEN", "Đen", "200.000",
     "180.000", 1, "180.000", "180.000", "Buyer_One", "A", "******89", "TP. Hồ Chí Minh", "Z"],
]
TIKTOK_HEAD = ["Order ID", "Order Status", "Order Substatus", "Cancelation/Return Type", "SKU ID", "Seller SKU",
               "Product Name", "Variation", "Quantity", "SKU Unit Original Price", "SKU Subtotal After Discount",
               "Order Amount", "Created Time", "Buyer Username", "Recipient", "Phone #", "Province"]
TIKTOK_DESC = ["Platform unique order ID.", "Order status.", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""]
TIKTOK_ROWS = [
    ["579123456789012345", "Completed", "Delivered", "", "1729", "M1-DEN", "Mực in 12A", "Đen", "1", "VND 200,000",
     "VND 180,000", "VND 195,000", "12/01/2026 10:23:45 PM", "tt_buyer", "C", "(+84)******12", "Hồ Chí Minh"],
    ["579123456789099999", "Completed", "Delivered", "Return/Refund", "1729", "M1-DEN", "Mực in 12A", "Đen", "1",
     "VND 200,000", "VND 180,000", "VND 180,000", "12/02/2026 09:00:00 AM", "tt_buyer", "C", "(+84)******12", "Hồ Chí Minh"],
]


def as_rows(head, rows):
    return [dict(zip(head, r, strict=True)) for r in rows]


def test_shopee_rows_group_into_orders_with_lines_products_and_hashed_buyer():
    out = mf.to_orders(as_rows(SHOPEE_HEAD, SHOPEE_ROWS), "shopee_orders", "org-1", KEY)
    assert [o["external_id"] for o in out] == ["2412170ABCDEF", "2412180XYZ123", "2412190QWE456"]
    first = out[0]
    assert first["total"] == 395000 and first["channel"] == "Shopee" and first["status"] == "completed"
    assert first["ordered_at"] == "2026-12-01 10:23:00"
    assert [(ln["product_external_id"], ln["quantity"], ln["unit_price"], ln["line_total"]) for ln in first["lines"]] == [
        ("M1-DEN", 2, 180000, 360000), ("G1", 1, 35000, 35000)]
    assert {p["external_id"]: p["name"] for p in first["products"]} == {"M1-DEN": "Mực in 12A (Đen)", "G1": "Giấy A4"}
    assert out[1]["status"] == "cancelled" and out[2]["status"] == "open"
    # Same buyer (case and spaces ignored) on two orders, a different one on the other; the username is not kept.
    assert out[0]["customer_external_id"] == out[2]["customer_external_id"] != out[1]["customer_external_id"]
    assert "buyer_one" not in repr(out)
    # ONE-167: the recipient travels with the order (sync seals it); the address is not repeated with its province.
    assert first["recipient"] == {"name": "Nguyễn Văn A", "phone": "******89", "address": "12 Đường X, TP. Hồ Chí Minh"}
    assert "recipient" not in first["customer"]


def test_tiktok_english_export_skips_description_line_and_reads_us_dates():
    out = mf.to_orders(as_rows(TIKTOK_HEAD, [TIKTOK_DESC, *TIKTOK_ROWS]), "tiktok_orders", "org-1", KEY)
    assert [o["external_id"] for o in out] == ["579123456789012345", "579123456789099999"]
    assert out[0]["ordered_at"] == "2026-12-01 22:23:45" and out[0]["total"] == 180000 and out[0]["channel"] == "TikTok Shop"
    assert out[0]["lines"][0]["product_external_id"] == "M1-DEN" and out[1]["status"] == "returned"
    # The same username on another platform is another customer.
    shopee = mf.to_orders(as_rows(["Mã đơn hàng", "Ngày đặt hàng", "Số lượng", "Tổng giá trị đơn hàng (VND)", "Người Mua"],
                                  [["ABC123456", "2026-12-01", 1, 1000, "tt_buyer"]]), "shopee_orders", "org-1", KEY)
    assert shopee[0]["customer_external_id"] != out[0]["customer_external_id"]


def test_vietnamese_tiktok_headers_and_missing_columns():
    head = ["ID đơn hàng", "Trạng thái đơn hàng", "SKU người bán", "Tên sản phẩm", "Số lượng", "Tổng phụ SKU sau chiết khấu",
            "Thời gian tạo"]
    out = mf.to_orders(as_rows(head, [["579000000000000001", "Đã hủy", "S1", "Bút", "2", "20.000", "01/12/2026 08:00:00"]]),
                       "tiktok_orders", "org-1", KEY)
    assert out[0]["status"] == "cancelled" and out[0]["total"] == 20000 and out[0]["customer_external_id"] is None
    with pytest.raises(mf.TemplateMismatch):
        mf.to_orders([{"Mã": "1", "Tên": "x"}], "shopee_orders", "org-1", KEY)


def test_bad_cells_are_row_errors_not_a_failed_file():
    rows = as_rows(SHOPEE_HEAD, SHOPEE_ROWS[:1]) + [dict(zip(SHOPEE_HEAD, ["BAD000001", "hôm qua", *SHOPEE_ROWS[0][2:]], strict=True))]
    out = mf.to_orders(rows, "shopee_orders", "org-1", KEY)
    assert out[-1] == {"_error": "bad_date", "external_id": "BAD000001"}


def test_api_takes_a_template_source_without_mapping(yctx):  # noqa: F811
    body = {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
            "config": {"template": "shopee_orders"}}
    got = new_source(yctx, body)
    assert got["config"] == {"template": "shopee_orders"} and got["mapping"]["external_id"] == "external_id"
    for bad in ({"config": {"template": "lazada"}}, {"entity": "products"}, {"config": {"template": "shopee_orders", "sheet": "x"}},
                {"mapping": {"external_id": "Mã đơn hàng"}}):
        r = yctx["client"].post("/org/data-sources", json=body | bad)
        assert r.status_code == 422, bad


def test_upload_writes_orders_lines_products_customers_and_keeps_older_orders(yctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)
    source = new_source(yctx, {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
                               "config": {"template": "shopee_orders"}})
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *SHOPEE_ROWS])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        orders = dict(c.execute(text("SELECT external_id, status FROM biz_orders WHERE organization_id=:a"), yctx).all())
        lines = c.scalar(text("SELECT count(*) FROM biz_order_lines WHERE organization_id=:a AND product_id IS NOT NULL"), yctx)
        products = dict(c.execute(text("SELECT external_id, name FROM biz_products WHERE organization_id=:a"), yctx).all())
        buyers = c.execute(text("""SELECT count(DISTINCT customer_id) FROM biz_orders WHERE organization_id=:a"""), yctx).scalar()
        names = c.execute(text("SELECT display_name FROM biz_customers WHERE organization_id=:a"), yctx).scalars().all()
    assert orders == {"2412170ABCDEF": "completed", "2412180XYZ123": "cancelled", "2412190QWE456": "open"}
    assert lines == 4 and products == {"M1-DEN": "Mực in 12A (Đen)", "G1": "Giấy A4"} and buyers == 2
    assert all(n.startswith("Khách Shopee #") for n in names)
    # Next month's file has other orders: those of the first file stay.
    later = [["2501010NEW001", "2027-01-02 10:00", "Hoàn thành", "", "G1", "Giấy A4", "", "", "70.000", "35.000", 1,
              "35.000", "35.000", "buyer_three", "", "", "Hà Nội", ""]]
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *later])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_orders WHERE organization_id=:a"), yctx) == 4
    # A file of another kind fails clearly instead of writing nothing silently.
    assert upload(yctx, source, workbook([["Mã", "Tên"], ["1", "x"]])).status_code == 201
    assert run(yctx) == {"failed": 1}
    got = yctx["client"].get(f"/org/data-sources/{source['id']}").json()
    assert got["last_run"]["error_code"] == "template_mismatch"


def test_sales_model_is_in_the_profile_and_in_me(yctx):  # noqa: F811
    try:
        _sales_model_checks(yctx["client"])
    finally:
        with yctx["admin"].begin() as c:
            c.execute(text("DELETE FROM business_profiles WHERE organization_id=:a"), yctx)


def _sales_model_checks(client):
    assert client.get("/me").json()["sales_model"] == ""
    r = client.post("/org/business-profile", json={"document": {"name": "Shop", "sales_model": "marketplace"}})
    assert r.status_code == 201, r.text
    assert client.get("/me").json()["sales_model"] == "marketplace"
    assert client.post("/org/business-profile", json={"document": {"name": "Shop", "sales_model": "retail"}}).status_code == 422
    assert client.post("/org/business-profile", json={"document": {"name": "Shop"}}).status_code == 201
    assert client.get("/me").json()["sales_model"] == ""


def test_onboard_takes_the_sales_model():
    import onboard
    req = onboard.Request(org_name="Shop Sàn", owner_email="a@example.com", password="x" * 12, sales_model="marketplace")
    assert onboard.validate(req).sales_model == "marketplace"
    with pytest.raises(onboard.OnboardError):
        onboard.validate(onboard.Request(org_name="Shop", owner_email="a@example.com", password="x" * 12, sales_model="lazada"))
    assert "san TMDT" in onboard.format_summary({"name": "S", "slug": "s", "organization_id": "1", "owner_email": "a@x",
                                                 "policy_version": 1, "agents": {}, "budget_month": "2026-12-01",
                                                 "monthly_limit_minor": 1, "sales_model": "marketplace"})


def test_marketplace_buyers_get_no_call_or_message_case(rctx):  # noqa: F811
    """Review #350 M1: a buyer read from a marketplace export cannot be contacted outside the marketplace."""
    from test_repurchase085 import open_due, seed
    seed(rctx)
    with rctx["admin"].begin() as c:
        c.execute(text("""UPDATE data_sources SET kind='xlsx_upload', config='{"template": "shopee_orders"}'
          WHERE organization_id=:a"""), rctx)
    assert open_due(rctx) == 0
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET config='{}' WHERE organization_id=:a"), rctx)
    assert open_due(rctx) == 2


def test_buyer_hash_differs_between_organizations_and_platforms():
    """Review #350 L1."""
    a = mf.buyer_id("Buyer_One", "org-a", "shopee", KEY)
    assert a == mf.buyer_id(" buyer_one ", "org-a", "shopee", KEY)
    assert a != mf.buyer_id("buyer_one", "org-b", "shopee", KEY) and a != mf.buyer_id("buyer_one", "org-a", "tiktok_shop", KEY)
    assert mf.buyer_id("buyer_one", "org-a", "shopee", {}) is None and mf.buyer_id("***", "org-a", "shopee", KEY) is None


def test_dates_without_am_pm_follow_the_file():
    """Review #350 L2: '12/01/2026 10:23' is 12 January in a Vietnamese file and 1 December in an English TikTok file
    (US month first); a day above 12 anywhere in the column settles it."""
    en = ["Order ID", "Created Time", "Quantity", "Order Amount"]
    vi = ["ID đơn hàng", "Thời gian tạo", "Số lượng", "Số tiền đơn hàng"]
    row = ["579000000000000001", "12/01/2026 10:23", "1", "1000"]
    assert mf.to_orders(as_rows(en, [row]), "tiktok_orders", "o", KEY)[0]["ordered_at"] == "2026-12-01 10:23:00"
    assert mf.to_orders(as_rows(vi, [row]), "tiktok_orders", "o", KEY)[0]["ordered_at"] == "2026-01-12 10:23:00"
    later = ["579000000000000002", "25/11/2026 08:00", "1", "1000"]
    assert mf.to_orders(as_rows(en, [row, later]), "tiktok_orders", "o", KEY)[0]["ordered_at"] == "2026-01-12 10:23:00"
    us = ["579000000000000003", "11/25/2026 08:00", "1", "1000"]
    assert mf.to_orders(as_rows(vi, [row, us]), "tiktok_orders", "o", KEY)[0]["ordered_at"] == "2026-12-01 10:23:00"


def test_recipient_is_sealed_opened_by_owner_and_erased_for_good(yctx, monkeypatch):  # noqa: F811
    import secret_box
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)
    monkeypatch.setenv("ONE_RECIPIENT_PUBLIC_KEY", public)
    monkeypatch.setenv("ONE_RECIPIENT_PRIVATE_KEY", private)
    source = new_source(yctx, {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
                               "config": {"template": "shopee_orders"}})
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *SHOPEE_ROWS])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        stored = c.execute(text("SELECT sealed FROM biz_order_recipients WHERE organization_id=:a"), yctx).scalars().all()
        order = c.scalar(text("SELECT id FROM biz_orders WHERE organization_id=:a AND external_id='2412170ABCDEF'"), yctx)
        audit_before = c.scalar(text("SELECT count(*) FROM audit_events WHERE action='order.recipient_view'"))
    assert len(stored) == 3
    for blob in stored:
        assert "Nguyễn".encode() not in bytes(blob) and b"Hanoi" not in bytes(blob)
    client = yctx["client"]
    listing = client.get("/org/orders?days=30").json()["orders"]
    assert all(o["has_recipient"] for o in listing) and "Nguyễn" not in str(listing)
    got = client.get(f"/org/orders/{order}/recipient")
    assert got.status_code == 200
    assert got.json() == {"order_id": str(order), "code": "2412170ABCDEF", "name": "Nguyễn Văn A", "phone": "******89",
                          "address": "12 Đường X, TP. Hồ Chí Minh"}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE action='order.recipient_view'")) == audit_before + 1
    # Without the private key the API cannot open it.
    monkeypatch.delenv("ONE_RECIPIENT_PRIVATE_KEY")
    assert client.get(f"/org/orders/{order}/recipient").status_code == 503
    monkeypatch.setenv("ONE_RECIPIENT_PRIVATE_KEY", private)
    # Owner erases it; then it is gone, and uploading the same file again does not bring it back (review M1).
    assert client.delete(f"/org/orders/{order}/recipient").status_code == 200
    assert client.get(f"/org/orders/{order}/recipient").status_code == 404
    assert client.delete(f"/org/orders/{order}/recipient").status_code == 404
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE source_files SET sha256=repeat('0', 64) WHERE source_id=:s"), {"s": source["id"]})
        c.execute(text("UPDATE sync_runs SET created_at = created_at - interval '2 hours' WHERE source_id=:s"),
                  {"s": source["id"]})
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *SHOPEE_ROWS])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        kept = c.execute(text("""SELECT sealed IS NULL AND key_id IS NULL AND erased_at IS NOT NULL
          FROM biz_order_recipients WHERE order_id=:o"""), {"o": order}).scalar_one()
    assert kept is True
    assert client.get(f"/org/orders/{order}/recipient").status_code == 404
    erased = next(o for o in client.get("/org/orders?days=30").json()["orders"] if o["id"] == str(order))
    assert erased["has_recipient"] is False


def test_recipient_owner_only_and_capped_per_day(yctx, monkeypatch):  # noqa: F811
    """Review L1/L2: an admin cannot open recipients; the owner opens at most VIEWS_PER_DAY in 24 hours."""
    import order_recipients
    import secret_box
    from test_auth import sign_in
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)
    monkeypatch.setenv("ONE_RECIPIENT_PUBLIC_KEY", public)
    monkeypatch.setenv("ONE_RECIPIENT_PRIVATE_KEY", private)
    source = new_source(yctx, {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
                               "config": {"template": "shopee_orders"}})
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *SHOPEE_ROWS])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        order = c.scalar(text("SELECT id FROM biz_orders WHERE organization_id=:a AND external_id='2412170ABCDEF'"), yctx)
    client = yctx["client"]
    assert client.get(f"/org/orders/{order}/recipient").status_code == 200
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:mo"), {"mo": yctx["member_owner"]})
    try:
        sign_in(yctx)
        assert client.get(f"/org/orders/{order}/recipient").status_code == 403
        assert client.delete(f"/org/orders/{order}/recipient").status_code == 403
    finally:
        with yctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET role='owner' WHERE id=:mo"), {"mo": yctx["member_owner"]})
    sign_in(yctx)
    with yctx["admin"].begin() as c:
        for _ in range(order_recipients.VIEWS_PER_DAY - 1):
            c.execute(text("""INSERT INTO audit_events(id, organization_id, actor_type, actor_id, action)
              VALUES (gen_random_uuid(), :a, 'user', :o, 'order.recipient_view')"""),
                      {"a": yctx["a"], "o": yctx["owner"]})
    assert client.get(f"/org/orders/{order}/recipient").status_code == 429


def test_recipient_not_kept_without_key(yctx, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ONE_RECIPIENT_PUBLIC_KEY", raising=False)
    source = new_source(yctx, {"kind": "xlsx_upload", "entity": "orders", "name": "Đơn Shopee", "source_ref": None,
                               "config": {"template": "shopee_orders"}})
    assert upload(yctx, source, workbook([SHOPEE_HEAD, *SHOPEE_ROWS])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_order_recipients WHERE organization_id=:a"), yctx) == 0
    run_info = yctx["client"].get(f"/org/data-sources/{source['id']}").json()["last_run"]
    assert run_info["rows_written"] == 3


def test_api_opens_only_recipients_never_source_or_channel_secrets():
    """ONE-167: the API now holds one private key, ONE_RECIPIENT_PRIVATE_KEY; it still cannot open data source or
    channel secrets (NC-034-02 keeps open_sealed out of main.py)."""
    import pathlib
    here = pathlib.Path(__file__).parent
    module = (here / "order_recipients.py").read_text()
    assert "open_sealed" in module and "ONE_RECIPIENT_PRIVATE_KEY" in module
    for name in ("main.py", "order_recipients.py"):
        body = (here / name).read_text()
        assert "ONE_SECRETS_PRIVATE_KEY" not in body and "ONE_CHANNEL_PRIVATE_KEY" not in body, name
    compose = (here.parent.parent / "compose.yaml").read_text()
    api = compose.split("\n  api:\n", 1)[1].split("\n  sync:\n", 1)[0]
    assert "ONE_RECIPIENT_PRIVATE_KEY" in api and "ONE_SECRETS_PRIVATE_KEY" not in api and "ONE_CHANNEL_PRIVATE_KEY" not in api


# ONE-172: headers and value shapes of real Seller Center exports (17/12/2026), with invented values.
SHOPEE_REAL_HEAD = ["Mã đơn hàng", "Ngày đặt hàng", "Trạng Thái Đơn Hàng", "Trạng thái Trả hàng/Hoàn tiền", "SKU sản phẩm",
                    "Tên sản phẩm", "SKU phân loại hàng", "Tên phân loại hàng", "Giá gốc", "Người bán trợ giá",
                    "Tổng số tiền được người bán trợ giá", "Giá ưu đãi", "Số lượng", "Tổng số tiền Người mua thanh toán",
                    "Tổng giá trị đơn hàng (VND)", "Mã giảm giá của Shop", "Mã giảm giá của Shopee",
                    "Tổng số tiền người mua thanh toán", "Người Mua"]
RECEIVED = ("Người mua xác nhận đã nhận được hàng, tuy nhiên Người mua vẫn có thể gửi yêu cầu Trả hàng/Hoàn tiền "
            "tới ngày 2026-12-20.")


def test_shopee_real_export_shape_revenue_and_statuses():
    rows = [
        # 2 x 100.000 with 20.000 seller discount, 10.000 shop voucher (repeated per line), Shopee voucher 30.000.
        ["261201AAAAAA", "2026-12-01 10:00", RECEIVED, "", "P1", "Áo", "", "", "100000.00", "10000.00", "20000.00",
         None, "2", "180000.00", "185000.00", "10000.00", "30000.00", "185000.00", "u1"],
        ["261201AAAAAA", "2026-12-01 10:00", RECEIVED, "", "P2", "Quần", "", "", "50000.00", "0.00", "0.00",
         None, "1", "50000.00", "185000.00", "10000.00", "30000.00", "185000.00", "u1"],
        ["261202BBBBBB", "2026-12-02 11:00", "Hoàn thành", "Đã Chấp Thuận Yêu Cầu", "P1", "Áo", "", "",
         "100000.00", "0.00", "0.00", None, "1", "100000.00", "100000.00", "0.00", "0.00", "100000.00", "u2"],
        ["261203CCCCCC", "2026-12-03 12:00", "Đã giao", "Yêu cầu bị từ chối", "P1", "Áo", "", "",
         "100000.00", "0.00", "0.00", None, "1", "100000.00", "100000.00", "0.00", "0.00", "100000.00", "u3"],
    ]
    out = mf.to_orders(as_rows(SHOPEE_REAL_HEAD, rows), "shopee_orders", "org-1", KEY)
    first = out[0]
    # Goods after the shop's discount and voucher; the Shopee voucher is paid by Shopee and stays revenue.
    assert [ln["line_total"] for ln in first["lines"]] == [180000, 50000]
    assert first["total"] == 220000 and first["discount"] == 10000
    assert first["status"] == "completed"  # "received, may still ask for a return" is not a return
    assert out[1]["status"] == "returned"  # approved return request
    assert out[2]["status"] == "completed"  # a turned-down request is not a return


def test_tiktok_real_export_status_and_platform_discount():
    head = ["Order ID", "Order Status", "Order Substatus", "Cancelation/Return Type", "Seller SKU", "Product Name",
            "Variation", "Quantity", "SKU Unit Original Price", "SKU Subtotal Before Discount", "SKU Platform Discount",
            "SKU Seller Discount", "SKU Subtotal After Discount", "Order Amount", "Created Time", "Buyer Username"]
    desc = ["Platform unique order ID."] + [""] * (len(head) - 1)
    rows = [
        ["587000000000000001", "Đã hoàn tất", "Đã hoàn tất", "", "S1", "Bàn chải", "Đen", "1", "200000", "200000",
         "15000", "20000", "165000", "170000", "17/12/2026 15:30:32", "b1"],
        ["587000000000000002", "Đã vận chuyển", "Đang trung chuyển", "", "S1", "Bàn chải", "Đen", "1", "200000",
         "200000", "0", "0", "200000", "200000", "13/12/2026 08:00:00", "b2"],
        ["587000000000000003", "Đã hủy", "Đã hủy", "Cancel", "S1", "Bàn chải", "Đen", "1", "200000", "200000", "0",
         "0", "200000", "200000", "12/12/2026 08:00:00", "b3"],
    ]
    out = mf.to_orders(as_rows(head, [desc, *rows]), "tiktok_orders", "org-1", KEY)
    # TikTok pays its own discount: revenue = after discount + platform discount = before discount - seller discount.
    assert out[0]["total"] == 180000 and out[0]["status"] == "completed"
    assert out[0]["ordered_at"] == "2026-12-17 15:30:32"
    assert [o["status"] for o in out[1:]] == ["open", "cancelled"]


def _one_cell_per_row_element(rows):
    """An xlsx written like TikTok's export: every cell in its own <row r="n"> element."""
    import io
    import zipfile

    from openpyxl.utils import get_column_letter
    from test_uploads import rezip
    cells = "".join(f'<row r="{r}"><c r="{get_column_letter(c)}{r}" t="inlineStr"><is><t>{v}</t></is></c></row>'
                    for r, row in enumerate(rows, 1) for c, v in enumerate(row, 1))
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             f'spreadsheetml/2006/main"><dimension ref="A1"/><sheetData>{cells}</sheetData></worksheet>')
    base = workbook([["x"]])
    name = next(n for n in zipfile.ZipFile(io.BytesIO(base)).namelist() if n.startswith("xl/worksheets/sheet"))
    return rezip(base, replace={name: sheet.encode()})


def test_xlsx_with_one_cell_per_row_element_reads_every_column():
    import file_reader
    content = _one_cell_per_row_element([["Order ID", "Order Status", "Quantity"], ["587000000000000001", "Đã hủy", "2"]])
    assert file_reader.read_xlsx(content) == [{"Order ID": "587000000000000001", "Order Status": "Đã hủy",
                                               "Quantity": "2"}]


def test_nc_172_01_repeated_row_elements_are_bounded(monkeypatch):
    """Merging repeated <row r="n"> elements must not let a small file make the parser walk without end."""
    import file_reader
    monkeypatch.setattr(file_reader, "MAX_BLANK_ROWS", 5)
    # Every repeated element of row 1 counts toward the cell budget (here (1 + 3 + 5 + 1) x 100 x 2 = 2000).
    import io
    import zipfile

    from test_uploads import rezip
    cells = '<row r="1"><c r="A1" t="inlineStr"><is><t>a</t></is></c></row>' * 2100
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             f'spreadsheetml/2006/main"><sheetData>{cells}</sheetData></worksheet>')
    base = workbook([["x"]])
    name = next(n for n in zipfile.ZipFile(io.BytesIO(base)).namelist() if n.startswith("xl/worksheets/sheet"))
    with pytest.raises(file_reader.FileRejected, match="too_many_cells"):
        file_reader.read_xlsx(rezip(base, replace={name: sheet.encode()}), max_rows=3)


def test_return_column_counts_only_a_return_request():
    """Review #359 Low: a return column that holds some other word ("Không", "-") is not a return."""
    delivered = "Người mua xác nhận đã nhận được hàng"
    assert mf.status_of(delivered, "Không") == "completed"
    assert mf.status_of(delivered, "-") == "completed"
    assert mf.status_of(delivered, "") == "completed"
    assert mf.status_of(delivered, "Đã Chấp Thuận Yêu Cầu") == "returned"
    assert mf.status_of("Completed", "Return/Refund") == "returned"
    assert mf.status_of(delivered, "Yêu cầu bị từ chối") == "completed"
    assert mf.status_of("Cancelled", "Cancel") == "cancelled"
