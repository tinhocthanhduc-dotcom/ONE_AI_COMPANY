"""ONE-228: a question in plain words → one catalogue entry → figures computed from the synced data."""
# ruff: noqa: F811
from datetime import UTC, date, datetime, timedelta

import ask
import biz_metrics
import main
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from tenant import TenantContext
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import VN, Seed, mctx, seed_b  # noqa: F401
from test_staff081 import as_role

DAY = date(2026, 12, 26)  # a Saturday
NOW = datetime.now(UTC)
TODAY = datetime.now(VN).date()
PARTS = {"inventory": ("purchases", "payables"), "service_tickets": ("jobs",)}


def key(question):
    return ask.match(question, DAY)[0]


@pytest.mark.parametrize(("question", "expected"), [
    ("tháng này ai nợ nhiều nhất?", "debt_top"),
    ("Thang nay ai no nhieu nhat", "debt_top"),
    ("tổng công nợ khách hàng hiện tại", "debt_top"),
    ("khách nào nợ quá hạn", "debt_overdue"),
    ("ai nợ lâu nhất vậy em", "debt_overdue"),
    ("mình nợ nhà cung cấp bao nhiêu", "payables"),
    ("Mình đang nợ ai", "payables"),
    ("công nợ NCC", "payables"),
    ("doanh thu tuần này", "revenue"),
    ("hôm qua bán được bao nhiêu", "revenue"),
    ("tháng 11 có bao nhiêu đơn", "revenue"),
    ("hôm nay thu được bao nhiêu tiền", "cash_in"),
    ("hàng nào bán chạy tháng trước", "top_products"),
    ("khách nào mua nhiều nhất năm nay", "top_customers"),
    ("khách nào lâu rồi không mua", "quiet_customers"),
    ("khách nào lâu không mua lại", "quiet_customers"),
    ("cần nhập hàng gì", "restock"),
    ("mực nào sắp hết hàng", "restock"),
    ("hàng nào tồn lâu không bán", "slow_stock"),
    ("báo giá sửa nào khách chưa trả lời", "repair_quotes"),
    ("máy nào sửa xong khách chưa lấy", "machines_ready"),
    ("phiếu sửa nào trễ hẹn", "late_jobs"),
    ("máy ai sắp hết bảo hành", "warranty"),
    ("việc nào quá hạn", "late_work"),
    ("tháng trước lãi bao nhiêu", "profit"),
    ("tồn kho trị giá bao nhiêu", "stock_value"),
    ("thời tiết hôm nay thế nào", None),
    ("nó đi đâu rồi", None),
    ("", None),
])
def test_nc_228_01_words_pick_the_entry(question, expected):
    assert key(question) == expected


def test_nc_228_02_every_title_is_understood_as_itself():
    for q in ask.CATALOGUE.values():
        if q.key != "debt_customer":
            assert key(q.title) == q.key, q.title


@pytest.mark.parametrize(("question", "name"), [
    ("Công ty Minh An nợ bao nhiêu", "minh an"), ("công nợ của anh Hùng", "hung"), ("Minh nợ bao nhiêu tiền", "minh"),
    ("Trường tiểu học An Lạc còn nợ không", "truong tieu hoc an lac"), ("KTD0123 nợ bao nhiêu", "ktd0123"),
    ("tháng này chị Lan nợ nhiều nhất không", "lan"), ("khách hàng nào đang còn nợ", None),
    ("chị Hằng nợ bao nhiêu", "hang"), ("anh Tài còn nợ không", "tai"), ("cong ty minh an no bao nhieu", "minh an"),
])
def test_nc_228_03_the_name_in_a_debt_question(question, name):
    k, _, found = ask.match(question, DAY)
    assert (k, found and found[0]) == (("debt_customer", name) if name else ("debt_top", None))


