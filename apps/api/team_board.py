"""The AI team page (ONE-212, DATA-CONTRACT §139): who is doing what, what came out, what is stuck.

Founder 24/12/2026 ("Làm cả 3, thẻ tiền trước", part 3). One read-only snapshot, counted by code; no model is called
and nothing changes. The four quick questions are four parts of one answer:

- done: Việc agents finished and another agent passed today, plus other agent tasks finished today;
- doing: agent tasks running or waiting for the worker;
- stuck: Việc agents gave back that are still open, agent tasks that failed today, active agents without budget;
- decide: what waits for the owner (messages AI wrote, approvals, requests to accept, Việc after three reminders).

The timeline names the work and its result, never just "one task done". Admin+ (titles of Việc, report summaries); the
number of messages waiting is shown to the owner only, like the messages themselves (§98).
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import agent_work
import biz_metrics
import budget
import kpis
import owner_requests
from fastapi import APIRouter, Request
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter()
MAX_ROWS = 20
FEED_ROWS = 30
FEED_DAYS = 3
SUMMARY_CHARS = 300


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _short(value):
    out = " ".join(str(value or "").split())
    return out if len(out) <= SUMMARY_CHARS else out[:SUMMARY_CHARS - 1].rstrip() + "…"


def _item(row):
    """One line that links to its Việc (or to its task when there is none)."""
    return {"title": row["title"], "role": row["role"], "at": row["at"].isoformat() if row["at"] else None,
            "case_id": str(row["case_id"]) if row["case_id"] else None,
            "task_id": str(row["task_id"]) if row["task_id"] else None, "note": _short(row["note"])}


def _rows(conn, sql, **params):
    rows = conn.execute(text(sql), params).mappings().all()
    return rows, int(rows[0]["total"]) if rows else 0


# The Việc a task works for (agent_work, ONE-211), when there is one.
_WORK = """LEFT JOIN agent_work w ON w.organization_id = t.organization_id AND (w.work_task_id = t.id OR w.check_task_id = t.id)
  LEFT JOIN cases k ON k.organization_id = w.organization_id AND k.id = w.case_id"""
# Tasks agent_work made, a first round it already replaced included.
_OF_WORK = "t.idempotency_key LIKE 'agent-work:%'"
_SUMMARY = """(SELECT coalesce(r.report->>'summary', r.report->>'rationale') FROM agent_reports r
  WHERE r.organization_id = t.organization_id AND r.task_id = t.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1)"""


def _done(conn, since):
    return _rows(conn, f"""SELECT x.*, count(*) OVER () AS total FROM (
        SELECT k.title, w.role_key AS role, w.finished_at AS at, w.case_id, w.work_task_id AS task_id,
          (SELECT r.report->>'summary' FROM agent_reports r WHERE r.organization_id = w.organization_id
             AND r.task_id = w.check_task_id ORDER BY r.created_at DESC, r.id DESC LIMIT 1) AS note
        FROM agent_work w JOIN cases k ON k.organization_id = w.organization_id AND k.id = w.case_id
        WHERE w.status = 'passed' AND w.finished_at >= :since
        UNION ALL
        SELECT t.title, a.role_key, t.updated_at, NULL, t.id, {_SUMMARY}
        FROM tasks t JOIN agents a ON a.organization_id = t.organization_id AND a.id = t.agent_id
        WHERE t.assignee_type = 'agent' AND t.state = 'done' AND t.updated_at >= :since AND NOT {_OF_WORK}
      ) x ORDER BY x.at DESC LIMIT :n""", since=since, n=MAX_ROWS)


def _doing(conn):
    return _rows(conn, f"""SELECT t.title, a.role_key AS role, t.updated_at AS at, w.case_id, t.id AS task_id,
        CASE WHEN t.state = 'running' THEN 'running' ELSE 'queued' END AS note, a.id AS agent_id, count(*) OVER () AS total
      FROM tasks t JOIN agents a ON a.organization_id = t.organization_id AND a.id = t.agent_id {_WORK}
      WHERE t.assignee_type = 'agent' AND t.state IN ('ready', 'running')
      ORDER BY (t.state = 'running') DESC, t.priority DESC, t.created_at, t.id LIMIT :n""", n=MAX_ROWS)


def _stuck(conn, since):
    rows, total = _rows(conn, f"""SELECT x.*, count(*) OVER () AS total FROM (
        SELECT k.title, w.role_key AS role, w.finished_at AS at, w.case_id, w.work_task_id AS task_id, w.reason AS note,
          w.feedback, true AS work
        FROM agent_work w JOIN cases k ON k.organization_id = w.organization_id AND k.id = w.case_id
        WHERE w.status = 'to_owner' AND k.status = 'open'
        UNION ALL
        SELECT t.title, a.role_key, t.updated_at, NULL, t.id, NULL, '', false
        FROM tasks t JOIN agents a ON a.organization_id = t.organization_id AND a.id = t.agent_id
        WHERE t.assignee_type = 'agent' AND t.state = 'failed' AND t.updated_at >= :since AND NOT {_OF_WORK}
      ) x ORDER BY x.at DESC LIMIT :n""", since=since, n=MAX_ROWS)
    return [dict(r) | {"note": agent_work.REASONS.get(r["note"], "") if r["work"] else "Agent chạy bị lỗi"}
            for r in rows], total


def _feed(conn, since):
    """What agents did, newest first: their steps on a Việc, and the results of their other tasks."""
    rows, _total = _rows(conn, f"""SELECT x.*, 0 AS total FROM (
        SELECT k.title, a.role_key AS role, e.created_at AS at, e.case_id, NULL::uuid AS task_id, e.note
        FROM case_events e JOIN cases k ON k.organization_id = e.organization_id AND k.id = e.case_id
          JOIN agents a ON a.organization_id = e.organization_id AND a.id = e.actor_id
        WHERE e.actor_type = 'agent' AND e.created_at >= :since AND e.note <> '' AND e.kind <> 'step'
        UNION ALL
        SELECT k.title, w.role_key, w.finished_at, w.case_id, NULL, 'reason:' || w.reason
        FROM agent_work w JOIN cases k ON k.organization_id = w.organization_id AND k.id = w.case_id
        WHERE w.status = 'to_owner' AND w.finished_at >= :since
        UNION ALL
        SELECT t.title, a.role_key, r.created_at, NULL, t.id, coalesce(r.report->>'summary', r.report->>'rationale')
        FROM agent_reports r JOIN tasks t ON t.organization_id = r.organization_id AND t.id = r.task_id
          JOIN agents a ON a.organization_id = r.organization_id AND a.id = r.agent_id
        WHERE r.created_at >= :since AND NOT {_OF_WORK}
      ) x ORDER BY x.at DESC LIMIT :n""", since=since, n=FEED_ROWS)
    out = []
    for r in rows:
        note = r["note"] or ""
        if note.startswith("reason:"):
            note = f"Giao lại cho chủ: {agent_work.REASONS.get(note[7:], 'cần người xem')}"
        out.append(_item(dict(r) | {"note": note}))
    return out


def _decide(conn, owner):
    """What waits for the owner: counts and where to go. Only what is not zero."""
    drafts = conn.scalar(text("""SELECT count(*) FROM case_drafts d JOIN cases k ON k.id = d.case_id
      WHERE d.status = 'pending' AND k.status = 'open' AND k.step_key = d.step_key
        AND k.step_started_at = d.step_started_at AND k.assignee_type = 'agent'""")) if owner else 0
    approvals = conn.scalar(text("""SELECT count(*) FROM approvals
      WHERE status = 'pending' AND (expires_at IS NULL OR expires_at > now())"""))
    exceptions = conn.scalar(text("SELECT count(*) FROM cases WHERE status = 'open' AND escalation >= 3"))
    reviews, _list = owner_requests.review_waiting(conn, limit=1)
    counts = (("drafts", drafts), ("approvals", approvals), ("requests", reviews), ("exceptions", exceptions))
    return [{"key": k, "count": int(n)} for k, n in counts if n]


def build(conn, org, *, owner=False, now=None):
    """The team page of the connection's tenant. Call inside biz_metrics.snapshot_transaction."""
    tz = ZoneInfo(biz_metrics._timezone(conn))
    today = now.astimezone(tz).date() if now else kpis.today_in(str(tz))
    since = datetime.combine(today, time.min, tzinfo=tz)
    done, done_total = _done(conn, since)
    doing, doing_total = _doing(conn)
    stuck, stuck_total = _stuck(conn, since)
    agents = []
    for a in conn.execute(text("""SELECT a.id, a.role_key, a.status,
          (SELECT count(*) FROM task_runs r WHERE r.organization_id = a.organization_id AND r.agent_id = a.id
             AND r.status = 'done' AND r.finished_at >= :since) AS runs_today,
          (SELECT max(r.finished_at) FROM task_runs r WHERE r.organization_id = a.organization_id
             AND r.agent_id = a.id AND r.status = 'done') AS last_at
        FROM agents a ORDER BY a.role_key, a.created_at, a.id"""), {"since": since}).mappings().all():
        mine = [r for r in doing if r["agent_id"] == a["id"]]
        active = a["status"] == "active"
        budget_ok = not active or budget.available(conn, org, a["id"])
        state = ("paused" if not active else "running" if any(r["note"] == "running" for r in mine)
                 else "no_budget" if not budget_ok else "queued" if mine else "idle")
        agents.append({"id": str(a["id"]), "role": a["role_key"], "state": state, "now": mine[0]["title"] if mine else None,
                       "runs_today": int(a["runs_today"]), "last_at": a["last_at"].isoformat() if a["last_at"] else None})
    order = {"running": 0, "queued": 1, "no_budget": 2, "idle": 3, "paused": 4}
    agents.sort(key=lambda x: (order[x["state"]], -x["runs_today"], x["role"]))
    return {"today": today.isoformat(), "agents": agents,
            "done": {"total": done_total, "items": [_item(r) for r in done]},
            "doing": {"total": doing_total, "items": [_item(r) for r in doing]},
            "stuck": {"total": stuck_total, "items": [_item(r) for r in stuck],
                      "no_budget": [a["role"] for a in agents if a["state"] == "no_budget"]},
            "decide": _decide(conn, owner), "feed": _feed(conn, since - timedelta(days=FEED_DAYS - 1))}


@router.get("/org/team")
@access("admin")
def get_team(request: Request):
    s = request.state.session
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(s["organization_id"])) as c:
        return build(c, s["organization_id"], owner=s["role"] == "owner")
