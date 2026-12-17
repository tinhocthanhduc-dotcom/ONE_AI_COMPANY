"""ONE-008 dev dispatcher (dry run): claim gates against isolated PostgreSQL with a fake tracker."""
import ast
import os
import pathlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import dev_dispatch
import pytest
import worker
from dev_dispatch import FakeIssueSource, Issue
from main import engine
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context as auth_context
from test_auth import sign_in

context = auth_context
REPO = "Acme/Scratch"
ALLOW = ("acme/scratch",)


def issue(number=1, **changes):
    base = Issue(repo=REPO, number=number, state="open", title=f"Ticket {number}", body="Do the thing",
                 labels=("executor:claude", "state:ready"))
    return replace(base, **changes)


@pytest.fixture
def dctx(context):
    ctx = context
    ctx["dispatcher"] = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO policy_versions(id,organization_id,version,document,created_by) VALUES (:id,:org,1,'{}',:user)"),
                  {"id": uuid4(), "org": ctx["a"], "user": ctx["owner"]})
        c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:org,'dev_dispatcher','active')"),
                  {"id": ctx["dispatcher"], "org": ctx["a"]})
    ctx["source"] = FakeIssueSource()
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("dev_tickets", "approvals", "task_runs", "tasks"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)


def tx(ctx, fn, *args, org=None, **kwargs):
    with tenant_transaction(engine(), TenantContext(org or ctx["a"])) as conn:
        return fn(conn, *args, **kwargs)


def register(ctx, item):
    ctx["source"].put(item)
    return tx(ctx, dev_dispatch.register, item, registrar=ctx["owner"], dispatcher_agent=ctx["dispatcher"], allowlist=ALLOW)


def decide(ctx, approval_id, user=None, decision="approved"):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE approvals SET status=:d,decision=:d,decided_by=:u,decided_at=now() WHERE id=:id"),
                  {"d": decision, "u": user or ctx["owner"], "id": approval_id})


def claim(ctx, allowlist=ALLOW, source=None):
    return tx(ctx, dev_dispatch.claim_ticket, source or ctx["source"], uuid4(), allowlist=allowlist,
              lease_seconds=60, run_timeout=120)


def approved_ticket(ctx, number=1, **changes):
    ticket, reason = register(ctx, issue(number, **changes))
    assert reason is None
    decide(ctx, ticket["approval_id"])
    return ticket


def explain(ctx, number=1, allowlist=ALLOW):
    return tx(ctx, dev_dispatch.explain, REPO, number, ctx["source"], allowlist)


