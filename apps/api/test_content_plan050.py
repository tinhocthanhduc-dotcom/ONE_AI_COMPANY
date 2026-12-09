"""ONE-050 (ADR-0006 D5): monthly content calendar, campaign codes, UTM links and results computed by code."""
import json
import threading
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import campaign
import content_plan
import kiotviet
import outbound
import pytest
import sapo
import sync
from fastapi.testclient import TestClient
from main import app, engine
from sqlalchemy import text
from test_outbound042 import decide
from test_outbound046 import (  # noqa: F401  (fixtures)
    KEYS,
    FakeSite,
    actx,
    context,
    wctx,
)
from test_outbound046 import connect as connect_wp
from test_outbound046 import prepare as prepare_wp
from test_outbound049 import PAGE, FakeGraph
from test_outbound049 import connect as connect_fb
from test_outbound049 import prepare as prepare_fb

VN = ZoneInfo("Asia/Ho_Chi_Minh")
BIZ = ("biz_order_lines", "biz_orders", "biz_products", "biz_search_terms", "biz_post_metrics")


def next_month():
    today = datetime.now(VN).date()
    return content_plan.add_months(today.replace(day=1), 1)


def month_text(first):
    return first.strftime("%Y-%m")


@pytest.fixture
def pctx(wctx):  # noqa: F811
    yield wctx
    with wctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("content_plan_items", *BIZ, "data_sources"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), {"a": wctx["a"], "b": wctx["b"]})


def source(c, org, user, entity, deleted=False):
    sid = uuid4()
    c.execute(text("""INSERT INTO data_sources(id, organization_id, kind, entity, name, mapping, status, verify_code,
        created_by, verified_at, deleted_at)
      VALUES (:id, :org, 'fake', :entity, 'synthetic', '{}'::jsonb, :status, :code, :user, now(),
        CASE WHEN :deleted THEN now() END)"""),
      {"id": sid, "org": org, "entity": entity, "status": "deleted" if deleted else "active",
       "code": f"ONE-{uuid4().hex}", "user": user, "deleted": deleted})
    return sid


def row(c, table, org, sid, **values):
    values = {"id": uuid4(), "organization_id": org, "source_id": sid, "external_id": uuid4().hex} | values
    cols = ", ".join(values)
    marks = ", ".join(f"CAST(:{k} AS jsonb)" if k == "extra" else f":{k}" for k in values)
    c.execute(text(f"INSERT INTO {table}({cols}) VALUES ({marks})"), values)
    return values["id"]


def seed_topics(ctx):
    """A Search Console opportunity, a query holding a phone number, and one best-selling product."""
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        terms = source(c, ctx["a"], ctx["owner"], "search_terms")
        for n in range(3):
            row(c, "biz_search_terms", ctx["a"], terms, day=today - timedelta(days=n + 2), query="mực in hp 12a",
                page="https://shop.example.com/muc-in", clicks=0, impressions=40, position=8)
            row(c, "biz_search_terms", ctx["a"], terms, day=today - timedelta(days=n + 2), query="gọi 0912345678 sửa máy in",
                page="https://shop.example.com/", clicks=0, impressions=40, position=9)
        orders = source(c, ctx["a"], ctx["owner"], "orders")
        product = row(c, "biz_products", ctx["a"], orders, name="Máy in Canon 2900")
        order = row(c, "biz_orders", ctx["a"], orders, ordered_at=datetime.now(UTC) - timedelta(days=3), total_minor=3_000_000)
        row(c, "biz_order_lines", ctx["a"], orders, order_id=order, product_id=product, quantity=1,
            unit_price_minor=3_000_000, line_total_minor=3_000_000)


def create(client, first, web=2, fb=3):
    return client.post("/org/content-plan", json={"month": month_text(first), "web_per_week": web, "facebook_per_week": fb})


def test_nc_050_01_plan_days_and_spread():
    assert content_plan.spread([1, 2, 3, 4, 5, 6, 7], 2) == [2, 6]
    assert content_plan.spread([1, 2], 3) == [1, 2, 2]
    assert content_plan.spread([], 2) == [] and content_plan.spread([1], 0) == []
    first = date(2027, 2, 1)  # Monday; 28 days = 4 full weeks
    days = content_plan.plan_days(first, date(2027, 1, 20), 3)
    assert len(days) == 12 and all(d.month == 2 for d in days) and days == sorted(days)
    # Only days after today: a plan made on the 20th covers the 21st onwards.
    days = content_plan.plan_days(date(2027, 3, 1), date(2027, 3, 20), 7)
    assert days[0] == date(2027, 3, 21) and days[-1] == date(2027, 3, 31) and len(days) == 11
    assert content_plan.plan_days(first, date(2027, 2, 28), 3) == []
    items = content_plan.build_items(first, date(2027, 1, 1), 1, 1, ["mực in"], ["Máy in"])
    web = [i for i in items if i["channel"] == "wordpress"]
    fb = [i for i in items if i["channel"] == "facebook_page"]
    assert web[0] == {"planned_on": web[0]["planned_on"], "channel": "wordpress", "topic": "Bài về từ khóa: mực in",
                      "keyword": "mực in"}
    assert fb[0]["topic"] == "Giới thiệu sản phẩm: Máy in" and fb[0]["keyword"] is None
    generic = content_plan.build_items(first, date(2027, 1, 1), 1, 0, [], [])
    assert {i["topic"] for i in generic} == {content_plan.GENERIC["wordpress"]}
    for bad in ("2027-13", "27-01", "2027-1", None, "2027-01-01"):
        with pytest.raises(ValueError):
            content_plan.parse_month(bad)


