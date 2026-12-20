"""ONE-207 (ADR-0009 chỗ 7): the owner approves a department app's waiting item on ONE; the app does the work.

A waiting item of an app is a Việc on ONE (ONE-114). When the app allows a one-click action on it (today: "approve"
a draft post it would let the owner approve in one click), the owner presses it on the Việc. ONE only records the
decision; the app takes it on its next sync (`take`), runs its own approval with the same checks as its own button,
and reports `done` or `failed` with a short code (`report`). Nothing leaves ONE: the app publishes, as before.

- Only the owner decides (approving can publish). The item must be open, its Việc open, the action allowed by the app
  at its last sync and the app still active with "tasks.write". One open decision per item.
- A decision taken but not reported within RETAKE_MINUTES is offered again (the app restarted mid-way); the app's
  approval is idempotent on its side (an approved post is no longer waiting).
- A decision not finished within EXPIRE_HOURS of the owner's press expires (failed "expired"): an app that was down for
  days must not approve a draft that may have changed since; the owner presses again.
- The Việc closes as before, when the app stops listing the item. A decision the app took but whose result never came
  back is then counted done (the item left the app's waiting list), one never taken fails "item_gone".
"""
import re
from datetime import timedelta
from uuid import uuid4

import audit
import cases
from sqlalchemy import text

RETAKE_MINUTES = 30
EXPIRE_HOURS = 24
TAKE_LIMIT = 20
ERROR_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
NOTE_ERRORS = {"low_seo": "điểm SEO thấp, cần sửa bài trong app", "not_found": "app không còn thấy việc này",
               "not_allowed": "app không cho duyệt nhanh việc này", "state": "việc đã đổi trạng thái trong app",
               "expired": "quá 24 giờ app chưa làm, bấm duyệt lại nếu vẫn muốn"}


