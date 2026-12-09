"""ONE-079 (ADR-0007 C02): monthly goals by the owner, CEO split into KPI targets, KPI actuals by code."""
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import kpis
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")
CURRENT = TODAY.replace(day=1)
MONTH = CURRENT.isoformat()[:7]


@pytest.fixture
def kctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("kpi_targets", "goals", "cases", "support_tickets"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def at(month, day=5, hour=10):
    return datetime(month.year, month.month, day, hour, tzinfo=UTC)


def seed_history(ctx):
    """Three previous months: 4 orders, 8 000 000 revenue, 2 000 000 of it from a returning customer.
    This month: 2 orders, 3 000 000, both from customers who bought before."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        old, new = uuid4(), uuid4()
        for cid, name in ((old, "Khách cũ"), (new, "Khách mới")):
            s.row("biz_customers", id=cid, display_name=name)
        s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -5)), total_minor=100_000, customer_id=old)
        for back, total, cid in ((3, 3_000_000, new), (2, 1_000_000, None), (2, 2_000_000, old), (1, 2_000_000, None)):
            s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -back)), total_minor=total, customer_id=cid)
        s.row("biz_orders", ordered_at=at(kpis.add_months(CURRENT, -1)), total_minor=5_000_000, status="Đã hủy")
        s.row("biz_orders", ordered_at=datetime.now(UTC) - timedelta(minutes=5), total_minor=1_000_000, customer_id=old)
        s.row("biz_orders", ordered_at=datetime.now(UTC) - timedelta(minutes=5), total_minor=2_000_000, customer_id=new)
        s.row("biz_receivables", amount_minor=4_000_000, paid_minor=1_000_000, due_date=TODAY - timedelta(days=45))


def get(client, month=MONTH):
    r = client.get(f"/org/goals/{month}")
    assert r.status_code == 200, r.text
    return r.json()


def kpi(body, key):
    return next(k for k in body["kpis"] if k["key"] == key)


def test_nc_079_01_owner_goals_split_and_actuals(kctx):
    seed_history(kctx)
    seed_b(kctx)
    owner = kctx["client"]
    for key, value in (("revenue", 9_000_000), ("overdue_debt_max", 1_000_000)):
        r = owner.post(f"/org/goals/{MONTH}/goal", json={"key": key, "target_minor": value, "note": "gọi 0912345678"})
        assert r.status_code == 200, r.text
    r = owner.post(f"/org/goals/{MONTH}/split")
    assert r.status_code == 200, r.text
    split = r.json()
    assert (split["baseline"]["revenue_minor"], split["baseline"]["orders"]) == (8_000_000, 4)
    assert split["baseline"]["returning_revenue_minor"] == 2_000_000
    body = get(owner)
    assert body["period"] == "current" and body["timezone"] == "Asia/Ho_Chi_Minh"
    revenue = kpi(body, "sales.revenue")
    assert (revenue["actual"], revenue["target"], revenue["target_source"]) == (3_000_000, 9_000_000, "formula")
    assert revenue["projected"] == 3_000_000 * body["days_in_month"] // body["days_elapsed"]
    # 8 000 000 / 4 orders = 2 000 000 a order -> 5 orders for 9 000 000 (rounded up).
    assert kpi(body, "sales.orders")["target"] == 5
    # Returning share 2 000 000 / 8 000 000 = 25 %.
    assert kpi(body, "sales.returning_revenue")["target"] == 2_250_000
    assert kpi(body, "sales.returning_revenue")["actual"] == 3_000_000  # both customers bought before this month
    debt = kpi(body, "finance.receivables_overdue")
    assert (debt["actual"], debt["target"], debt["status"]) == (3_000_000, 1_000_000, "behind")
    assert kpi(body, "finance.receivables_over_30")["actual"] == 3_000_000
    assert kpi(body, "ceo.cases_overdue")["target"] == 0 and kpi(body, "ceo.cases_overdue")["status"] == "on_track"
    assert kpi(body, "sales.gross_profit")["target"] is None and kpi(body, "sales.gross_profit")["status"] == "no_target"
    assert kpi(body, "operations.out_of_stock")["actual"] == 0  # org B's negative stock is not ours
    goal = next(g for g in body["goals"] if g["key"] == "revenue")
    assert goal["target_minor"] == 9_000_000 and "0912345678" not in goal["note"]
    assert "7000000" not in str(body) and "9000000" not in str(kpi(body, "finance.receivables_overdue"))
    assert {d["department"] for d in body["not_measured"]} == {"strategy", "research", "product", "marketing", "service"}


def test_nc_079_02_split_keeps_owner_targets_and_audits(kctx):
    owner = kctx["client"]
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 5_000_000}).status_code == 200
    assert owner.post(f"/org/goals/{MONTH}/target", json={"key": "sales.revenue", "target": 6_000_000}).status_code == 200
    r = owner.post(f"/org/goals/{MONTH}/split")
    assert r.status_code == 200 and "sales.revenue" in r.json()["kept_owner"]
    assert "sales.orders" not in r.json()["written"]  # no sales history: no order formula
    body = get(owner)
    assert (kpi(body, "sales.revenue")["target"], kpi(body, "sales.revenue")["target_source"]) == (6_000_000, "owner")
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 7_000_000}).status_code == 200
    with kctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version FROM goals WHERE organization_id=:a"), kctx) == 2
        actions = [r.action for r in c.execute(text("""SELECT action FROM audit_events WHERE organization_id=:a
          AND action IN ('goal.set','kpi.split','kpi.target_set') ORDER BY created_at, id"""), kctx)]
    assert actions == ["goal.set", "kpi.target_set", "kpi.split", "goal.set"]


def test_nc_079_03_only_owner_writes_admin_reads(kctx):
    admin = as_role(kctx, "admin")
    assert admin.get(f"/org/goals/{MONTH}").status_code == 200
    assert admin.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 1}).status_code == 403
    assert admin.post(f"/org/goals/{MONTH}/split").status_code == 403
    assert admin.post(f"/org/goals/{MONTH}/target", json={"key": "sales.revenue", "target": 1}).status_code == 403
    operator = as_role(kctx, "operator")
    assert operator.get(f"/org/goals/{MONTH}").status_code == 403


def test_nc_079_04_month_and_input_validation(kctx):
    owner = kctx["client"]
    old = kpis.add_months(CURRENT, -2).isoformat()[:7]
    far = kpis.add_months(CURRENT, 13).isoformat()[:7]
    for month in ("2026-13", "26-12", "abcd-ef", far):
        assert owner.get(f"/org/goals/{month}").status_code == 422, month
    assert owner.get(f"/org/goals/{old}").status_code == 200
    assert owner.post(f"/org/goals/{old}/goal", json={"key": "revenue", "target_minor": 1}).status_code == 422
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "profit", "target_minor": 1}).status_code == 422
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": -1}).status_code == 422
    assert owner.post(f"/org/goals/{MONTH}/target", json={"key": "sales.nope", "target": 1}).status_code == 422
    assert owner.post(f"/org/goals/{MONTH}/split").status_code == 409  # no goals yet
    future = get(owner, kpis.add_months(CURRENT, 1).isoformat()[:7])
    assert future["period"] == "future" and all(k["actual"] is None for k in future["kpis"])


def test_nc_079_05_past_month_has_flows_not_levels(kctx):
    seed_history(kctx)
    body = get(kctx["client"], kpis.add_months(CURRENT, -1).isoformat()[:7])
    assert body["period"] == "past"
    assert kpi(body, "sales.revenue")["actual"] == 2_000_000 and kpi(body, "sales.revenue")["projected"] == 2_000_000
    assert kpi(body, "finance.receivables_overdue")["actual"] is None


def test_nc_079_06_database_guards(kctx):
    owner = kctx["client"]
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 1}).status_code == 200
    with tenant_transaction(engine(), TenantContext(kctx["a"])) as c:
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("DELETE FROM goals"))
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("UPDATE goals SET target_minor = 2"))  # version not increased
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("""INSERT INTO goals(id, organization_id, month, goal_key, target_minor, set_by)
                  VALUES (:id, :a, :m, 'gross_profit', 1, :o)"""), {"id": uuid4(), "a": kctx["a"], "o": kctx["owner"],
                                                                     "m": CURRENT + timedelta(days=1)})
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("""INSERT INTO kpi_targets(id, organization_id, month, department, kpi_key, target, source,
                  set_by) VALUES (:id, :b, :m, 'sales', 'sales.revenue', 1, 'owner', :o)"""),
                  {"id": uuid4(), "b": kctx["b"], "o": kctx["owner"], "m": CURRENT})  # other tenant
    with tenant_transaction(engine(), TenantContext(kctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM goals")) == 0


def test_formula_is_documented_and_pure():
    base = {"from": "2026-09-01", "to": "2026-11-30", "revenue_minor": 0, "orders": 0, "returning_revenue_minor": 0,
            "ai_budget_month_minor": 300_000}
    out = kpis.formula({"gross_profit": 2_000_000}, base)
    assert out["sales.gross_profit"][0] == 2_000_000 and "sales.revenue" not in out
    assert out["engineering.ai_cost"] == (300_000, {"rule": "org_month_budget"})
    assert all(out[k][0] == 0 for k in kpis.ZERO_TARGETS)
    assert kpis.formula({"revenue": 10**16}, base)["sales.revenue"][0] == kpis.MAX_MINOR
    assert set(kpis.NOT_MEASURED).isdisjoint({k.department for k in kpis.CATALOG})
    assert kpis.parse_month("2026-02") == date(2026, 2, 1) and kpis.last_day(date(2028, 2, 1)).day == 29


def test_nc_079_07_owner_overrides_formula_then_split_keeps_it(kctx):
    """Review #184 L1: split writes a formula row, the owner changes it (UPDATE branch), a new split keeps it."""
    owner = kctx["client"]
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 5_000_000}).status_code == 200
    assert owner.post(f"/org/goals/{MONTH}/split").status_code == 200
    assert kpi(get(owner), "sales.revenue")["target_source"] == "formula"
    assert owner.post(f"/org/goals/{MONTH}/target", json={"key": "sales.revenue", "target": 4_000_000}).status_code == 200
    assert owner.post(f"/org/goals/{MONTH}/goal", json={"key": "revenue", "target_minor": 8_000_000}).status_code == 200
    r = owner.post(f"/org/goals/{MONTH}/split")
    assert "sales.revenue" in r.json()["kept_owner"]
    body = kpi(get(owner), "sales.revenue")
    assert (body["target"], body["target_source"]) == (4_000_000, "owner")
    with kctx["admin"].connect() as c:
        row = c.execute(text("SELECT version, basis FROM kpi_targets WHERE organization_id=:a AND kpi_key='sales.revenue'"),
                        kctx).one()
    assert row.version == 2 and row.basis == {}


def test_nc_079_08_receivables_over_30_boundary(kctx):
    """Review #184 L2: 30 days overdue is not 'over 30'; 31 days is."""
    with kctx["admin"].begin() as c:
        s = Seed(c, kctx["a"], kctx["owner"], entity="receivables", synced=datetime.now(UTC))
        s.row("biz_receivables", amount_minor=1_000_000, paid_minor=0, due_date=TODAY - timedelta(days=30))
        s.row("biz_receivables", amount_minor=2_000_000, paid_minor=0, due_date=TODAY - timedelta(days=31))
        s.row("biz_receivables", amount_minor=4_000_000, paid_minor=0, due_date=TODAY)  # due today: not overdue
    body = get(kctx["client"])
    assert kpi(body, "finance.receivables_overdue")["actual"] == 3_000_000
    assert kpi(body, "finance.receivables_over_30")["actual"] == 2_000_000
