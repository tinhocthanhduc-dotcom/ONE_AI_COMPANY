"""Cases ("Việc") moving through processes (ADR-0007 D2, D3; ONE-073 / C01).

- A case sits on one step of its process with a deadline (the step's SLA). It moves only to a step the process
  lists as next, by a person (API) or by the step's data check (case tick). Every move, note, assignment and
  escalation is a case_events row; the case row keeps only the current state.
- Overdue step (case tick): first a reminder to the assignee (level 1), then escalation to the CEO (level 2), then
  an exception waiting for the owner (level 3, no further automatic action). Each stage gives the step another
  ESCALATION_GRACE before the next one. Moving the case to another step resets the level.
- Nothing here sends anything outside the system, calls a model, spends money or creates approvals.
"""
import logging
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import processes
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

LOGGER = logging.getLogger("one.cases")
ESCALATION_GRACE = timedelta(hours=24)
ESCALATION_KINDS = {1: "reminder", 2: "escalate", 3: "exception"}
MAX_PER_PASS = 50  # cases handled for one organization in one worker pass
MAX_NOTE = 1000
ASSIGNABLE_ROLES = ("operator", "admin", "owner")
VN = ZoneInfo("Asia/Ho_Chi_Minh")


class CaseError(ValueError):
    """Refused change; `code` is a short, safe reason."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _deadline(step, now, due_at=None):
    if step.sla is None:
        return due_at
    limit = now + step.sla
    return min(limit, due_at) if due_at is not None and due_at > now else limit


def _next_escalation(step, now):
    grace = step.grace if step is not None else None
    if callable(grace):
        return grace(now)
    return now + (grace or ESCALATION_GRACE)


def _next_check(step, now):
    return now + step.check_every if step.check is not None else None


def event(conn, org, case_id, kind, *, actor_type="system", actor_id=None, from_step=None, to_step=None, note="",
          due_at=None, amount_minor=None):
    """Append one timeline row. `due_at` is the step deadline in force when it happened (staff on-time figures)."""
    conn.execute(text("""INSERT INTO case_events(id, organization_id, case_id, kind, from_step, to_step, actor_type,
        actor_id, note, due_at, amount_minor) VALUES (:id, :org, :case, :kind, :from_step, :to_step, :actor_type,
        :actor_id, :note, :due_at, :amount)"""),
                 {"id": uuid4(), "org": org, "case": case_id, "kind": kind, "from_step": from_step, "to_step": to_step,
                  "actor_type": actor_type, "actor_id": actor_id, "note": (note or "")[:MAX_NOTE], "due_at": due_at,
                  "amount": amount_minor})


def check_assignee(conn, org, assignee_type, assignee_id):
    """An active member who can work (operator+) or an active agent of this organization. The organization is
    checked explicitly as well as by RLS."""
    if assignee_type is None:
        return
    if assignee_type == "user":
        ok = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM memberships WHERE organization_id=:org AND user_id=:id
          AND status='active' AND deleted_at IS NULL AND role = ANY(:roles))"""),
          {"org": org, "id": assignee_id, "roles": list(ASSIGNABLE_ROLES)})
    elif assignee_type == "agent":
        ok = conn.scalar(text("SELECT EXISTS(SELECT 1 FROM agents WHERE organization_id=:org AND id=:id AND status='active')"),
                         {"org": org, "id": assignee_id})
    else:
        ok = False
    if not ok:
        raise CaseError("assignee")


