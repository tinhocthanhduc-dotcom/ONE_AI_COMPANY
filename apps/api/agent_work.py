"""Agents do the Việc the CEO gives them; another agent checks the result (ONE-211).

Founder 24/12/2026: agents work with each other and the owner hears only when a Việc is done or stuck.

1. A Việc of a request marked `ai` goes to the department's agent when the owner turned on "AI làm thay" for that
   department, the agent is active and a different active agent can check (Auditor, else CEO). Otherwise it is
   assigned as before (staff, or the owner).
2. The agent runs its normal task (the same reviewed runner and input as a CEO subtask), which only writes a report
   or drafts inside ONE. Mức A: nothing is sent, paid or changed outside.
3. The checker reads the report (work_check.py): pass closes the Việc; redo runs the work once more with the
   feedback, at most MAX_ROUNDS rounds; anything else gives the Việc to the owner with the reason.
4. A person who moves, reassigns or closes the Việc wins: the agents stop.

Every step is a row in the Việc's timeline, written as the agent that did it.
"""
import hashlib
import json
import logging
from uuid import uuid4

import agent_staff
import audit
import budget
import cases
import ceo_agent
import processes
import request_plan
import support
import work_check
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

LOGGER = logging.getLogger("one.agent_work")

MAX_ROUNDS = 2
PER_PASS = 200
STUCK_HOURS = 6  # a task that has not finished by then (no worker, no model) goes to the owner
PRIORITY = 5
MAX_BRIEF = 500
MAX_FEEDBACK = 300
WAITING = ("draft", "ready", "running")
REASONS = {
    "off": "Phòng đã tắt AI làm thay",
    "agent": "Agent đã tạm dừng",
    "budget": "Hết ngân sách AI",
    "stuck": f"Agent chưa chạy xong sau {STUCK_HOURS} giờ",
    "work_failed": "Agent làm bị lỗi",
    "check_failed": "Agent kiểm bị lỗi",
    "person": "Việc này cần người làm",
    "not_passed": "Đã sửa một lần vẫn chưa đạt",
    "error": "ONE bị lỗi khi xử lý Việc này",
}
DRAFT_ROLES = ("sales", "customer_care")  # their work leaves messages only the owner can send


def pick(conn, department):
    """(role, worker agent id, checker agent id) when agents can take a Việc of this department, else None."""
    role = agent_staff.SWITCHES.get(department)
    if role is None or department not in agent_staff.enabled(conn):
        return None
    agents, _active = agent_staff._agents(conn)
    checker = next((agents[r] for r in work_check.CHECKER_ROLES if r in agents and r != role), None)
    if role not in agents or checker is None:
        return None
    return role, agents[role], checker


def take(conn, org, case_id, picked, brief):
    """Record that the agents do this open Việc (already assigned to the worker agent). The worker's pass starts it."""
    role, agent, checker = picked
    cleaned, _hits = support.mask(" ".join(brief.split()))
    work_id = request_plan.new_request_id()  # an id the model input filter leaves as it is
    conn.execute(text("""INSERT INTO agent_work(id, organization_id, case_id, role_key, worker_agent_id, checker_agent_id, brief)
      VALUES (:id, :org, :case, :role, :agent, :checker, :brief)"""),
                 {"id": work_id, "org": org, "case": case_id, "role": role, "agent": agent, "checker": checker,
                  "brief": cleaned[:MAX_BRIEF]})
    audit.record(conn, org, "agent_work.take", actor_type="system", target_type="case", target_id=case_id,
                 metadata={"work_id": str(work_id), "role": role})
    return work_id


def _task(conn, org, work, case, step, agent, title, task_input):
    key = work_check.task_key(work["id"], step, work["round"])
    task_id = uuid4()
    conn.execute(text("""INSERT INTO tasks(id, organization_id, title, input, state, assignee_type, agent_id, created_by,
        idempotency_key, request_hash, priority)
      VALUES (:id, :org, :title, CAST(:input AS jsonb), 'ready', 'agent', :agent, :by, :key, :hash, :priority)"""),
                 {"id": task_id, "org": org, "title": title[:200], "input": json.dumps(task_input, ensure_ascii=False),
                  "agent": agent, "by": case["created_by"], "key": key,
                  "hash": hashlib.sha256(key.encode()).hexdigest(), "priority": PRIORITY})
    audit.record(conn, org, "task.create", actor_type="system", target_type="task", target_id=task_id,
                 metadata={"source": "agent_work", "work_id": str(work["id"]), "step": step, "round": work["round"],
                           "agent_id": str(agent)})
    return task_id


