"""ONE-120 (issue #257): the CEO split goes down to each person of the sales department; the owner changes any
person's target; returning-customer target on short data."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import kpis
import pytest
import staff_targets
import sync
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")
CURRENT = TODAY.replace(day=1)
MONTH = CURRENT.isoformat()[:7]


@pytest.fixture
def tctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("staff_targets", "kpi_targets", "goals", "app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def at(month, day=5, hour=10):
    return datetime(month.year, month.month, day, hour, tzinfo=UTC)


def seed_sales(ctx):
    """Three previous months: NV01 sold 6 000 000, nv02 2 000 000 (codes are matched case-insensitively), 2 000 000
    with no seller. This month: NV01 sold 1 000 000 to a customer who bought before."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        old = s.row("biz_customers", display_name="Khách cũ")
        s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -5)), total_minor=100_000, customer_id=old)
        for back, total, seller in ((3, 6_000_000, "NV01"), (2, 2_000_000, "nv02"), (1, 2_000_000, None)):
            s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -back)), total_minor=total,
                  extra=f'{{"seller": "{seller}"}}' if seller else "{}")
        s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -1)), total_minor=9_000_000, status="Đã hủy",
              extra='{"seller": "nv02"}')
        s.row("biz_orders", ordered_at=datetime.now(UTC) - timedelta(minutes=5), total_minor=1_000_000,
              customer_id=old, extra='{"seller": "nv01"}')


def profile(client, user, department="sales", capacity=10, **extra):
    r = client.post(f"/org/staff/{user}", json={"department": department, "skills": [], "capacity": capacity} | extra)
    assert r.status_code == 200, r.text


def split(client, month=MONTH):
    r = client.post(f"/org/goals/{month}/split")
    assert r.status_code == 200, r.text
    return r.json()


def targets(client, month=MONTH):
    r = client.get(f"/org/staff/targets/{month}")
    assert r.status_code == 200, r.text
    return {p["user_id"]: {i["key"]: i for i in p["items"]} for p in r.json()["people"]}


def setup_two(ctx):
    """Owner (NV01, capacity 10) and the second user as operator (nv02, capacity 10), both in sales."""
    as_role(ctx, "operator")
    owner = sign_in(ctx)
    profile(owner, ctx["owner"], seller_code="NV01")
    profile(owner, ctx["viewer"], seller_code="NV02")
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 10_000_000}).status_code == 200
    return owner


def test_nc_120_01_split_to_people_owner_override_and_reset(tctx):
    seed_sales(tctx)
    seed_b(tctx)
    owner = setup_two(tctx)
    body = split(owner)
    assert body["people"]["sales.revenue"] == {"people": 2, "kept_owner": 0, "history": True, "owner_over": False}
    t = targets(owner)
    me, staff = str(tctx["owner"]), str(tctx["viewer"])
    # History 6/8 and 2/8 of the sellers' revenue (cancelled order left out), capacity 1/2 each:
    # 50 % x 75 % + 50 % x 50 % = 62.5 % and 37.5 %.
    assert (t[me]["sales.revenue"]["target"], t[staff]["sales.revenue"]["target"]) == (6_250_000, 3_750_000)
    assert t[me]["sales.revenue"]["source"] == "formula"
    department = {k["key"]: k["target"] for k in owner.get(f"/org/goals/{MONTH}").json()["kpis"]}
    for key in staff_targets.SPLIT_KEYS:
        assert t[me][key]["target"] + t[staff][key]["target"] == department[key], key
    # Actuals by seller code, this month: NV01 sold 1 000 000 to a returning customer.
    assert (t[me]["sales.revenue"]["actual"], t[me]["sales.orders"]["actual"],
            t[me]["sales.returning_revenue"]["actual"]) == (1_000_000, 1, 1_000_000)
    assert t[staff]["sales.revenue"]["actual"] == 0 and t[staff]["staff.collected"]["actual"] == 0
    assert t[me]["staff.collected"]["target"] is None and t[me]["staff.collected"]["status"] == "no_target"
    # The owner sets a person's share by hand: the split keeps it and gives the rest to the others.
    r = owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue", "target": 5_000_000})
    assert r.status_code == 200, r.text
    # review #258 L1: the others' shares follow at once, without another press of "CEO chia".
    t = targets(owner)
    assert (t[me]["sales.revenue"]["target"], t[staff]["sales.revenue"]["target"]) == (5_000_000, 5_000_000)
    assert split(owner)["people"]["sales.revenue"]["kept_owner"] == 1
    t = targets(owner)
    assert (t[me]["sales.revenue"]["target"], t[staff]["sales.revenue"]["target"]) == (5_000_000, 5_000_000)
    assert t[staff]["sales.revenue"]["source"] == "owner"
    # Back to the CEO split.
    r = owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue", "target": None})
    assert r.status_code == 200, r.text
    t = targets(owner)
    assert (t[staff]["sales.revenue"]["target"], t[staff]["sales.revenue"]["source"]) == (3_750_000, "formula")
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue",
                                                           "target": None}).status_code == 409
    # A hand-set target outside the split (money collected through cases).
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "staff.collected",
                                                           "target": 2_000_000}).status_code == 200
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": str(uuid4()), "key": "staff.collected",
                                                           "target": 1}).status_code == 404
    with tctx["admin"].connect() as c:
        actions = {r.action for r in c.execute(text("""SELECT action FROM audit_events WHERE organization_id=:a
          AND action LIKE 'kpi.%'"""), tctx)}
    assert {"kpi.split", "kpi.split_people", "kpi.staff_target_set", "kpi.staff_target_reset"} <= actions