def test_nc_050_02_create_plan_by_code_with_clean_topics(pctx):
    ctx = pctx
    seed_topics(ctx)
    first = next_month()
    r = create(ctx["admin2"], first)
    assert r.status_code == 201, r.text
    items = r.json()["items"]
    assert {i["channel"] for i in items} == {"wordpress", "facebook_page"}
    assert all(campaign.check_code(i["campaign"]) == i["campaign"] for i in items)
    assert len({i["campaign"] for i in items}) == len(items)
    topics = " ".join(i["topic"] for i in items)
    # The opportunity keyword and the best seller are used; the query with a phone number is not.
    assert "mực in hp 12a" in topics and "Máy in Canon 2900" in topics
    assert "0912345678" not in topics and "REDACTED" not in topics
    assert all(i["state"] == "planned" and i["orders_with_code"] == 0 for i in items)
    assert create(ctx["admin2"], first).status_code == 409  # one plan per month
    assert create(ctx["owner_client"], content_plan.add_months(first, 5)).status_code == 422
    assert create(ctx["owner_client"], content_plan.add_months(first, -2)).status_code == 422
    assert create(ctx["owner_client"], first, web=0, fb=0).status_code == 422
    assert create(ctx["owner_client"], first, web=8).status_code == 422
    got = ctx["owner_client"].get(f"/org/content-plan?month={month_text(first)}")
    assert got.status_code == 200 and [i["id"] for i in got.json()["items"]] == [i["id"] for i in items]
    assert content_plan.create_plan.required_role == "admin" and content_plan.change_item.required_role == "admin"
    assert content_plan.get_plan.required_role == "admin"  # review #122 M1: revenue, best sellers, search terms


def test_nc_050_03_change_item(pctx):
    ctx = pctx
    first = next_month()
    item = create(ctx["admin2"], first, web=1, fb=0).json()["items"][0]
    url = f"/org/content-plan/items/{item['id']}"
    changed = ctx["admin2"].post(url, json={"topic": "  Mực   in  HP  ", "keyword": "", "planned_on": str(first)})
    assert changed.status_code == 200, changed.text
    assert changed.json()["topic"] == "Mực in HP" and changed.json()["keyword"] is None
    assert changed.json()["planned_on"] == str(first)
    assert ctx["admin2"].post(url, json={"planned_on": str(content_plan.add_months(first, 1))}).status_code == 422
    assert ctx["admin2"].post(url, json={"topic": " \n "}).status_code == 422
    assert ctx["admin2"].post(url, json={"campaign": "ONE-22222222"}).status_code == 422
    assert ctx["admin2"].post(url, json={"status": "skipped"}).json()["state"] == "skipped"
    assert ctx["admin2"].post(f"/org/content-plan/items/{uuid4()}", json={"status": "planned"}).status_code == 404


def test_nc_050_04_post_carries_the_item_code(pctx):
    ctx = pctx
    first = next_month()
    items = create(ctx["admin2"], first, web=1, fb=1).json()["items"]
    web = next(i for i in items if i["channel"] == "wordpress")
    fb = next(i for i in items if i["channel"] == "facebook_page")
    assert connect_wp(ctx["owner_client"]).status_code == 201
    assert connect_fb(ctx["owner_client"]).status_code == 201
    assert prepare_wp(ctx["admin2"], ctx, plan_item_id=fb["id"]).status_code == 409  # wrong channel
    approval = prepare_wp(ctx["admin2"], ctx, plan_item_id=web["id"])
    assert approval.status_code == 201, approval.text
    payload = approval.json()["action_payload"]
    assert payload["campaign"] == web["campaign"] and payload["source"]["plan_item_id"] == web["id"]
    # One live post per item; a different text for the same item is refused too.
    assert prepare_wp(ctx["admin2"], ctx, plan_item_id=web["id"], title="Bài khác").status_code == 409
    # Without an item a post still gets its own new code.
    free = prepare_fb(ctx["admin2"], ctx).json()["action_payload"]
    assert campaign.check_code(free["campaign"]) == free["campaign"] and "plan_item_id" not in free["source"]
    ctx["admin2"].post(f"/org/content-plan/items/{fb['id']}", json={"status": "skipped"})
    assert prepare_fb(ctx["admin2"], ctx, message="Khác", plan_item_id=fb["id"]).status_code == 409
    listed = ctx["owner_client"].get(f"/org/content-plan?month={month_text(first)}").json()["items"]
    assert next(i for i in listed if i["id"] == web["id"])["state"] == "awaiting_approval"
    # A rejected post frees the item.
    assert ctx["owner_client"].post(f"/org/approvals/{approval.json()['id']}/decide",
                                    json={"decision": "rejected"}).status_code == 200
    assert prepare_wp(ctx["admin2"], ctx, plan_item_id=web["id"], title="Bài khác").status_code == 201