def _update(conn, work, **values):
    sets = ", ".join(f"{k} = :{k}" for k in values)
    conn.execute(text(f"UPDATE agent_work SET {sets}, updated_at = now() WHERE id = :id"), values | {"id": work["id"]})


def _finish(conn, org, work, status, reason=None):
    conn.execute(text("""UPDATE agent_work SET status = :s, reason = :r, updated_at = now(), finished_at = clock_timestamp()
      WHERE id = :id"""), {"s": status, "r": reason, "id": work["id"]})
    for task_id in (work["work_task_id"], work["check_task_id"]):  # a task nobody started must not run any more
        if task_id is not None:
            conn.execute(text("""UPDATE tasks SET state = 'cancelled', version = version + 1, updated_at = now()
              WHERE id = :id AND state = 'ready'"""), {"id": task_id})
    audit.record(conn, org, "agent_work.finish", actor_type="system", target_type="case", target_id=work["case_id"],
                 metadata={"work_id": str(work["id"]), "status": status, "reason": reason, "round": work["round"]})
    return status


def _to_owner(conn, org, work, case, reason, detail=""):
    owner = agent_staff._owner(conn, org)
    note = REASONS[reason] + (f": {detail}" if detail else "")
    agent_staff._give(conn, org, case, "user" if owner else None, owner, f"{note}. Giao chủ."[:cases.MAX_NOTE])
    return _finish(conn, org, work, "to_owner", reason)


def _note(conn, org, case, agent, body):
    cases.event(conn, org, case["id"], "note", actor_type="agent", actor_id=agent, from_step=case["step_key"], note=body)


def _brief(work, feedback=""):
    """What the worker agent reads (its text field holds MAX_BRIEF characters); the feedback always fits."""
    if not feedback:
        return work["brief"]
    tail = f" Lần trước chưa đạt, cần sửa: {feedback}"
    return work["brief"][:MAX_BRIEF - len(tail)] + tail


def _start(conn, org, work, case, feedback=""):
    if not budget.available(conn, org, work["worker_agent_id"]):
        return _to_owner(conn, org, work, case, "budget")
    task_input = ceo_agent.subtask_input(work["role_key"], _brief(work, feedback))
    task_id = _task(conn, org, work, case, "do", work["worker_agent_id"], case["title"], task_input)
    _update(conn, work, work_task_id=task_id, check_task_id=None, round=work["round"], feedback=feedback, status="working")
    return "started"


def _state(conn, task_id):
    """done | failed | waiting | stuck."""
    row = conn.execute(text("""SELECT state, created_at < now() - make_interval(hours => :h) AS old FROM tasks
      WHERE id = :id"""), {"id": task_id, "h": STUCK_HOURS}).mappings().one()
    if row["state"] == "done":
        return "done"
    if row["state"] in WAITING:
        return "stuck" if row["old"] else "waiting"
    return "failed"


def _report(conn, task_id, kind):
    return conn.scalar(text("""SELECT report FROM agent_reports WHERE task_id = :t AND kind = :k
      ORDER BY created_at DESC, id DESC LIMIT 1"""), {"t": task_id, "k": kind})


