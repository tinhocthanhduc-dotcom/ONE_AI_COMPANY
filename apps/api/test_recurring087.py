"""ONE-087 (ADR-0007 C07): recurring ink plans inferred from order lines, delivery cases (PROCESSES.md P5)."""
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import cases
import pytest
import recurring_p5
import repurchase_p1
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = datetime.now(VN).date()


@pytest.fixture
def pctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_events", "cases", "recurring_plans", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def at(day):
    return datetime.combine(day, time(10), tzinfo=VN)


def buy(s, customer, product, day, qty=2):
    order = s.row("biz_orders", customer_id=customer, ordered_at=at(day), total_minor=qty * 250_000)
    s.row("biz_order_lines", order_id=order, product_id=product, quantity=qty, unit_price_minor=250_000,
          line_total_minor=qty * 250_000)


def seed(ctx):
    """regular: ink every 30 days, due in 2 days; irregular gaps; only two orders; lapsed long ago."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="order_lines", synced=datetime.now(UTC))
        ink = s.row("biz_products", code="M12A", name="Mực HP 12A", price_minor=250_000, cost_minor=100_000)
        ids = {"ink": ink}
        for key, offsets in (("regular", (28, 58, 88, 118)), ("irregular", (10, 15, 105, 125)), ("two", (20, 50)),
                             ("lapsed", (200, 230, 260))):
            ids[key] = s.row("biz_customers", code=key, display_name=f"Khách {key} 0912345678")
            for d in offsets:
                buy(s, ids[key], ink, TODAY - timedelta(days=d))
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'service', 10, :o)"""), {"id": uuid4(), "a": ctx["a"], "u": ctx["viewer"], "o": ctx["owner"]})
        c.execute(text("UPDATE memberships SET role='operator' WHERE id=:id"), {"id": ctx["member_viewer"]})
    return ids, s


def run(ctx, on=TODAY):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return recurring_p5.run(c, ctx["a"], on)


def plans(ctx):
    with ctx["admin"].connect() as c:
        return {r["customer_id"]: r for r in c.execute(text(
            "SELECT * FROM recurring_plans WHERE organization_id = :a"), ctx).mappings()}