@pytest.mark.parametrize(("question", "start", "end", "before"), [
    ("doanh thu hôm nay", DAY, DAY, (date(2026, 12, 25), date(2026, 12, 25))),
    ("doanh thu tuần này", date(2026, 12, 21), DAY, (date(2026, 12, 14), date(2026, 12, 19))),
    ("doanh thu tuần trước", date(2026, 12, 14), date(2026, 12, 20), (date(2026, 12, 7), date(2026, 12, 13))),
    ("doanh thu tháng này", date(2026, 12, 1), DAY, (date(2026, 11, 1), date(2026, 11, 26))),
    ("doanh thu tháng trước", date(2026, 11, 1), date(2026, 11, 30), (date(2026, 10, 1), date(2026, 10, 31))),
    ("doanh thu tháng 2", date(2026, 2, 1), date(2026, 2, 28), (date(2026, 1, 1), date(2026, 1, 31))),
    ("doanh thu tháng 12 năm 2025", date(2025, 12, 1), date(2025, 12, 31), (date(2025, 11, 1), date(2025, 11, 30))),
    ("doanh thu 7 ngày qua", date(2026, 12, 20), DAY, (date(2026, 12, 13), date(2026, 12, 19))),
    ("doanh thu quý này", date(2026, 10, 1), DAY, None), ("doanh thu năm nay", date(2026, 1, 1), DAY, None),
    ("doanh thu năm ngoái", date(2025, 1, 1), date(2025, 12, 31), (date(2024, 1, 1), date(2024, 12, 31))),
    ("doanh thu năm 2025", date(2025, 1, 1), date(2025, 12, 31), (date(2024, 1, 1), date(2024, 12, 31))),
    ("doanh thu quý trước", date(2026, 7, 1), date(2026, 9, 30), (date(2026, 4, 1), date(2026, 6, 30))),
    ("doanh thu quý 3", date(2026, 7, 1), date(2026, 9, 30), (date(2026, 4, 1), date(2026, 6, 30))),
    ("doanh thu quý 1 năm ngoái", date(2025, 1, 1), date(2025, 3, 31), (date(2024, 10, 1), date(2024, 12, 31))),
    ("doanh thu ngày 20/12", date(2026, 12, 20), date(2026, 12, 20), (date(2026, 12, 19), date(2026, 12, 19))),
    ("doanh thu 20/12/2025", date(2025, 12, 20), date(2025, 12, 20), (date(2025, 12, 19), date(2025, 12, 19))),
    ("doanh thu ngày 20 tháng 12", date(2026, 12, 20), date(2026, 12, 20), (date(2026, 12, 19), date(2026, 12, 19))),
    ("doanh thu ngày 28", date(2026, 11, 28), date(2026, 11, 28), (date(2026, 11, 27), date(2026, 11, 27))),
    ("doanh thu ngày 28/12", date(2025, 12, 28), date(2025, 12, 28), (date(2025, 12, 27), date(2025, 12, 27))),
    ("doanh thu hôm kia", date(2026, 12, 24), date(2026, 12, 24), (date(2026, 12, 23), date(2026, 12, 23))),
    ("doanh thu từ đầu năm", date(2026, 1, 1), DAY, None), ("doanh thu từ đầu tháng đến nay", date(2026, 12, 1), DAY, (date(2026, 11, 1), date(2026, 11, 26))),
    ("doanh thu 3 tháng qua", date(2026, 9, 27), DAY, (date(2026, 6, 28), date(2026, 9, 26))),
    ("doanh thu ba tháng nay", date(2026, 9, 27), DAY, (date(2026, 6, 28), date(2026, 9, 26))),
    ("doanh thu 2 tuần qua", date(2026, 12, 13), DAY, (date(2026, 11, 29), date(2026, 12, 12))),
    ("doanh thu từ ngày 1/12 đến ngày 15/12", date(2026, 12, 1), date(2026, 12, 15), (date(2026, 11, 16), date(2026, 11, 30))),
    ("doanh thu từ 25/11 đến 5/12", date(2026, 11, 25), date(2026, 12, 5), (date(2026, 11, 14), date(2026, 11, 24))),
    ("doanh thu tháng này so với tháng trước", date(2026, 12, 1), DAY, (date(2026, 11, 1), date(2026, 11, 26))),
    ("doanh thu tháng 11 năm nay", date(2026, 11, 1), date(2026, 11, 30), (date(2026, 10, 1), date(2026, 10, 31))),
])
def test_nc_228_04_periods(question, start, end, before):
    k, p, _ = ask.match(question, DAY)
    assert (k, p.start, p.end, p.before) == ("revenue", start, end, before)