def test_nc_050_05_facebook_link_gets_utm_on_own_site_only(pctx):
    ctx = pctx
    assert connect_fb(ctx["owner_client"]).status_code == 201
    link = "https://shop.example.com/muc-in?ref=1&utm_source=x"
    assert prepare_fb(ctx["admin2"], ctx, link=link).status_code == 409  # no website connected
    assert connect_wp(ctx["owner_client"]).status_code == 201
    for bad in ("http://shop.example.com/a", "https://evil.example.org/a", "https://shop.example.com.evil.org/",
                "https://user:pw@shop.example.com/", "https://shop.example.com:8443/", "javascript:alert(1)"):
        assert prepare_fb(ctx["admin2"], ctx, link=bad).status_code == 422, bad
    r = prepare_fb(ctx["admin2"], ctx, link=link)
    assert r.status_code == 201, r.text
    payload = r.json()["action_payload"]
    code = payload["campaign"].lower()
    assert payload["message"].endswith(
        f"\n\nhttps://shop.example.com/muc-in?ref=1&utm_source=facebook&utm_medium=social&utm_campaign={code}")


def test_nc_050_06_campaign_codes_and_links():
    code = campaign.new_code()
    assert campaign.check_code(code) == code and campaign.check_code(code.lower()) == code
    for bad in ("ONE-0000000O", "ONE-ABC", "ONE-ABCDEFGHJ", "XONE-ABCDEFGH", 5, None):
        assert campaign.check_code(bad) is None, bad
    assert campaign.find_code("CK anh Tuấn 0912345678 one-ab23cd45 cảm ơn") == "ONE-AB23CD45"
    assert campaign.find_code("mã XONE-AB23CD45 hoặc ONE-AB23CD456") is None
    assert campaign.find_code(None) is None and campaign.find_code("") is None
    with pytest.raises(ValueError):
        campaign.utm_link("https://shop.example.com/a b", "shop.example.com", "facebook_page", code)
    assert campaign.utm_link("https://WWW.shop.example.com", "shop.example.com", "wordpress", code) \
        == f"https://www.shop.example.com/?utm_source=website&utm_medium=blog&utm_campaign={code.lower()}"


def test_nc_050_07_order_notes_keep_only_the_code(pctx):
    mapping = {"external_id": "Số", "ordered_at": "Ngày", "total": "Tổng", "campaign": "Ghi chú"}
    values = sync.map_row("orders", mapping, {"Số": "HD1", "Ngày": "2026-12-01", "Tổng": "100000",
                                               "Ghi chú": "Anh Tuấn 0912345678 ONE-AB23CD45"})
    assert values["campaign"] == "ONE-AB23CD45"
    assert sync.map_row("orders", mapping, {"Số": "HD2", "Ngày": "2026-12-01", "Tổng": "1", "Ghi chú": "gọi lại"})["campaign"] is None
    kv = kiotviet.order_rows([{"id": 5, "purchaseDate": "2026-12-01T10:00:00", "total": 1, "description": "x ONE-AB23CD45"}])
    assert kv[0]["campaign"] == "x ONE-AB23CD45"  # raw note in memory only; map_row keeps the code
    sp = sapo.order_rows([{"id": 7, "created_on": "2026-12-01T10:00:00Z", "total_price": "1", "note": "ONE-AB23CD45"}])
    assert sp[0]["campaign"] == "ONE-AB23CD45"
    ctx = pctx
    with ctx["admin"].begin() as c:
        sid = source(c, ctx["a"], ctx["owner"], "orders")
        c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(ctx["a"])})
        for n, note in enumerate(("Anh Tuấn 0912345678 ONE-AB23CD45", "không mã")):
            v = sync.map_row("orders", mapping, {"Số": f"HD{n}", "Ngày": "2026-12-01", "Tổng": "1000", "Ghi chú": note})
            assert sync.write_row(c, ctx["a"], sid, "orders", v, {"kind": "fake"}) is None
        extras = c.execute(text("SELECT external_id, extra FROM biz_orders WHERE source_id=:s ORDER BY external_id"),
                           {"s": sid}).all()
    assert [(x, e) for x, e in extras] == [("HD0", {"campaign": "ONE-AB23CD45"}), ("HD1", {})]


