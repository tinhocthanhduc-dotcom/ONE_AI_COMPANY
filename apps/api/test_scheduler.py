"""ONE-039 agent schedules: synthetic data in isolated PostgreSQL only."""
# Fixtures are imported from test_budget, so pytest arguments shadow the imports.
# ruff: noqa: F811
import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
import scheduler
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401

FINANCE = {"kind": "agent", "title": "Báo cáo Finance", "period": "yesterday", "cadence": "daily", "hour": 8, "minute": 0}


@pytest.fixture
def sctx(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='finance' WHERE id=:id"), {"id": ctx["agent"]})
        c.execute(text("UPDATE agents SET role_key='research' WHERE id=:id"), {"id": ctx["agent2"]})
    yield ctx
    with ctx["admin"].begin() as c:
        for table in ("agent_schedules", "audit_events", "business_profiles", "approvals", "outbound_actions"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)
        c.execute(text("DELETE FROM tasks WHERE organization_id IN (:a,:b) AND id <> :task"), ctx)


def create(client, ctx, **overrides):
    body = FINANCE | {"agent_id": str(ctx["agent"])} | overrides
    response = client.post("/org/schedules", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def due(ctx, schedule_id, at):
    """Move a schedule's next slot to `at` (tests cannot wait for the clock)."""
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agent_schedules SET next_run_at=:at WHERE id=:id"), {"at": at, "id": schedule_id})


def schedule_row(ctx, schedule_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM agent_schedules WHERE id=:id"), {"id": schedule_id}).mappings().one()


def scheduled_tasks(ctx, schedule_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT * FROM tasks WHERE organization_id=:a AND idempotency_key LIKE :k ORDER BY created_at"""),
                         {"a": ctx["a"], "k": f"schedule:{schedule_id}:%"}).mappings().all()


def as_role(ctx, role):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})
    return sign_in(ctx, "viewer")


SLOT = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)  # 08:00 on 9 Dec 2026 in Vietnam


def test_nc_039_03_fires_once_per_slot_with_local_period(sctx):
    client = sign_in(sctx)
    sched = create(client, sctx)
    assert sched["next_run_local"].endswith("T08:00:00+07:00") and sched["when"] == "hằng ngày 08:00"
    due(sctx, sched["id"], SLOT)
    now = SLOT + timedelta(minutes=1)
    assert scheduler.run_due(engine(), sctx["a"], now) == ["created"]
    assert scheduler.run_due(engine(), sctx["a"], now) == []  # next slot is tomorrow
    tasks = scheduled_tasks(sctx, sched["id"])
    assert len(tasks) == 1
    task = tasks[0]
    assert (task["state"], task["assignee_type"], task["agent_id"], task["created_by"]) == ("ready", "agent", sctx["agent"], sctx["owner"])
    assert task["input"] == {"from": "2026-12-08", "to": "2026-12-08"} and task["title"] == "Báo cáo Finance · 2026-12-09"
    row = schedule_row(sctx, sched["id"])
    assert row["next_run_at"] == SLOT + timedelta(days=1) and row["last_outcome"] == "created" and row["last_task_id"] == task["id"]
    with sctx["admin"].connect() as c:
        actions = [r[0] for r in c.execute(text("""SELECT action FROM audit_events WHERE organization_id=:a
          AND action IN ('schedule.create','schedule.fire','task.create') ORDER BY created_at"""), sctx)]
        # A schedule never asks for approval or sends anything.
        assert c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:a"), sctx) == 0
        assert c.scalar(text("SELECT count(*) FROM outbound_actions WHERE organization_id=:a"), sctx) == 0
    assert sorted(actions) == ["schedule.create", "schedule.fire", "task.create"]


def test_nc_039_04_concurrent_workers_create_one_task(sctx):
    client = sign_in(sctx)
    sched = create(client, sctx)
    due(sctx, sched["id"], SLOT)
    workers = 6
    barrier = threading.Barrier(workers)

    def run(_):
        barrier.wait(timeout=10)
        return scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(minutes=1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = [o for result in pool.map(run, range(workers)) for o in result]
    assert outcomes == ["created"] and len(scheduled_tasks(sctx, sched["id"])) == 1


def test_nc_039_05_timezone_from_business_profile(sctx):
    with sctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO business_profiles(id,organization_id,version,document,created_by)
          VALUES (:id,:a,1,CAST(:d AS jsonb),:u)"""), {"id": uuid4(), "a": sctx["a"], "u": sctx["owner"],
                                                       "d": json.dumps({"timezone": "Asia/Tokyo"})})
    sched = create(sign_in(sctx), sctx)
    assert sched["timezone"] == "Asia/Tokyo" and sched["next_run_local"].endswith("T08:00:00+09:00")
    assert datetime.fromisoformat(sched["next_run_at"]).astimezone(UTC).hour == 23


def test_next_run_cadences():
    vn = "Asia/Ho_Chi_Minh"
    after = datetime(2026, 12, 8, 13, 0, tzinfo=UTC)  # Tuesday 20:00 in Vietnam
    assert scheduler.next_run("daily", 8, 0, None, None, after, vn) == datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    assert scheduler.next_run("daily", 21, 30, None, None, after, vn) == datetime(2026, 12, 8, 14, 30, tzinfo=UTC)
    assert scheduler.next_run("weekly", 8, 0, 1, None, after, vn) == datetime(2026, 12, 14, 1, 0, tzinfo=UTC)  # Monday
    assert scheduler.next_run("weekly", 21, 0, 2, None, after, vn) == datetime(2026, 12, 8, 14, 0, tzinfo=UTC)  # today
    assert scheduler.next_run("weekly", 8, 0, 2, None, after, vn) == datetime(2026, 12, 15, 1, 0, tzinfo=UTC)
    assert scheduler.next_run("monthly", 8, 0, None, 1, after, vn) == datetime(2027, 1, 1, 1, 0, tzinfo=UTC)
    assert scheduler.next_run("monthly", 8, 0, None, 28, datetime(2027, 1, 28, 2, tzinfo=UTC), vn) == datetime(2027, 2, 28, 1, tzinfo=UTC)
    # Exactly at the slot: the next one, never the same one again.
    assert scheduler.next_run("daily", 8, 0, None, None, datetime(2026, 12, 9, 1, 0, tzinfo=UTC), vn) == datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
    assert scheduler.period_range("previous_month", date(2027, 1, 1)) == (date(2026, 12, 1), date(2026, 12, 31))
    assert scheduler.period_range("last_7_days", date(2026, 12, 9)) == (date(2026, 12, 2), date(2026, 12, 8))
    assert scheduler.period_range("month_to_date", date(2026, 12, 9)) == (date(2026, 12, 1), date(2026, 12, 9))


def test_nc_039_06_no_budget_no_task(sctx):
    client = sign_in(sctx)
    sched = create(client, sctx)
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET spent_minor=limit_minor WHERE id=:id"), {"id": sctx["accounts"]["agent"]})
    due(sctx, sched["id"], SLOT)
    assert scheduler.run_due(engine(), sctx["a"], SLOT) == ["budget"]
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET spent_minor=0, overrun_at=now() WHERE id=:id"), {"id": sctx["accounts"]["org"]})
    due(sctx, sched["id"], SLOT)
    assert scheduler.run_due(engine(), sctx["a"], SLOT) == ["budget"]
    with sctx["admin"].begin() as c:
        c.execute(text("DELETE FROM budget_accounts WHERE id IN (:x,:y)"), {"x": sctx["accounts"]["org"], "y": sctx["accounts"]["agent"]})
    due(sctx, sched["id"], SLOT)
    assert scheduler.run_due(engine(), sctx["a"], SLOT) == ["budget"]
    assert scheduled_tasks(sctx, sched["id"]) == []
    row = schedule_row(sctx, sched["id"])
    assert row["status"] == "active" and row["next_run_at"] == SLOT + timedelta(days=1)


def test_nc_039_07_skips_suspended_agent_open_task_lost_creator_and_late_slot(sctx):
    client = sign_in(sctx)
    sched = create(client, sctx)
    due(sctx, sched["id"], SLOT)
    assert scheduler.run_due(engine(), sctx["a"], SLOT) == ["created"]
    # The previous scheduled task is still ready: no second one.
    due(sctx, sched["id"], SLOT + timedelta(days=1))
    assert scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(days=1)) == ["previous_open"]
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE tasks SET state='cancelled' WHERE idempotency_key LIKE :k"), {"k": f"schedule:{sched['id']}:%"})
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:id"), {"id": sctx["agent"]})
    due(sctx, sched["id"], SLOT + timedelta(days=2))
    assert scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(days=2)) == ["agent_inactive"]
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='active' WHERE id=:id"), {"id": sctx["agent"]})
    # Thirteen hours late (worker was down): skipped, not run late.
    due(sctx, sched["id"], SLOT + timedelta(days=3))
    assert scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(days=3, hours=13)) == ["missed"]
    assert schedule_row(sctx, sched["id"])["next_run_at"] == SLOT + timedelta(days=4)
    # The creator is no longer an admin: the schedule pauses itself.
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE id=:id"), {"id": sctx["member_owner"]})
    due(sctx, sched["id"], SLOT + timedelta(days=4))
    assert scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(days=4)) == ["creator_inactive"]
    row = schedule_row(sctx, sched["id"])
    assert (row["status"], row["next_run_at"]) == ("paused", None)
    assert len(scheduled_tasks(sctx, sched["id"])) == 1
    with sctx["admin"].connect() as c:
        reasons = [r[0] for r in c.execute(text("""SELECT metadata->>'reason' FROM audit_events WHERE organization_id=:a
          AND action='schedule.skip' ORDER BY created_at"""), sctx)]
    assert reasons == ["previous_open", "agent_inactive", "missed", "creator_inactive"]


