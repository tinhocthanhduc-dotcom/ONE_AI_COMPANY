"""ONE-008 PR 2: isolated synthetic runner, cancel/timeout, revision limit and read-only GitHub source."""
import ast
import io
import json
import os
import pathlib
import sys
import threading
import time
from uuid import uuid4

import dev_dispatch
import dev_github
import dev_runner
import pytest
import test_dev_dispatch
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_dev_dispatch import ALLOW, REPO, approved_ticket, issue, tx

context = test_dev_dispatch.context
dctx = test_dev_dispatch.dctx
PY = [sys.executable, "-I", "-c"]


@pytest.fixture
def script(monkeypatch):
    """Tests swap the fixed runner for a synthetic script; production has no such parameter."""
    def use(code):
        monkeypatch.setattr(dev_runner, "_runner_argv", lambda: [*PY, code])
    return use


def dispatch(ctx, run_timeout=5, worker_id=None):
    return dev_runner.dispatch_once(engine(), ctx["a"], ctx["source"], worker_id or uuid4(), allowlist=ALLOW,
                                    lease_seconds=2, run_timeout=run_timeout)


def run(timeout=10, **kwargs):
    return dev_runner.run_isolated({"repo": "acme/scratch", "issue_number": 1}, timeout=timeout, **kwargs)


def runs(ctx, task_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT attempt,status,error_code FROM task_runs WHERE task_id=:t ORDER BY attempt"),
                         {"t": task_id}).all()


def task_state(ctx, task_id):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT state FROM tasks WHERE id=:t"), {"t": task_id})


