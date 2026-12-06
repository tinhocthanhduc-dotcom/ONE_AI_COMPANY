"""Worker leases and recovery against isolated PostgreSQL, using synthetic timestamps."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context as auth_context
from worker import claim, complete, fail, heartbeat, process_once, recover

context = auth_context


@pytest.fixture
def wctx(context):
    ctx = context
    ctx["task"] = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,created_by,idempotency_key,request_hash)
          VALUES (:id,:org,'fake','{}','ready','user',:user,:key,:hash)"""),
          {"id": ctx["task"], "org": ctx["a"], "user": ctx["owner"], "key": str(uuid4()), "hash": "0" * 64})
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM task_runs WHERE organization_id IN (:a,:b)"), ctx)
        c.execute(text("DELETE FROM tasks WHERE organization_id IN (:a,:b)"), ctx)


def call(ctx, fn, *args, **kwargs):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        return fn(conn, *args, **kwargs)


def expire(ctx, run, *, timeout=False):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        if timeout:
            c.execute(text("UPDATE task_runs SET started_at=now()-interval '31 minutes', deadline_at=now()-interval '1 minute', lease_expires_at=now()+interval '1 minute' WHERE id=:id"), {"id": run["id"]})
        else:
            c.execute(text("UPDATE task_runs SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": run["id"]})


def state(ctx):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT state FROM tasks WHERE id=:id"), {"id": ctx["task"]})


def test_nc_007_01_recover_expired_lease(wctx):
    ctx = wctx
    run = call(ctx, claim, uuid4())
    assert run["attempt"] == 1
    assert run["worker_kind"] == "service"
    assert (run["lease_expires_at"] - run["started_at"]).total_seconds() == 300
    assert (run["deadline_at"] - run["started_at"]).total_seconds() == 1800
    expire(ctx, run)
    assert call(ctx, recover) == 1 and state(ctx) == "ready"
    next_run = call(ctx, claim, uuid4())
    assert next_run["attempt"] == 2
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM task_runs WHERE id=:id"), {"id": run["id"]}) == "expired"
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:org AND action='task.recover'"), {"org": ctx["a"]}) == 1


def test_nc_007_02_exhausted_attempts_fail(wctx):
    ctx = wctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE tasks SET max_retries=0 WHERE id=:id"), {"id": ctx["task"]})
    run = call(ctx, claim, uuid4())
    expire(ctx, run)
    assert call(ctx, recover) == 1 and state(ctx) == "failed"
    assert call(ctx, claim, uuid4()) is None


def test_nc_007_03_timeout(wctx):
    ctx = wctx
    run = call(ctx, claim, uuid4())
    expire(ctx, run, timeout=True)
    assert call(ctx, recover) == 1
    with ctx["admin"].connect() as c:
        assert c.execute(text("SELECT status,error_code FROM task_runs WHERE id=:id"), {"id": run["id"]}).one() == ("timed_out", "timeout")
    assert state(ctx) == "ready"


def test_nc_007_04_stale_worker_cannot_write(wctx):
    ctx = wctx
    worker = uuid4()
    run = call(ctx, claim, worker)
    expire(ctx, run)
    assert not call(ctx, heartbeat, run["id"], worker)
    assert not call(ctx, complete, run["id"], worker)
    assert not call(ctx, fail, run["id"], worker)
    assert state(ctx) == "running"
    assert call(ctx, recover) == 1
    assert not call(ctx, complete, run["id"], worker)


def test_db_guards_lease_and_terminal_status(wctx):
    ctx = wctx
    worker = uuid4()
    run = call(ctx, claim, worker)
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE tasks SET state='ready' WHERE id=:id"), {"id": ctx["task"]})
    assert error.value.orig.sqlstate == "23514"
    expire(ctx, run)
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE task_runs SET status='done' WHERE id=:id"), {"id": run["id"]})
    assert error.value.orig.sqlstate == "23514"
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE task_runs SET error_code='stale-result' WHERE id=:id"), {"id": run["id"]})
    assert error.value.orig.sqlstate == "23514"
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE tasks SET state='done' WHERE id=:id"), {"id": ctx["task"]})
    assert error.value.orig.sqlstate == "23514"
    assert call(ctx, recover) == 1
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE task_runs SET status='running' WHERE id=:id"), {"id": run["id"]})
    assert error.value.orig.sqlstate == "23514"


def test_concurrent_claim_single_winner(wctx):
    ctx = wctx
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: call(ctx, claim, uuid4()), range(2)))
    assert sum(r is not None for r in runs) == 1
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM task_runs WHERE task_id=:id"), {"id": ctx["task"]}) == 1


