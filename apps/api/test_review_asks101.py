"""ONE-101: ask customers for a review and a referral after an order (synthetic data)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import inquiries
import match_keys
import pytest
import review_asks
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401
from test_ledger import as_role

KEY = "k" * 40


@pytest.fixture
def rctx(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "review_asks", "review_settings", "inquiries", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def now():
    return datetime.now(UTC)


def shop(ctx):
    """Four customers: a new one (first order 3 days ago), a returning one, one asked recently, one too recent."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=now())
        new = s.row("biz_customers", code="KH01", display_name="Anh Tâm 0912345678",
                    phone_hash=match_keys.digest("phone", "0912345678", ctx["a"]))
        old = s.row("biz_customers", code="KH02", display_name="Công ty Phú Mỹ")
        fresh = s.row("biz_customers", code="KH03", display_name="Chị Lan")
        s.row("biz_orders", customer_id=new, ordered_at=now() - timedelta(days=3), total_minor=1_500_000)
        s.row("biz_orders", customer_id=old, ordered_at=now() - timedelta(days=300), total_minor=100_000)
        s.row("biz_orders", customer_id=old, ordered_at=now() - timedelta(days=4), total_minor=9_000_000)
        s.row("biz_orders", customer_id=old, ordered_at=now() - timedelta(days=5), total_minor=200_000)
        s.row("biz_orders", customer_id=fresh, ordered_at=now() - timedelta(hours=5), total_minor=700_000)  # too soon
        s.row("biz_orders", customer_id=fresh, ordered_at=now() - timedelta(days=20), total_minor=700_000)  # too old
        cancelled = s.row("biz_customers", code="KH04", display_name="Đơn hủy")
        s.row("biz_orders", customer_id=cancelled, ordered_at=now() - timedelta(days=3), total_minor=1, status="Đã hủy")
    return {"new": new, "old": old, "fresh": fresh, "source": s.source}


def open_due(ctx, now_=None):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return review_asks.open_due(c, ctx["a"], now=now_)


def asks(ctx):
    with ctx["admin"].connect() as c:
        return {r["customer_code"]: r for r in c.execute(text(
            "SELECT * FROM review_asks WHERE organization_id=:a ORDER BY created_at"), ctx).mappings()}


def case_of(ctx, ask_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='review_ask' AND subject_ref=:r"),
                         {"r": str(ask_id)}).mappings().first()


def test_nc_101_01_picks_one_order_per_customer_first_orders_first(rctx, monkeypatch):
    ids = shop(rctx)
    monkeypatch.setattr(review_asks, "PER_DAY", 1)
    assert open_due(rctx) == 1
    first = asks(rctx)
    assert list(first) == ["KH01"]  # the new customer comes first
    a = first["KH01"]
    assert a["first_order"] is True and a["order_minor"] == 1_500_000 and "0912345678" not in a["customer_name"]
    assert open_due(rctx) == 0  # today's quota used
    monkeypatch.setattr(review_asks, "PER_DAY", 10)
    assert open_due(rctx) == 1
    got = asks(rctx)
    assert set(got) == {"KH01", "KH02"}  # too recent, too old and cancelled orders are not asked about
    assert got["KH02"]["order_minor"] == 9_000_000  # the latest order in the window
    assert got["KH02"]["first_order"] is False
    k = case_of(rctx, got["KH01"]["id"])
    assert k["status"] == "open" and k["assignee_id"] == rctx["owner"] and k["title"].startswith("Xin đánh giá: Anh Tâm")
    assert "0912345678" not in k["title"]
    assert open_due(rctx) == 0  # each customer once
    assert ids["fresh"] not in {a["customer_id"] for a in got.values()}