def actions(ctx, task_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT action FROM audit_events WHERE target_id=:t ORDER BY created_at"), {"t": task_id}).scalars().all()


def test_dry_run_ends_in_review(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    assert dispatch(ctx) == "review"
    assert runs(ctx, ticket["task_id"]) == [(1, "done", None)]
    assert dispatch(ctx) is None  # review is not re-dispatched
    seen = actions(ctx, ticket["task_id"])
    assert seen.index("dev.claimed") < seen.index("dev.started") < seen.index("dev.completed")


def test_nc_008_04_runner_sees_no_dispatcher_secrets(monkeypatch):
    for key in ("GITHUB_TOKEN", "DEV_DISPATCH_GITHUB_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AUDIT_HMAC_KEY"):
        monkeypatch.setenv(key, "synthetic-secret-value")
    assert os.environ.get("DATABASE_URL")
    result = run()
    assert result.outcome == "done"
    keys = set(result.plan["env_keys"])
    # LC_CTYPE may be added by the child interpreter itself (PEP 538 locale coercion).
    assert keys <= set(dev_runner.SAFE_ENV_KEYS) | {"HOME", "TMPDIR", "ONE_DEV_DRY_RUN", "LC_CTYPE"}
    assert not any("TOKEN" in k or "KEY" in k or "DATABASE" in k or "PASSWORD" in k for k in keys)


PROC_PARENT = """
import json, sys
sys.path.insert(0, {here!r})
import dev_runner
probe = ("import json,os\\ntry:\\n  leaked=b'synthetic-secret-value' in open(f'/proc/{{os.getppid()}}/environ','rb').read()\\n"
         "except OSError:\\n  leaked=False\\nprint(json.dumps({{'dry_run':True,'leaked':leaked}}))")
dev_runner._runner_argv = lambda: [sys.executable, "-I", "-c", probe]
print(json.dumps(dev_runner.run_isolated({{"repo": "a/b", "issue_number": 1}}, timeout=10).plan))
"""


def test_runner_cannot_read_dispatcher_environ_via_proc():
    import subprocess

    here = str(pathlib.Path(dev_runner.__file__).parent)
    env = {"PATH": os.environ.get("PATH", ""), "GITHUB_TOKEN": "synthetic-secret-value",
           "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    # The secret is in the dispatcher's *initial* environment, which is what /proc exposes.
    def as_normal_user():
        # Root bypasses /proc permissions. Drop to nobody *before* exec so the new process
        # starts dumpable, exactly like a dispatcher started by a normal service user.
        if os.geteuid() == 0:
            os.setgid(65534)
            os.setuid(65534)

    result = subprocess.run([sys.executable, "-c", PROC_PARENT.format(here=here)], env=env, cwd="/",
                            capture_output=True, text=True, timeout=60, check=False, preexec_fn=as_normal_user)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])["leaked"] is False


def test_runner_command_is_not_configurable():
    import inspect

    for fn in (dev_runner.run_isolated, dev_runner.dispatch_once):
        assert not {"command", "argv", "cmd"} & set(inspect.signature(fn).parameters)
    assert dev_runner._runner_argv()[-1].endswith("dev_fake_runner.py")


def test_runner_workdir_is_private_and_removed(script):
    script("import os,json;print(json.dumps({'dry_run':True,'cwd':os.getcwd(),'home':os.environ['HOME']}))")
    result = run()
    assert result.outcome == "done" and result.plan["cwd"] == result.plan["home"]
    assert not pathlib.Path(result.plan["cwd"]).exists()


def test_invalid_or_oversized_output_fails(script):
    for code in ("print('not json')", "print('[1]')", "import json;print(json.dumps({'dry_run':False}))",
                 "print('x'*70000)", "raise SystemExit(3)"):
        script(code)
        assert run().outcome == "failed"


def alive(pid):
    status = pathlib.Path(f"/proc/{pid}/status")
    return status.exists() and "State:\tZ" not in status.read_text()


SPAWN = ("import os,signal,subprocess,sys,time\n"
         "child=subprocess.Popen([sys.executable,'-c',{child!r}],start_new_session={new_session})\n"
         "open({marker!r},'w').write(str(child.pid))\n")
IGNORE_TERM = "import signal,time\nsignal.signal(signal.SIGTERM,signal.SIG_IGN)\ntime.sleep(60)"


@pytest.mark.parametrize("new_session", [False, True], ids=["same-group", "new-session"])
@pytest.mark.parametrize("leader", ["sleeps", "exits"])
def test_kill_reaches_every_descendant(tmp_path, script, new_session, leader):
    marker = tmp_path / "child.pid"
    tail = "time.sleep(60)\n" if leader == "sleeps" else "import json;print(json.dumps({'dry_run':True}))\n"
    script(SPAWN.format(child=IGNORE_TERM, new_session=new_session, marker=str(marker)) + tail)
    started = time.monotonic()
    result = run(timeout=1.5)
    assert result.outcome == ("timeout" if leader == "sleeps" else "done")
    assert time.monotonic() - started < 15
    child = int(marker.read_text())
    deadline = time.monotonic() + 3
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(child)


def test_timeout_counts_as_failed_attempt(dctx, script):
    ctx = dctx
    ticket = approved_ticket(ctx)
    script("import time;time.sleep(60)")
    assert dispatch(ctx, run_timeout=3) == "failed"
    assert runs(ctx, ticket["task_id"]) == [(1, "failed", "timeout")]


def test_revision_limit_after_two_retries(dctx, script):
    ctx = dctx
    ticket = approved_ticket(ctx)
    script("raise SystemExit(1)")
    assert [dispatch(ctx) for _ in range(3)] == ["failed", "failed", "failed"]
    assert dispatch(ctx) is None
    assert [r.status for r in runs(ctx, ticket["task_id"])] == ["failed", "failed", "failed"]
    seen = actions(ctx, ticket["task_id"])
    assert seen.count("dev.requeued") == 2 and seen.count("dev.revision_limit") == 1


def test_lease_recovery_on_last_attempt_records_revision_limit(dctx):
    import worker

    ctx = dctx
    ticket = approved_ticket(ctx)
    for _ in range(3):
        with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
            run_row = dev_dispatch.claim_ticket(conn, ctx["source"], uuid4(), allowlist=ALLOW, lease_seconds=60, run_timeout=120)
        assert run_row is not None
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("UPDATE task_runs SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": run_row["id"]})
        with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
            worker.recover(conn)
            dev_dispatch.audit_exhausted(conn)
    assert task_state(ctx, ticket["task_id"]) == "failed"
    assert [r.status for r in runs(ctx, ticket["task_id"])] == ["expired", "expired", "expired"]
    assert actions(ctx, ticket["task_id"]).count("dev.revision_limit") == 1
    assert dispatch(ctx) is None and actions(ctx, ticket["task_id"]).count("dev.revision_limit") == 1


def test_cancel_arriving_after_last_poll_wins_over_done(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    worker_id = uuid4()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        run_row = dev_dispatch.claim_ticket(conn, ctx["source"], worker_id, allowlist=ALLOW, lease_seconds=60, run_timeout=120)
    assert tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["owner"]) is True
    assert tx(ctx, dev_dispatch.finish_ticket, run_row["id"], worker_id, "done") == "blocked"
    assert runs(ctx, ticket["task_id"]) == [(1, "cancelled", "cancelled")]


