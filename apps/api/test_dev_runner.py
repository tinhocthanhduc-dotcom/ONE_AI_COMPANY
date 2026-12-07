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
from test_dev_dispatch import ALLOW, REPO, approved_ticket, issue, tx

context = test_dev_dispatch.context
dctx = test_dev_dispatch.dctx
PY = [sys.executable, "-I", "-c"]


def dispatch(ctx, command=None, run_timeout=5, worker_id=None):
    return dev_runner.dispatch_once(engine(), ctx["a"], ctx["source"], worker_id or uuid4(), allowlist=ALLOW,
                                    lease_seconds=2, run_timeout=run_timeout, command=command)


def runs(ctx, task_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT attempt,status,error_code FROM task_runs WHERE task_id=:t ORDER BY attempt"),
                         {"t": task_id}).all()


def task_state(ctx, task_id):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT state FROM tasks WHERE id=:t"), {"t": task_id})


def test_dry_run_ends_in_review(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    assert dispatch(ctx) == "review"
    assert runs(ctx, ticket["task_id"]) == [(1, "done", None)]
    assert dispatch(ctx) is None  # review is not re-dispatched


def test_nc_008_04_runner_sees_no_dispatcher_secrets(monkeypatch):
    for key in ("GITHUB_TOKEN", "DEV_DISPATCH_GITHUB_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AUDIT_HMAC_KEY"):
        monkeypatch.setenv(key, "synthetic-secret-value")
    assert os.environ.get("DATABASE_URL")
    result = dev_runner.run_isolated({"repo": "acme/scratch", "issue_number": 1}, timeout=10)
    assert result.outcome == "done"
    keys = set(result.plan["env_keys"])
    # LC_CTYPE may be added by the child interpreter itself (PEP 538 locale coercion).
    assert keys <= set(dev_runner.SAFE_ENV_KEYS) | {"HOME", "TMPDIR", "ONE_DEV_DRY_RUN", "LC_CTYPE"}
    assert not any("TOKEN" in k or "KEY" in k or "DATABASE" in k or "PASSWORD" in k for k in keys)


def test_runner_workdir_is_private_and_removed():
    script = "import os,json;print(json.dumps({'dry_run':True,'cwd':os.getcwd(),'home':os.environ['HOME']}))"
    result = dev_runner.run_isolated({"repo": "acme/scratch", "issue_number": 1}, timeout=10, command=[*PY, script])
    assert result.outcome == "done" and result.plan["cwd"] == result.plan["home"]
    assert not pathlib.Path(result.plan["cwd"]).exists()


def test_invalid_or_oversized_output_fails():
    for script in ("print('not json')", "print('[1]')", "import json;print(json.dumps({'dry_run':False}))",
                   "print('x'*70000)", "raise SystemExit(3)"):
        assert dev_runner.run_isolated({"repo": "a/b", "issue_number": 1}, timeout=10,
                                       command=[*PY, script]).outcome == "failed"


def test_timeout_kills_whole_process_group(tmp_path):
    marker = tmp_path / "child.pid"
    script = ("import subprocess,sys,time;"
              f"p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);open({str(marker)!r},'w').write(str(p.pid));"
              "time.sleep(60)")
    started = time.monotonic()
    result = dev_runner.run_isolated({"repo": "a/b", "issue_number": 1}, timeout=1.5, command=[*PY, script])
    assert result.outcome == "timeout" and time.monotonic() - started < 10
    child = int(marker.read_text())
    time.sleep(0.2)
    # Dead means gone or a zombie waiting for init to reap it; never still running.
    status = pathlib.Path(f"/proc/{child}/status")
    assert not status.exists() or "State:\tZ" in status.read_text()


def test_timeout_counts_as_failed_attempt(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    assert dispatch(ctx, command=[*PY, "import time;time.sleep(60)"], run_timeout=3) == "failed"
    assert runs(ctx, ticket["task_id"]) == [(1, "failed", "timeout")]


def test_revision_limit_blocks_after_two_retries(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    failing = [*PY, "raise SystemExit(1)"]
    assert [dispatch(ctx, failing) for _ in range(3)] == ["failed", "failed", "blocked"]
    assert dispatch(ctx, failing) is None
    assert [r.status for r in runs(ctx, ticket["task_id"])] == ["failed", "failed", "failed"]
    with ctx["admin"].connect() as c:
        actions = c.execute(text("SELECT action FROM audit_events WHERE target_id=:t"), {"t": ticket["task_id"]}).scalars().all()
    assert actions.count("dev.requeued") == 2 and "dev.revision_limit" in actions


def test_requeue_rechecks_approval(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    assert dispatch(ctx, [*PY, "raise SystemExit(1)"]) == "failed"
    ctx["source"].put(issue(body="edited after the failure"))
    assert dispatch(ctx) is None
    assert task_state(ctx, ticket["task_id"]) == "ready"


def test_cancel_kills_runner_and_blocks_ticket(dctx):
    ctx = dctx
    ticket = approved_ticket(ctx)
    outcome = {}
    thread = threading.Thread(target=lambda: outcome.update(state=dispatch(ctx, [*PY, "import time;time.sleep(60)"], run_timeout=30)))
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
