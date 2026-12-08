"""ONE-006 integration tests: synthetic data in isolated PostgreSQL only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from budget import (
    check_consistency,
    mark_usage_unknown,
    reconcile,
    reserve,
    sweep_stale,
)
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context as auth_context
from test_auth import sign_in

context = auth_context


@pytest.fixture
def budget_context(context):
    ctx = context
    ctx["agent"] = uuid4()
    ctx["agent2"] = uuid4()
    ctx["unit"] = uuid4()
    ctx["task"] = uuid4()
    ctx["run"] = uuid4()
    ctx["accounts"] = {scope: uuid4() for scope in ("org", "unit", "agent", "agent2")}
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO business_units(id,organization_id,name,status) VALUES (:id,:o,'unit','active')"), {"id": ctx["unit"], "o": ctx["a"]})
        for agent in (ctx["agent"], ctx["agent2"]):
            c.execute(text("INSERT INTO agents(id,organization_id,role_key,status,business_unit_id) VALUES (:id,:o,'test','active',:unit)"), {"id": agent, "o": ctx["a"], "unit": ctx["unit"]})
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,idempotency_key,request_hash)
          VALUES (:id,:o,'fake','{}','ready','agent',:agent,:u,:key,:hash)"""), {"id": ctx["task"], "o": ctx["a"], "u": ctx["owner"], "agent": ctx["agent"], "key": str(uuid4()), "hash": "0" * 64})
        c.execute(text("UPDATE tasks SET state='running' WHERE id=:id"), {"id": ctx["task"]})
        c.execute(text("INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id) VALUES (:id,:o,:task,1,:u,'running',:agent)"), {"id": ctx["run"], "o": ctx["a"], "task": ctx["task"], "u": ctx["owner"], "agent": ctx["agent"]})
        for key, scope, sid in (("org", "org", ctx["a"]), ("unit", "business_unit", ctx["unit"]), ("agent", "agent", ctx["agent"]), ("agent2", "agent", ctx["agent2"])):
            c.execute(text("""INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor)
              VALUES (:id,:o,:scope,:sid,'month',date_trunc('month',now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,2000000)"""),
              {"id": ctx["accounts"][key], "o": ctx["a"], "scope": scope, "sid": sid})
    yield ctx
    with ctx["admin"].begin() as c:
        for table in ("budget_reservations", "usage_ledger", "budget_accounts", "task_runs", "tasks", "agents"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)


def operation(ctx, fn, *args):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return fn(c, ctx["a"], *args)


def reserve_call(ctx, agent, call, amount):
    return operation(ctx, reserve, agent, call, amount, ctx["run"], "fake", "fake")


def account(ctx, key):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"][key]}).mappings().one()


def consistent(ctx):
    assert operation(ctx, check_consistency) == []


