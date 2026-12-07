"""Isolated synthetic runner and dispatch loop for ONE-008 (dry run).

The runner is a separate process with an allowlisted environment (no tokens, no DATABASE_URL),
its own temporary directory and session; timeout and cancel kill the whole process group.
"""
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import dev_dispatch
import worker
from sqlalchemy import create_engine, text
from tenant import TenantContext, tenant_transaction

LOGGER = logging.getLogger("one.dev_runner")
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ")
MAX_OUTPUT = 65536
FAKE_RUNNER = Path(__file__).with_name("dev_fake_runner.py")


@dataclass(frozen=True)
class RunnerResult:
    outcome: str  # done | failed | timeout | cancelled
    plan: dict | None = None


def runner_env(workdir):
    env = {key: os.environ[key] for key in SAFE_ENV_KEYS if key in os.environ}
    env.update({"HOME": str(workdir), "TMPDIR": str(workdir), "ONE_DEV_DRY_RUN": "1"})
    return env


def _kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def run_isolated(ticket, *, timeout, should_stop=lambda: False, poll=0.2, command=None):
    """Run the synthetic runner for one ticket. should_stop() is polled for cancel/lease loss."""
    with tempfile.TemporaryDirectory(prefix="one-dev-") as tmp:
        workdir = Path(tmp)
        ticket_file = workdir / "ticket.json"
        ticket_file.write_text(json.dumps({"repo": ticket["repo"], "issue_number": ticket["issue_number"]}))
        argv = command or [sys.executable, "-I", str(FAKE_RUNNER)]
        with open(workdir / "stdout", "w+b") as out:
            process = subprocess.Popen([*argv, str(ticket_file)], cwd=workdir, env=runner_env(workdir),
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                                       close_fds=True, start_new_session=True)
            stop_at = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if should_stop():
                        _kill_group(process)
                        return RunnerResult("cancelled")
                    if time.monotonic() >= stop_at:
                        _kill_group(process)
                        return RunnerResult("timeout")
                    time.sleep(poll)
            finally:
                if process.poll() is None:
                    _kill_group(process)
            # Children left in the group (e.g. backgrounded) are killed too.
            _kill_group(process)
            if process.returncode != 0:
                return RunnerResult("failed")
            out.seek(0)
            raw = out.read(MAX_OUTPUT + 1)
        if len(raw) > MAX_OUTPUT:
            return RunnerResult("failed")
        try:
            plan = json.loads(raw)
        except ValueError:
            return RunnerResult("failed")
        if not isinstance(plan, dict) or plan.get("dry_run") is not True:
            return RunnerResult("failed")
        return RunnerResult("done", plan)


def dispatch_once(engine, org, source, worker_id, *, allowlist, lease_seconds=300, run_timeout=1800, command=None):
    """Claim one eligible ticket for org, run it isolated, and close the run. Returns the task state or None."""
    with tenant_transaction(engine, TenantContext(org)) as conn:
        worker.recover(conn)
        dev_dispatch.requeue_failed(conn)
        run = dev_dispatch.claim_ticket(conn, source, worker_id, allowlist=allowlist,
                                        lease_seconds=lease_seconds, run_timeout=run_timeout)
        ticket = None if run is None else conn.execute(
            text("SELECT repo, issue_number FROM dev_tickets WHERE task_id=:t"), {"t": run["task_id"]}).mappings().one()
    if run is None:
        return None
    state = {"lost": False, "cancel": False, "next": 0.0}
    lock = threading.Lock()

    def should_stop():
        now = time.monotonic()
        if now < state["next"]:
            return state["lost"] or state["cancel"]
        state["next"] = now + max(0.2, lease_seconds / 3)
        with lock, tenant_transaction(engine, TenantContext(org)) as conn:
            state["cancel"] = dev_dispatch.cancel_requested(conn, run["id"])
            if not state["cancel"] and not worker.heartbeat(conn, run["id"], worker_id, lease_seconds):
                state["lost"] = True
        return state["lost"] or state["cancel"]

    # Stop before the DB deadline so the run is closed by this worker with a valid lease.
    budget = max(1, run_timeout - max(1, min(30, run_timeout // 10)))
    result = run_isolated(ticket, timeout=budget, should_stop=should_stop, command=command)
    if state["lost"]:
        with tenant_transaction(engine, TenantContext(org)) as conn:
            worker.recover(conn)
        return None
    with tenant_transaction(engine, TenantContext(org)) as conn:
        return dev_dispatch.finish_ticket(conn, run["id"], worker_id, result.outcome)


def main():
    """Disabled unless DEV_DISPATCH_DRY_RUN=1. GitHub access is read-only and also opt-in."""
    if os.environ.get("DEV_DISPATCH_DRY_RUN", "0") != "1":
        LOGGER.info("dev dispatcher disabled")
        return
    import dev_github

    allowlist = tuple(r for r in os.environ.get("DEV_DISPATCH_REPOS", "").split(",") if r.strip())
    source = dev_github.GitHubIssueSource.from_env()
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    worker_id = uuid4()
    interval = worker._duration(int(os.environ.get("DEV_DISPATCH_POLL_SECONDS", "60")), 3600)
    while True:
        try:
            with engine.connect() as conn:
                orgs = conn.execute(text("SELECT organization_id FROM worker_due_organizations()")).scalars().all()
            for org in orgs:
                dispatch_once(engine, org, source, worker_id, allowlist=allowlist)
        except Exception as exc:  # noqa: BLE001
            LOGGER.error("dev dispatch failed: %s", type(exc).__name__)
        time.sleep(interval)


if __name__ == "__main__":
    main()