def test_nc_039_08_admin_only_and_tenant_isolated(sctx):
    owner = sign_in(sctx)
    sched = create(owner, sctx)
    owner.post("/auth/logout")
    for role, code in (("viewer", 403), ("operator", 403)):
        client = as_role(sctx, role)
        assert client.get("/org/schedules").status_code == code, role
        assert client.post("/org/schedules", json=FINANCE | {"agent_id": str(sctx["agent"])}).status_code == code, role
        assert client.post(f"/org/schedules/{sched['id']}/status", json={"status": "paused"}).status_code == code, role
        client.post("/auth/logout")
    admin = as_role(sctx, "admin")
    assert [s["id"] for s in admin.get("/org/schedules").json()] == [sched["id"]]
    paused = admin.post(f"/org/schedules/{sched['id']}/status", json={"status": "paused"})
    assert paused.status_code == 200 and paused.json()["next_run_at"] is None
    resumed = admin.post(f"/org/schedules/{sched['id']}/status", json={"status": "active"}).json()
    assert resumed["status"] == "active" and datetime.fromisoformat(resumed["next_run_at"]) > datetime.now(UTC)
    assert admin.post(f"/org/schedules/{sched['id']}/status", json={"status": "deleted"}).status_code == 200
    assert admin.get("/org/schedules").json() == []
    assert admin.post(f"/org/schedules/{sched['id']}/status", json={"status": "active"}).status_code == 404
    # Organization B sees and changes nothing of A's, and the scheduler run for B fires nothing of A's.
    with tenant_transaction(engine(), TenantContext(sctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM agent_schedules")) == 0
        assert c.execute(text("UPDATE agent_schedules SET status='active' WHERE id=:id"), {"id": sched["id"]}).rowcount == 0
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE agent_schedules SET status='active', next_run_at=:at WHERE id=:id"), {"at": SLOT, "id": sched["id"]})
    assert scheduler.run_due(engine(), sctx["b"], SLOT) == []
    # The application role cannot rewrite what a schedule runs, nor delete it.
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(sctx["a"])) as c:  # noqa: B017
        c.execute(text("UPDATE agent_schedules SET agent_id=:x WHERE id=:id"), {"x": sctx["agent2"], "id": sched["id"]})
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(sctx["a"])) as c:  # noqa: B017
        c.execute(text("DELETE FROM agent_schedules WHERE id=:id"), {"id": sched["id"]})