def test_nc_006_01_limit_fails_closed(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=10 WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
    assert not reserve_call(ctx, ctx["agent"], uuid4(), 11)
    assert account(ctx, "org")["reserved_minor"] == 0
    consistent(ctx)


def test_nc_006_02_concurrent_reserve(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=10 WHERE id=:id"), {"id": ctx["accounts"]["org"]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve_call(ctx, ctx["agent"], uuid4(), 7), range(2)))
    assert sorted(results) == [False, True]
    assert account(ctx, "org")["reserved_minor"] == 7
    consistent(ctx)


def test_nc_006_03_usage_unknown(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    assert operation(ctx, mark_usage_unknown, call)
    assert account(ctx, "org")["reserved_minor"] == 10
    with ctx["admin"].connect() as c:
        assert c.execute(text("SELECT status,error_code FROM task_runs WHERE id=:id"), {"id": ctx["run"]}).one() == ("failed", "usage_unknown")
        assert c.scalar(text("SELECT state FROM tasks WHERE id=:id"), {"id": ctx["task"]}) == "blocked"
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:o AND action='budget.usage_unknown'"), {"o": ctx["a"]}) == 1
    consistent(ctx)


def test_nc_006_04_stale_is_flagged_not_released(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    assert operation(ctx, sweep_stale, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert account(ctx, "org")["reserved_minor"] == 10
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:o AND action='budget.stale_reserve'"), {"o": ctx["a"]}) == 1
    consistent(ctx)


def test_nc_006_05_database_guards(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    for sql, expected in (("UPDATE usage_ledger SET amount_minor=0", "42501"), ("DELETE FROM usage_ledger", "42501"),
                          ("UPDATE budget_accounts SET reserved_minor=-1", "23514"), ("UPDATE budget_accounts SET spent_minor=-1", "23514")):
        with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
            c.execute(text(sql))
        assert error.value.orig.sqlstate == expected
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,amount_minor)
          VALUES (:id,:o,:run,:call,'fake','fake','reserve',-1)"""), {"id": uuid4(), "o": ctx["a"], "run": ctx["run"], "call": uuid4()})
    assert error.value.orig.sqlstate == "23514"
    consistent(ctx)


def test_nc_006_06_agent_overrun_does_not_block_other_agent(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=100000 WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
        c.execute(text("UPDATE budget_accounts SET limit_minor=1000000 WHERE id=:id"), {"id": ctx["accounts"]["org"]})
    first = uuid4()
    assert reserve_call(ctx, ctx["agent"], first, 90000)
    assert operation(ctx, reconcile, first, 90000, 1, 1)
    # Additional organization spend comes from the other agent, matching the contract fixture.
    other = uuid4()
    assert reserve_call(ctx, ctx["agent2"], other, 210000)
    assert operation(ctx, reconcile, other, 210000, 1, 1)
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10000)
    assert operation(ctx, reconcile, call, 12000, 1, 1)
    assert (account(ctx, "agent")["spent_minor"], account(ctx, "org")["spent_minor"]) == (102000, 312000)
    assert account(ctx, "agent")["overrun_at"] is not None and account(ctx, "org")["overrun_at"] is None
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:o AND action='budget.overrun'"), {"o": ctx["a"]}) == 1
    assert not reserve_call(ctx, ctx["agent"], uuid4(), 1)
    assert reserve_call(ctx, ctx["agent2"], uuid4(), 5000)
    consistent(ctx)


def test_nc_006_07_reconcile_is_idempotent(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    assert operation(ctx, reconcile, call, 12, 2, 3)
    assert not operation(ctx, reconcile, call, 12, 2, 3)
    assert account(ctx, "org")["spent_minor"] == 12
    consistent(ctx)


def test_nc_006_08_organization_overrun_blocks_all_agents(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=1000000 WHERE id=:id"), {"id": ctx["accounts"]["org"]})
    first = uuid4()
    assert reserve_call(ctx, ctx["agent"], first, 990000)
    assert operation(ctx, reconcile, first, 990000, 1, 1)
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10000)
    assert operation(ctx, reconcile, call, 12000, 1, 1)
    assert account(ctx, "org")["spent_minor"] == 1002000
    assert account(ctx, "org")["overrun_at"] is not None
    assert not reserve_call(ctx, ctx["agent"], uuid4(), 1)
    assert not reserve_call(ctx, ctx["agent2"], uuid4(), 1)
    consistent(ctx)


def test_reconcile_uses_snapshot_after_agent_move_and_new_period(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 100)
    new_unit, new_unit_account, new_period_account = uuid4(), uuid4(), uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO business_units(id,organization_id,name,status) VALUES (:id,:o,'new','active')"), {"id": new_unit, "o": ctx["a"]})
        c.execute(text("UPDATE agents SET business_unit_id=:unit WHERE id=:id"), {"unit": new_unit, "id": ctx["agent"]})
        # Simulate period rollover in this isolated database without waiting for a calendar month.
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE budget_accounts SET period_start=(period_start-interval '1 month')::date WHERE id=:id"), {"id": ctx["accounts"]["org"]})
        c.execute(text("""INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor)
          VALUES (:id,:o,'org',:o,'month',date_trunc('month',now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,2000000),
                 (:unit_account,:o,'business_unit',:unit,'month',date_trunc('month',now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,2000000)"""),
          {"id": new_period_account, "o": ctx["a"], "unit_account": new_unit_account, "unit": new_unit})
    assert operation(ctx, reconcile, call, 120, 1, 1)
    assert account(ctx, "org")["spent_minor"] == 120
    assert account(ctx, "unit")["spent_minor"] == 120
    with ctx["admin"].connect() as c:
        rows = c.execute(text("SELECT reserved_minor,spent_minor FROM budget_accounts WHERE id IN (:a,:b)"), {"a": new_unit_account, "b": new_period_account}).all()
        assert len(rows) == 2 and all(tuple(row) == (0, 0) for row in rows)
    consistent(ctx)


def test_budget_api_authorization_and_tenant(budget_context):
    ctx = budget_context
    client = sign_in(ctx)
    aid = ctx["accounts"]["org"]
    assert client.patch(f"/org/budgets/{aid}", json={"limit_minor": 3000000}).status_code == 200
    assert client.post(f"/org/budgets/{aid}/clear-overrun", json={"reason": "reviewed"}).status_code == 200
    assert client.post(f"/org/budgets/{aid}/clear-overrun", json={"reason": " "}).status_code == 422
    viewer = sign_in(ctx, "viewer")
    assert viewer.get("/org/budgets").status_code == 403
    assert viewer.patch(f"/org/budgets/{aid}", json={"limit_minor": 1}).status_code == 403
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM usage_ledger WHERE organization_id=:a"), {"a": ctx["a"]}) == 0
        assert c.execute(text("UPDATE budget_accounts SET limit_minor=1 WHERE id=:id"), {"id": aid}).rowcount == 0


def test_missing_budget_fails_closed_and_snapshot_immutable(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
    assert not reserve_call(ctx, ctx["agent"], uuid4(), 1)
    call = uuid4()
    assert reserve_call(ctx, ctx["agent2"], call, 10)
    for statement in ("UPDATE budget_reservations SET amount_minor=0", "DELETE FROM budget_reservations", "UPDATE budget_accounts SET period='day'"):
        with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
            c.execute(text(statement))
        assert error.value.orig.sqlstate == "42501"
    consistent(ctx)


def test_budget_create_scope_and_cross_tenant_404(budget_context):
    ctx = budget_context
    assert reserve_call(ctx, ctx["agent"], uuid4(), 1)
    client = sign_in(ctx)
    payload = {"scope": "org", "scope_id": str(ctx["a"]), "period": "day", "period_start": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()), "limit_minor": 20}
    created = client.post("/org/budgets", json=payload)
    assert created.status_code == 201
    assert client.post("/org/budgets", json=payload).status_code == 409
    assert client.post("/org/budgets", json={**payload, "scope_id": str(ctx["b"])}).status_code == 404
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:o,:u,'owner','active')"), {"id": uuid4(), "o": ctx["b"], "u": ctx["owner"]})
    assert client.post("/auth/switch-org", json={"organization_id": str(ctx["b"])}).status_code == 200
    assert client.patch(f"/org/budgets/{created.json()['id']}", json={"limit_minor": 1}).status_code == 404
    assert client.get("/org/budgets").json() == []
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM budget_reservations WHERE organization_id=:a"), {"a": ctx["a"]}) == 0
        assert c.scalar(text("SELECT count(*) FROM usage_ledger WHERE organization_id=:a"), {"a": ctx["a"]}) == 0
        assert c.execute(text("UPDATE budget_accounts SET limit_minor=1 WHERE id=:id"), {"id": UUID(created.json()["id"])}).rowcount == 0


def test_audit_failure_rolls_back_reservation(budget_context, monkeypatch):
    import budget
    ctx = budget_context
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")
    monkeypatch.setattr(budget.audit, "record", fail)
    call = uuid4()
    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        reserve_call(ctx, ctx["agent"], call, 10)
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM usage_ledger WHERE call_id=:id"), {"id": call}) == 0
        assert c.scalar(text("SELECT count(*) FROM budget_reservations WHERE call_id=:id"), {"id": call}) == 0
    assert account(ctx, "org")["reserved_minor"] == 0
    consistent(ctx)


def test_concurrent_reconcile_is_idempotent(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: operation(ctx, reconcile, call, 12, 1, 1), range(2)))
    assert sorted(results) == [False, True]
    assert account(ctx, "org")["reserved_minor"] == 0
    assert account(ctx, "org")["spent_minor"] == 12
    consistent(ctx)


def test_budget_period_boundaries_vietnam_timezone(budget_context, monkeypatch):
    import budget

    ctx = budget_context
    with ctx["admin"].begin() as c:
        # Move existing synthetic monthly budgets to November, then add December
        # and daily budgets for both sides of the midnight boundary.
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE budget_accounts SET period_start='2026-11-01' WHERE organization_id=:org"), {"org": ctx["a"]})
        for scope, sid in (("org", ctx["a"]), ("business_unit", ctx["unit"]), ("agent", ctx["agent"])):
            for period, start in (("month", "2026-12-01"), ("day", "2026-11-30"), ("day", "2026-12-01")):
                c.execute(text("""INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor)
                                  VALUES (:id,:org,:scope,:sid,:period,:start,2000000)"""),
                          {"id": uuid4(), "org": ctx["a"], "scope": scope, "sid": sid, "period": period, "start": start})
    cases = (
        (datetime(2026, 11, 30, 16, 59, 59, tzinfo=UTC), "2026-11-30", "2026-11-01"),
        (datetime(2026, 11, 30, 17, 0, tzinfo=UTC), "2026-12-01", "2026-12-01"),
        (datetime(2026, 11, 30, 23, 30, tzinfo=UTC), "2026-12-01", "2026-12-01"),
    )
    for instant, day, month in cases:
        monkeypatch.setattr(budget, "_budget_instant", lambda _conn, value=instant: value)
        call = uuid4()
        assert reserve_call(ctx, ctx["agent"], call, 1)
        with ctx["admin"].connect() as c:
            rows = c.execute(text("""SELECT b.scope,b.period,b.period_start FROM budget_reservations r
              JOIN budget_accounts b ON b.id=r.budget_account_id WHERE r.call_id=:call"""), {"call": call}).all()
        assert len(rows) == 6
        assert {(r.scope, r.period, str(r.period_start)) for r in rows} == {
            (scope, period, start) for scope in ("org", "business_unit", "agent")
            for period, start in (("day", day), ("month", month))
        }
    consistent(ctx)


def test_spent_cannot_decrease_for_one_app(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    assert operation(ctx, reconcile, call, 12, 1, 1)
    aid = ctx["accounts"]["org"]
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE budget_accounts SET spent_minor=11 WHERE id=:id"), {"id": aid})
    assert error.value.orig.sqlstate == "23514"
    assert account(ctx, "org")["spent_minor"] == 12
    # A no-op remains valid; a genuine settlement increase is covered above.
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert c.execute(text("UPDATE budget_accounts SET spent_minor=spent_minor WHERE id=:id"), {"id": aid}).rowcount == 1
    consistent(ctx)


def test_stale_sweep_does_not_repeat_audit(budget_context):
    ctx = budget_context
    call = uuid4()
    assert reserve_call(ctx, ctx["agent"], call, 10)
    cutoff = datetime.now(UTC) + timedelta(seconds=1)
    assert operation(ctx, sweep_stale, cutoff) == 1
    assert operation(ctx, sweep_stale, cutoff) == 0
    with ctx["admin"].connect() as c:
        assert c.scalar(text("""SELECT count(*) FROM audit_events WHERE organization_id=:org
                             AND action='budget.stale_reserve' AND metadata->>'call_id'=:call"""),
                        {"org": ctx["a"], "call": str(call)}) == 1
    assert account(ctx, "org")["reserved_minor"] == 10
    consistent(ctx)


def test_budget_direct_limit_and_overrun_changes_are_audited(budget_context):
    ctx = budget_context
    aid = ctx["accounts"]["org"]
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=1900000,overrun_at=clock_timestamp() WHERE id=:id"), {"id": aid})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("SELECT set_config('app.user_id',:user,true)"), {"user": str(ctx["owner"])})
        c.execute(text("UPDATE budget_accounts SET overrun_at=NULL WHERE id=:id"), {"id": aid})
    with ctx["admin"].connect() as c:
        rows = c.execute(text("SELECT actor_type,actor_id FROM audit_events WHERE organization_id=:org AND target_id=:id AND action='budget.db_change' ORDER BY created_at,id"),
                         {"org": ctx["a"], "id": aid}).all()
    assert [tuple(row) for row in rows] == [("system", None), ("user", ctx["owner"])]


def test_concurrent_stale_sweeps_only_one_flag(budget_context):
    ctx = budget_context
    assert reserve_call(ctx, ctx["agent"], uuid4(), 10)
    cutoff = datetime.now(UTC) + timedelta(seconds=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: operation(ctx, sweep_stale, cutoff), range(2)))
    assert sorted(results) == [0, 1]
    consistent(ctx)


def test_nc_030_01_api_caps_budget_limits_like_the_web(budget_context):
    import main
    ctx = budget_context
    client = sign_in(ctx)
    aid = ctx["accounts"]["org"]
    assert main.MAX_BUDGET_MINOR == 1_000_000_000
    for value in (main.MAX_BUDGET_MINOR + 1, 9223372036854775807):
        assert client.patch(f"/org/budgets/{aid}", json={"limit_minor": value}).status_code == 422
    assert client.patch(f"/org/budgets/{aid}", json={"limit_minor": main.MAX_BUDGET_MINOR}).status_code == 200
    payload = {"scope": "org", "scope_id": str(ctx["a"]), "period": "day",
               "period_start": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()), "limit_minor": main.MAX_BUDGET_MINOR + 1}
    assert client.post("/org/budgets", json=payload).status_code == 422
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT limit_minor FROM budget_accounts WHERE id=:id"), {"id": aid}) == main.MAX_BUDGET_MINOR