def test_concurrent_cancel_and_finish_do_not_deadlock(dctx):
    from concurrent.futures import ThreadPoolExecutor

    ctx = dctx
    ticket = approved_ticket(ctx)
    worker_id = uuid4()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        run_row = dev_dispatch.claim_ticket(conn, ctx["source"], worker_id, allowlist=ALLOW, lease_seconds=60, run_timeout=120)

    def finish():
        with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
            conn.execute(text("SELECT id FROM tasks WHERE id=:t FOR UPDATE"), {"t": ticket["task_id"]})
            time.sleep(1)
            return dev_dispatch.finish_ticket(conn, run_row["id"], worker_id, "done")

    def cancel():
        time.sleep(0.3)
        return tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["owner"])

    with ThreadPoolExecutor(2) as pool:
        finished, cancelled = pool.submit(finish), pool.submit(cancel)
        # Neither side may fail; the cancel waits for the task lock and is recorded after the finish.
        assert finished.result(timeout=20) == "review"
        assert cancelled.result(timeout=20) is True
    assert runs(ctx, ticket["task_id"]) == [(1, "done", None)]
    assert dispatch(ctx) is None


def test_requeue_rechecks_approval(dctx, script):
    ctx = dctx
    ticket = approved_ticket(ctx)
    script("raise SystemExit(1)")
    assert dispatch(ctx) == "failed"
    ctx["source"].put(issue(body="edited after the failure"))
    assert dispatch(ctx) is None
    assert task_state(ctx, ticket["task_id"]) == "ready"


def test_cancel_kills_runner_and_blocks_ticket(dctx, script):
    ctx = dctx
    ticket = approved_ticket(ctx)
    outcome = {}
    script("import time;time.sleep(60)")
    thread = threading.Thread(target=lambda: outcome.update(state=dispatch(ctx, run_timeout=30)))
    thread.start()
    deadline = time.monotonic() + 10
    while task_state(ctx, ticket["task_id"]) != "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    with pytest.raises(DBAPIError):
        tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["viewer"])
    assert tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["owner"]) is True
    thread.join(20)
    assert not thread.is_alive() and outcome["state"] == "blocked"
    assert runs(ctx, ticket["task_id"]) == [(1, "cancelled", "cancelled")]
    assert dispatch(ctx) is None
    assert tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["owner"]) is False
    with pytest.raises(DBAPIError):
        tx(ctx, lambda c: c.execute(text("UPDATE dev_tickets SET cancel_requested_at=NULL, cancel_requested_by=NULL WHERE task_id=:t"),
                                    {"t": ticket["task_id"]}))


def test_cancel_before_claim_prevents_run(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    assert tx(ctx, dev_dispatch.request_cancel, REPO, 1, ctx["owner"]) is True
    assert dispatch(ctx) is None
    assert runs(ctx, ticket["task_id"]) == []


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_github_source_is_get_only_and_hides_token():
    seen = []

    def opener(request, timeout):
        seen.append((request.get_method(), request.full_url, request.get_header("Authorization"), request.data, timeout))
        return FakeResponse(json.dumps({"state": "open", "title": "T", "body": None,
                                        "labels": [{"name": "state:ready"}]}).encode())

    source = dev_github.GitHubIssueSource("synthetic-token", opener=opener)
    found = source.get("Acme/Scratch", 7)
    assert found == dev_dispatch.Issue("Acme/Scratch", 7, "open", "T", "", ("state:ready",))
    assert seen == [("GET", "https://api.github.com/repos/Acme/Scratch/issues/7", "Bearer synthetic-token", None, 10)]
    assert "synthetic-token" not in repr(source)
    assert source.get("bad", 1) is None and source.get("a/b/c", 1) is None and source.get("a/b", 0) is None
    pr = dev_github.GitHubIssueSource(opener=lambda r, timeout: FakeResponse(b'{"pull_request": {}, "state": "open"}'))
    assert pr.get("a/b", 1) is None


def test_github_source_refuses_redirects():
    import urllib.error
    import urllib.request

    handler = dev_github._NoRedirect()
    request = urllib.request.Request("https://api.github.com/repos/a/b/issues/1", headers={"Authorization": "Bearer t"})
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(request, None, 301, "Moved", {}, "https://evil.example/steal")
    assert dev_github.GitHubIssueSource()._opener == dev_github._OPENER.open


def test_nc_008_03_no_write_path_in_runner_or_github_source():
    for module in (dev_runner, dev_github):
        tree = ast.parse(pathlib.Path(module.__file__).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg in ("method", "data"):
                assert isinstance(node.value, ast.Constant) and node.value.value == "GET", (module.__name__, node.arg)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr.lower() not in {"post", "put", "patch", "delete", "merge", "push"}
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not {"POST", "PUT", "PATCH", "DELETE"} & set(node.value.split())
            if isinstance(node, ast.FunctionDef):
                assert "merge" not in node.name.lower() and "push" not in node.name.lower()


def test_dispatcher_disabled_by_default(monkeypatch):
    monkeypatch.delenv("DEV_DISPATCH_DRY_RUN", raising=False)
    assert dev_runner.main() is None
