"""ONE-085 (ADR-0007 C06 PR1): cases for customers due to buy again (PROCESSES.md P1)."""
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import cases
import pytest
import repurchase_p1
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def rctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def at(day):
    return datetime.combine(day, time(10), tzinfo=VN)


def seed(ctx):
    """due: every 30 days, last 30 days ago; upcoming: due in 3 days; later: due in 20 days; lapsed; one order."""
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="orders", synced=datetime.now(UTC))
        ids = {}
        for key, last, n, total in (("due", 30, 3, 900_000), ("upcoming", 27, 3, 300_000), ("later", 10, 3, 5_000_000),
                                    ("lapsed", 200, 3, 9_000_000), ("once", 40, 1, 9_000_000)):
            ids[key] = s.row("biz_customers", display_name=f"Khách {key} 0912345678")
            for i in range(n):
                s.row("biz_orders", customer_id=ids[key], ordered_at=at(today - timedelta(days=last + 30 * i)),
                      total_minor=total)
    return ids, s


def open_due(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return repurchase_p1.open_due(c, ctx["a"])


def case_for(ctx, customer):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT * FROM cases WHERE subject_type='customer' AND subject_ref=:r
          ORDER BY created_at DESC LIMIT 1"""), {"r": str(customer)}).mappings().first()


def shift(ctx, case_id, final=False, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        if final:  # move a closed case back in time (closed cases are final for the app)
            c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def test_nc_085_01_opens_for_due_customers_only(rctx):
    ids, _s = seed(rctx)
    assert rctx["a"] in repurchase_p1.due_organizations(engine())
    assert open_due(rctx) == 2
    assert open_due(rctx) == 0
    for key in ("later", "lapsed", "once"):
        assert case_for(rctx, ids[key]) is None, key
    row = case_for(rctx, ids["due"])
    assert (row["process_key"], row["step_key"], row["department"]) == ("repurchase", "contact", "sales")
    assert "Khách due" in row["title"] and "0912345678" not in row["title"] and "2.700.000 đ" in row["title"]


def test_nc_085_02_new_order_closes_and_cool_down(rctx):
    ids, s = seed(rctx)
    open_due(rctx)
    row = case_for(rctx, ids["due"])
    past = datetime.now(UTC) - timedelta(days=3)
    shift(rctx, row["id"], step_key="wait_reply", step_started_at=past, next_check_at=past)
    cases.run_due(engine(), rctx["a"])
    assert case_for(rctx, ids["due"])["step_key"] == "follow_up"  # 2 days passed, no order
    with rctx["admin"].begin() as c:
        s.conn = c
        s.row("biz_orders", customer_id=ids["due"], ordered_at=datetime.now(UTC), total_minor=450_000)
    shift(rctx, row["id"], next_check_at=past)
    cases.run_due(engine(), rctx["a"])
    done = case_for(rctx, ids["due"])
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "ordered", 450_000)
    assert open_due(rctx) == 0  # closed less than 30 days ago: not asked again


def test_nc_085_03_staff_close_with_reason_only_on_call(rctx):
    ids, _s = seed(rctx)
    with rctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 10, :o)"""), {"id": uuid4(), "a": rctx["a"], "u": rctx["viewer"], "o": rctx["owner"]})
    member = as_role(rctx, "operator")
    open_due(rctx)
    row = case_for(rctx, ids["due"])
    assert row["assignee_id"] == rctx["viewer"]
    path = f"/org/my/cases/{row['id']}/done"
    assert member.post(path, json={"note": "khách hết nhu cầu", "outcome": "no_need"}).status_code == 422  # not here
    assert member.post(path, json={"note": "đã nhắn Zalo"}).status_code == 200
    assert case_for(rctx, ids["due"])["step_key"] == "wait_reply"
    shift(rctx, row["id"], step_key="call")
    assert member.post(path, json={"note": ""}).status_code == 422  # call only closes, with a reason
    assert member.post(path, json={"note": "", "outcome": "price"}).status_code == 422  # reason text required
    assert member.post(path, json={"note": "chê giá", "outcome": "ordered"}).status_code == 422  # data-only outcome
    # Review #196 L1: no amount on a "did not buy" close (KPI "Tiền đã thu" sums amount_minor).
    assert member.post(path, json={"note": "chê giá", "outcome": "price", "amount_minor": 50_000_000}).status_code == 422
    assert member.post(path, json={"note": "chê giá cao", "outcome": "price"}).status_code == 200
    closed = case_for(rctx, ids["due"])
    assert (closed["status"], closed["outcome_code"], closed["outcome_amount_minor"]) == ("done", "price", None)
    # Cool-down: the customer is still due, but was asked less than 30 days ago (review #196 L2).
    assert open_due(rctx) == 0
    shift(rctx, row["id"], final=True, created_at=datetime.now(UTC) - timedelta(days=31))
    assert open_due(rctx) == 1 and case_for(rctx, ids["due"])["status"] == "open"
    # Review #194 I2: another person's case is 404 on the generic action route, open or closed (review #196 L2).
    other = case_for(rctx, ids["upcoming"])
    shift(rctx, other["id"], assignee_type="user", assignee_id=rctx["owner"])
    assert member.post(f"/org/my/cases/{other['id']}/start", json={}).status_code == 404
    shift(rctx, other["id"], status="done", outcome_code="not_needed", closed_at=datetime.now(UTC), step_due_at=None,
          next_check_at=None)
    assert member.post(f"/org/my/cases/{other['id']}/start", json={}).status_code == 404


def test_nc_085_04_cap_on_open_cases(rctx, monkeypatch):
    seed(rctx)
    monkeypatch.setattr(repurchase_p1, "MAX_OPEN", 1)
    assert open_due(rctx) == 1
    assert open_due(rctx) == 0