def open_case(conn, org, process, *, title, department=None, assignee_type=None, assignee_id=None,
              subject_type="none", subject_ref="", due_at=None, created_by=None, note="", now=None):
    """Insert a case on the process's first step. Returns (id, created); an open case for the same process
    and subject is returned instead of a second one."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    first = process.first
    department = first.department or department
    if department not in processes.DEPARTMENTS:
        raise CaseError("department")
    check_assignee(conn, org, assignee_type, assignee_id)
    case_id = uuid4()
    created = conn.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
        step_due_at, next_check_at, due_at, department, assignee_type, assignee_id, subject_type, subject_ref, created_by)
      VALUES (:id, :org, :process, :version, :title, :step, :step_due, :next_check, :due, :department, :atype, :aid,
        :stype, :sref, :user)
      ON CONFLICT (organization_id, process_key, subject_type, subject_ref) WHERE status = 'open' AND subject_ref <> ''
      DO NOTHING RETURNING id"""),
                           {"id": case_id, "org": org, "process": process.key, "version": process.version, "title": title,
                            "step": first.key, "step_due": _deadline(first, now, due_at),
                            "next_check": _next_check(first, now), "due": due_at, "department": department,
                            "atype": assignee_type, "aid": assignee_id, "stype": subject_type, "sref": subject_ref,
                            "user": created_by}).scalar()
    if created is None:
        existing = conn.scalar(text("""SELECT id FROM cases WHERE process_key=:p AND subject_type=:t AND subject_ref=:r
          AND status='open'"""), {"p": process.key, "t": subject_type, "r": subject_ref})
        return existing, False
    actor = ("user", created_by) if created_by else ("system", None)
    event(conn, org, case_id, "created", actor_type=actor[0], actor_id=actor[1], to_step=first.key, note=note)
    audit.record(conn, org, "case.create", actor_type=actor[0], actor_id=actor[1], target_type="case", target_id=case_id,
                 metadata={"process": process.key, "step": first.key, "department": department,
                           "assignee_type": assignee_type, "subject_type": subject_type})
    return case_id, True


def lock(conn, case_id):
    row = conn.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": case_id}).mappings().first()
    if row is None:
        raise CaseError("not_found")
    if row["status"] != "open":
        raise CaseError("closed")
    return row


def _process_step(row):
    process = processes.get(row["process_key"])
    step = process.step(row["step_key"]) if process else None
    if step is None:
        raise CaseError("unknown_step")
    return process, step


def _active_member(conn, org, user_id):
    return user_id is not None and conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM memberships WHERE organization_id=:org
      AND user_id=:id AND status='active' AND deleted_at IS NULL AND role = ANY(:roles))"""),
      {"org": org, "id": user_id, "roles": list(ASSIGNABLE_ROLES)})


def _assignee_for(conn, row, step):
    """Assignee when the case enters `step` (Step.assign_to); falls back to the current one."""
    keep = (row["assignee_type"], row["assignee_id"])
    if step.assign_to == "department":
        who = suggest_assignee(conn, row["organization_id"], step.department or row["department"])
    elif step.assign_to == "owner":
        who = conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
          AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": row["organization_id"]})
    elif step.assign_to == "creator":
        who = row["created_by"]
    elif step.assign_to == "last_actor":
        who = conn.scalar(text("""SELECT actor_id FROM case_events WHERE case_id=:id AND kind IN ('step', 'closed')
          AND from_step=:step AND actor_type='user' ORDER BY created_at DESC, id DESC LIMIT 1"""),
          {"id": row["id"], "step": step.actor_of or step.key})
    else:
        return keep
    return ("user", who) if _active_member(conn, row["organization_id"], who) else keep


def advance(conn, org, row, to_step, *, actor_type, actor_id=None, note="", outcome_code=None,
            outcome_amount_minor=None, now=None, amount_minor=None):
    """Move a locked open case to a listed next step, or close it with DONE."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    process, step = _process_step(row)
    # A data check may always close the case (e.g. the debt was paid), whatever step it is on (ONE-084).
    by_check = actor_type == "system" and step.check is not None and (
        to_step == processes.DONE or to_step in step.check_only)
    if to_step not in step.next and not by_check:
        raise CaseError("step")
    if outcome_code is not None and to_step != processes.DONE:
        raise CaseError("outcome")
    if to_step == processes.DONE:
        conn.execute(text("""UPDATE cases SET status='done', step_due_at=NULL, next_check_at=NULL, escalation=0,
            outcome_code=:code, outcome_amount_minor=:amount, closed_at=:now, closed_by=:by, updated_at=:now,
            version=version+1 WHERE id=:id"""),
                     {"code": outcome_code, "amount": outcome_amount_minor, "now": now,
                      "by": actor_id if actor_type == "user" else None, "id": row["id"]})
        event(conn, org, row["id"], "closed", actor_type=actor_type, actor_id=actor_id, from_step=row["step_key"],
              to_step=processes.DONE, note=note, due_at=row["step_due_at"],
              amount_minor=amount_minor if amount_minor is not None else outcome_amount_minor)
    else:
        new = process.step(to_step)
        atype, aid = _assignee_for(conn, row, new)
        conn.execute(text("""UPDATE cases SET step_key=:step, step_started_at=:now, step_due_at=:due, next_check_at=:check,
            department=:department, assignee_type=:atype, assignee_id=:aid, escalation=0, updated_at=:now,
            version=version+1 WHERE id=:id"""),
                     {"step": new.key, "now": now, "due": _deadline(new, now, row["due_at"]), "check": _next_check(new, now),
                      "department": new.department or row["department"], "atype": atype, "aid": aid, "id": row["id"]})
        event(conn, org, row["id"], "step", actor_type=actor_type, actor_id=actor_id, from_step=row["step_key"],
              to_step=new.key, note=note, due_at=row["step_due_at"], amount_minor=amount_minor)
    audit.record(conn, org, "case.step", actor_type=actor_type, actor_id=actor_id, target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "from": row["step_key"], "to": to_step,
                           "outcome": outcome_code, "note_chars": len(note or "")})