def _step(conn, org, work, on, active):
    case = conn.execute(text("SELECT * FROM cases WHERE id = :id FOR UPDATE"), {"id": work["case_id"]}).mappings().one()
    if (case["status"] != "open" or case["step_key"] != "do" or case["assignee_type"] != "agent"
            or case["assignee_id"] != work["worker_agent_id"]):
        return _finish(conn, org, work, "dropped", "taken_over")
    if case["department"] not in on:
        return _to_owner(conn, org, work, case, "off")
    if work["worker_agent_id"] not in active or work["checker_agent_id"] not in active:
        return _to_owner(conn, org, work, case, "agent")
    if work["work_task_id"] is None:
        return _start(conn, org, work, case)
    checking = work["status"] == "checking"
    state = _state(conn, work["check_task_id"] if checking else work["work_task_id"])
    if state == "waiting":
        return "waiting"
    if state == "stuck":
        return _to_owner(conn, org, work, case, "stuck")
    if not checking:
        report = _report(conn, work["work_task_id"], work_check.report_kind(work["role_key"])) if state == "done" else None
        if report is None:
            return _to_owner(conn, org, work, case, "work_failed")
        _note(conn, org, case, work["worker_agent_id"],
              f"Làm xong lần {work['round']}: {str(report.get('summary') or '')[:600]}")
        if not budget.available(conn, org, work["checker_agent_id"]):
            return _to_owner(conn, org, work, case, "budget", "chưa kiểm được kết quả")
        task_id = _task(conn, org, work, case, "check", work["checker_agent_id"], f"Kiểm: {case['title']}",
                        {"work_id": str(work["id"])})
        _update(conn, work, status="checking", check_task_id=task_id)
        return "checking"
    verdict = _report(conn, work["check_task_id"], work_check.REPORT_KIND) if state == "done" else None
    if verdict is None:
        return _to_owner(conn, org, work, case, "check_failed")
    if verdict["verdict"] == "pass":
        cases.advance(conn, org, case, "check", actor_type="agent", actor_id=work["worker_agent_id"],
                      note="Chuyển kết quả cho agent kiểm.")
        case = conn.execute(text("SELECT * FROM cases WHERE id = :id"), {"id": case["id"]}).mappings().one()
        sent = "Tin nháp (nếu có) chưa gửi, vẫn chờ chủ duyệt. " if work["role_key"] in DRAFT_ROLES else ""
        cases.advance(conn, org, case, processes.DONE, actor_type="agent", actor_id=work["checker_agent_id"],
                      note=f"{sent}Kiểm đạt: {verdict['summary']}", outcome_code="completed")
        return _finish(conn, org, work, "passed")
    feedback = " ".join(str(verdict["feedback"]).split())[:MAX_FEEDBACK]
    _note(conn, org, case, work["checker_agent_id"], f"Kiểm chưa đạt lần {work['round']}: {feedback}")
    if verdict["verdict"] == "person":
        return _to_owner(conn, org, work, case, "person", feedback)
    if work["round"] >= MAX_ROUNDS:
        return _to_owner(conn, org, work, case, "not_passed", feedback)
    return _start(conn, org, dict(work) | {"round": work["round"] + 1}, case, feedback)


def _safe_step(conn, org, work, on, active):
    """One broken Việc must not stop the others of the organization (review #441 I1): undo its half step and give it to
    the owner. A lost connection or a deadlock is tried again on the next pass."""
    try:
        with conn.begin_nested():
            return _step(conn, org, work, on, active)
    except OperationalError:
        LOGGER.error("agent work step will be retried work=%s", work["id"])
        return "retry"
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("agent work step failed work=%s error=%s", work["id"], type(exc).__name__)
    try:
        with conn.begin_nested():
            case = conn.execute(text("SELECT * FROM cases WHERE id = :id FOR UPDATE"), {"id": work["case_id"]}).mappings().one()
            if (case["status"] != "open" or case["assignee_type"] != "agent"
                    or case["assignee_id"] != work["worker_agent_id"]):
                return _finish(conn, org, work, "dropped", "taken_over")
            return _to_owner(conn, org, work, case, "error")
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("agent work could not be given to the owner work=%s error=%s", work["id"], type(exc).__name__)
        return "error"


def run(conn, org):
    """One worker pass: move each unfinished work one step. Returns {result: count}."""
    on = agent_staff.enabled(conn)
    _agents, active = agent_staff._agents(conn)
    counts = {}
    for work in conn.execute(text("""SELECT * FROM agent_work WHERE finished_at IS NULL ORDER BY updated_at, id LIMIT :n
      FOR UPDATE SKIP LOCKED"""), {"n": PER_PASS}).mappings().all():
        result = _safe_step(conn, org, work, on, active)
        counts[result] = counts.get(result, 0) + 1
    return counts


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM agent_work_due_organizations()")).scalars().all()


def for_case(conn, case_id):
    """The agents' work on one Việc for its page, or None."""
    row = conn.execute(text("""SELECT w.status, w.round, w.role_key, w.reason, w.work_task_id, w.finished_at,
        a.role_key AS checker FROM agent_work w JOIN agents a ON a.id = w.checker_agent_id WHERE w.case_id = :id"""),
                       {"id": case_id}).mappings().first()
    if row is None:
        return None
    return {"status": row["status"], "round": row["round"], "role": row["role_key"], "checker": row["checker"],
            "reason": REASONS.get(row["reason"]), "task_id": str(row["work_task_id"]) if row["work_task_id"] else None,
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None}