UNREAD = ("doanh thu tháng 13", "doanh thu 0 ngày qua", "doanh thu tháng 1 năm 2027", "doanh thu 999 ngày qua", "doanh thu năm 2027",
          "doanh thu ngày 31/11", "doanh thu mấy tháng qua", "doanh thu cuối tháng trước", "doanh thu từ tháng 9", "doanh thu quý 5",
          "doanh thu tháng 9 đến tháng 11", "doanh thu tháng 9 và tháng 10", "doanh thu sáng nay", "doanh thu tối hôm qua",
          "doanh thu 3 tuần trước", "doanh thu thứ hai", "doanh thu chủ nhật", "doanh thu tuần sau", "doanh thu dịp Tết", "doanh thu tháng mười",
          "doanh thu tháng này so với năm ngoái", "doanh thu ngày 20 đến 25", "doanh thu 2 giờ qua", "doanh thu tháng nào cao nhất",
          "hàng nào bán chạy tháng 13", "tháng 13 thu được bao nhiêu tiền", "lãi quý 5", "bao nhiêu phiếu sửa tuần sau")


def test_nc_228_05_impossible_periods_are_not_guessed():
    for question in UNREAD:
        _key, when, _name, rest = ask._understand(question, DAY)
        assert when is None or ask.unread_time(rest), question
    # Early in a year "tháng 11" is last year's; a 31-day month to date never runs past the shorter month before it.
    assert ask.match("doanh thu tháng 11", date(2027, 1, 5))[1].start == date(2026, 11, 1)
    assert ask.match("doanh thu tháng này", date(2026, 3, 30))[1].before == (date(2026, 2, 1), date(2026, 2, 28))
    assert ask.match("doanh thu từ 20/12 đến 5/1", date(2027, 1, 10))[1].start == date(2026, 12, 20)


def test_nc_228_14_a_time_not_read_gives_no_figure(mctx):
    """The answer itself, not only the match (review PR #476 M1)."""
    seed(mctx)
    for question in UNREAD:
        a = ask_as(mctx, question)
        assert (a["lines"], a["rows"], a["period"]) == ([], [], None), question
        if a["understood"]:
            assert "chưa đọc được mốc thời gian" in a["note"] and "năm ngoái" in ask.zalo_text(a), question
    for question in ("doanh thu", "doanh thu của anh Tuấn", "khách nào mua nhiều nhất trong tháng"):
        assert ask_as(mctx, question)["period"].startswith("tháng này ("), question


def test_nc_228_15_a_condition_is_said_never_dropped(mctx):
    seed(mctx)
    for question, words in (("doanh thu của công ty Minh An", "minh an"), ("mực 12A bán được bao nhiêu", "12a"),
                            ("khách nào nợ trên 5 triệu", "trên 5 triệu"), ("doanh thu chi nhánh Quận 7 hôm nay", "chi nhánh quận 7")):
        a = ask_as(mctx, question)
        assert a["lines"][0] == f"ONE chưa lọc được theo “{words}”. Số dưới đây tính chung tất cả.", question
    for question in ("đơn hàng nào chưa giao", "tháng này có bao nhiêu đơn hủy"):
        assert ask_as(mctx, question)["understood"] is False, question
    for question in ("doanh thu tháng này được bao nhiêu rồi em", "tháng này ai nợ nhiều nhất vậy", "hôm nay thu được bao nhiêu tiền rồi",
                     "top 5 khách mua nhiều nhất tháng trước", "hàng nào bán chạy nhất 3 tháng qua", "doanh thu thang nay the nao",
                     *[q.title for q in ask.CATALOGUE.values() if q.key != "debt_customer"]):
        assert not [x for x in ask_as(mctx, question)["lines"] if "chưa lọc" in x], question


def test_nc_228_16_common_words_are_not_customers():
    for question in ("khách mới nào nợ nhiều nhất", "khách nào hẹn trả nợ", "nợ được bao nhiêu rồi", "ai nợ trên 10 triệu", "nợ mấy tháng rồi"):
        assert ask.match(question, DAY)[0] == "debt_top", question
    assert ask.match("Công ty Đất Mới nợ bao nhiêu", DAY)[2][1].startswith("đất")