def test_nc_101_02_cool_down_per_customer(rctx):
    shop(rctx)
    open_due(rctx)
    with rctx["admin"].begin() as c:
        s = Seed(c, rctx["a"], rctx["owner"], synced=now())
        s.source = c.scalar(text("SELECT source_id FROM biz_customers WHERE code='KH01'"))
        cust = c.scalar(text("SELECT id FROM biz_customers WHERE code='KH01'"))
        s.n = 100
        s.row("biz_orders", customer_id=cust, ordered_at=now() - timedelta(days=2, hours=1), total_minor=3_000_000)
    assert open_due(rctx) == 0  # asked within COOL_DOWN_DAYS: a second order does not ask again
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE review_asks SET created_at = created_at - make_interval(days => :d)"),
                  {"d": review_asks.COOL_DOWN_DAYS + 1})
        c.execute(text("UPDATE cases SET created_at = created_at - make_interval(days => :d)"),
                  {"d": review_asks.COOL_DOWN_DAYS + 1})
    assert open_due(rctx) == 2  # after the cool-down: a new order of each customer, never the same order twice
    with rctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(DISTINCT order_id) FROM review_asks WHERE organization_id=:a"), rctx) == 4


def test_nc_101_03_asked_with_review_and_referral_makes_an_inquiry(rctx):
    owner = rctx["client"]
    shop(rctx)
    open_due(rctx)
    a = asks(rctx)["KH01"]
    r = owner.post(f"/org/review-asks/{a['id']}/result", json={
        "result": "asked", "reviewed": True, "note": "Khách hài lòng",
        "referral": {"name": "Chị Hoa (bạn anh Tâm)", "phone": "0987 000 222", "need": "Cần nạp mực"}})
    assert r.status_code == 200, r.text
    ref = r.json()["referral_inquiry_id"]
    with rctx["admin"].connect() as c:
        inq = c.execute(text("SELECT * FROM inquiries WHERE id=:id"), {"id": ref}).mappings().one()
        inq_case = c.execute(text("SELECT * FROM cases WHERE process_key='inquiry' AND subject_ref=:r"),
                             {"r": ref}).mappings().one()
        meta = c.scalar(text("SELECT metadata::text FROM audit_events WHERE action='review_ask.result' LIMIT 1"))
    assert inq["source"] == "referral" and inq["phone"] == "0987000222" and inq["stage"] == "new"
    assert inq["source_detail"] == "Giới thiệu bởi khách KH01" and inq_case["status"] == "open"
    assert "0987" not in meta and "Hoa" not in meta
    with rctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE action='inquiry.create' AND target_id=:id"),
                        {"id": ref}) == 1
    k = case_of(rctx, a["id"])
    assert k["status"] == "done" and k["outcome_code"] == "referred"
    row = asks(rctx)["KH01"]
    assert row["result"] == "asked" and row["reviewed"] is True and str(row["referral_inquiry_id"]) == ref
    again = owner.post(f"/org/review-asks/{a['id']}/result", json={"result": "declined", "note": "x"})
    assert again.status_code == 409
    summary = owner.get("/org/review-asks").json()["summary"]
    assert summary["asked"] == 1 and summary["reviewed"] == 1 and summary["referrals"] == 1 and summary["pending"] == 1


def test_nc_101_04_result_rules(rctx):
    owner = rctx["client"]
    shop(rctx)
    open_due(rctx)
    a = asks(rctx)["KH02"]
    url = f"/org/review-asks/{a['id']}/result"
    assert owner.post(url, json={"result": "declined"}).status_code == 422  # a reason is needed
    assert owner.post(url, json={"result": "declined", "note": "x", "reviewed": True}).status_code == 422
    assert owner.post(url, json={"result": "asked", "referral": {"name": "Không số"}}).status_code == 422
    assert owner.post(url, json={"result": "asked", "referral": {"name": "Sai", "phone": "12"}}).status_code == 422
    assert owner.post(url, json={"result": "asked"}).status_code == 200  # asked, no review, no referral
    assert case_of(rctx, a["id"])["outcome_code"] == "asked"
    b = asks(rctx)["KH01"]
    assert owner.post(f"/org/review-asks/{b['id']}/result", json={"result": "unreachable", "note": "Gọi 3 lần"}).status_code == 200
    assert case_of(rctx, b["id"])["outcome_code"] == "unreachable"


