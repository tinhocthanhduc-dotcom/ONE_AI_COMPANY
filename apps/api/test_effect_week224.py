"""ONE-224: ONE's result per week: sales brought in, AI cost, what is left, and the lines of the Monday brief (§148)."""
from datetime import date, datetime, timedelta
from uuid import uuid4

import briefing
import cost_report
import effect
import effect_week
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_budget import budget_context  # noqa: F401  (fixture)
from test_effect155 import add_rows, ectx  # noqa: F401  (fixture)
from test_ledger import as_role
from test_sales_push109 import pctx  # noqa: F401  (fixture)


def last_monday():
    return effect_week.monday(datetime.now(VN).date()) - timedelta(days=7)


def at(day, hour=9, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=VN)


def get(ctx, count=2, day=None):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return effect_week.weeks(c, day or datetime.now(VN).date(), count=count)


def pl_month(ctx, month, revenue, gross):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="orders", synced=datetime.now(VN))
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO biz_pl_months(id,organization_id,source_id,external_id,month,revenue_minor,cost_minor,
            gross_minor,net_minor) VALUES (:id,:a,:s,:m,:d,:r,:k,:g,:g)"""),
                  {"id": uuid4(), "a": ctx["a"], "s": s.source, "m": month.strftime("%Y-%m"), "d": month, "r": revenue,
                   "k": revenue - gross, "g": gross})


def drop_pl(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM biz_pl_months WHERE organization_id=:a"), ctx)


def inquiry(ctx, when, money):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO inquiries(id, organization_id, source, name, phone, received_at, created_by,
            matched_at, matched_by, first_order_at, first_order_minor, customer_was_new, counted_new)
          VALUES (:id, :a, 'website', 'Khách mới', '0912345678', :t, :o, :t, 'phone', :t, :m, true, true)"""),
                  {"id": uuid4(), "a": ctx["a"], "t": when, "o": ctx["owner"], "m": money})


def test_nc_224_01_week_figures(ectx):  # noqa: F811
    monday = last_monday()
    window = timedelta(days=effect.WINDOW_DAYS)
    add_rows(ectx, "repurchase", "one", 10, at(monday + timedelta(days=2)) - window, money=1_000_000)
    add_rows(ectx, "repurchase", "one", 10, at(monday - timedelta(days=3)) - window, money=1_000_000)
    inquiry(ectx, at(monday), 2_000_000)
    inquiry(ectx, at(monday + timedelta(days=7)), 7_000_000)  # this week: not over yet
    data = get(ectx)
    last, before = data["weeks"]
    assert last["from"] == monday.isoformat() and before["to"] == (monday - timedelta(days=1)).isoformat()
    # Nobody to compare with: no figure for old customers, and no net figure without a margin.
    assert last["old_extra_minor"] is None and not data["old_enough"] and data["control_matured"] == 0
    assert last["old_customers"] == 10 and before["old_customers"] == 10
    assert last["new_orders_minor"] == 2_000_000 == last["extra_minor"] and before["new_customers"] == 0
    assert data["gross_percent"] is None and last["net_minor"] is None
    # 20 control customers with half the money each: 500.000 more per customer, times the 10 of each week.
    add_rows(ectx, "repurchase", "control", 20, at(monday - timedelta(days=3)) - window, money=500_000)
    this = datetime.now(VN).date().replace(day=1)
    month = (this - timedelta(days=1)).replace(day=1)
    try:
        pl_month(ectx, this, 100, 90)  # the running month is not used
        pl_month(ectx, month, 1000, 250)
        data = get(ectx)
    finally:
        drop_pl(ectx)
    last, before = data["weeks"]
    assert last["old_extra_minor"] == 5_000_000 == before["old_extra_minor"]
    assert data["gross_percent"] == 25 and data["gross_month"] == month.strftime("%Y-%m")
    assert last["extra_minor"] == 7_000_000 and last["net_minor"] == 1_750_000 - last["ai_cost_minor"]


