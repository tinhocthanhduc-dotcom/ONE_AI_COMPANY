"""ONE-095: monthly revenue up/down by customer and product, suggested goals for next month (read-only)."""
from datetime import UTC, datetime, timedelta

import kpis
import pytest
import revenue_trend
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")
CURRENT = TODAY.replace(day=1)
M1, M2, M3 = (kpis.add_months(CURRENT, -i) for i in (1, 2, 3))


@pytest.fixture
def rctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("DELETE FROM goals WHERE organization_id IN (:a, :b)"), mctx)


def at(month, day=2):
    return datetime(month.year, month.month, day, 3, tzinfo=UTC)  # 10:00 in Viet Nam


def seed(ctx):
    """M-3: A 3tr. M-2: A 1tr, B 2tr. M-1: A 2tr, C 4tr (+ B 5tr cancelled). This month: A 1tr, B 2tr."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        a, b, cc = (s.row("biz_customers", display_name=n) for n in ("Khách A", "Khách B", "Khách\u200b C"))
        ink, printer = s.row("biz_products", name="Mực in"), s.row("biz_products", name="Máy in")

        def order(month, cust, total, product, status=None, when=None):
            o = s.row("biz_orders", customer_id=cust, ordered_at=when or at(month), total_minor=total, status=status)
            s.row("biz_order_lines", order_id=o, product_id=product, quantity=1, unit_price_minor=total,
                  line_total_minor=total)

        order(M3, a, 3_000_000, ink)
        order(M2, a, 1_000_000, ink)
        order(M2, b, 2_000_000, printer)
        order(M1, a, 2_000_000, ink)
        order(M1, cc, 4_000_000, printer)
        order(M1, b, 5_000_000, printer, status="Đã hủy")
        now = datetime.now(UTC) - timedelta(minutes=5)
        order(CURRENT, a, 1_000_000, ink, when=now)
        order(CURRENT, b, 2_000_000, printer, when=now)


def get(client, month=None):
    r = client.get("/org/revenue", params={"month": month} if month else {})
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_095_01_past_month_compares_full_months_and_movers(rctx):
    seed(rctx)
    seed_b(rctx)
    body = get(rctx["client"], M1.strftime("%Y-%m"))
    assert body["running"] is False and body["month"] == M1.strftime("%Y-%m")
    assert len(body["months"]) == revenue_trend.MONTHS and body["months"][-1]["month"] == body["month"]
    last = body["months"][-1]
    assert (last["revenue_minor"], last["orders"], last["customers"]) == (6_000_000, 2, 2)  # cancelled excluded
    cmp = body["compare"]
    assert (cmp["now_minor"], cmp["before_minor"], cmp["change_minor"], cmp["change_percent"]) == (6_000_000, 3_000_000, 3_000_000, 100)
    up = {m["label"]: m["change_minor"] for m in body["customers"]["up"]}
    down = {m["label"]: m["change_minor"] for m in body["customers"]["down"]}
    assert up == {"Khách C": 4_000_000, "Khách A": 1_000_000}  # invisible character removed from the name
    assert down == {"Khách B": -2_000_000}
    assert {m["label"]: m["change_minor"] for m in body["products"]["up"]} == {"Mực in": 1_000_000, "Máy in": 2_000_000}
    assert body["products"]["down"] == []
    assert body["next"]["suggestions"] == []  # only for the running month
    assert "Hàng của B" not in str(body) and "B-only" not in str(body)  # tenant B never shows


def test_nc_095_02_running_month_same_days_and_suggestions(rctx):
    seed(rctx)
    body = get(rctx["client"])
    assert body["running"] is True and body["month"] == CURRENT.strftime("%Y-%m")
    cmp = body["compare"]
    assert cmp["now_minor"] == 3_000_000
    # Previous month, same number of days: M-1 orders are on day 2, so they count from the 2nd day on.
    assert cmp["before_minor"] == (6_000_000 if TODAY.day >= 2 else 0)
    sugg = {s["key"]: s["target_minor"] for s in body["next"]["suggestions"]}
    # Average of the three full months (3tr, 3tr, 6tr) = 4tr; +10 % = 4,4tr; best month = 6tr.
    assert sugg == {"keep": 4_000_000, "grow": 4_400_000, "best": 6_000_000}
    assert body["next"]["month"] == kpis.add_months(CURRENT, 1).strftime("%Y-%m") and body["next"]["goal_minor"] is None
    r = rctx["client"].post(f"/org/goals/{body['next']['month']}/goal", json={"key": "revenue", "target_minor": 4_400_000})
    assert r.status_code == 200, r.text
    assert get(rctx["client"])["next"]["goal_minor"] == 4_400_000


def test_nc_095_03_access_and_month_bounds(rctx):
    for role in ("viewer", "operator"):
        assert as_role(rctx, role).get("/org/revenue").status_code == 403, role
    client = sign_in(rctx)  # the test client keeps one cookie jar: sign the owner in again
    for bad in ("2026-13", "x", "2026-1", kpis.add_months(CURRENT, 1).strftime("%Y-%m"), "1999-01"):
        assert client.get("/org/revenue", params={"month": bad}).status_code == 422, bad
    empty = get(client)
    assert empty["compare"]["change_percent"] is None and empty["next"]["suggestions"] == []


def test_nc_095_04_suggestion_rule_is_pure_and_rounded():
    cur = CURRENT
    series = {kpis.add_months(cur, -i).strftime("%Y-%m"): {"revenue_minor": v} for i, v in ((1, 1_234_567), (2, 0), (3, 0))}
    got = {s["key"]: s["target_minor"] for s in revenue_trend.suggestions(series, cur)}
    assert got == {"keep": 400_000, "grow": 500_000, "best": 1_200_000}
    assert revenue_trend.suggestions({}, cur) == []


def test_nc_095_05_running_month_compares_the_same_number_of_days(rctx):
    """Review #214 L1: 3 days into March, February counts only its first 3 days (1tr), not the 10th (5tr)."""
    from datetime import date

    from main import engine
    from tenant import TenantContext, tenant_transaction
    with rctx["admin"].begin() as c:
        s = Seed(c, rctx["a"], rctx["owner"], synced=datetime.now(UTC))
        for when, total in ((datetime(2026, 2, 2, 3, tzinfo=UTC), 1_000_000), (datetime(2026, 2, 10, 3, tzinfo=UTC), 5_000_000),
                            (datetime(2026, 3, 2, 3, tzinfo=UTC), 2_000_000)):
            s.row("biz_orders", ordered_at=when, total_minor=total)
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        body = revenue_trend.build(c, rctx["a"], date(2026, 3, 1), date(2026, 3, 3))
    assert body["running"] is True
    assert (body["compare"]["now_minor"], body["compare"]["before_minor"]) == (2_000_000, 1_000_000)
    assert (body["compare"]["before_from"], body["compare"]["before_to"]) == ("2026-02-01", "2026-02-03")
