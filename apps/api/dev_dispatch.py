"""Dev dispatcher (dry run): register approved GitHub issues and claim them one at a time.

GitHub labels are only a necessary condition. Founder, Codex and Claude share one GitHub
account, so a label proves nothing about who approved. The sufficient condition is a
dev.dispatch approval in ONE, decided by an active owner, bound to the issue content hash.
"""
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Protocol
from uuid import uuid4

import approvals
import audit
import worker
from sqlalchemy import text

LOGGER = logging.getLogger("one.dev_dispatch")
READY_LABEL = "state:ready"
ACTION_TYPE = "dev.dispatch"
MAX_REVISIONS = 2


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    state: str
    title: str
    body: str
    labels: tuple[str, ...] = field(default_factory=tuple)


class IssueSource(Protocol):
    """Read-only view of an issue tracker. Implementations must never write."""

    def get(self, repo: str, number: int) -> Issue | None: ...


class FakeIssueSource:
    def __init__(self, issues=()):
        self.issues = {(i.repo.lower(), i.number): i for i in issues}

    def put(self, issue):
        self.issues[(issue.repo.lower(), issue.number)] = issue

    def get(self, repo, number):
        return self.issues.get((repo.lower(), number))


def normalize_repo(repo):
    return repo.strip().lower()


def body_sha256(issue):
    canonical = json.dumps({"title": issue.title, "body": issue.body}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def payload(issue):
    return {"repo": normalize_repo(issue.repo), "issue_number": issue.number,
            "body_sha256": body_sha256(issue), "labels": sorted(set(issue.labels))}


def _tracker_reason(issue, allowlist):
    """Conditions visible on the tracker. All are necessary, none is sufficient."""
    if issue is None:
        return "issue_missing"
    if normalize_repo(issue.repo) not in {normalize_repo(r) for r in allowlist}:
        return "repo_not_allowed"
    if issue.state != "open":
        return "issue_closed"
    if READY_LABEL not in issue.labels:
        return "not_ready"
    return None


def _tenant(conn):
    return worker._tenant(conn)


def register(conn, issue, *, registrar, dispatcher_agent, allowlist, ttl_hours=72):
    """Create or refresh the task and pending approval for one issue. Returns (ticket, reason)."""
    org = _tenant(conn)
    reason = _tracker_reason(issue, allowlist)
    if reason:
        return None, reason
    repo, data = normalize_repo(issue.repo), payload(issue)
    ticket = conn.execute(text("""SELECT d.*, t.state AS task_state FROM dev_tickets d JOIN tasks t
      ON t.organization_id=d.organization_id AND t.id=d.task_id
      WHERE d.repo=:repo AND d.issue_number=:n FOR UPDATE OF d, t"""), {"repo": repo, "n": issue.number}).mappings().first()
    if ticket is not None:
        current = conn.execute(text("SELECT action_hash FROM approvals WHERE id=:id"), {"id": ticket["approval_id"]}).scalar()
        if current == approvals.action_hash(ACTION_TYPE, data) or ticket["task_state"] == "running":
            return dict(ticket), None
        row = approvals.create_approval(conn, org, ticket["task_id"], ACTION_TYPE, data, requested_by_type="agent",
                                        requested_by=dispatcher_agent, ttl_hours=ttl_hours)
        if row is None:
            return None, "no_policy"
        conn.execute(text("UPDATE dev_tickets SET approval_id=:a, body_sha256=:h, updated_at=now() WHERE id=:id"),
                     {"a": row["id"], "h": data["body_sha256"], "id": ticket["id"]})
        audit.record(conn, org, "dev.reapproval_requested", actor_type="agent", actor_id=dispatcher_agent,
                     target_type="task", target_id=ticket["task_id"],
                     metadata={"repo": repo, "issue_number": issue.number, "approval_id": str(row["id"])})
        return dict(ticket) | {"approval_id": row["id"], "body_sha256": data["body_sha256"]}, None
    key = f"dev:{repo}#{issue.number}"
    task_id = uuid4()
    conn.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,
        idempotency_key,request_hash,max_retries)
      VALUES (:id,:org,:title,CAST(:input AS jsonb),'ready','agent',:agent,:user,:key,:hash,:retries)"""),
      {"id": task_id, "org": org, "title": f"[dev] {repo}#{issue.number}",
       "input": json.dumps({"kind": "dev_dispatch", "repo": repo, "issue_number": issue.number}),
       "agent": dispatcher_agent, "user": registrar, "key": key,
       "hash": hashlib.sha256(key.encode()).hexdigest(), "retries": MAX_REVISIONS})
    row = approvals.create_approval(conn, org, task_id, ACTION_TYPE, data, requested_by_type="agent",
                                    requested_by=dispatcher_agent, ttl_hours=ttl_hours)
    if row is None:
        raise RuntimeError("no policy version")  # rolls back the task insert
    ticket = conn.execute(text("""INSERT INTO dev_tickets(id,organization_id,repo,issue_number,task_id,approval_id,body_sha256)
      VALUES (:id,:org,:repo,:n,:task,:approval,:hash) RETURNING *"""),
      {"id": uuid4(), "org": org, "repo": repo, "n": issue.number, "task": task_id,
       "approval": row["id"], "hash": data["body_sha256"]}).mappings().one()
    audit.record(conn, org, "dev.registered", actor_type="agent", actor_id=dispatcher_agent, target_type="task",
                 target_id=task_id, metadata={"repo": repo, "issue_number": issue.number, "approval_id": str(row["id"])})
    return dict(ticket), None


def is_dev_task(conn, task_id):
    return bool(conn.scalar(text("SELECT EXISTS(SELECT 1 FROM dev_tickets WHERE task_id=:t)"), {"t": task_id}))


def eligibility(conn, ticket, issue, allowlist):
    """Return None when the ticket may run now, otherwise the first failing reason. Fail closed."""
    reason = _tracker_reason(issue, allowlist)
    if reason:
        return reason
    if normalize_repo(issue.repo) != ticket["repo"] or issue.number != ticket["issue_number"]:
        return "issue_mismatch"
    data = payload(issue)
    if data["body_sha256"] != ticket["body_sha256"]:
        return "issue_changed"
    approval = conn.execute(text("SELECT * FROM approvals WHERE id=:id"), {"id": ticket["approval_id"]}).mappings().first()
    if approval is None or approval["task_id"] != ticket["task_id"]:
        return "approval_missing"
    if not approvals.is_valid(conn, approval, ACTION_TYPE, data):
        return "approval_invalid"
    # is_valid compares with transaction start time; tracker reads can take a while.
    if not conn.scalar(text("SELECT :expires > clock_timestamp()"), {"expires": approval["expires_at"]}):
        return "approval_invalid"
    owner = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM memberships WHERE user_id=:user AND role='owner'
      AND status='active' AND deleted_at IS NULL)"""), {"user": approval["decided_by"]})
    if not owner:
        return "approver_not_owner"
    return None