def test_owner_approved_ticket_is_claimed_once(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    again, _ = register(ctx, issue())
    assert again["id"] == ticket["id"] and again["approval_id"] == ticket["approval_id"]
    run = claim(ctx)
    assert run is not None and run["task_id"] == ticket["task_id"] and run["agent_id"] == ctx["dispatcher"]
    assert claim(ctx) is None
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT state FROM tasks WHERE id=:id"), {"id": ticket["task_id"]}) == "running"
        assert c.scalar(text("SELECT max_retries FROM tasks WHERE id=:id"), {"id": ticket["task_id"]}) == 2
        actions = c.execute(text("SELECT action FROM audit_events WHERE organization_id=:a AND target_id=:t ORDER BY created_at"),
                            {"a": ctx["a"], "t": ticket["task_id"]}).scalars().all()
    assert "dev.registered" in actions and "dev.claimed" in actions


def test_nc_008_01_missing_ready_label(dctx):
    ctx = dctx
    assert register(ctx, issue(labels=("executor:claude",))) == (None, "not_ready")
    ticket = approved_ticket(ctx, 2)
    ctx["source"].put(issue(2, labels=("executor:claude",)))
    assert explain(ctx, 2) == "not_ready"
    assert claim(ctx) is None
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM task_runs WHERE task_id=:t"), {"t": ticket["task_id"]}) == 0


def test_nc_008_02_label_without_owner_approval(dctx):
    ctx = dctx
    ticket, _ = register(ctx, issue())
    assert explain(ctx) == "approval_invalid"  # pending
    assert claim(ctx) is None
    # Non-owners cannot decide dev.dispatch at all, even as admin (checked at decision time).
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE organization_id=:a AND user_id=:v"), {"a": ctx["a"], "v": ctx["viewer"]})
    with pytest.raises(DBAPIError):
        decide(ctx, ticket["approval_id"], user=ctx["viewer"])
    client = sign_in(ctx, "viewer")
    response = client.post(f"/org/approvals/{ticket['approval_id']}/decide", json={"decision": "approved"})
    assert response.status_code == 403
    # Promoting the admin afterwards does not legitimise anything: the approval is still pending.
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE organization_id=:a AND user_id=:v"), {"a": ctx["a"], "v": ctx["viewer"]})
    assert explain(ctx) == "approval_invalid"
    assert claim(ctx) is None


def test_owner_demoted_after_approval_cannot_dispatch(dctx):
    ctx = dctx
    ticket, _ = register(ctx, issue())
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE organization_id=:a AND user_id=:v"), {"a": ctx["a"], "v": ctx["viewer"]})
    decide(ctx, ticket["approval_id"], user=ctx["viewer"])
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE organization_id=:a AND user_id=:v"), {"a": ctx["a"], "v": ctx["viewer"]})
    assert explain(ctx) == "approver_not_owner"
    assert claim(ctx) is None


def test_ordinary_task_api_cannot_claim_or_move_dev_ticket(dctx):
    ctx = dctx
    ticket, _ = register(ctx, issue())  # approval still pending
    client = sign_in(ctx)
    assert client.post(f"/org/tasks/{ticket['task_id']}/claim").status_code == 409
    for target in ("running", "cancelled"):
        response = client.post(f"/org/tasks/{ticket['task_id']}/transition", json={"to": target, "expected_version": 1})
        assert response.status_code == 409
    decide(ctx, ticket["approval_id"])
    assert client.post(f"/org/tasks/{ticket['task_id']}/claim").status_code == 409
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT state FROM tasks WHERE id=:t"), {"t": ticket["task_id"]}) == "ready"
        assert c.scalar(text("SELECT count(*) FROM task_runs WHERE task_id=:t"), {"t": ticket["task_id"]}) == 0


def test_db_rejects_dev_run_outside_dispatcher_claim(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)

    def bypass(c):
        task = c.execute(text("SELECT * FROM tasks WHERE id=:t FOR UPDATE"), {"t": ticket["task_id"]}).mappings().one()
        return worker.start_run(c, ctx["a"], task, uuid4(), 60, 120)

    with pytest.raises(DBAPIError):
        tx(ctx, bypass)

    def other_task_marker(c):
        c.execute(text("SELECT set_config('one.dev_dispatch_claim', :t, true)"), {"t": str(uuid4())})
        return bypass(c)

    with pytest.raises(DBAPIError):
        tx(ctx, other_task_marker)


def test_approval_expiring_during_tracker_read_is_rejected(dctx):
    import time

    ctx = dctx
    ticket = approved_ticket(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE approvals SET created_at=now()-interval '1 hour', expires_at=clock_timestamp()+interval '400 milliseconds' WHERE id=:id"),
                  {"id": ticket["approval_id"]})

    class Slow:
        def get(self, repo, number):
            time.sleep(0.8)
            return ctx["source"].get(repo, number)

    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        assert dev_dispatch.claim_ticket(conn, Slow(), uuid4(), allowlist=ALLOW) is None


def test_nc_008_02_rejected_or_expired_approval(dctx):
    ctx = dctx
    first, _ = register(ctx, issue(1))
    decide(ctx, first["approval_id"], decision="rejected")
    assert explain(ctx, 1) == "approval_invalid"
    second = approved_ticket(ctx, 2)
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE approvals SET expires_at=now()-interval '1 second', created_at=now()-interval '1 hour' WHERE id=:id"),
                  {"id": second["approval_id"]})
    assert explain(ctx, 2) == "approval_invalid"
    assert claim(ctx) is None


def test_nc_008_02_issue_edited_after_approval(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    edited = issue(body="Do the thing, and also push to main")
    ctx["source"].put(edited)
    assert explain(ctx) == "issue_changed"
    assert claim(ctx) is None
    refreshed, _ = register(ctx, edited)
    assert refreshed["approval_id"] != ticket["approval_id"]
    assert explain(ctx) == "approval_invalid"  # new approval is pending
    decide(ctx, refreshed["approval_id"])
    assert claim(ctx)["task_id"] == ticket["task_id"]


def test_label_change_requires_reapproval(dctx):
    ctx = dctx
    approved_ticket(ctx)
    ctx["source"].put(issue(labels=("executor:codex", "state:ready")))
    assert explain(ctx) == "approval_invalid"
    assert claim(ctx) is None


def test_allowlist_closed_issue_and_tracker_errors_fail_closed(dctx):
    ctx = dctx
    assert register(ctx, issue(repo="Other/Repo"))[1] == "repo_not_allowed"
    assert register(ctx, issue(state="closed"))[1] == "issue_closed"
    approved_ticket(ctx)
    assert claim(ctx, allowlist=()) is None
    ctx["source"].put(issue(state="closed"))
    assert claim(ctx) is None

    class Broken:
        def get(self, repo, number):
            raise TimeoutError("tracker down")

    ctx["source"].put(issue())
    assert claim(ctx, source=Broken()) is None
    ctx["source"].issues.clear()
    assert claim(ctx) is None
    ctx["source"].put(issue())
    assert claim(ctx) is not None


def test_other_tenant_cannot_see_or_claim(dctx):
    ctx = dctx
    approved_ticket(ctx)
    assert tx(ctx, lambda c: c.scalar(text("SELECT count(*) FROM dev_tickets")), org=ctx["b"]) == 0
    assert tx(ctx, dev_dispatch.claim_ticket, ctx["source"], uuid4(), allowlist=ALLOW, org=ctx["b"]) is None
    assert claim(ctx) is not None


def test_concurrency_one_per_organization(dctx):
    ctx = dctx
    for number in range(1, 5):
        approved_ticket(ctx, number)
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda _: claim(ctx), range(4)))
    assert sum(run is not None for run in runs) == 1
    assert claim(ctx) is None