def test_nc_228_17_parts_read_along_have_their_own_time(mctx):
    """Fresh stock and tickets say nothing about the supplier debts and open repairs read with them (review PR #476 M2)."""
    asked = ("máy nào sửa xong khách chưa lấy", "báo giá sửa nào khách chưa trả lời", "phiếu sửa nào trễ hẹn", "mình nợ nhà cung cấp bao nhiêu")
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="inventory", synced=NOW)
        s.add_source(mctx["owner"], entity="service_tickets", synced=NOW)

    def read(hours):
        with mctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""UPDATE data_sources SET parts_synced_at = jsonb_build_object(CASE entity WHEN 'inventory' THEN 'payables'
              ELSE 'jobs' END, now() - make_interval(hours => :h)) WHERE organization_id = :a"""), {"a": mctx["a"], "h": hours})
    for question in asked:
        a = ask_as(mctx, question)
        assert a["lines"] == [] and a["as_of"] is None and a["note"].startswith("ONE chưa đọc được phần này"), question
    read(30)
    for question in asked:
        a = ask_as(mctx, question)
        assert a["lines"] and a["stale"] is True and "đã cũ hơn 24 giờ" in ask.zalo_text(a), question
    read(0)
    for question in asked:
        a = ask_as(mctx, question)
        assert a["lines"][0].startswith("Không") and a["stale"] is False, question


def test_nc_228_18_profit_covers_every_month_asked(mctx):
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="pl_months", synced=NOW)
        for month, net in ((1, 1_000_000), (2, 2_000_000), (3, -500_000)):
            s.row("biz_pl_months", external_id=f"2025-{month:02}", month=date(2025, month, 1), revenue_minor=10_000_000,
                  gross_minor=0, net_minor=net)
    a = ask_as(mctx, "lãi quý 1 năm 2025 bao nhiêu")
    assert a["lines"] == ["Lãi ròng tháng 1/2025 đến tháng 3/2025: 2.500.000 đ, theo bảng lãi lỗ của phần mềm bán hàng."]
    assert a["rows"][0] == {"name": "Doanh thu", "value": "30.000.000 đ"}
    assert "Mới có số của 3/12 tháng trong kỳ này." in ask_as(mctx, "lãi năm 2025")["lines"]
    assert "không tách được theo ngày" in ask_as(mctx, "lãi ngày 5/2/2025")["lines"][-1]


def ask_as(ctx, question, web=True, now=None):
    with biz_metrics.snapshot_transaction(main.engine(), TenantContext(ctx["a"])) as c:
        return ask.answer(c, question, web=web, now=now)


def seed(ctx):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=NOW)
        for entity in ("orders", "order_lines", "inventory", "receipts", "service_tickets"):
            s.add_source(ctx["owner"], entity=entity, synced=NOW, parts=PARTS.get(entity, ()))
        an = s.row("biz_customers", external_id="KTD01", display_name="Công ty Minh An 0909123456")
        binh = s.row("biz_customers", external_id="KTD02", display_name="Trường Bình Minh")
        s.row("biz_customers", external_id="KTD03", display_name="Lan Chi")
        s.row("biz_receivables", customer_id=an, amount_minor=1_000_000, paid_minor=200_000, due_date=TODAY - timedelta(days=10))
        s.row("biz_receivables", customer_id=an, amount_minor=300_000, due_date=TODAY + timedelta(days=5))
        s.row("biz_receivables", customer_id=binh, amount_minor=5_000_000, due_date=TODAY + timedelta(days=5))
        s.row("biz_receivables", customer_id=binh, amount_minor=9_000_000, status="Đã hủy")
        s.row("biz_receivables", customer_id=binh, amount_minor=100_000, paid_minor=100_000)
        p = s.row("biz_products", name="Mực 12A", code="TD12", cost_minor=100_000)
        slow = s.row("biz_products", name="Máy in cũ", code="TD99", cost_minor=700_000)
        for product, qty in ((p, 5), (slow, 2)):
            s.row("biz_inventory", product_id=product, warehouse="Kho A", quantity=qty, snapshot_at=NOW)
        for days, customer, total, item in ((0, an, 400_000, p), (80, binh, 900_000, p), (100, binh, 600_000, slow)):
            o = s.row("biz_orders", customer_id=customer, ordered_at=NOW - timedelta(days=days), total_minor=total)
            s.row("biz_order_lines", order_id=o, product_id=item, quantity=1, unit_price_minor=total, line_total_minor=total)


def test_nc_228_06_debts(mctx):
    seed(mctx)
    seed_b(mctx)
    a = ask_as(mctx, "tháng này ai nợ nhiều nhất")
    assert a["lines"] == ["2 khách đang nợ 6.100.000 đ, trong đó quá hạn 800.000 đ."]
    assert [r["name"] for r in a["rows"]] == ["Trường Bình Minh", "Công ty Minh An [REDACTED]"]
    assert a["rows"][1]["value"] == "1.100.000 đ, quá hạn 800.000 đ (10 ngày)"
    assert a["note"].startswith("Số tính đến lúc này") and a["period"] is None and a["stale"] is False
    late = ask_as(mctx, "khách nào nợ quá hạn")
    assert late["rows"] == [{"name": "Công ty Minh An [REDACTED]", "value": "800.000 đ, lâu nhất 10 ngày"}]
    one = ask_as(mctx, "Minh An nợ bao nhiêu")
    assert (one["key"], one["lines"], len(one["rows"])) == ("debt_customer", [], 1)
    both = ask_as(mctx, "Minh nợ bao nhiêu")
    assert both["lines"] == ["Có 2 khách tên “minh”, 2 khách đang nợ."]
    assert ask_as(mctx, "KTD02 nợ bao nhiêu")["rows"][0]["value"] == "5.000.000 đ"
    assert ask_as(mctx, "Lan Chi nợ bao nhiêu")["lines"] == ["Lan Chi không nợ khoản nào."]
    assert ask_as(mctx, "Hoàng Gia nợ bao nhiêu")["lines"][0].startswith("Không thấy khách nào có tên “hoàng gia”")


def test_nc_228_07_sales_stock_and_quiet_customers(mctx):
    seed(mctx)
    seed_b(mctx)
    a = ask_as(mctx, "doanh thu hôm nay")
    assert a["lines"][0] == "Doanh thu 400.000 đ từ 1 đơn, 1 khách." and "chưa có số để so" in a["lines"][2]
    assert a["period"].startswith("hôm nay (")
    assert ask_as(mctx, "hàng nào bán chạy 30 ngày qua")["rows"] == [{"name": "Mực 12A", "value": "400.000 đ, 1 cái"}]
    assert ask_as(mctx, "khách nào mua nhiều nhất 90 ngày qua")["rows"][0] == {"name": "Trường Bình Minh", "value": "900.000 đ, 1 đơn"}
    assert ask_as(mctx, "khách nào lâu không mua")["rows"] == [{"name": "Trường Bình Minh", "value": "80 ngày, từng mua 1.500.000 đ"}]
    slow = ask_as(mctx, "hàng nào tồn lâu không bán")
    assert slow["rows"] == [{"name": "TD99 Máy in cũ", "value": "còn 2, 1.400.000 đ"}]
    zalo = ask_as(mctx, "hàng nào tồn lâu không bán", web=False)
    assert "giá vốn" not in zalo["lines"][0] and zalo["rows"][0]["value"] == "còn 2"


def test_nc_228_08_short_history_says_so(mctx):
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="inventory", synced=NOW)
        s.row("biz_orders", ordered_at=NOW - timedelta(days=20), total_minor=1)
    assert ask_as(mctx, "hàng nào tồn lâu")["lines"][0].startswith("Dữ liệu bán hàng chưa đủ 90 ngày")


def test_nc_228_09_sources_missing_and_old(mctx):
    a = ask_as(mctx, "ai nợ nhiều nhất")
    assert (a["lines"], a["rows"], a["href"]) == ([], [], "/sources") and a["note"].startswith("Chưa kết nối")
    seed(mctx)
    old = ask_as(mctx, "ai nợ nhiều nhất", now=NOW + timedelta(hours=30))
    assert old["stale"] is True and "đã cũ hơn 24 giờ" in ask.zalo_text(old)


def test_nc_228_10_every_entry_answers_with_and_without_data(mctx):
    for filled in (False, True):
        if filled:
            seed(mctx)
            with mctx["admin"].begin() as c:
                s = Seed(c, mctx["a"], mctx["owner"], entity="pl_months", synced=NOW)
                s.add_source(mctx["owner"], entity="equipment", synced=NOW)
        for q in ask.CATALOGUE.values():
            a = ask_as(mctx, "Minh nợ bao nhiêu" if q.key == "debt_customer" else q.title)
            assert a["key"] == q.key
            assert a["lines"] or a["rows"] or a["note"], q.key
            assert ask.zalo_text(a)


def test_nc_228_11_profit_from_the_sales_app(mctx):
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="pl_months", synced=NOW)
        s.row("biz_pl_months", external_id=TODAY.strftime("%Y-%m"), month=TODAY.replace(day=1), revenue_minor=10_000_000,
              gross_minor=3_000_000, net_minor=-500_000)
    a = ask_as(mctx, "tháng này lãi bao nhiêu")
    assert a["lines"][0].startswith("Lỗ ròng") and "500.000 đ" in a["lines"][0]
    away = ask_as(mctx, "tháng này lãi bao nhiêu", web=False)
    assert away["lines"] == [] and away["rows"] == [] and "500.000" not in ask.zalo_text(away)


def test_nc_228_12_web_roles_and_input(mctx):
    seed(mctx)
    r = mctx["client"].post("/org/ask", json={"question": "ai nợ nhiều nhất"})
    assert r.status_code == 200 and r.json()["key"] == "debt_top"
    unknown = mctx["client"].post("/org/ask", json={"question": "kể chuyện cười"}).json()
    assert unknown["understood"] is False and unknown["suggestions"][0] == ask.CATALOGUE["debt_top"].title
    for bad in ({"question": ""}, {"question": "x" * 201}, {}, {"question": "a", "sql": "x"}):
        assert mctx["client"].post("/org/ask", json=bad).status_code == 422
    with as_role(mctx, "operator") as client:
        assert client.post("/org/ask", json={"question": "ai nợ nhiều nhất"}).status_code == 403


def test_nc_228_13_the_app_needs_its_own_scope(mctx):
    seed(mctx)
    seed_b(mctx)

    def app_key(scopes, name):
        r = mctx["client"].post("/org/apps", json={"name": name, "department": "sales", "base_url": "https://app.example.invalid",
                                                   "scopes": scopes})
        assert r.status_code == 201, r.text
        return r.json()["key"]

    def send(value, body):
        with TestClient(main.app) as client:
            return client.post("/ext/v1/ask", headers={"Authorization": f"Bearer {value}"}, json=body)
    good, other = app_key(["answers.read"], "Ask app"), app_key(["reports.read"], "Brief app")
    try:
        r = send(good, {"question": "ai nợ nhiều nhất"})
        assert r.status_code == 200 and set(r.json()) == {"understood", "text", "suggestions"}
        assert "1. Trường Bình Minh: 5.000.000 đ" in r.json()["text"] and "9.000.000" not in r.json()["text"]
        assert send(good, {"question": "xyz"}).json()["understood"] is False
        for question in ("tháng này lãi bao nhiêu", "tồn kho trị giá bao nhiêu"):
            text_ = send(good, {"question": question}).json()["text"]
            assert "chỉ xem trên web ONE" in text_ and " đ" not in text_.replace(" đến", "")
        slow = send(good, {"question": "hàng nào tồn lâu không bán"}).json()["text"]
        assert "còn 2" in slow and "vốn" not in slow and "1.400.000" not in slow
        assert "Lãi bao nhiêu" not in send(good, {"question": "lời lãi ra sao"}).json()["suggestions"]
        assert send(good, {}).status_code == 422
        assert send(other, {"question": "ai nợ nhiều nhất"}).status_code == 401
        assert send("one_app_" + "x" * 43, {}).status_code == 401
    finally:
        with mctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), mctx)
