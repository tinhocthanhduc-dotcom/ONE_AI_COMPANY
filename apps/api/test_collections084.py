"""ONE-084 (ADR-0007 C05): debt collection cases from synced receivables (PROCESSES.md P6)."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import cases
import collections_p6
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role

SECRET = "Công ty Nợ Thử"


@pytest.fixture
def cctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def seed(ctx):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        cust = s.row("biz_customers", display_name=SECRET + " 0912345678")
        ids = {
            "overdue": s.row("biz_receivables", customer_id=cust, amount_minor=1_000_000, paid_minor=200_000,
                             due_date=today - timedelta(days=10)),
            "today": s.row("biz_receivables", customer_id=cust, amount_minor=500_000, due_date=today),
            "future": s.row("biz_receivables", customer_id=cust, amount_minor=300_000, due_date=today + timedelta(days=5)),
            "paid": s.row("biz_receivables", customer_id=cust, amount_minor=200_000, paid_minor=200_000,
                          due_date=today - timedelta(days=3)),
            "cancelled": s.row("biz_receivables", customer_id=cust, amount_minor=999_000,
                               due_date=today - timedelta(days=3), status="cancelled"),
            "no_date": s.row("biz_receivables", customer_id=cust, amount_minor=100_000),
        }
    return ids, s.source


def open_due(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return collections_p6.open_due(c, ctx["a"])


def case_for(ctx, receivable):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE subject_type='receivable' AND subject_ref=:r"),
                         {"r": str(receivable)}).mappings().first()


def shift(ctx, case_id, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def tick(ctx):
    return cases.run_due(engine(), ctx["a"])


def test_nc_084_01_opens_one_case_per_due_receivable(cctx):
    ids, _source = seed(cctx)
    assert cctx["a"] in collections_p6.due_organizations(engine())
    assert cctx["b"] not in collections_p6.due_organizations(engine())
    assert open_due(cctx) == 2
    assert open_due(cctx) == 0  # idempotent
    for key in ("future", "paid", "cancelled", "no_date"):
        assert case_for(cctx, ids[key]) is None, key
    row = case_for(cctx, ids["overdue"])
    assert row["process_key"] == "collect" and row["step_key"] == "remind1" and row["department"] == "finance"
    assert SECRET in row["title"] and "800.000 đ" in row["title"] and "0912345678" not in row["title"]
    # A cancelled case is never reopened: the owner's decision stands.
    owner = sign_in(cctx)
    assert owner.post(f"/org/cases/{row['id']}/cancel", json={"note": "đã thỏa thuận"}).status_code == 200
    assert open_due(cctx) == 0


def test_nc_084_02_moves_on_time_and_closes_when_paid(cctx):
    ids, _source = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, ids["overdue"])
    owner = sign_in(cctx)
    r = owner.post(f"/org/cases/{row['id']}/advance", json={"to_step": "wait1"})
    assert r.status_code == 200, r.text
    tick(cctx)  # still within 3 days
    assert case_for(cctx, ids["overdue"])["step_key"] == "wait1"
    past = datetime.now(UTC) - timedelta(days=4)
    shift(cctx, row["id"], step_started_at=past, next_check_at=past)
    tick(cctx)
    assert case_for(cctx, ids["overdue"])["step_key"] == "remind2"
    with cctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_receivables SET paid_minor = amount_minor WHERE id=:id"), {"id": ids["overdue"]})
    shift(cctx, row["id"], next_check_at=past)
    tick(cctx)
    done = case_for(cctx, ids["overdue"])
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "paid", 1_000_000)


def test_nc_084_03_promise_waits_until_the_day_then_reminds(cctx):
    ids, _source = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, ids["overdue"])
    owner = sign_in(cctx)
    today = datetime.now(VN).date()
    r = owner.post(f"/org/cases/{row['id']}/promise", json={"promised_on": today.isoformat()})
    assert r.status_code == 409  # remind1 takes no promise
    shift(cctx, row["id"], step_key="call")
    for bad in (today - timedelta(days=1), today + timedelta(days=61)):
        r = owner.post(f"/org/cases/{row['id']}/promise", json={"promised_on": bad.isoformat()})
        assert r.status_code == 422, bad
    day = today + timedelta(days=2)
    r = owner.post(f"/org/cases/{row['id']}/promise",
                   json={"promised_on": day.isoformat(), "amount_minor": 800_000, "note": "gọi lại 0912345678"})
    assert r.status_code == 200, r.text
    promised = case_for(cctx, ids["overdue"])
    assert promised["step_key"] == "promised"
    assert promised["step_due_at"].astimezone(VN).date() == day
    with cctx["admin"].connect() as c:
        ev = c.execute(text("SELECT note, amount_minor FROM case_events WHERE case_id=:id AND to_step='promised'"),
                       {"id": row["id"]}).mappings().one()
    assert ev["amount_minor"] is None and "800.000 đ" in ev["note"]  # a promise is not money collected (M1)
    assert "0912345678" not in ev["note"] and day.strftime("%d/%m/%Y") in ev["note"]
    past = datetime.now(UTC) - timedelta(minutes=1)
    shift(cctx, row["id"], next_check_at=past)
    tick(cctx)
    assert case_for(cctx, ids["overdue"])["step_key"] == "promised"  # the day has not passed
    shift(cctx, row["id"], step_due_at=past, next_check_at=past)
    tick(cctx)
    assert case_for(cctx, ids["overdue"])["step_key"] == "remind3"


def test_nc_084_04_staff_steps_and_owner_decision(cctx):
    ids, _source = seed(cctx)
    with cctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'finance', 10, :o)"""), {"id": uuid4(), "a": cctx["a"], "u": cctx["viewer"], "o": cctx["owner"]})
    member = as_role(cctx, "operator")
    open_due(cctx)
    row = case_for(cctx, ids["overdue"])
    assert (row["assignee_type"], row["assignee_id"]) == ("user", cctx["viewer"])
    # Staff "done" moves to the next step; it never closes a collection case.
    assert member.post(f"/org/my/cases/{row['id']}/done", json={"note": "đã nhắn Zalo"}).status_code == 200
    assert case_for(cctx, ids["overdue"])["step_key"] == "wait1"
    # Review #194 L1: a waiting step does not move on a click.
    assert member.post(f"/org/my/cases/{row['id']}/done", json={}).status_code == 409
    assert case_for(cctx, ids["overdue"])["step_key"] == "wait1"
    other = case_for(cctx, ids["today"])
    shift(cctx, other["id"], step_key="call", assignee_type="user", assignee_id=cctx["owner"])
    day = datetime.now(VN).date().isoformat()
    assert member.post(f"/org/my/cases/{other['id']}/promise", json={"promised_on": day}).status_code == 404
    shift(cctx, other["id"], assignee_id=cctx["viewer"])
    # Review #194 L2: the admin route needs admin+; an operator uses /org/my only.
    assert member.post(f"/org/cases/{other['id']}/promise", json={"promised_on": day}).status_code == 403
    assert member.post(f"/org/my/cases/{other['id']}/promise",
                       json={"promised_on": day, "amount_minor": 50_000_000}).status_code == 200
    with cctx["admin"].connect() as c:  # Review #194 M1: a promise never counts as money collected
        assert c.scalar(text("""SELECT coalesce(sum(amount_minor), 0) FROM case_events
          WHERE organization_id=:a AND actor_id=:v"""), cctx | {"v": cctx["viewer"]}) == 0
    # Owner step: given to the owner; only the owner/admin closes it with an outcome.
    shift(cctx, row["id"], step_key="remind3", assignee_id=cctx["viewer"], assignee_type="user")
    assert member.post(f"/org/my/cases/{row['id']}/done", json={}).status_code == 200
    at_owner = case_for(cctx, ids["overdue"])
    assert (at_owner["step_key"], at_owner["department"], at_owner["assignee_id"]) == ("owner", "owner", cctx["owner"])
    owner = sign_in(cctx)
    r = owner.post(f"/org/cases/{row['id']}/advance", json={"to_step": "done", "outcome": "completed"})
    assert r.status_code == 422
    r = owner.post(f"/org/cases/{row['id']}/advance", json={"to_step": "done", "outcome": "write_off", "note": "xóa nợ"})
    assert r.status_code == 200, r.text
    # Review #194 I2: someone else's closed case is 404, not 409.
    member = as_role(cctx, "operator")
    assert member.post(f"/org/my/cases/{row['id']}/promise", json={"promised_on": day}).status_code == 404
    assert case_for(cctx, ids["overdue"])["outcome_code"] == "write_off"
    assert open_due(cctx) == 0