def cancel(conn, org, row, *, actor_id, note=""):
    conn.execute(text("""UPDATE cases SET status='cancelled', step_due_at=NULL, next_check_at=NULL, closed_at=now(),
        closed_by=:by, updated_at=now(), version=version+1 WHERE id=:id"""), {"by": actor_id, "id": row["id"]})
    event(conn, org, row["id"], "cancelled", actor_type="user", actor_id=actor_id, from_step=row["step_key"], note=note)
    audit.record(conn, org, "case.cancel", actor_id=actor_id, target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "step": row["step_key"], "note_chars": len(note or "")})


def assign(conn, org, row, assignee_type, assignee_id, *, actor_id):
    check_assignee(conn, org, assignee_type, assignee_id)
    conn.execute(text("""UPDATE cases SET assignee_type=:t, assignee_id=:a, updated_at=now(), version=version+1
      WHERE id=:id"""), {"t": assignee_type, "a": assignee_id, "id": row["id"]})
    event(conn, org, row["id"], "assign", actor_type="user", actor_id=actor_id, from_step=row["step_key"],
          note=f"{assignee_type or 'none'}")
    audit.record(conn, org, "case.assign", actor_id=actor_id, target_type="case", target_id=row["id"],
                 metadata={"assignee_type": assignee_type})


def note(conn, org, row, *, actor_id, body):
    event(conn, org, row["id"], "note", actor_type="user", actor_id=actor_id, from_step=row["step_key"], note=body)
    conn.execute(text("UPDATE cases SET updated_at=now(), version=version+1 WHERE id=:id"), {"id": row["id"]})
    audit.record(conn, org, "case.note", actor_id=actor_id, target_type="case", target_id=row["id"],
                 metadata={"note_chars": len(body)})


# ---- staff (ONE-081, ADR-0007 D7): a person's own case ----------------------------------------------------------

def _plan_waits(conn, row):
    return conn.scalar(text("SELECT EXISTS(SELECT 1 FROM action_plans WHERE id::text = :ref AND status = 'pending')"),
                       {"ref": row["subject_ref"]})


STAFF_ACTIONS = ("accept", "start", "done", "decline")