def test_nc_120_02_staff_see_only_their_own(tctx):
    seed_sales(tctx)
    owner = setup_two(tctx)
    split(owner)
    staff = sign_in(tctx, "viewer")
    assert staff.get(f"/org/staff/targets/{MONTH}").status_code == 403
    assert staff.post(f"/org/staff/targets/{MONTH}", json={"user_id": str(tctx["viewer"]), "key": "sales.revenue",
                                                           "target": 1}).status_code == 403
    assert staff.post(f"/org/goals/{MONTH}/split").status_code == 403
    r = staff.get("/org/my/targets")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["me"]["user_id"] == str(tctx["viewer"]) and "people" not in body
    mine = {i["key"]: i for i in body["me"]["items"]}
    assert mine["sales.revenue"]["target"] == 3_750_000
    assert "6250000" not in r.text and str(tctx["owner"]) not in r.text
    as_role(tctx, "admin")
    assert sign_in(tctx, "viewer").get(f"/org/staff/targets/{MONTH}").status_code == 403  # owner only


def test_nc_120_03_people_leave_and_unmeasured(tctx):
    owner = setup_two(tctx)
    profile(owner, tctx["viewer"])  # no seller_code in the body: the code is kept
    with tctx["admin"].connect() as c:
        assert c.scalar(text("SELECT seller_code FROM staff_profiles WHERE user_id=:viewer"), tctx) == "NV02"
    r = owner.post(f"/org/staff/{tctx['owner']}", json={"department": "sales", "skills": [], "capacity": 10,
                                                        "seller_code": "nv02"})
    assert (r.status_code, r.json()["detail"]) == (409, "seller_taken")
    split(owner)  # no sales history: capacity only, 10/10
    t = targets(owner)
    me, staff = str(tctx["owner"]), str(tctx["viewer"])
    assert (t[me]["sales.revenue"]["target"], t[staff]["sales.revenue"]["target"]) == (5_000_000, 5_000_000)
    # No order source carries sellers yet: sales figures are not measured, with the reason.
    assert (t[me]["sales.revenue"]["actual"], t[me]["sales.revenue"]["reason"]) == (None, "no_seller_data")
    profile(owner, tctx["owner"], seller_code="")
    assert targets(owner)[me]["sales.revenue"]["reason"] == "no_seller_code"
    # The operator moves to customer care: their formula targets are withdrawn, the owner gets everything.
    profile(owner, tctx["viewer"], department="customer_care")
    split(owner)
    t = targets(owner)
    assert t[me]["sales.revenue"]["target"] == 10_000_000
    assert t[staff]["sales.revenue"]["target"] is None
    with tctx["admin"].connect() as c:
        row = c.execute(text("""SELECT target, basis->>'rule' AS rule FROM staff_targets WHERE user_id=:viewer
          AND kpi_key='sales.revenue'"""), tctx).one()
    assert (row.target, row.rule) == (0, "left")