def claim_ticket(conn, source, worker_id, *, allowlist, lease_seconds=300, run_timeout=1800):
    """Claim at most one eligible dev ticket; at most one dev run per organization at a time."""
    org = _tenant(conn)
    if not worker._active(conn, org):
        return None
    worker._duration(lease_seconds, 1800)
    worker._duration(run_timeout, 1800)
    # Serialises dispatchers of one organization so the concurrency check cannot race.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('one.dev_dispatch:' || CAST(:org AS text), 0))"),
                 {"org": str(org)})
    busy = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM dev_tickets d JOIN tasks t
      ON t.organization_id=d.organization_id AND t.id=d.task_id WHERE t.state='running')"""))
    if busy:
        return None
    tickets = conn.execute(text("""SELECT d.*, t.agent_id, t.id AS tid FROM dev_tickets d JOIN tasks t
      ON t.organization_id=d.organization_id AND t.id=d.task_id
      WHERE t.state='ready' AND t.agent_id IS NOT NULL AND t.max_retries <= 2
        AND EXISTS(SELECT 1 FROM agents a WHERE a.organization_id=t.organization_id AND a.id=t.agent_id AND a.status='active')
        AND coalesce((SELECT max(r.attempt) FROM task_runs r WHERE r.task_id=t.id),0) < t.max_retries+1
      ORDER BY t.priority DESC, t.created_at, t.id FOR UPDATE OF t SKIP LOCKED""")).mappings().all()
    for ticket in tickets:
        try:
            issue = source.get(ticket["repo"], ticket["issue_number"])
        except Exception as exc:  # noqa: BLE001 - tracker errors never grant a claim
            # Log only the type: tracker messages may echo URLs or credentials.
            LOGGER.warning("dev ticket source failed: %s", type(exc).__name__)
            continue
        if eligibility(conn, ticket, issue, allowlist) is not None:
            continue
        conn.execute(text("SELECT set_config('one.dev_dispatch_claim', :task, true)"), {"task": str(ticket["task_id"])})
        run = worker.start_run(conn, org, {"id": ticket["task_id"], "agent_id": ticket["agent_id"]},
                               worker_id, lease_seconds, run_timeout)
        audit.record(conn, org, "dev.claimed", actor_type="system", target_type="task", target_id=ticket["task_id"],
                     metadata={"repo": ticket["repo"], "issue_number": ticket["issue_number"], "run_id": str(run["id"])})
        return run
    return None


def explain(conn, repo, number, source, allowlist):
    """Operator helper: why a registered ticket is or is not claimable (None means eligible)."""
    ticket = conn.execute(text("SELECT * FROM dev_tickets WHERE repo=:repo AND issue_number=:n"),
                          {"repo": normalize_repo(repo), "n": number}).mappings().first()
    if ticket is None:
        return "not_registered"
    return eligibility(conn, ticket, source.get(repo, number), allowlist)