def staff_action(conn, org, row, action, *, user_id, note="", amount_minor=None, outcome=None):
    """Nhận / Đang làm / Xong / Không làm được on a locked open case assigned to `user_id`.

    done: closes the case ("completed") when the step may end it, otherwise moves it to the step's first next step
    (for the manual process: to acceptance by the person who gave it). decline: needs a reason; the case goes back
    to unassigned for an admin to give to someone else."""
    if action not in STAFF_ACTIONS:
        raise CaseError("action")
    if row["assignee_type"] != "user" or row["assignee_id"] != user_id:
        raise CaseError("not_yours")
    if amount_minor is not None and action != "done":
        raise CaseError("amount")
    if outcome is not None and action != "done":
        raise CaseError("outcome")
    if action in ("accept", "start"):
        done_before = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM case_events WHERE case_id=:id AND kind=:kind
          AND actor_type='user' AND actor_id=:user AND created_at >= :since)"""),
          {"id": row["id"], "kind": action, "user": user_id, "since": row["step_started_at"]})
        if done_before:
            raise CaseError("repeat")
        event(conn, org, row["id"], action, actor_type="user", actor_id=user_id, from_step=row["step_key"], note=note,
              due_at=row["step_due_at"])
        conn.execute(text("UPDATE cases SET updated_at=now(), version=version+1 WHERE id=:id"), {"id": row["id"]})
    elif action == "done":
        process, step = _process_step(row)
        if amount_minor is not None and not process.staff_amount:  # review #239 L1: no self-reported sales money
            raise CaseError("amount")
        # A waiting step moves on data or time (its check), not on a click (review #194 L1); an admin can still
        # move it by hand on the case page.
        if step.level == "A" and step.check is not None:
            raise CaseError("waiting")
        # ONE-086: e.g. the quote step moves when the quote is entered. ONE-239: "Xong" is no approval, so the case of a
        # plan that waits closes only with the owner's answer; one with nothing to approve closes like any other.
        if step.form is not None and not (step.form == "plan" and not _plan_waits(conn, row)):
            raise CaseError("form")
        if outcome is not None:  # ONE-085: close with a reason the step allows (Step.staff_outcomes)
            if outcome not in step.staff_outcomes:
                raise CaseError("outcome")
            if not note.strip():
                raise CaseError("reason")
            if amount_minor is not None:  # review #196 L1: a "did not buy" close carries no money into the KPI
                raise CaseError("amount")
            advance(conn, org, row, processes.DONE, actor_type="user", actor_id=user_id, note=note,
                    outcome_code=outcome)
            return
        # Close only where the process knows a plain "completed" outcome (manual work); a process with its own
        # outcomes (e.g. debt collection) is closed by its data check or by an admin choosing the outcome.
        if processes.DONE in step.next and "completed" in process.outcomes:
            advance(conn, org, row, processes.DONE, actor_type="user", actor_id=user_id, note=note,
                    outcome_code="completed", outcome_amount_minor=amount_minor)
        else:
            # ONE-109: never into a step that only its own action enters (e.g. "quoting").
            following = next((n for n in step.next if n != processes.DONE and not process.step(n).form_only), None)
            if following is None:
                raise CaseError("outcome")  # the step only closes, with one of its staff outcomes
            advance(conn, org, row, following, actor_type="user", actor_id=user_id, note=note,
                    amount_minor=amount_minor)
        return
    else:
        if not note.strip():
            raise CaseError("reason")
        conn.execute(text("""UPDATE cases SET assignee_type=NULL, assignee_id=NULL, updated_at=now(), version=version+1
          WHERE id=:id"""), {"id": row["id"]})
        event(conn, org, row["id"], "decline", actor_type="user", actor_id=user_id, from_step=row["step_key"], note=note,
              due_at=row["step_due_at"])
    audit.record(conn, org, f"case.{action}", actor_id=user_id, target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "step": row["step_key"], "note_chars": len(note or "")})


PROMISE_DAYS = 60  # how far ahead a customer's promise may be


def promise(conn, org, row, *, actor_id, promised_on, amount_minor, note="", today):
    """Record a customer's promise to pay on a step that allows it (Step.promise_to). The case moves to that step and
    its deadline becomes the end of the promised day (Vietnam time); the step's check takes over from there."""
    _process, step = _process_step(row)
    if step.promise_to is None:
        raise CaseError("promise")
    if not today <= promised_on <= today + timedelta(days=PROMISE_DAYS):
        raise CaseError("promise_date")
    # The promised amount goes in the note, never in amount_minor: staff KPIs add amount_minor up as money
    # collected, and a promise is not money (review #194 M1).
    amount = (", số tiền " + f"{int(amount_minor):,}".replace(",", ".") + " đ") if amount_minor is not None else ""
    text_note = f"Khách hứa trả ngày {promised_on.strftime('%d/%m/%Y')}{amount}" + (f". {note}" if note else "")
    advance(conn, org, row, step.promise_to, actor_type="user", actor_id=actor_id, note=text_note)
    conn.execute(text("""UPDATE cases SET step_due_at = ((CAST(:day AS date) + 1)::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh')
        - interval '1 second', version=version+1 WHERE id=:id"""), {"day": promised_on, "id": row["id"]})
    audit.record(conn, org, "case.promise", actor_id=actor_id, target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "step": row["step_key"], "days_ahead": (promised_on - today).days})