class Refused(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def decide(conn, org, case_id, action, user_id):
    """Record the owner's decision on the app item behind a Việc. Returns the decision id."""
    row = conn.execute(text("""SELECT t.id, t.app_id, t.status, t.actions, c.status AS case_status, c.step_key,
        a.status AS app_status, 'tasks.write' = ANY(a.scopes) AS can_sync, a.name
      FROM app_tasks t JOIN cases c ON c.organization_id = t.organization_id AND c.id = t.case_id
      JOIN connected_apps a ON a.organization_id = t.organization_id AND a.id = t.app_id
      WHERE t.case_id = :case ORDER BY t.first_seen_at DESC LIMIT 1 FOR UPDATE OF t"""), {"case": case_id}).mappings().first()
    if row is None:
        raise Refused("not_found", 404)
    if row["status"] != "open" or row["case_status"] != "open":
        raise Refused("closed")
    if action not in (row["actions"] or []):
        raise Refused("not_allowed")
    if row["app_status"] != "active" or not row["can_sync"]:
        raise Refused("app")
    expire(conn, {"app_id": row["app_id"]}, conn.scalar(text("SELECT clock_timestamp()")))  # app gone quiet: press again
    if conn.scalar(text("""SELECT 1 FROM app_task_decisions WHERE task_id=:t AND status IN ('pending', 'taken')"""),
                   {"t": row["id"]}):
        raise Refused("pending")
    decision = uuid4()
    conn.execute(text("""INSERT INTO app_task_decisions(id, organization_id, app_id, task_id, action, decided_by)
      VALUES (:id, :org, :app, :task, :action, :user)"""),
                 {"id": decision, "org": org, "app": row["app_id"], "task": row["id"], "action": action, "user": user_id})
    cases.event(conn, org, case_id, "note", actor_type="user", actor_id=user_id, from_step=row["step_key"],
                note=f"Chủ duyệt trên ONE; chờ {row['name']} làm ở lượt đồng bộ kế tiếp")
    audit.record(conn, org, "app_task.decide", actor_id=user_id, target_type="case", target_id=case_id,
                 metadata={"decision_id": str(decision), "action": action, "app_id": str(row["app_id"])})
    return decision


def pending(conn, case_id):
    """The open decision of the Việc's item, for the Việc page: {"action", "status", "created_at"} or None; the last
    finished one when none is open (so a failure stays visible until the next decision)."""
    row = conn.execute(text("""SELECT d.action, d.status, d.error, d.created_at, d.finished_at FROM app_task_decisions d
      JOIN app_tasks t ON t.id = d.task_id WHERE t.case_id = :case
      ORDER BY (d.status IN ('pending', 'taken')) DESC, d.created_at DESC LIMIT 1"""), {"case": case_id}).mappings().first()
    if row is None:
        return None
    if row["status"] in ("pending", "taken") and row["created_at"] < conn.scalar(
            text("SELECT clock_timestamp() - make_interval(hours => :h)"), {"h": EXPIRE_HOURS}):
        # The app stopped calling ONE, so nothing marked it: show it expired; pressing again marks it (decide).
        return {"action": row["action"], "status": "failed", "error": "expired", "created_at": row["created_at"].isoformat(),
                "finished_at": None}
    return {"action": row["action"], "status": row["status"], "error": row["error"],
            "created_at": row["created_at"].isoformat(),
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None}


def take(conn, app, now=None):
    """Decisions for this app to carry out: pending ones, and taken ones not reported within RETAKE_MINUTES."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    expire(conn, app, now)
    rows = conn.execute(text("""SELECT d.id, d.action, t.ext_id, t.kind FROM app_task_decisions d
      JOIN app_tasks t ON t.id = d.task_id
      WHERE d.app_id = :app AND (d.status = 'pending' OR (d.status = 'taken' AND d.taken_at < :stale))
      ORDER BY d.created_at LIMIT :n FOR UPDATE OF d SKIP LOCKED"""),
                        {"app": app["app_id"], "stale": now - timedelta(minutes=RETAKE_MINUTES), "n": TAKE_LIMIT}).mappings().all()
    if rows:
        conn.execute(text("UPDATE app_task_decisions SET status='taken', taken_at=:now WHERE id = ANY(:ids)"),
                     {"now": now, "ids": [r["id"] for r in rows]})
    return [{"id": str(r["id"]), "action": r["action"], "item_id": r["ext_id"], "kind": r["kind"]} for r in rows]


def expire(conn, app, now):
    """Fail this app's open decisions pressed more than EXPIRE_HOURS ago, with a note on each Việc still open."""
    rows = conn.execute(text("""UPDATE app_task_decisions d SET status='failed', error='expired', finished_at=:now
      FROM app_tasks t WHERE t.id = d.task_id AND d.app_id = :app AND d.status IN ('pending', 'taken')
        AND d.created_at < :cut RETURNING d.id, d.organization_id, t.case_id"""),
                        {"app": app["app_id"], "now": now, "cut": now - timedelta(hours=EXPIRE_HOURS)}).mappings().all()
    for r in rows:
        case = conn.execute(text("SELECT status, step_key FROM cases WHERE id=:id"), {"id": r["case_id"]}).first()
        if case is not None and case.status == "open":
            cases.event(conn, r["organization_id"], r["case_id"], "note", from_step=case.step_key,
                        note="Duyệt trên ONE đã hết hạn: " + NOTE_ERRORS["expired"])
    return len(rows)


def report(conn, org, app, decision_id, ok, error=None, now=None):
    """The app's result of a decision it took. Returns the new status; Refused when it is not this app's taken one."""
    if not ok and (not isinstance(error, str) or not ERROR_RE.fullmatch(error)):
        raise Refused("error", 422)
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    row = conn.execute(text("""SELECT d.id, d.status, t.case_id FROM app_task_decisions d
      JOIN app_tasks t ON t.id = d.task_id WHERE d.id = :id AND d.app_id = :app FOR UPDATE OF d"""),
                       {"id": decision_id, "app": app["app_id"]}).mappings().first()
    if row is None:
        raise Refused("not_found", 404)
    if row["status"] != "taken":
        raise Refused("state")
    status = "done" if ok else "failed"
    conn.execute(text("""UPDATE app_task_decisions SET status=:s, error=:e, finished_at=:now WHERE id=:id"""),
                 {"s": status, "e": None if ok else error, "now": now, "id": decision_id})
    case = conn.execute(text("SELECT status, step_key FROM cases WHERE id=:id"), {"id": row["case_id"]}).first()
    if case is not None and case.status == "open":
        note = ("App đã làm theo duyệt trên ONE" if ok else
                "App không làm được: " + NOTE_ERRORS.get(error, error) + ". Mở việc trong app để xử lý")
        cases.event(conn, org, row["case_id"], "note", from_step=case.step_key, note=note)
    audit.record(conn, org, "app_task.decision_result", actor_type="system", target_type="connected_app",
                 target_id=app["app_id"], metadata={"decision_id": str(decision_id), "status": status, "error": error})
    return status