def test_heartbeat_fencing_and_handler(wctx):
    ctx = wctx
    worker = uuid4()
    run = call(ctx, claim, worker)
    assert not call(ctx, heartbeat, run["id"], uuid4())
    assert call(ctx, heartbeat, run["id"], worker)
    assert not call(ctx, complete, run["id"], uuid4())
    assert call(ctx, complete, run["id"], worker)
    assert state(ctx) == "done"
    assert not call(ctx, complete, run["id"], worker)


def test_discovery_and_synthetic_handler(wctx):
    ctx = wctx
    with engine().connect() as conn:
        assert ctx["a"] in conn.execute(text("SELECT organization_id FROM worker_due_organizations()")).scalars().all()
    import multiprocessing

    with multiprocessing.Manager() as manager:
        seen = manager.list()
        assert process_once(engine(), ctx["a"], uuid4(), lambda run: seen.append(run["task_id"]))
        assert list(seen) == [ctx["task"]] and state(ctx) == "done"
    with ctx["admin"].begin() as conn:
        conn.execute(text("UPDATE organizations SET status='suspended' WHERE id=:id"), {"id": ctx["b"]})
    with engine().connect() as conn:
        assert ctx["b"] not in conn.execute(text("SELECT organization_id FROM worker_due_organizations()")).scalars().all()


def test_db_rejects_attempt_beyond_limit(wctx):
    ctx = wctx
    run = call(ctx, claim, uuid4())
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status)
          VALUES (:id,:org,:task,99,:worker,'running')"""),
          {"id": uuid4(), "org": ctx["a"], "task": ctx["task"], "worker": uuid4()})
    assert error.value.orig.sqlstate == "23514"
    assert run["attempt"] == 1


def test_suspended_organization_is_not_processed(wctx):
    ctx = wctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:id"), {"id": ctx["a"]})
    with engine().connect() as c:
        assert ctx["a"] not in c.execute(text("SELECT organization_id FROM worker_due_organizations()" )).scalars().all()
    assert call(ctx, claim, uuid4()) is None
    assert call(ctx, recover) == 0
    assert state(ctx) == "ready"


def test_handler_timeout_stops_process_and_recovers(wctx):
    import multiprocessing

    ctx = wctx
    event = multiprocessing.get_context("fork").Event()
    assert process_once(engine(), ctx["a"], uuid4(), lambda _run: event.wait(), lease_seconds=1, run_timeout=1)
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM task_runs WHERE task_id=:id"), {"id": ctx["task"]}) == "timed_out"
    assert state(ctx) == "ready"


def test_timeout_kills_handler_that_ignores_termination(wctx):
    import multiprocessing
    import signal

    ctx = wctx
    event = multiprocessing.get_context("fork").Event()
    def ignores_termination(_run):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        event.wait()
    assert process_once(engine(), ctx["a"], uuid4(), ignores_termination, lease_seconds=1, run_timeout=1)
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM task_runs WHERE task_id=:id"), {"id": ctx["task"]}) == "timed_out"
    assert state(ctx) == "ready"


def test_worker_migration_round_trip_preserves_compatible_run(wctx):
    import os
    import subprocess

    ctx = wctx
    worker = uuid4()
    run = call(ctx, claim, worker)
    assert call(ctx, complete, run["id"], worker)
    subprocess.run(["alembic", "downgrade", "005_budget"], check=True, cwd=os.path.dirname(__file__))
    subprocess.run(["alembic", "upgrade", "head"], check=True, cwd=os.path.dirname(__file__))
    with ctx["admin"].connect() as c:
        assert c.execute(text("SELECT status,attempt FROM task_runs WHERE id=:id"), {"id": run["id"]}).one() == ("done", 1)
        assert c.scalar(text("SELECT state FROM tasks WHERE id=:id"), {"id": ctx["task"]}) == "done"


def test_synthetic_handler_failure_marks_run_and_task_failed(wctx):
    ctx = wctx
    def handler(_run):
        raise RuntimeError("synthetic handler error")
    assert process_once(engine(), ctx["a"], uuid4(), handler)
    assert state(ctx) == "failed"
    with ctx["admin"].connect() as c:
        assert c.execute(text("SELECT status,error_code FROM task_runs WHERE task_id=:id"), {"id": ctx["task"]}).one() == ("failed", "handler_failed")


def test_forked_handler_disposes_inherited_engine_pool(wctx):
    import multiprocessing

    ctx = wctx
    shared_engine = engine()
    with shared_engine.connect() as parent:
        parent_pid = parent.scalar(text("SELECT pg_backend_pid()"))
        with multiprocessing.Manager() as manager:
            child_pids = manager.list()
            def handler(_run):
                with shared_engine.connect() as child:
                    child_pids.append(child.scalar(text("SELECT pg_backend_pid()")))
            assert process_once(shared_engine, ctx["a"], uuid4(), handler)
            assert len(child_pids) == 1 and child_pids[0] != parent_pid
        assert parent.scalar(text("SELECT 1")) == 1