def suggest_assignee(conn, org, department):
    """Active staff of `department` with the fewest open cases, under their capacity; None when nobody fits."""
    return conn.scalar(text("""SELECT s.user_id FROM staff_profiles s
      JOIN memberships m ON m.organization_id = s.organization_id AND m.user_id = s.user_id
        AND m.status = 'active' AND m.deleted_at IS NULL AND m.role = ANY(:roles)
      CROSS JOIN LATERAL (SELECT count(*) AS n FROM cases c WHERE c.organization_id = s.organization_id
        AND c.status = 'open' AND c.assignee_type = 'user' AND c.assignee_id = s.user_id) load
      WHERE s.organization_id = :org AND s.department = :department AND load.n < s.capacity
      ORDER BY load.n, s.updated_at, s.user_id LIMIT 1"""),
      {"org": org, "department": department, "roles": list(ASSIGNABLE_ROLES)})


def tick(conn, org, row, now):
    """Handle one due, locked open case. Returns what happened."""
    try:
        _process, step = _process_step(row)
    except CaseError:
        step = None
    if step is not None and step.check is not None and row["next_check_at"] is not None and row["next_check_at"] <= now:
        result = None
        try:
            with conn.begin_nested():
                result = step.check(conn, row)
        except Exception:  # noqa: BLE001 - one bad check must not stop the tick; it is retried later
            LOGGER.error("case check failed process=%s step=%s", row["process_key"], row["step_key"])
        if result is not None:
            try:
                advance(conn, org, row, result.to_step, actor_type="system", note=result.note,
                        outcome_code=result.outcome_code, outcome_amount_minor=result.outcome_amount_minor, now=now)
                return "checked"
            except CaseError:
                LOGGER.error("case check returned an invalid step process=%s step=%s", row["process_key"], row["step_key"])
        conn.execute(text("UPDATE cases SET next_check_at=:next, version=version+1 WHERE id=:id"),
                     {"next": now + step.check_every, "id": row["id"]})
        if not (row["step_due_at"] is not None and row["step_due_at"] <= now and row["escalation"] < 3):
            return "check_pending"
        row = conn.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": row["id"]}).mappings().one()
    if row["step_due_at"] is None or row["step_due_at"] > now or row["escalation"] >= 3:
        return "nothing"
    if step is not None and not step.escalate:
        return "nothing"
    level = row["escalation"] + 1
    kind = ESCALATION_KINDS[level]
    # Level 3 waits for the owner: the deadline stays in the past and the case is no longer picked up.
    conn.execute(text("""UPDATE cases SET escalation=:level, step_due_at=:due, version=version+1 WHERE id=:id"""),
                 {"level": level, "due": _next_escalation(step, now) if level < 3 else row["step_due_at"], "id": row["id"]})
    event(conn, org, row["id"], kind, from_step=row["step_key"],
          note="" if step is not None else "unknown step")
    audit.record(conn, org, f"case.{kind}", actor_type="system", target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "step": row["step_key"], "level": level})
    return kind