def test_nc_050_08_results_computed_by_code(pctx):
    ctx = pctx
    first = next_month()
    items = create(ctx["admin2"], first, web=1, fb=1).json()["items"]
    web = next(i for i in items if i["channel"] == "wordpress")
    fb = next(i for i in items if i["channel"] == "facebook_page")
    assert connect_wp(ctx["owner_client"]).status_code == 201
    approval = prepare_wp(ctx["admin2"], ctx, plan_item_id=web["id"]).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    site = FakeSite()
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"wordpress": site.channel(ctx)}) == "sent"
    slug = approval["action_payload"]["slug"]
    today = datetime.now(UTC).date()
    with ctx["admin"].begin() as c:
        terms = source(c, ctx["a"], ctx["owner"], "search_terms")
        for page, clicks in ((f"https://shop.example.com/{slug}/", 3), (f"https://shop.example.com/{slug}?x=1#a", 2),
                             (f"https://shop.example.com/other-{slug}x/", 50), ("https://shop.example.com/", 70)):
            row(c, "biz_search_terms", ctx["a"], terms, day=today, query="mực in", page=page, clicks=clicks,
                impressions=clicks * 10, position=5)
        orders = source(c, ctx["a"], ctx["owner"], "orders")
        gone = source(c, ctx["a"], ctx["owner"], "orders", deleted=True)
        when = datetime.now(UTC)
        row(c, "biz_orders", ctx["a"], orders, ordered_at=when, total_minor=500_000, extra=json.dumps({"campaign": web["campaign"]}))
        row(c, "biz_orders", ctx["a"], orders, ordered_at=when, total_minor=200_000, extra=json.dumps({"campaign": fb["campaign"]}))
        row(c, "biz_orders", ctx["a"], orders, ordered_at=when, total_minor=900_000, status="Đã hủy",
            extra=json.dumps({"campaign": web["campaign"]}))
        row(c, "biz_orders", ctx["a"], gone, ordered_at=when, total_minor=700_000, extra=json.dumps({"campaign": web["campaign"]}))
        # Another organization's order with the same code is never counted.
        b_user = uuid4()
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:u,:e,'B','active')"),
                  {"u": b_user, "e": f"{b_user}@example.invalid"})
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:m,:b,:u,'owner','active')"),
                  {"m": uuid4(), "b": ctx["b"], "u": b_user})
        other = source(c, ctx["b"], b_user, "orders")
        row(c, "biz_orders", ctx["b"], other, ordered_at=when, total_minor=8_000_000, extra=json.dumps({"campaign": web["campaign"]}))
    listed = {i["id"]: i for i in ctx["owner_client"].get(f"/org/content-plan?month={month_text(first)}").json()["items"]}
    result = listed[web["id"]]
    assert result["state"] == "sent" and result["went_out_on"] == str(today)
    assert result["orders_with_code"] == 1 and result["revenue_with_code_minor"] == 500_000
    assert result["search"]["days_7"] == {"clicks": 5, "impressions": 50, "complete": False}
    assert listed[fb["id"]]["orders_with_code"] == 1 and listed[fb["id"]]["search"] is None
    assert listed[fb["id"]]["state"] == "planned"


def test_nc_050_09_old_shop_mapping_still_accepted():
    import data_sources
    old = {k: v for k, v in data_sources.KIOTVIET_MAPPING["orders"].items() if k != "campaign"}
    assert data_sources._without_campaign(data_sources.KIOTVIET_MAPPING["orders"]) == old
    assert "campaign" in data_sources.SAPO_MAPPING["orders"] and "campaign" in data_sources.FIELDS["orders"][1]
    assert PAGE and FakeGraph and KEYS  # fixtures module loaded


def test_nc_050_10_parallel_prepares_fill_an_item_once(pctx):
    # Review #122 L1: the item row lock serialises prepares; exactly one post per item.
    ctx = pctx
    item = create(ctx["admin2"], next_month(), web=1, fb=0).json()["items"][0]
    assert connect_wp(ctx["owner_client"]).status_code == 201
    n = 6
    clients = [TestClient(app, base_url="https://testserver", cookies=ctx["admin2"].cookies) for _ in range(n)]
    barrier = threading.Barrier(n)
    codes = [None] * n

    def run(i):
        barrier.wait()
        codes[i] = prepare_wp(clients[i], ctx, plan_item_id=item["id"], title=f"Bài {i}").status_code

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    for client in clients:
        client.close()
    assert sorted(codes) == [201] + [409] * (n - 1), codes