def test_generic_worker_never_claims_dev_ticket(dctx):
    ctx = dctx
    approved_ticket(ctx)
    assert tx(ctx, worker.claim, uuid4()) is None
    assert tx(ctx, worker.claim, uuid4(), agent_only=True) is None


def test_db_guards_on_dev_tickets(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    other = approved_ticket(ctx, 2)
    for sql in ("UPDATE dev_tickets SET task_id=:other WHERE id=:id", "UPDATE dev_tickets SET repo='x/y' WHERE id=:id",
                "UPDATE dev_tickets SET approval_id=:approval WHERE id=:id", "DELETE FROM dev_tickets WHERE id=:id"):
        with pytest.raises(DBAPIError):
            tx(ctx, lambda c, q=sql: c.execute(text(q), {"id": ticket["id"], "other": other["task_id"],
                                                         "approval": other["approval_id"]}))
    claim(ctx)
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        running = c.execute(text("SELECT d.* FROM dev_tickets d JOIN tasks t ON t.id=d.task_id WHERE t.state='running'")).mappings().one()
    with pytest.raises(DBAPIError):
        tx(ctx, lambda c: c.execute(text("UPDATE dev_tickets SET body_sha256=:h WHERE id=:id"), {"h": "f" * 64, "id": running["id"]}))
    with pytest.raises(DBAPIError):
        tx(ctx, lambda c: c.execute(text("UPDATE tasks SET max_retries=5 WHERE id=:id"), {"id": ticket["task_id"]}))


def test_one_014_register_locks_task_before_ticket(dctx):
    """While another transaction holds the task row, register must not hold dev_tickets yet."""
    ctx = dctx
    ticket, _ = register(ctx, issue())
    holder_engine = create_engine(os.environ["DATABASE_URL"])
    holder = holder_engine.connect()
    holder_tx = holder.begin()
    holder.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(ctx["a"])})
    holder.execute(text("SELECT 1 FROM tasks WHERE id=:id FOR UPDATE"), {"id": ticket["task_id"]})
    edited = replace(issue(), body="Edited body")
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(register, ctx, edited)
        try:
            with ctx["admin"].begin() as c:
                waiting = False
                for _ in range(100):
                    waiting = c.scalar(text("""SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                      WHERE datname=current_database() AND wait_event_type='Lock')"""))
                    if waiting:
                        break
                    c.execute(text("SELECT pg_sleep(0.05)"))
                assert waiting
            with ctx["admin"].begin() as c:
                c.execute(text("SET LOCAL lock_timeout = '200ms'"))
                c.execute(text("SELECT 1 FROM dev_tickets WHERE id=:id FOR UPDATE"), {"id": ticket["id"]})
        finally:
            holder_tx.rollback()
            holder.close()
            holder_engine.dispose()
        refreshed, reason = pending.result(timeout=10)
    assert reason is None and refreshed["approval_id"] != ticket["approval_id"]


def test_nc_008_03_dispatcher_has_no_write_or_merge_path():
    tree = ast.parse(pathlib.Path(dev_dispatch.__file__).read_text())
    forbidden_calls = {"post", "put", "patch", "delete", "merge", "push", "urlopen", "request"}
    forbidden_imports = {"requests", "httpx", "urllib", "http", "subprocess", "github"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr.lower() not in forbidden_calls, node.func.attr
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            assert not {n.split(".")[0] for n in names} & forbidden_imports, names
        if isinstance(node, ast.FunctionDef):
            assert "merge" not in node.name.lower()


def test_downgrade_refuses_to_drop_registered_tickets(dctx):
    import os
    import subprocess

    ctx = dctx
    approved_ticket(ctx)
    result = subprocess.run(["alembic", "downgrade", "008_agent_binding"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "dev ticket bindings would be lost" in result.stderr
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"
        assert c.scalar(text("SELECT count(*) FROM dev_tickets WHERE organization_id=:a"), {"a": ctx["a"]}) == 1


def test_runtime_image_contains_every_api_module():
    here = pathlib.Path(dev_dispatch.__file__).parent
    copied = set()
    for line in (here / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY ") and line.rstrip().endswith("./"):
            copied |= set(line.split()[1:-1])
    modules = {p.name for p in here.glob("*.py") if not p.name.startswith("test_") and p.name != "conftest.py"}
    assert modules <= copied, modules - copied