def test_nc_101_05_staff_see_only_their_own_with_the_inquiry_phone(rctx):
    owner = rctx["client"]
    shop(rctx)
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:  # Anh Tâm came through an inquiry
        iid, _case, _at = inquiries.create(c, rctx["a"], rctx["owner"], name="Anh Tâm", phone="0912345678", tax_code=None,
                                           source="google_maps")
        c.execute(text("""UPDATE inquiries SET matched_at=now(), matched_by='phone', customer_id=
            (SELECT id FROM biz_customers WHERE code='KH01'), first_order_at=now(), customer_was_new=true,
            counted_new=true, version=version+1 WHERE id=:id"""), {"id": iid})
    with rctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 10, :o)"""), {"id": uuid4(), "a": rctx["a"], "u": rctx["viewer"], "o": rctx["owner"]})
    assert owner.post("/org/review-asks/settings", json={"review_url": "https://g.page/r/abc123/review"}).status_code == 200
    staff = as_role(rctx, "operator")
    open_due(rctx)
    body = staff.get("/org/my/review-asks").json()
    mine = {a["customer_code"]: a for a in body["asks"]}
    assert body["review_url"] == "https://g.page/r/abc123/review"
    assert set(mine) == {"KH01", "KH02"} and mine["KH01"]["phone"] == "0912345678" and mine["KH02"]["phone"] is None
    assert staff.get("/org/review-asks").status_code == 403
    assert staff.post("/org/review-asks/settings", json={"review_url": ""}).status_code == 403
    ok = staff.post(f"/org/review-asks/{mine['KH02']['id']}/result", json={"result": "asked", "reviewed": True})
    assert ok.status_code == 200
    assert staff.post(f"/org/review-asks/{uuid4()}/result", json={"result": "asked"}).status_code == 404


def test_nc_101_06_review_link_only_google(rctx):
    owner = rctx["client"]
    for bad in ("http://g.page/r/x", "https://evil.example/review", "https://g.page:8443/x", "https://u@g.page/x",
                "https://www.google.com/search?q=x", "javascript:alert(1)", "https://g.page/x y",
                "https://www.google.com/maps/../url?q=https://evil.example", "https://g.page/%2e%2e/x",
                "https://search.google.com/search?q=x"):
        assert owner.post("/org/review-asks/settings", json={"review_url": bad}).status_code == 422, bad
    for good in ("https://maps.app.goo.gl/AbCd", "https://search.google.com/local/writereview?placeid=X",
                 "https://www.google.com/maps/place/X", ""):
        r = owner.post("/org/review-asks/settings", json={"review_url": good})
        assert r.status_code == 200 and r.json()["review_url"] == good


def test_nc_101_07_other_organization_and_database_guards(rctx):
    shop(rctx)
    open_due(rctx)
    a = asks(rctx)["KH01"]
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET organization_id=:b, role='owner' WHERE id=:id"),
                  {"b": rctx["b"], "id": rctx["member_viewer"]})
    other = sign_in(rctx, "viewer")
    assert other.get("/org/review-asks").json()["asks"] == []
    assert other.post(f"/org/review-asks/{a['id']}/result", json={"result": "asked"}).status_code == 404
    assert sign_in(rctx).post(f"/org/review-asks/{a['id']}/result", json={"result": "asked"}).status_code == 200
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(rctx["a"])) as c:  # noqa: B017
        c.execute(text("UPDATE review_asks SET reviewed=true, version=version+1 WHERE id=:id"), {"id": a["id"]})
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(rctx["a"])) as c:  # noqa: B017
        c.execute(text("DELETE FROM review_asks WHERE id=:id"), {"id": a["id"]})


def test_nc_101_08_staff_cannot_act_or_see_others_and_open_cap(rctx, monkeypatch):
    """Review #226 L1: the assignee check, the "mine" filter and MAX_OPEN are held by tests."""
    shop(rctx)
    monkeypatch.setattr(review_asks, "MAX_OPEN", 1)
    assert open_due(rctx) == 1  # cap of open cases
    assert open_due(rctx, now() + timedelta(days=1)) == 0
    monkeypatch.setattr(review_asks, "MAX_OPEN", 20)
    assert open_due(rctx) == 1
    staff = as_role(rctx, "operator")  # every case went to the owner (no sales staff)
    assert staff.get("/org/my/review-asks").json()["asks"] == []
    a = asks(rctx)["KH01"]
    assert staff.post(f"/org/review-asks/{a['id']}/result", json={"result": "asked"}).status_code == 404
    assert asks(rctx)["KH01"]["result"] == "pending"