def test_nc_224_02_ai_cost_by_vietnam_week(budget_context):  # noqa: F811
    ctx, monday = budget_context, last_monday()
    calls = [(111, True, at(monday, 0, 5)), (222, True, at(monday - timedelta(days=1), 23, 55)),
             (50, False, at(monday + timedelta(days=6), 23, 55)), (999, True, at(monday + timedelta(days=7), 0, 1))]
    with ctx["admin"].begin() as c:
        for amount, known, when in calls:
            call = uuid4()
            for kind in ("reserve", "actual", "release") if known else ("reserve",):
                c.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,
                    amount_minor,created_at) VALUES (:id,:o,:run,:call,'fake','fake',:kind,:amount,:at)"""),
                          {"id": uuid4(), "o": ctx["a"], "run": ctx["run"], "call": call, "kind": kind, "amount": amount,
                           "at": when})
    last, before = get(ctx)["weeks"]
    assert (last["ai_cost_minor"], before["ai_cost_minor"]) == (161, 222)  # 50 is held: its cost is not known yet
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:  # the Costs page says the same
        totals = cost_report.build_report(c, ctx["a"], monday, monday + timedelta(days=6))["totals"]
    assert totals["actual_minor"] + totals["open_reserved_minor"] == 161


def test_nc_224_03_owner_minutes_are_sittings(context):  # noqa: F811
    monday = last_monday()
    with context["admin"].begin() as c:
        for actor, when in ((context["owner"], at(monday, 8, 0)), (context["owner"], at(monday, 8, 6)),
                            (context["owner"], at(monday, 8, 12)), (context["owner"], at(monday, 15, 0)),
                            (None, at(monday, 8, 3))):
            c.execute(text("""INSERT INTO audit_events(id, organization_id, actor_type, actor_id, action, created_at)
              VALUES (:id, :a, :kind, :who, 'x', :at)"""),
                      {"id": uuid4(), "a": context["a"], "kind": "user" if actor else "system", "who": actor, "at": when})
    assert get(context)["weeks"][0]["owner_minutes"] == 14  # 8:00–8:12 is 12 + 1, 15:00 alone is 1


def test_nc_224_04_monday_brief_and_text(ectx):  # noqa: F811
    monday = last_monday() + timedelta(days=7)
    with tenant_transaction(engine(), TenantContext(ectx["b"])) as c:
        assert effect_week.for_brief(c, monday) is None  # nothing measured, nothing spent: no empty lines
    inquiry(ectx, at(monday - timedelta(days=4)), 2_000_000)
    with tenant_transaction(engine(), TenantContext(ectx["a"])) as c:
        assert effect_week.for_brief(c, monday + timedelta(days=1)) is None
        week = effect_week.for_brief(c, monday)
        document = briefing.morning(c, ectx["a"], monday)
    assert document["effect_week"] == week and week["new_orders_minor"] == 2_000_000
    out = briefing.zalo_text({"day": monday.isoformat(), "effect_week": week})
    assert "chưa tính được tiền còn lại" in out and "chưa đủ mẫu (0/20 khách đối chứng)" in out
    assert "khách mới 2.000.000 đ (1 khách)" in out and "0912345678" not in out
    known = week | {"net_minor": -120_000, "gross_percent": 25, "old_extra_minor": 300_000}
    text_ = "\n".join(effect_week.lines(known))
    assert "LỖ khoảng 120.000 đ sau tiền AI (lãi gộp 25%)" in text_ and "khách cũ 300.000 đ" in text_
    assert "ONE tuần" not in briefing.zalo_text({"day": monday.isoformat()})  # briefs stored before ONE-224


def test_nc_224_05_access_and_isolation(ectx):  # noqa: F811
    inquiry(ectx, at(last_monday()), 2_000_000)
    body = sign_in(ectx).get("/org/effect/weeks").json()
    assert len(body["weeks"]) == 8 and body["weeks"][0]["new_orders_minor"] == 2_000_000
    assert as_role(ectx, "admin").get("/org/effect/weeks").status_code == 200
    for role in ("viewer", "operator"):
        assert as_role(ectx, role).get("/org/effect/weeks").status_code == 403, role
    with tenant_transaction(engine(), TenantContext(ectx["b"])) as c:
        other = effect_week.weeks(c, datetime.now(VN).date())
    assert all(w["extra_minor"] == 0 for w in other["weeks"]) and other["started_at"] is None


def test_nc_224_06_margin_months_across_the_new_year(ectx):  # noqa: F811
    try:
        pl_month(ectx, date(2025, 11, 1), 1000, 300)
        for day, want in ((date(2026, 1, 5), 30), (date(2026, 2, 2), 30), (date(2026, 3, 2), None)):
            with tenant_transaction(engine(), TenantContext(ectx["a"])) as c:
                assert effect_week._margin(c, day)[0] == want, day
    finally:
        drop_pl(ectx)
