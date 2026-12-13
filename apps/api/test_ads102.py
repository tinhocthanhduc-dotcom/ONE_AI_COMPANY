"""ONE-102: Google Ads plans drafted by ONE, spend approved by the owner, run by hand (synthetic data)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import ads
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401
from test_ledger import as_role

PLAN = {"name": "Tìm kiếm Quận 1", "area": "Quận 1", "keywords": ["mực in hp", "mực in hp quận 1", "Mực in HP"],
        "headlines": ["Mực in chính hãng", "Giao trong ngày", "Báo giá 5 phút"],
        "descriptions": ["Mực in, máy in chính hãng tại Quận 1.", "Gọi ngay để được báo giá."],
        "landing_url": "https://shop.example/muc-in", "daily_budget_minor": 150_000, "days": 20}


@pytest.fixture
def actx(mctx):
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "ad_spend", "ad_plans", "inquiries", "business_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def create(client, **over):
    r = client.post("/org/ad-plans", json=PLAN | over)
    assert r.status_code == 201, r.text
    return r.json()


def case(ctx, plan_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='ad_plan' AND subject_ref=:r"),
                         {"r": str(plan_id)}).mappings().one()


def monday(days_ago=0):
    d = datetime.now(ads.VN).date() - timedelta(days=days_ago)
    return d - timedelta(days=d.weekday())


def test_nc_102_01_suggest_from_top_products_and_profile(actx):
    owner = actx["client"]
    with actx["admin"].begin() as c:
        c.execute(text("""INSERT INTO business_profiles(id, organization_id, version, document, created_by)
          VALUES (gen_random_uuid(), :a, 1, CAST(:d AS jsonb), :o)"""),
                  {"a": actx["a"], "o": actx["owner"],
                   "d": '{"name": "Tin Học Mẫu", "industry": "máy in", "region": "Quận 1"}'})
        s = Seed(c, actx["a"], actx["owner"], synced=datetime.now(UTC))
        prod = s.row("biz_products", name="Mực in HP 12A")
        order = s.row("biz_orders", ordered_at=datetime.now(UTC) - timedelta(days=3), total_minor=500_000)
        s.row("biz_order_lines", order_id=order, product_id=prod, quantity=2, unit_price_minor=250_000, line_total_minor=500_000)
    r = owner.get("/org/ad-plans/suggest")
    assert r.status_code == 200, r.text
    d = r.json()
    assert "Mực in HP 12A" in d["keywords"] and "Mực in HP 12A Quận 1" in d["keywords"] and d["area"] == "Quận 1"
    assert all(len(h) <= ads.HEADLINE_MAX for h in d["headlines"]) and len(d["headlines"]) >= 3
    assert all(len(x) <= ads.DESCRIPTION_MAX for x in d["descriptions"])
    assert d["daily_budget_minor"] == ads.DEFAULT_DAILY_MINOR and d["based_on"] == {"products": 1, "profile": True}
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM ad_plans WHERE organization_id=:a"), actx) == 0  # nothing saved


def test_nc_102_02_only_the_owner_approves_and_the_cap_is_fixed(actx):
    owner = actx["client"]
    made = create(owner)
    assert made["cap_minor"] == 3_000_000
    k = case(actx, made["id"])
    assert k["step_key"] == "approve" and k["assignee_id"] == actx["owner"] and k["title"].startswith("Duyệt chi")
    admin = as_role(actx, "admin")
    assert admin.post(f"/org/ad-plans/{made['id']}/decide", json={"decision": "approve"}).status_code == 403
    assert admin.post(f"/org/ad-plans/{made['id']}/status", json={"status": "running"}).status_code == 409  # not approved
    owner = sign_in(actx)
    assert owner.post(f"/org/ad-plans/{made['id']}/decide", json={"decision": "reject"}).status_code == 422  # reason
    r = owner.post(f"/org/ad-plans/{made['id']}/decide", json={"decision": "approve"})
    assert r.status_code == 200 and r.json()["cap_minor"] == 3_000_000
    assert owner.post(f"/org/ad-plans/{made['id']}/decide", json={"decision": "reject", "note": "x"}).status_code == 409
    assert case(actx, made["id"])["step_key"] == "launch"
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(actx["a"])) as c:  # noqa: B017
        c.execute(text("UPDATE ad_plans SET approved_cap_minor=1, version=version+1 WHERE id=:id"), {"id": made["id"]})
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(actx["a"])) as c:  # noqa: B017
        c.execute(text("UPDATE ad_plans SET daily_budget_minor=999999 WHERE id=:id"), {"id": made["id"]})


def test_nc_102_03_run_spend_and_cost_per_new_customer(actx):
    owner = actx["client"]
    made = create(owner)
    pid = made["id"]
    assert owner.post(f"/org/ad-plans/{pid}/spend", json={"week_start": str(monday()), "spend_minor": 1}).status_code == 409
    owner.post(f"/org/ad-plans/{pid}/decide", json={"decision": "approve"})
    assert owner.post(f"/org/ad-plans/{pid}/status", json={"status": "running"}).status_code == 200
    k = case(actx, pid)
    assert k["status"] == "done" and k["outcome_code"] == "running"
    week = monday()
    assert owner.post(f"/org/ad-plans/{pid}/spend", json={"week_start": str(week + timedelta(days=1)),
                                                          "spend_minor": 1}).status_code == 422  # not a Monday
    assert owner.post(f"/org/ad-plans/{pid}/spend", json={"week_start": str(week + timedelta(days=7)),
                                                          "spend_minor": 1}).status_code == 422  # future
    r = owner.post(f"/org/ad-plans/{pid}/spend", json={"week_start": str(week), "spend_minor": 900_000, "clicks": 40})
    assert r.status_code == 200 and r.json() == {"id": pid, "spent_minor": 900_000, "cap_minor": 3_000_000,
                                                 "over_cap": False}
    r = owner.post(f"/org/ad-plans/{pid}/spend", json={"week_start": str(week), "spend_minor": 1_200_000, "clicks": 50})
    assert r.json()["spent_minor"] == 1_200_000  # the same week corrects, not adds
    with actx["admin"].begin() as c:  # two new customers from Google Ads this month (matched by the worker)
        for i, phone in enumerate(("0912000001", "0912000002")):
            c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, received_at, created_by,
                matched_at, matched_by, customer_id, first_order_id, first_order_at, customer_was_new, counted_new)
              VALUES (gen_random_uuid(), :a, :n, :p, 'google_ads', now(), :o, now(), 'phone', gen_random_uuid(),
                gen_random_uuid(), now(), true, true)"""), {"a": actx["a"], "n": f"Khách {i}", "p": phone, "o": actx["owner"]})
        c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, received_at, created_by,
            matched_at, matched_by, customer_id, first_order_id, first_order_at, customer_was_new, counted_new)
          VALUES (gen_random_uuid(), :a, 'Hỏi lại', '0912000003', 'google_ads', now(), :o, now(), 'phone',
            gen_random_uuid(), gen_random_uuid(), now(), true, false)"""), {"a": actx["a"], "o": actx["owner"]})
        # Review #228 L2: a new customer from another source is not a Google Ads customer.
        c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, received_at, created_by,
            matched_at, matched_by, customer_id, first_order_id, first_order_at, customer_was_new, counted_new)
          VALUES (gen_random_uuid(), :a, 'Từ Zalo', '0912000004', 'zalo', now(), :o, now(), 'phone',
            gen_random_uuid(), gen_random_uuid(), now(), true, true)"""), {"a": actx["a"], "o": actx["owner"]})
    body = owner.get("/org/ad-plans").json()
    month = body["report"][0]
    if week.month == datetime.now(ads.VN).month:
        assert month["spend_minor"] == 1_200_000 and month["new_customers"] == 2
        assert month["cost_per_new_customer_minor"] == 600_000 and month["clicks"] == 50
    plan = body["plans"][0]
    assert plan["spent_minor"] == 1_200_000 and plan["status"] == "running" and plan["over_cap"] is False
    assert owner.post(f"/org/ad-plans/{pid}/status", json={"status": "stopped"}).status_code == 200
    assert owner.post(f"/org/ad-plans/{pid}/status", json={"status": "running"}).status_code == 409