@pytest.mark.parametrize("body", [
    {"period": None},  # finance needs a period
    {"period": "last_year"},
    {"cadence": "weekly"},  # weekly needs a weekday
    {"cadence": "monthly", "month_day": 31},
    {"hour": 24},
    {"input": {"from": "2026-01-01", "to": "2026-01-02"}},  # dates come from the period
    {"title": "  "},
    {"kind": "reminder"},  # a reminder has no agent or period
    {"extra": 1},
])
def test_nc_039_09_bad_schedule_refused(sctx, body):
    client = sign_in(sctx)
    assert client.post("/org/schedules", json=FINANCE | {"agent_id": str(sctx["agent"])} | body).status_code == 422
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM agent_schedules WHERE organization_id=:a"), sctx) == 0


def test_role_templates(sctx):
    client = sign_in(sctx)
    research = {"kind": "agent", "agent_id": str(sctx["agent2"]), "title": "Tin ngành", "cadence": "weekly", "weekday": 1,
                "hour": 7, "minute": 30}
    assert client.post("/org/schedules", json=research).status_code == 422  # question required
    assert client.post("/org/schedules", json=research | {"input": {"question": "Giá mực in tuần này?"}}).status_code == 201
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='sales' WHERE id=:id"), {"id": sctx["agent2"]})
    sales = research | {"title": "Khách đến hạn"}
    assert client.post("/org/schedules", json=sales | {"input": {"as_of": "2026-12-01"}}).status_code == 422
    assert client.post("/org/schedules", json=sales | {"input": {"lead_days": 99}}).status_code == 422
    made = client.post("/org/schedules", json=sales | {"input": {"lead_days": 7, "max_customers": 10}}).json()
    assert made["when"] == "thứ 2 hằng tuần 07:30"
    due(sctx, made["id"], datetime(2026, 12, 14, 0, 30, tzinfo=UTC))
    with sctx["admin"].begin() as c:  # only the sales schedule is due
        c.execute(text("UPDATE agent_schedules SET next_run_at=next_run_at + interval '30 days' WHERE id<>:id"), {"id": made["id"]})
    assert scheduler.run_due(engine(), sctx["a"], datetime(2026, 12, 14, 0, 31, tzinfo=UTC)) == ["created"]
    assert scheduled_tasks(sctx, made["id"])[0]["input"] == {"lead_days": 7, "max_customers": 10, "as_of": "2026-12-14"}
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='test' WHERE id=:id"), {"id": sctx["agent2"]})
    assert client.post("/org/schedules", json=sales | {"input": {}}).status_code == 422  # role without a runner


