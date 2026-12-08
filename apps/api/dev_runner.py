"""Isolated synthetic runner and dispatch loop for ONE-008 (dry run).

The runner is a separate process with an allowlisted environment (no tokens, no DATABASE_URL),
its own temporary directory and session; timeout and cancel kill the whole process group.
"""
import ctypes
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


_PR_SET_DUMPABLE = 4
_PR_SET_CHILD_SUBREAPER = 36


def _prctl(option, value):
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return False
    return libc.prctl(option, value, 0, 0, 0) == 0


def harden_dispatcher():
    """Linux only, idempotent.

    Non-dumpable: /proc/<dispatcher>/environ and memory become unreadable to same-UID
    runners, so secrets in the dispatcher's environment cannot be read through /proc.
    Child subreaper: orphans of the runner (even after setsid) are re-parented to the
    dispatcher, so they can still be found and killed.
    """
    return _prctl(_PR_SET_DUMPABLE, 0) and _prctl(_PR_SET_CHILD_SUBREAPER, 1)


def _process_table():
    parents = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        # Field 4 (ppid) follows the parenthesised command, which may contain spaces.
        fields = stat[stat.rindex(")") + 2:].split()
        parents[int(entry.name)] = (int(fields[1]), fields[0])
    return parents


def _tree(roots):
    table = _process_table()
    found, frontier = set(), [r for r in roots if r in table]
    while frontier:
        pid = frontier.pop()
        if pid in found:
            continue
        found.add(pid)
        frontier.extend(child for child, (ppid, _state) in table.items() if ppid == pid)
    return found


def _kill_tree(process, known_children):
    """SIGKILL the runner, its process group and every descendant, including adopted orphans."""
    me = os.getpid()
    for _ in range(50):
        adopted = {pid for pid, (ppid, _s) in _process_table().items() if ppid == me and pid not in known_children}
        roots = adopted | ({process.pid} if process.poll() is None else set())
        targets = _tree(roots)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        for pid in targets:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        process.poll()
        for pid in adopted:
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass
        if not targets and process.poll() is not None:
            return
        time.sleep(0.05)
    LOGGER.error("runner processes survived kill")


def _runner_argv():
    """The only runner this dry run executes. Not configurable by callers or environment."""
    return [sys.executable, "-I", str(FAKE_RUNNER)]


def run_isolated(ticket, *, timeout, should_stop=lambda: False, poll=0.2, on_start=lambda: None):
    """Run the synthetic runner for one ticket. should_stop() is polled for cancel/lease loss."""
    harden_dispatcher()
    me = os.getpid()
    known_children = {pid for pid, (ppid, _s) in _process_table().items() if ppid == me}
    with tempfile.TemporaryDirectory(prefix="one-dev-") as tmp:
        workdir = Path(tmp)
        ticket_file = workdir / "ticket.json"
        ticket_file.write_text(json.dumps({"repo": ticket["repo"], "issue_number": ticket["issue_number"]}))
        with open(workdir / "stdout", "w+b") as out:
            process = subprocess.Popen([*_runner_argv(), str(ticket_file)], cwd=workdir, env=runner_env(workdir),
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                                       close_fds=True, start_new_session=True)
            outcome = None
            try:
                on_start()
                stop_at = time.monotonic() + timeout
                while process.poll() is None:
                    if should_stop():
                        outcome = "cancelled"
                        break
                    if time.monotonic() >= stop_at:
                        outcome = "timeout"
                        break
                    time.sleep(poll)
            finally:
                # Always sweep: also kills descendants left behind by a runner that exited.
                _kill_tree(process, known_children)
            if outcome:
                return RunnerResult(outcome)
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


def dispatch_once(engine, org, source, worker_id, *, allowlist, lease_seconds=300, run_timeout=1800):
    """Claim one eligible ticket for org, run it isolated, and close the run. Returns the task state or None."""
    with tenant_transaction(engine, TenantContext(org)) as conn:
        worker.recover(conn)
        dev_dispatch.audit_exhausted(conn)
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
    def started():
        with lock, tenant_transaction(engine, TenantContext(org)) as conn:
            dev_dispatch.record_started(conn, run["id"])

    result = run_isolated(ticket, timeout=budget, should_stop=should_stop, on_start=started)
    if state["lost"]:
        with tenant_transaction(engine, TenantContext(org)) as conn:
            worker.recover(conn)
            dev_dispatch.audit_exhausted(conn)
        return None
    with tenant_transaction(engine, TenantContext(org)) as conn:
        return dev_dispatch.finish_ticket(conn, run["id"], worker_id, result.outcome)


def main():
    """Disabled unless DEV_DISPATCH_DRY_RUN=1. GitHub access is read-only and also opt-in."""
    if os.environ.get("DEV_DISPATCH_DRY_RUN", "0") != "1":
        LOGGER.info("dev dispatcher disabled")
        return
    if not harden_dispatcher():
        LOGGER.error("dev dispatcher requires Linux prctl hardening")
        return
    import dev_github

    allowlist = tuple(r for r in os.environ.get("DEV_DISPATCH_REPOS", "").split(",") if r.strip())
    source = dev_github.GitHubIssueSource.from_env()
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True, hide_parameters=True)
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