def test_nc_102_04_plan_rules(actx):
    owner = actx["client"]
    for bad in ({"landing_url": "http://shop.example"}, {"landing_url": "https://u@shop.example"},
                {"headlines": ["a", "a", "b"]}, {"headlines": ["x" * 31, "b", "c"]}, {"keywords": [""]},
                {"daily_budget_minor": 5_000}, {"days": 91}, {"descriptions": ["chỉ một"]}):
        r = owner.post("/org/ad-plans", json=PLAN | bad)
        assert r.status_code == 422, (bad, r.text)
    made = create(owner, keywords=["mực in", "Mực In", "mực in 0912345678"])
    with actx["admin"].connect() as c:
        kw = c.scalar(text("SELECT keywords FROM ad_plans WHERE id=:id"), {"id": made["id"]})
    assert kw[:2] == ["mực in"] + kw[1:2] and len(kw) == 2 and "0912345678" not in str(kw)  # deduplicated, masked


def test_nc_102_05_roles_and_other_organization(actx):
    owner = actx["client"]
    made = create(owner)
    staff = as_role(actx, "operator")
    assert staff.get("/org/ad-plans").status_code == 403
    assert staff.post("/org/ad-plans", json=PLAN).status_code == 403
    assert staff.get("/org/ad-plans/suggest").status_code == 403
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET organization_id=:b, role='owner' WHERE id=:id"),
                  {"b": actx["b"], "id": actx["member_viewer"]})
    other = sign_in(actx, "viewer")
    assert other.get("/org/ad-plans").json()["plans"] == []
    assert other.post(f"/org/ad-plans/{made['id']}/decide", json={"decision": "approve"}).status_code == 404
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(actx["a"])) as c:  # noqa: B017
        c.execute(text("DELETE FROM ad_plans WHERE id=:id"), {"id": made["id"]})


