"""ONE-116: sales pages for every client: quotes, repurchase (open cases + the month) and recent orders (read-only)."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import cases
import pytest
import sales_pages
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def sctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_quotes", "app_outbox", "collection_subjects", "case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def customers(ctx):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="customers", synced=datetime.now(UTC))
        return {k: s.row("biz_customers", code=f"KH-{k}", display_name=f"Khách\u200b {k}") for k in ("a", "b", "c", "d", "e")}


def open_case(ctx, process, customer, title):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        case_id, _ = cases.open_case(c, ctx["a"], cases.processes.get(process), title=title, subject_type="customer",
                                     subject_ref=str(customer))
    return case_id


def close(ctx, case_id, outcome, amount=None, by=None):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE cases SET status='done', outcome_code=:o, outcome_amount_minor=:m, closed_at=now(),
            closed_by=:by, step_due_at=NULL, next_check_at=NULL, version=version+1 WHERE id=:id"""),
                  {"o": outcome, "m": amount, "by": by, "id": case_id})


def quote(ctx, case_id, total):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO case_quotes(id, organization_id, case_id, lines, total_minor, route, created_by)
          VALUES (:id, :a, :c, CAST(:lines AS jsonb), :t, 'approve', :u)"""),
                  {"id": uuid4(), "a": ctx["a"], "c": case_id, "t": total, "u": ctx["owner"],
                   "lines": json.dumps([{"product_code": "M12A", "quantity": 1, "unit_price_minor": total}])})


def get(client, path, **params):
    r = client.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_116_01_quote_cases_open_value_and_month(sctx):
    k = customers(sctx)
    a = open_case(sctx, "quote", k["a"], "Báo giá mực cho A")
    quote(sctx, a, 2_000_000)
    quote(sctx, a, 3_000_000)  # the latest version counts
    open_case(sctx, "quote", k["b"], "Báo giá máy in cho B")
    won = open_case(sctx, "quote", k["c"], "Báo giá C")
    close(sctx, won, "ordered", 5_000_000)  # closed by the order data
    hand = open_case(sctx, "quote", k["d"], "Báo giá D")
    close(sctx, hand, "ordered", 1_000_000, by=sctx["owner"])  # an admin typed the amount
    lost = open_case(sctx, "quote", k["e"], "Báo giá E")
    close(sctx, lost, "price")
    open_case(sctx, "repurchase", k["a"], "Mời A mua lại")  # another process never shows here
    body = get(sctx["client"], "/org/sales-cases", process="quote")
    assert body["process"] == "quote" and body["open_now"] == 2 and len(body["open"]) == 2
    rows = {r["customer"]: r for r in body["open"]}
    assert set(rows) == {"Khách a", "Khách b"}  # invisible character removed
    assert rows["Khách a"]["quote_minor"] == 3_000_000 and rows["Khách b"]["quote_minor"] is None
    assert rows["Khách a"]["step_key"] == "draft" and rows["Khách a"]["step_title"].startswith("Ghi yêu cầu")
    assert body["open_quote_minor"] == 3_000_000
    assert (body["opened"], body["ordered"], body["lost"], body["lost_total"]) == (5, 2, {"price": 1}, 1)
    assert body["close_rate_percent"] == 67
    assert (body["money_minor"], body["manual_money_minor"]) == (5_000_000, 1_000_000)


def test_nc_116_02_repurchase_month_access_and_errors(sctx):
    k = customers(sctx)
    seed_b(sctx)
    open_case(sctx, "repurchase", k["a"], "Mời A mua lại")
    body = get(sctx["client"], "/org/sales-cases", process="repurchase")
    assert body["open_now"] == 1 and body["open"][0]["title"] == "Mời A mua lại"
    assert body["close_rate_percent"] is None and body["lost"] == {}
    last = (datetime.now(UTC).replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    past = get(sctx["client"], "/org/sales-cases", process="repurchase", month=last)
    assert past["opened"] == 0 and past["open_now"] == 1  # open cases are always today's
    for params in ({"process": "winback"}, {"process": "quote", "month": "2099-01"}, {"process": "quote", "month": "x"}):
        assert sctx["client"].get("/org/sales-cases", params=params).status_code == 422, params
    viewer = as_role(sctx, "operator")
    assert viewer.get("/org/sales-cases", params={"process": "quote"}).status_code == 403
    assert viewer.get("/org/orders").status_code == 403
    sign_in(sctx)


def test_nc_116_03_orders_window_cancelled_customer_and_tenant(sctx):
    seed_b(sctx)
    now = datetime.now(UTC)
    with sctx["admin"].begin() as c:
        s = Seed(c, sctx["a"], sctx["owner"], synced=now)
        a = s.row("biz_customers", code="KH-A", display_name="Khách A")
        b = s.row("biz_customers", code="KH-B", display_name="Khách B")
        s.row("biz_orders", external_id="DH-1", customer_id=a, ordered_at=now - timedelta(days=1), total_minor=1_000_000)
        s.row("biz_orders", external_id="DH-2", customer_id=b, ordered_at=now - timedelta(days=2), total_minor=3_000_000,
              channel="Web")
        s.row("biz_orders", external_id="DH-3", customer_id=a, ordered_at=now - timedelta(days=3), total_minor=9_000_000,
              status="Cancelled")
        s.row("biz_orders", external_id="DH-4", customer_id=a, ordered_at=now - timedelta(days=20), total_minor=2_000_000)
        gone = Seed(c, sctx["a"], sctx["owner"], status="deleted")
        gone.row("biz_orders", external_id="DH-X", ordered_at=now - timedelta(days=1), total_minor=50_000_000)
    week = get(sctx["client"], "/org/orders", days=7)
    assert [o["code"] for o in week["orders"]] == ["DH-1", "DH-2", "DH-3"]  # newest first, deleted source left out
    assert (week["count"], week["total_minor"], week["cancelled"], week["customers"]) == (2, 4_000_000, 1, 2)
    assert week["average_minor"] == 2_000_000 and week["orders"][2]["cancelled"] is True
    assert week["orders"][1]["customer"] == "Khách B" and week["orders"][1]["channel"] == "Web"
    month = get(sctx["client"], "/org/orders")
    assert month["days"] == 30 and month["count"] == 3 and month["total_minor"] == 6_000_000
    only_a = get(sctx["client"], "/org/orders", days=30, customer="KH-A")
    assert [o["code"] for o in only_a["orders"]] == ["DH-1", "DH-3", "DH-4"] and only_a["total_minor"] == 3_000_000
    assert get(sctx["client"], "/org/orders", customer="KH-none")["orders"] == []
    assert "B-only" not in json.dumps(get(sctx["client"], "/org/orders", days=90))  # tenant B never shows
    assert sctx["client"].get("/org/orders", params={"days": 365}).status_code == 422


def test_nc_116_04_image_copies_the_module():
    dockerfile = (Path(__file__).parent / "Dockerfile").read_text()
    assert "sales_pages.py" in dockerfile and set(sales_pages.PROCESSES) == {"quote", "repurchase"}