def test_nc_084_05_source_gone_closes_not_needed(cctx):
    ids, source = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, ids["today"])
    with cctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='deleted', deleted_at=now() WHERE id=:id"), {"id": source})
    shift(cctx, row["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    tick(cctx)
    closed = case_for(cctx, ids["today"])
    assert (closed["status"], closed["outcome_code"]) == ("done", "not_needed")
    assert cctx["a"] not in collections_p6.due_organizations(engine())


def test_nc_111_01_collected_money_comes_from_the_data(cctx):
    """ONE-111 (review #240 L1): no typed amount on a collection case; the KPI "đã thu" takes the paid amount the
    synced data shows when the case closes, for the person the case was assigned to."""
    ids, _source = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, ids["overdue"])
    shift(cctx, row["id"], assignee_type="user", assignee_id=cctx["viewer"])
    staff = as_role(cctx, "operator")
    path = f"/org/my/cases/{row['id']}/done"
    assert staff.post(path, json={"note": "đã nhắc", "amount_minor": 50_000_000}).status_code == 422
    assert staff.post(path, json={"note": "đã nhắc"}).status_code == 200
    month = datetime.now(VN).strftime("%Y-%m")

    def collected(user):
        rows = sign_in(cctx).get(f"/org/staff/kpi/{month}").json()["staff"]
        return next(r for r in rows if r["user_id"] == str(user))["collected_minor"]

    assert collected(cctx["viewer"]) == 0
    with cctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_receivables SET paid_minor = amount_minor WHERE id=:id"), {"id": ids["overdue"]})
    shift(cctx, row["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    tick(cctx)
    assert case_for(cctx, ids["overdue"])["outcome_code"] == "paid"
    assert collected(cctx["viewer"]) == 1_000_000


def test_nc_112_01_owner_step_credit_and_only_paid(cctx):
    """Review #241: settled on the owner's step -> credit to the last person who did a reminder (I1); a write-off
    with an amount is not money collected (L2)."""
    ids, _source = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, ids["overdue"])
    shift(cctx, row["id"], assignee_type="user", assignee_id=cctx["viewer"])
    staff = as_role(cctx, "operator")
    assert staff.post(f"/org/my/cases/{row['id']}/done", json={"note": "đã nhắc"}).status_code == 200
    owner = sign_in(cctx)
    shift(cctx, row["id"], step_key="owner", assignee_type="user", assignee_id=cctx["owner"])
    with cctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_receivables SET paid_minor = amount_minor WHERE id=:id"), {"id": ids["overdue"]})
    shift(cctx, row["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    tick(cctx)
    assert case_for(cctx, ids["overdue"])["outcome_code"] == "paid"
    month = datetime.now(VN).strftime("%Y-%m")
    rows = owner.get(f"/org/staff/kpi/{month}").json()["staff"]
    money = {r["user_id"]: r["collected_minor"] for r in rows}
    assert money[str(cctx["viewer"])] == 1_000_000 and money[str(cctx["owner"])] == 0
    other = case_for(cctx, ids["today"])
    shift(cctx, other["id"], step_key="owner", assignee_type="user", assignee_id=cctx["viewer"])
    r = owner.post(f"/org/cases/{other['id']}/advance",
                   json={"to_step": "done", "outcome": "write_off", "amount_minor": 500_000})
    assert r.status_code == 200, r.text
    rows = owner.get(f"/org/staff/kpi/{month}").json()["staff"]
    assert {r["user_id"]: r["collected_minor"] for r in rows}[str(cctx["viewer"])] == 1_000_000