def test_nc_102_06_suggest_with_long_address_and_product_names(actx):
    """Review #228 L1: a long Vietnamese address or product name must not break the draft (was a 500)."""
    owner = actx["client"]
    with actx["admin"].begin() as c:
        c.execute(text("""INSERT INTO business_profiles(id, organization_id, version, document, created_by)
          VALUES (gen_random_uuid(), :a, 1, CAST(:d AS jsonb), :o)"""),
                  {"a": actx["a"], "o": actx["owner"], "d": '{"name": "Công ty TNHH Thương mại Dịch vụ Tin Học Mẫu Rất Dài", '
                   '"industry": "máy in, mực in, linh kiện văn phòng", '
                   '"region": "Phường Bến Nghé, Quận 1, Thành phố Hồ Chí Minh, Việt Nam"}'})
        s = Seed(c, actx["a"], actx["owner"], synced=datetime.now(UTC))
        prod = s.row("biz_products", name="Hộp mực in laser chính hãng HP 12A dùng cho máy LaserJet 1020 1018 3050")
        order = s.row("biz_orders", ordered_at=datetime.now(UTC) - timedelta(days=3), total_minor=500_000)
        s.row("biz_order_lines", order_id=order, product_id=prod, quantity=1, unit_price_minor=500_000,
              line_total_minor=500_000)
    r = owner.get("/org/ad-plans/suggest")
    assert r.status_code == 200, r.text
    d = r.json()
    assert all(len(k) <= ads.KEYWORD_MAX for k in d["keywords"]) and d["keywords"]
    assert all(len(h) <= ads.HEADLINE_MAX for h in d["headlines"]) and len(d["headlines"]) >= 3
    assert all(len(x) <= ads.DESCRIPTION_MAX for x in d["descriptions"]) and len(d["descriptions"]) >= 2
    assert any("Quận 1" in k for k in d["keywords"])  # the district, not the whole address
    plan = {k: v for k, v in d.items() if k != "based_on"} | {"landing_url": "https://shop.example/x"}
    made = owner.post("/org/ad-plans", json=plan)
    assert made.status_code == 201, made.text  # the draft is accepted as it is