def test_monthly_reminder_for_a_person(sctx):
    client = sign_in(sctx)
    made = client.post("/org/schedules", json={"kind": "reminder", "title": "Nhập chi phí AI tháng {prev_month} vào sổ cái ONE",
                                               "cadence": "monthly", "month_day": 1, "hour": 8, "minute": 0}).json()
    slot = datetime(2027, 1, 1, 1, 0, tzinfo=UTC)
    due(sctx, made["id"], slot)
    with sctx["admin"].begin() as c:  # no budget is needed for a reminder
        c.execute(text("DELETE FROM budget_accounts WHERE organization_id=:a"), sctx)
    assert scheduler.run_due(engine(), sctx["a"], slot) == ["created"]
    task = scheduled_tasks(sctx, made["id"])[0]
    assert (task["assignee_type"], task["assignee_id"], task["agent_id"], task["state"]) == ("user", sctx["owner"], None, "ready")
    assert task["title"] == "Nhập chi phí AI tháng 2026-12 vào sổ cái ONE" and task["input"] == {}
    assert schedule_row(sctx, made["id"])["next_run_at"] == datetime(2027, 2, 1, 1, 0, tzinfo=UTC)


def test_schedule_limit(sctx, monkeypatch):
    client = sign_in(sctx)
    monkeypatch.setattr(scheduler, "MAX_SCHEDULES", 2)
    create(client, sctx)
    create(client, sctx)
    assert client.post("/org/schedules", json=FINANCE | {"agent_id": str(sctx["agent"])}).status_code == 409


def test_due_organizations_and_downgrade_guard(sctx):
    sched = create(sign_in(sctx), sctx)
    assert sctx["a"] not in scheduler.due_organizations(engine())
    due(sctx, sched["id"], datetime.now(UTC) - timedelta(minutes=1))
    assert sctx["a"] in scheduler.due_organizations(engine())
    env = os.environ | {"DATABASE_URL": os.environ["MIGRATION_DATABASE_URL"]}
    here = os.path.dirname(__file__)
    down = subprocess.run(["alembic", "downgrade", "023_ledger_ai_cost_guard"], cwd=here, env=env, capture_output=True, text=True, check=False)
    assert down.returncode != 0 and "agent schedules would be lost" in down.stderr
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "026_strategy_product_engineering"


def test_nc_039_10_no_one_can_take_a_schedules_slot(sctx):
    """Review #96 H1: a task made by someone else with the schedule's key must not count as the scheduled run."""
    owner = sign_in(sctx)
    sched = create(owner, sctx)
    owner.post("/auth/logout")
    key = f"schedule:{sched['id']}:{SLOT.isoformat()}"
    operator = as_role(sctx, "operator")
    squat = operator.post("/org/tasks", headers={"Idempotency-Key": key},
                          json={"title": "x", "input": {}, "assignee_type": "user"})
    assert squat.status_code == 422
    # Defence in depth: even a row written straight with SQL under the key is not taken as the run.
    with tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,created_by,idempotency_key,request_hash)
          VALUES (:id,:a,'x','{}','draft','user',:u,:key,:hash)"""),
                  {"id": uuid4(), "a": sctx["a"], "u": sctx["viewer"], "key": key, "hash": "0" * 64})
    due(sctx, sched["id"], SLOT)
    assert scheduler.run_due(engine(), sctx["a"], SLOT) == ["conflict"]
    row = schedule_row(sctx, sched["id"])
    assert (row["last_outcome"], row["last_task_id"], row["next_run_at"]) == ("conflict", None, SLOT + timedelta(days=1))
    # The next slot runs normally.
    due(sctx, sched["id"], SLOT + timedelta(days=1))
    assert scheduler.run_due(engine(), sctx["a"], SLOT + timedelta(days=1)) == ["created"]