# ONE-199 (A5): a sales case that reached the owner and then saw nothing for OWNER_IDLE closes by itself; while
# OWNER_BACKLOG or more of one process wait for the owner, no new ones of it open.
OWNER_IDLE = timedelta(days=3)
OWNER_BACKLOG = 5


def owner_backlog(conn, process_key):
    """Open cases of this process waiting for the owner (escalation 3)."""
    return int(conn.scalar(text("""SELECT count(*) FROM cases WHERE process_key=:p AND status='open'
      AND escalation >= 3"""), {"p": process_key}))


def expire_owner_idle(conn, org, process_key, now, *, outcome="not_needed", limit=MAX_PER_PASS):
    """Close cases of this process that wait for the owner and had no event for OWNER_IDLE (nobody acted on them).
    A case whose AI message sits with the sending app is left alone; its pending drafts go stale. Returns the count."""
    rows = conn.execute(text("""SELECT c.* FROM cases c WHERE c.process_key=:p AND c.status='open' AND c.escalation >= 3
        AND NOT EXISTS (SELECT 1 FROM case_events e WHERE e.case_id = c.id AND e.created_at >= :since)
        AND NOT EXISTS (SELECT 1 FROM app_outbox o WHERE o.case_id = c.id AND o.status IN ('queued', 'claimed'))
      ORDER BY c.step_due_at, c.id LIMIT :n FOR UPDATE OF c SKIP LOCKED"""),
                        {"p": process_key, "since": now - OWNER_IDLE, "n": limit}).mappings().all()
    days = OWNER_IDLE.days
    for row in rows:
        conn.execute(text("UPDATE case_drafts SET status='stale', decided_at=now() WHERE case_id=:c AND status='pending'"),
                     {"c": row["id"]})
        advance(conn, org, row, processes.DONE, actor_type="system", outcome_code=outcome, now=now,
                note=f"Chờ chủ {days} ngày không ai xử lý, ONE tự đóng để mở Việc mới")
    if rows:
        audit.record(conn, org, "case.expire", actor_type="system", target_type="organization", target_id=org,
                     metadata={"process": process_key, "count": len(rows)})
    return len(rows)


# ONE-196: steps that never escalate (processes.quiet_steps) are only picked for their data check.
DUE = """status='open' AND ((step_due_at <= :now AND escalation < 3
  AND NOT (process_key || '.' || step_key) = ANY(:quiet)) OR next_check_at <= :now)"""


def run_due(engine, org, now=None):
    """Tick the organization's due cases, one transaction each. Returns the outcomes."""
    outcomes = []
    for _ in range(MAX_PER_PASS):
        with tenant_transaction(engine, TenantContext(org)) as conn:
            if not conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM organizations WHERE id=:id AND status='active'
                AND deleted_at IS NULL)"""), {"id": org}):
                return outcomes
            instant = now or conn.scalar(text("SELECT clock_timestamp()"))
            row = conn.execute(text(f"""SELECT * FROM cases WHERE {DUE}
              ORDER BY LEAST(step_due_at, next_check_at) NULLS LAST, id FOR UPDATE SKIP LOCKED LIMIT 1"""),
                               {"now": instant, "quiet": processes.quiet_steps()}).mappings().first()
            if row is None:
                return outcomes
            outcomes.append(tick(conn, org, row, instant))
    return outcomes


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM case_due_organizations()")).scalars().all()