def test_nc_120_04_returning_target_on_short_data(tctx):
    """Data starts last month: the usual rule (bought before the order's month) sees no returning customer."""
    last = kpis.add_months(CURRENT, -1)
    with tctx["admin"].begin() as c:
        s = Seed(c, tctx["a"], tctx["owner"], synced=datetime.now(UTC))
        x, y = s.row("biz_customers", display_name="X"), s.row("biz_customers", display_name="Y")
        s.row("biz_orders", ordered_at=at(last, 5), total_minor=2_000_000, customer_id=x)
        again = s.row("biz_orders", ordered_at=at(last, 20), total_minor=1_000_000, customer_id=x)
        s.row("biz_orders", ordered_at=at(last, 6), total_minor=1_000_000, customer_id=y)
    owner = sign_in(tctx)
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 8_000_000}).status_code == 200
    body = split(owner)
    assert body["baseline"]["returning_rule"] == "earlier_in_data"
    assert body["baseline"]["returning_revenue_minor"] == 1_000_000
    goals = {k["key"]: k for k in owner.get(f"/org/goals/{MONTH}").json()["kpis"]}
    assert goals["sales.returning_revenue"]["target"] == 2_000_000  # 25 % of 8 000 000
    # Without any repeat order the share is 0 on short data: no target (owner sets it), stale formula withdrawn.
    with tctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_orders SET status = 'Đã hủy' WHERE id = :id"), {"id": again})
    body = split(owner)
    assert {"kpi": "sales.returning_revenue", "reason": "short_data"} in body["skipped"]
    goals = {k["key"]: k for k in owner.get(f"/org/goals/{MONTH}").json()["kpis"]}
    assert goals["sales.returning_revenue"]["target"] is None
    # Long data keeps the usual rule (test_kpis079 covers the figures).
    base = {"from": "x", "to": "y", "revenue_minor": 100, "orders": 1, "returning_revenue_minor": 0,
            "returning_rule": "before_month", "ai_budget_month_minor": None}
    assert kpis.formula({"revenue": 1000}, base)["sales.returning_revenue"][0] == 0


def test_nc_120_05_seller_column_and_shares():
    mapping = {"external_id": "id", "ordered_at": "at", "total": "total", "seller": "nv"}
    row = {"id": "1", "at": "2026-12-01 10:00", "total": "100000", "nv": "  NV01 "}
    assert sync.map_row("orders", mapping, row)["seller"] == "NV01"
    assert sync.map_row("orders", mapping, row | {"nv": "x" * 101})["seller"] is None  # dropped, order kept
    assert staff_targets.shares(10, {"a": 1, "b": 1, "c": 1}) == {"a": 4, "b": 3, "c": 3}
    assert staff_targets.shares(7, {"a": 0, "b": 0}) == {"a": 4, "b": 3}
    assert sum(staff_targets.shares(999_999_999, {"a": 3333, "b": 3333, "c": 3334}).values()) == 999_999_999


def test_nc_120_06_rows_are_kept_and_isolated(tctx):
    owner = setup_two(tctx)
    split(owner)
    with tctx["admin"].begin() as c, pytest.raises(DBAPIError):
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(tctx["a"])})
        c.execute(text("DELETE FROM staff_targets"))
    with tctx["admin"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :b, true)"), {"b": str(tctx["b"])})
        assert c.scalar(text("SELECT count(*) FROM staff_targets")) == 0


def test_nc_122_01_owner_targets_of_people_who_left_count(tctx):
    """Review #258 L2/I1: a hand-set target stays in the total after the person leaves the department."""
    owner = setup_two(tctx)
    split(owner)
    me, staff = str(tctx["owner"]), str(tctx["viewer"])
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue",
                                                           "target": 3_000_000}).status_code == 200
    profile(owner, tctx["viewer"], department="customer_care")
    body = split(owner)
    t = targets(owner)
    assert (t[me]["sales.revenue"]["target"], t[staff]["sales.revenue"]["target"]) == (7_000_000, 3_000_000)
    assert body["people"]["sales.revenue"]["owner_over"] is False
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue",
                                                           "target": 15_000_000}).status_code == 200
    assert targets(owner)[me]["sales.revenue"]["target"] == 0
    assert split(owner)["people"]["sales.revenue"]["owner_over"] is True