def ink_case(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT * FROM cases WHERE organization_id = :a AND process_key = 'ink'
          ORDER BY created_at DESC LIMIT 1"""), ctx).mappings().first()


def shift(ctx, case_id, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def test_nc_087_01_suggest_then_owner_confirms(pctx):
    ids, _s = seed(pctx)
    assert pctx["a"] in recurring_p5.due_organizations(engine())
    assert run(pctx) == 0  # suggested only: nothing opens before the owner confirms
    found = plans(pctx)
    assert set(found) == {ids["regular"]}
    plan = found[ids["regular"]]
    assert (plan["status"], plan["cycle_days"], plan["next_due"]) == ("suggested", 30, TODAY + timedelta(days=2))
    owner = sign_in(pctx)
    listed = owner.get("/org/recurring-plans").json()
    assert listed["counts"]["suggested"] == 1 and listed["plans"][0]["product_code"] == "M12A"
    assert owner.post(f"/org/recurring-plans/{plan['id']}", json={"status": "active"}).status_code == 200
    assert run(pctx) == 1 and run(pctx) == 0
    case = ink_case(pctx)
    assert (case["step_key"], case["department"], case["assignee_id"]) == ("confirm", "service", pctx["viewer"])
    assert "Mực HP 12A" in case["title"] and "0912345678" not in case["title"] and "chu kỳ ~30 ngày" in case["title"]


def test_nc_087_02_order_closes_and_plan_moves_on(pctx):
    ids, s = seed(pctx)
    run(pctx)
    plan = plans(pctx)[ids["regular"]]
    sign_in(pctx).post(f"/org/recurring-plans/{plan['id']}", json={"status": "active"})
    run(pctx)
    case = ink_case(pctx)
    member = as_role(pctx, "operator")
    assert member.post(f"/org/my/cases/{case['id']}/done", json={"note": "khách hẹn chiều"}).status_code == 200
    assert ink_case(pctx)["step_key"] == "deliver"
    with pctx["admin"].begin() as c:
        s.conn = c
        buy(s, ids["regular"], ids["ink"], TODAY, qty=3)
    shift(pctx, case["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    cases.run_due(engine(), pctx["a"])
    done = ink_case(pctx)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "delivered", 750_000)
    assert run(pctx) == 0
    plan = plans(pctx)[ids["regular"]]
    assert (plan["last_order_on"], plan["next_due"], plan["orders_seen"]) == (TODAY, TODAY + timedelta(days=30), 5)


def test_nc_087_03_owner_cycle_dismiss_and_access(pctx):
    ids, s = seed(pctx)
    run(pctx)
    plan = plans(pctx)[ids["regular"]]
    owner = sign_in(pctx)
    path = f"/org/recurring-plans/{plan['id']}"
    assert owner.post(path, json={}).status_code == 422
    assert owner.post(path, json={"cycle_days": 2}).status_code == 422
    assert owner.post(f"/org/recurring-plans/{uuid4()}", json={"status": "active"}).status_code == 404
    assert owner.post(path, json={"status": "active", "cycle_days": 45}).status_code == 200
    with pctx["admin"].begin() as c:
        s.conn = c
        buy(s, ids["regular"], ids["ink"], TODAY - timedelta(days=1))
    run(pctx)
    plan = plans(pctx)[ids["regular"]]
    assert (plan["basis"], plan["cycle_days"], plan["next_due"]) == ("owner", 45, TODAY + timedelta(days=44))
    # Review #200 L1: pausing a plan closes its open delivery case at the next check.
    run(pctx, TODAY + timedelta(days=42))
    case = ink_case(pctx)
    assert case["status"] == "open"
    assert owner.post(path, json={"status": "paused"}).status_code == 200
    shift(pctx, case["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    cases.run_due(engine(), pctx["a"])
    assert (ink_case(pctx)["status"], ink_case(pctx)["outcome_code"]) == ("done", "not_needed")
    # Review #200 I1: a customer who stopped buying for 3 cycles gets no more cases.
    assert owner.post(path, json={"status": "active"}).status_code == 200
    with pctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET created_at = now() - interval '60 days' WHERE organization_id = :a"), pctx)
    assert run(pctx, TODAY + timedelta(days=4 * 45)) == 0
    assert run(pctx, TODAY + timedelta(days=60)) == 1
    assert owner.post(path, json={"status": "dismissed"}).status_code == 200
    run(pctx)
    assert plans(pctx)[ids["regular"]]["status"] == "dismissed"  # never suggested again
    assert owner.post("/org/recurring-plans/infer").json() == {"suggested": 0, "refreshed": 0}
    for role in ("operator", "viewer"):
        member = as_role(pctx, role)
        assert member.get("/org/recurring-plans").status_code == 403
        assert member.post(path, json={"status": "active"}).status_code == 403


def test_nc_087_04_reason_wait_and_no_double_with_repurchase(pctx):
    ids, _s = seed(pctx)
    run(pctx)
    plan = plans(pctx)[ids["regular"]]
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        assert repurchase_p1.open_due(c, pctx["a"]) >= 1  # still a repurchase candidate while only suggested
    with pctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM case_events WHERE organization_id = :a"), pctx)
        c.execute(text("DELETE FROM cases WHERE organization_id = :a"), pctx)
    sign_in(pctx).post(f"/org/recurring-plans/{plan['id']}", json={"status": "active"})
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        repurchase_p1.open_due(c, pctx["a"])
    with pctx["admin"].connect() as c:
        assert not c.scalar(text("""SELECT count(*) FROM cases WHERE process_key = 'repurchase'
          AND subject_ref = :r"""), {"r": str(ids["regular"])})  # an active plan replaces the repurchase case
    run(pctx)
    case = ink_case(pctx)
    member = as_role(pctx, "operator")
    path = f"/org/my/cases/{case['id']}/done"
    assert member.post(path, json={"note": "", "outcome": "no_need"}).status_code == 422
    assert member.post(path, json={"note": "khách còn mực", "outcome": "no_need"}).status_code == 200
    assert ink_case(pctx)["outcome_code"] == "no_need"
    assert run(pctx) == 0  # cool-down after a case
    shift_created = datetime.now(UTC) - timedelta(days=20)
    with pctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET created_at = :t WHERE id = :id"), {"t": shift_created, "id": case["id"]})
    assert run(pctx) == 1
    case = ink_case(pctx)
    member.post(f"/org/my/cases/{case['id']}/done", json={"note": "ok"})
    member.post(f"/org/my/cases/{case['id']}/done", json={"note": "đã giao"})
    assert ink_case(pctx)["step_key"] == "wait_order"
    past = datetime.now(UTC) - timedelta(days=3)
    shift(pctx, case["id"], step_started_at=past, next_check_at=past)
    cases.run_due(engine(), pctx["a"])
    row = ink_case(pctx)
    assert (row["step_key"], row["assignee_id"]) == ("owner", pctx["owner"])
